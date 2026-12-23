"""Zibal IPG clients; API request, verify and inquiry use Iranian rials."""
from __future__ import annotations

import re
import threading
import time
from typing import Optional, List, Literal
from urllib.parse import urljoin, urlsplit

from irgateway._core import (
    GatewayProtocolError, PaymentAmountMismatch, code_int, decode_json, iban,
    emit_event, is_retryable_read_error, mobile as validate_mobile, money, optional_int,
    optional_string, required_string, rial, sync_post, async_post, url,
    legacy_buyer_fee,
)
from .errors import ERROR_MAP, ZibalException
from .types import (
    MultiplexingInfo, PaymentRequest, PaymentVerification, ZibalConfig,
    ZibalInquiry, ZibalPaymentStatus,
)
from .fees import estimate_buyer_fee


def _validate_proxy(proxy: Optional[str]) -> Optional[str]:
    if proxy is None:
        return None
    parts = urlsplit(proxy) if isinstance(proxy, str) else None
    if (parts is None or parts.scheme not in ('http', 'https', 'socks5', 'socks5h')
            or not parts.hostname):
        raise ValueError('proxy must be an http(s) or socks5 proxy URL')
    return proxy


class ZibalBaseClient:
    def __init__(self, merchant: str, config: Optional[ZibalConfig] = None,
                 *, proxy: Optional[str] = None, event_hook=None):
        self.merchant = required_string(merchant, name='merchant')
        self.config = config if config is not None else ZibalConfig()
        self.config.__post_init__()  # catch post-construction mutation
        self.proxy = _validate_proxy(proxy)
        self._base_url = self.config.api_base_url.rstrip('/') + '/'
        # Best-effort same-client memory (like Zarinpal's): lets verify()
        # validate the charged amount even when the caller omits
        # expected_amount. NOT durable transaction storage.
        self._recent_payments = {}
        self._recent_lock = threading.Lock()
        if event_hook is not None and not callable(event_hook):
            raise ValueError('event_hook must be callable or None')
        self.event_hook = event_hook
        if self.config.startpay_endpoint:
            start = self.config.startpay_endpoint.replace('{track_id}', '1')
            url(start, name='startpay_endpoint')

    def _get_endpoint(self, path: str) -> str:
        return urljoin(self._base_url, path)

    def _begin_post(self) -> float:
        self.config.__post_init__()  # catch mutation after construction
        return time.perf_counter()

    def _end_post(self, path: str, started: float, error: BaseException | None) -> None:
        emit_event(self.event_hook, {
            'gateway': 'zibal', 'operation': path.rsplit('/', 1)[-1],
            'ok': error is None,
            'error_type': type(error).__name__ if error else None,
            'duration_ms': round((time.perf_counter() - started) * 1000, 3),
        })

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
            exc = mapped()
            exc.gateway_message = message if isinstance(message, str) else None
            raise exc
        raise ZibalException(code, message or 'خطای نامشخص در درگاه زیبال', '')

    def _check(self, response: dict, *, allow_codes: tuple[int, ...] = (100,)) -> tuple[int, dict]:
        code, data = self._get_response(response)
        if code not in allow_codes:
            self._handle_error(code, data.get('message'))
        return code, data

    @staticmethod
    def _add_fee(amount: int, currency: str = 'IRT') -> int:
        """Legacy v0.2.11 helper; returns gross amount in caller units."""
        return money(amount) + legacy_buyer_fee(amount, gateway='zibal', currency=currency)

    def _fee_amount(self, amount: int, buyer_fee: int | Literal['auto'] | None) -> int:
        if self.config.fee_type not in ('BUYER', 'MERCHANT'):
            raise ValueError('fee_type must be MERCHANT or BUYER')
        if self.config.fee_type == 'BUYER':
            if buyer_fee is None:
                return legacy_buyer_fee(amount, gateway='zibal', currency=self.config.currency)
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
                         buyer_fee: int | Literal['auto'] | None,
                         allowed_cards: Optional[List[str]] = None,
                         check_mobile_with_card: Optional[bool] = None) -> tuple[dict, int]:
        money(amount)
        url(callback_url, require_https=self.config.require_https)
        required_string(description, name='description')
        total = amount + self._fee_amount(amount, buyer_fee)
        payload = {'merchant': self.merchant, 'amount': rial(total, self.config.currency),
                   'callbackUrl': callback_url, 'description': description}
        if order_id is not None:
            payload['orderId'] = required_string(order_id, name='order_id')
        if mobile is not None:
            payload['mobile'] = validate_mobile(mobile)
        if allowed_cards is not None:
            if (not isinstance(allowed_cards, list) or not allowed_cards
                    or any(not isinstance(card, str)
                           or not re.fullmatch(r'\d{16}', card.strip())
                           for card in allowed_cards)):
                raise ValueError('allowed_cards must be a list of 16-digit card numbers')
            payload['allowedCards'] = [card.strip() for card in allowed_cards]
        if check_mobile_with_card is not None:
            if not isinstance(check_mobile_with_card, bool):
                raise ValueError('check_mobile_with_card must be a boolean')
            payload['checkMobileWithCard'] = check_mobile_with_card
        if multiplexing_infos:
            for item in multiplexing_infos:
                iban(item.iban, name='multiplexing.iban')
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
        message = data.get('message', '')
        return PaymentRequest(track_id=track, code=code,
                              message=message if isinstance(message, str) else '',
                              payment_url=self._get_start_pay_url(track), amount=amount,
                              payable_amount=total, amount_rials=rial(total, self.config.currency),
                              buyer_fee=total - amount)

    def _remember_payment(self, result: PaymentRequest) -> PaymentRequest:
        with self._recent_lock:
            self._recent_payments[result.track_id] = (
                result.amount, result.payable_amount, result.amount_rials)
            if len(self._recent_payments) > 256:
                self._recent_payments.pop(next(iter(self._recent_payments)))
        return result

    def _track_payload(self, track_id: int) -> dict:
        return {'merchant': self.merchant, 'trackId': money(track_id, name='track_id')}

    def _verification_result(self, response: dict, *, expected_amount: Optional[int],
                             allow_already_verified: bool = False,
                             track_id: Optional[int] = None) -> PaymentVerification:
        code, data = self._check(response, allow_codes=(100, 201) if allow_already_verified else (100,))
        received = data.get('amount')
        actual = code_int(received)
        if received is not None and actual is None:
            raise GatewayProtocolError('Zibal verification has invalid amount')
        with self._recent_lock:
            known = (self._recent_payments.get(track_id)
                     if track_id is not None else None)
        expected_rials = None
        if expected_amount is not None:
            money(expected_amount, name='expected_amount')
            if known is not None and expected_amount in known:
                # Caller passed the original, payable or rial total of a
                # payment this client created; all name the same charge.
                expected_rials = known[2]
            else:
                expected_rials = rial(expected_amount, self.config.currency)
        elif known is not None:
            # Same-client payment: validate even without expected_amount,
            # so the legacy verify(track_id) call is no longer fail-open.
            expected_rials = known[2]
        if expected_rials is not None:
            if actual is None:
                raise GatewayProtocolError('Zibal verification missing amount; cannot validate order total')
            if expected_rials != actual:
                raise PaymentAmountMismatch(expected_rials, actual)
        ref_number = optional_int(data.get('refNumber'), name='refNumber')
        if code == 100 and ref_number is None:
            raise GatewayProtocolError('Zibal verification missing refNumber')
        message = data.get('message', '')
        order_id = data.get('orderId')
        if isinstance(order_id, int) and not isinstance(order_id, bool):
            order_id = str(order_id)
        return PaymentVerification(
            code=code, message=message if isinstance(message, str) else '',
            ref_number=ref_number,
            card_number=optional_string(data.get('cardNumber'), name='cardNumber'),
            amount=actual,
            order_id=optional_string(order_id, name='orderId'),
            multiplexing=self._parse_multiplexing(data),
            status=optional_int(data.get('status'), name='status'),
            paid_at=optional_string(data.get('paidAt'), name='paidAt'))

    @staticmethod
    def _parse_multiplexing(data: dict) -> Optional[List[MultiplexingInfo]]:
        raw = data.get('multiplexingInfos')
        if raw is None:
            return None
        if not isinstance(raw, list):
            raise GatewayProtocolError('Zibal verification has invalid multiplexingInfos')
        parsed = []
        for entry in raw:
            if not isinstance(entry, dict):
                raise GatewayProtocolError('Zibal verification has invalid multiplexingInfos')
            parsed.append(MultiplexingInfo(
                iban=optional_string(entry.get('iban'), name='multiplexing.iban') or '',
                amount=optional_int(entry.get('amount'), name='multiplexing.amount') or 0))
        return parsed or None

    def _inquiry_result(self, response: dict) -> dict:
        """Return the raw Zibal inquiry details, without treating it as verification."""
        _, data = self._check(response)
        return data

    def _inquiry_typed_result(self, response: dict) -> ZibalInquiry:
        code, data = self._check(response)
        status_code = optional_int(data.get('status'), name='status')
        try:
            status = ZibalPaymentStatus(status_code) if status_code is not None else None
        except ValueError:
            status = None  # unknown future code; status_code keeps the raw value
        message = data.get('message', '')
        order_id = data.get('orderId')
        if isinstance(order_id, int) and not isinstance(order_id, bool):
            order_id = str(order_id)
        return ZibalInquiry(
            code=code, status=status, status_code=status_code,
            amount=optional_int(data.get('amount'), name='amount'),
            order_id=optional_string(order_id, name='orderId'),
            ref_number=optional_int(data.get('refNumber'), name='refNumber'),
            card_number=optional_string(data.get('cardNumber'), name='cardNumber'),
            paid_at=optional_string(data.get('paidAt'), name='paidAt'),
            message=message if isinstance(message, str) else '')


