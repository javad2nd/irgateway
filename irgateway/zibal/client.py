"""Zibal IPG clients; API request, verify and inquiry use Iranian rials."""
from __future__ import annotations

from typing import Optional, List, Literal
from urllib.parse import urljoin

from irgateway._core import (
    GatewayProtocolError, PaymentAmountMismatch, code_int, decode_json,
    money, required_string, rial, sync_post, async_post, url, legacy_buyer_fee,
)
from .errors import ERROR_MAP, ZibalException
from .types import PaymentRequest, PaymentVerification, ZibalConfig, MultiplexingInfo
from .fees import estimate_buyer_fee


class ZibalBaseClient:
    def __init__(self, merchant: str, config: Optional[ZibalConfig] = None):
        self.merchant = required_string(merchant, name='merchant')
        self.config = config if config is not None else ZibalConfig()
        self._base_url = self.config.api_base_url.rstrip('/') + '/'
        if self.config.startpay_endpoint:
            start = self.config.startpay_endpoint.replace('{track_id}', '1')
            url(start, name='startpay_endpoint')

    def _get_endpoint(self, path: str) -> str:
        return urljoin(self._base_url, path)

    def _get_start_pay_url(self, track_id: int) -> str:
        template = self.config.startpay_endpoint or 'https://gateway.zibal.ir/start/{track_id}'
        return template.replace('{track_id}', str(track_id))

    @staticmethod
    def _get_response(response: dict) -> tuple[int, dict]:
        data = decode_json(response)
        code = code_int(data.get('result'))
        if code is None:
            raise GatewayProtocolError('Zibal response missing a valid result code')
        return code, data

    @staticmethod
    def _handle_error(code: int, message: str | None = None):
        mapped = ERROR_MAP.get(code)
        if mapped:
            raise mapped()
        raise ZibalException(code, message or 'خطای نامشخص در درگاه زیبال', '')

    def _check(self, response: dict, *, allow_codes: tuple[int, ...] = (100,)) -> tuple[int, dict]:
        code, data = self._get_response(response)
        if code not in allow_codes:
            self._handle_error(code, data.get('message'))
        return code, data

    @staticmethod
    def _add_fee(amount: int) -> int:
        """Legacy v0.2.11 helper; returns gross amount in caller units."""
        return money(amount) + legacy_buyer_fee(amount, gateway='zibal')

    def _fee_amount(self, amount: int, buyer_fee: int | Literal['auto'] | None) -> int:
        if self.config.fee_type == 'BUYER':
            if buyer_fee is None:
                return legacy_buyer_fee(amount, gateway='zibal')
            if buyer_fee == 'auto':
                return estimate_buyer_fee(amount, currency=self.config.currency,
                                          policy=self.config.fee_policy)
            return money(buyer_fee, name='buyer_fee', zero=True)
        if buyer_fee is not None:
            raise ValueError('buyer_fee requires config.fee_type=BUYER')
        return 0

    def _request_payload(self, amount: int, callback_url: str, description: str,
                         order_id: Optional[str], mobile: Optional[str],
                         multiplexing_infos: Optional[List[MultiplexingInfo]],
                         buyer_fee: int | Literal['auto'] | None) -> tuple[dict, int]:
        money(amount)
        url(callback_url)
        required_string(description, name='description')
        total = amount + self._fee_amount(amount, buyer_fee)
        payload = {'merchant': self.merchant, 'amount': rial(total, self.config.currency),
                   'callbackUrl': callback_url, 'description': description}
        if order_id is not None:
            payload['orderId'] = required_string(order_id, name='order_id')
        if mobile is not None:
            payload['mobile'] = required_string(mobile, name='mobile')
        if multiplexing_infos:
            split = sum(money(item.amount, name='multiplexing.amount') for item in multiplexing_infos)
            if split > total:
                raise ValueError('Sum of multiplexing amounts exceeds total payable amount')
            payload['multiplexingInfos'] = [dict(item.to_dict(), amount=rial(item.amount, self.config.currency))
                                            for item in multiplexing_infos]
        return payload, total

    def _request_result(self, response: dict, amount: int, total: int) -> PaymentRequest:
        code, data = self._check(response)
        track = code_int(data.get('trackId'))
        if track is None or track <= 0:
            raise GatewayProtocolError('Zibal response missing trackId')
        return PaymentRequest(track_id=track, code=code, message=data.get('message', ''),
                              payment_url=self._get_start_pay_url(track), amount=amount,
                              payable_amount=total, amount_rials=rial(total, self.config.currency),
                              buyer_fee=total - amount)

    def _track_payload(self, track_id: int) -> dict:
        return {'merchant': self.merchant, 'trackId': money(track_id, name='track_id')}

    def _verification_result(self, response: dict, *, expected_amount: Optional[int],
                             allow_already_verified: bool = False) -> PaymentVerification:
        code, data = self._check(response, allow_codes=(100, 201) if allow_already_verified else (100,))
        received = data.get('amount')
        if expected_amount is not None:
            expected_rials = rial(expected_amount, self.config.currency)
            actual = code_int(received)
            if actual is None:
                raise GatewayProtocolError('Zibal verification missing amount; cannot validate order total')
            if expected_rials != actual:
                raise PaymentAmountMismatch(expected_rials, actual)
        return PaymentVerification(code=code, message=data.get('message', ''),
                                   ref_number=data.get('refNumber'), card_number=data.get('cardNumber'),
                                   amount=code_int(received), order_id=data.get('orderId'),
                                   status=code_int(data.get('status')), paid_at=data.get('paidAt'))

    def _inquiry_result(self, response: dict) -> dict:
        """Return the raw Zibal inquiry details, without treating it as verification."""
        _, data = self._check(response)
        return data