class ZibalClient(ZibalBaseClient):
    __type__ = 'SYNC'

    def __init__(self, merchant: str, config: Optional[ZibalConfig] = None, *,
                 session=None, proxy: Optional[str] = None, event_hook=None):
        super().__init__(merchant, config, proxy=proxy, event_hook=event_hook)
        self._owns_session = session is None
        if session is None:
            import requests
            session = requests.Session()
            session.headers.update({'Content-Type': 'application/json',
                                    'Accept': 'application/json'})
            if self.config.trust_env is not None:
                session.trust_env = self.config.trust_env
        self._session = session

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        # An injected session stays the caller's responsibility.
        if self._owns_session:
            self._session.close()

    def _post(self, path: str, payload: dict) -> dict:
        started = self._begin_post()
        try:
            result = sync_post(self._session, self._get_endpoint(path), payload,
                               self.config.timeout, proxy=self.proxy,
                               max_response_bytes=self.config.max_response_bytes)
        except BaseException as exc:
            self._end_post(path, started, exc)
            raise
        self._end_post(path, started, None)
        return result

    def _post_read(self, path: str, payload: dict) -> dict:
        # Read-only endpoint: opt-in retries (config.read_retries, default 0).
        attempt = 0
        while True:
            try:
                return self._post(path, payload)
            except Exception as exc:
                if attempt >= self.config.read_retries or not is_retryable_read_error(exc):
                    raise
                attempt += 1
                time.sleep(min(0.5 * 2 ** (attempt - 1), 5.0))

    def calculate_buyer_fee(self, amount: int) -> int:
        """Return the estimated surcharge in config.currency, without any HTTP call."""
        return estimate_buyer_fee(amount, currency=self.config.currency,
                                  policy=self.config.fee_policy)

    def request(self, amount: int, callback_url: str, description: str = 'پرداخت',
                order_id: Optional[str] = None, mobile: Optional[str] = None,
                multiplexing_infos: Optional[List[MultiplexingInfo]] = None,
                *, buyer_fee: int | Literal['auto'] | None = None,
                allowed_cards: Optional[List[str]] = None,
                check_mobile_with_card: Optional[bool] = None) -> PaymentRequest:
        payload, total = self._request_payload(amount, callback_url, description, order_id,
                                               mobile, multiplexing_infos, buyer_fee,
                                               allowed_cards, check_mobile_with_card)
        return self._remember_payment(
            self._request_result(self._post('request', payload), amount, total))

    def verify(self, track_id: int, *, expected_amount: Optional[int] = None,
               allow_already_verified: bool = False) -> PaymentVerification:
        if (self.config.require_expected_amount and expected_amount is None):
            with self._recent_lock:
                known = track_id in self._recent_payments
            if not known:
                raise ValueError(
                    'expected_amount is required for payments not created '
                    'by this client (config.require_expected_amount)')
        return self._verification_result(self._post('verify', self._track_payload(track_id)),
                                         expected_amount=expected_amount,
                                         allow_already_verified=allow_already_verified,
                                         track_id=track_id)

    def inquiry(self, track_id: int) -> dict:
        return self._inquiry_result(self._post_read('inquiry', self._track_payload(track_id)))

    def inquiry_typed(self, track_id: int) -> ZibalInquiry:
        """Typed inquiry result; inquiry() keeps returning the raw dict."""
        return self._inquiry_typed_result(
            self._post_read('inquiry', self._track_payload(track_id)))


class AsyncZibalClient(ZibalBaseClient):
    __type__ = 'ASYNC'

    def __init__(self, merchant: str, config: Optional[ZibalConfig] = None, *,
                 session=None, proxy: Optional[str] = None, event_hook=None):
        if session is None:
            try:
                import aiohttp  # noqa: F401
            except ImportError as exc:
                raise ImportError('Install irgateway[async] for asynchronous clients') from exc
        super().__init__(merchant, config, proxy=proxy, event_hook=event_hook)
        self._owns_session = session is None
        self._session = session
        self._session_loop = None
        self._orphaned_sessions = []

    async def _ensure_session(self):
        import asyncio

        import aiohttp
        loop = asyncio.get_running_loop()
        if self._session is not None and not self._session.closed:
            if self._session_loop is None or self._session_loop is loop:
                self._session_loop = loop
                return
            # Session belongs to a previous (usually closed) event loop and
            # cannot be reused or closed from here; park it to avoid an
            # unclosed-session warning and start fresh on this loop.
            self._orphaned_sessions.append(self._session)
            del self._orphaned_sessions[:-8]  # bounded; oldest dropped
            self._session = None
            self._owns_session = True
        self._session = aiohttp.ClientSession(
            timeout=aiohttp.ClientTimeout(total=self.config.timeout),
            headers={'Content-Type': 'application/json', 'Accept': 'application/json'},
            trust_env=bool(self.config.trust_env))
        self._session_loop = loop
        self._owns_session = True

    async def __aenter__(self):
        await self._ensure_session()
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def close(self):
        # An injected session stays the caller's responsibility.
        if self._owns_session and self._session is not None and not self._session.closed:
            await self._session.close()
        self._session_loop = None

    async def _post(self, path: str, payload: dict) -> dict:
        started = self._begin_post()
        try:
            await self._ensure_session()
            result = await async_post(
                self._session, self._get_endpoint(path), payload,
                proxy=self.proxy,
                max_response_bytes=self.config.max_response_bytes)
        except BaseException as exc:
            self._end_post(path, started, exc)
            raise
        self._end_post(path, started, None)
        return result

    async def _post_read(self, path: str, payload: dict) -> dict:
        attempt = 0
        while True:
            try:
                return await self._post(path, payload)
            except Exception as exc:
                if attempt >= self.config.read_retries or not is_retryable_read_error(exc):
                    raise
                attempt += 1
                import asyncio

                await asyncio.sleep(min(0.5 * 2 ** (attempt - 1), 5.0))

    async def calculate_buyer_fee(self, amount: int) -> int:
        """Return the estimated surcharge in config.currency, without any HTTP call."""
        return estimate_buyer_fee(amount, currency=self.config.currency,
                                  policy=self.config.fee_policy)

    async def request(self, amount: int, callback_url: str, description: str = 'پرداخت',
                      order_id: Optional[str] = None, mobile: Optional[str] = None,
                      multiplexing_infos: Optional[List[MultiplexingInfo]] = None,
                      *, buyer_fee: int | Literal['auto'] | None = None,
                      allowed_cards: Optional[List[str]] = None,
                      check_mobile_with_card: Optional[bool] = None) -> PaymentRequest:
        payload, total = self._request_payload(amount, callback_url, description, order_id,
                                               mobile, multiplexing_infos, buyer_fee,
                                               allowed_cards, check_mobile_with_card)
        return self._remember_payment(
            self._request_result(await self._post('request', payload), amount, total))

    async def verify(self, track_id: int, *, expected_amount: Optional[int] = None,
                     allow_already_verified: bool = False) -> PaymentVerification:
        if (self.config.require_expected_amount and expected_amount is None):
            with self._recent_lock:
                known = track_id in self._recent_payments
            if not known:
                raise ValueError(
                    'expected_amount is required for payments not created '
                    'by this client (config.require_expected_amount)')
        return self._verification_result(await self._post('verify', self._track_payload(track_id)),
                                         expected_amount=expected_amount,
                                         allow_already_verified=allow_already_verified,
                                         track_id=track_id)

    async def inquiry(self, track_id: int) -> dict:
        return self._inquiry_result(
            await self._post_read('inquiry', self._track_payload(track_id)))

    async def inquiry_typed(self, track_id: int) -> ZibalInquiry:
        """Typed inquiry result; inquiry() keeps returning the raw dict."""
        return self._inquiry_typed_result(
            await self._post_read('inquiry', self._track_payload(track_id)))