class ZibalClient(ZibalBaseClient):
    __type__ = 'SYNC'

    def __init__(self, merchant: str, config: Optional[ZibalConfig] = None):
        import requests
        super().__init__(merchant, config)
        self._session = requests.Session()
        self._session.headers.update({'Content-Type': 'application/json', 'Accept': 'application/json'})

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self._session.close()

    def _post(self, path: str, payload: dict) -> dict:
        return sync_post(self._session, self._get_endpoint(path), payload, self.config.timeout)

    def calculate_buyer_fee(self, amount: int) -> int:
        """Return the estimated surcharge in config.currency, without any HTTP call."""
        return estimate_buyer_fee(amount, currency=self.config.currency,
                                  policy=self.config.fee_policy)

    def request(self, amount: int, callback_url: str, description: str = 'پرداخت',
                order_id: Optional[str] = None, mobile: Optional[str] = None,
                multiplexing_infos: Optional[List[MultiplexingInfo]] = None,
                *, buyer_fee: int | Literal['auto'] | None = None) -> PaymentRequest:
        payload, total = self._request_payload(amount, callback_url, description, order_id,
                                               mobile, multiplexing_infos, buyer_fee)
        return self._request_result(self._post('request', payload), amount, total)

    def verify(self, track_id: int, *, expected_amount: Optional[int] = None,
               allow_already_verified: bool = False) -> PaymentVerification:
        return self._verification_result(self._post('verify', self._track_payload(track_id)),
                                         expected_amount=expected_amount,
                                         allow_already_verified=allow_already_verified)

    def inquiry(self, track_id: int) -> dict:
        return self._inquiry_result(self._post('inquiry', self._track_payload(track_id)))


class AsyncZibalClient(ZibalBaseClient):
    __type__ = 'ASYNC'

    def __init__(self, merchant: str, config: Optional[ZibalConfig] = None):
        try:
            import aiohttp  # noqa: F401
        except ImportError as exc:
            raise ImportError('Install irgateway[async] for asynchronous clients') from exc
        super().__init__(merchant, config)
        self._session = None

    async def _ensure_session(self):
        import aiohttp
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=self.config.timeout),
                                                  headers={'Content-Type': 'application/json', 'Accept': 'application/json'})

    async def __aenter__(self):
        await self._ensure_session()
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def close(self):
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _post(self, path: str, payload: dict) -> dict:
        await self._ensure_session()
        return await async_post(self._session, self._get_endpoint(path), payload)

    async def calculate_buyer_fee(self, amount: int) -> int:
        """Return the estimated surcharge in config.currency, without any HTTP call."""
        return estimate_buyer_fee(amount, currency=self.config.currency,
                                  policy=self.config.fee_policy)

    async def request(self, amount: int, callback_url: str, description: str = 'پرداخت',
                      order_id: Optional[str] = None, mobile: Optional[str] = None,
                      multiplexing_infos: Optional[List[MultiplexingInfo]] = None,
                      *, buyer_fee: int | Literal['auto'] | None = None) -> PaymentRequest:
        payload, total = self._request_payload(amount, callback_url, description, order_id,
                                               mobile, multiplexing_infos, buyer_fee)
        return self._request_result(await self._post('request', payload), amount, total)

    async def verify(self, track_id: int, *, expected_amount: Optional[int] = None,
                     allow_already_verified: bool = False) -> PaymentVerification:
        return self._verification_result(await self._post('verify', self._track_payload(track_id)),
                                         expected_amount=expected_amount,
                                         allow_already_verified=allow_already_verified)

    async def inquiry(self, track_id: int) -> dict:
        return self._inquiry_result(await self._post('inquiry', self._track_payload(track_id)))
