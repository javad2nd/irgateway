"""Zarinpal v4 clients. Monetary inputs use config.currency (default IRT)."""
from __future__ import annotations

from datetime import datetime
import re
from typing import Optional, List, Literal
from urllib.parse import urljoin

from irgateway._core import (
    GatewayProtocolError, code_int, decode_json, money, required_string, rial,
    sync_post, async_post, url, legacy_buyer_fee, PaymentAmountMismatch,
)
from .errors import ERROR_MAP, ZarinpalException
from .types import (
    PaymentRequest, PaymentVerification, UnverifiedTransactions, UnverifiedTransaction,
    PaymentMetadata, ZarinpalConfig, PaymentCartData, Wage, FeeCalculation,
)
from .enums import Environment, PaymentStatus


class BaseClient:
    def __init__(self, merchant_id: str, environment: Environment = Environment.PRODUCTION,
                 config: Optional[ZarinpalConfig] = None):
        self.merchant_id = required_string(merchant_id, name='merchant_id')
        if not isinstance(environment, Environment):
            raise ValueError('environment must be an Environment enum')
        self.environment = environment
        self.config = config if config is not None else ZarinpalConfig()
        self._base_url = environment.value
        self._recent_payments = {}  # best-effort convenience, NOT durable transaction storage
        if self.config.startpay_endpoint:
            url(self.config.startpay_endpoint, name='startpay_endpoint')

    def _get_endpoint(self, path: str) -> str:
        return urljoin(self._base_url, path)

    def _get_custom_endpoint(self, authority: str) -> str:
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', authority):
            raise GatewayProtocolError('Invalid payment authority')
        if self.config.startpay_endpoint:
            return urljoin(self.config.startpay_endpoint.rstrip('/') + '/', authority)
        return self._get_endpoint(f'pg/StartPay/{authority}')

    @staticmethod
    def _get_response(response: dict) -> tuple[int, dict]:
        response = decode_json(response)
        data = response.get('data')
        if isinstance(data, dict) and 'code' in data:
            code = code_int(data['code'])
            if code is None:
                raise GatewayProtocolError('Invalid Zarinpal response code')
            return code, data
        errors = response.get('errors')
        if isinstance(errors, dict) and errors:
            code = code_int(errors.get('code'))
            if code is None:
                # Example: {"errors": {"authority": ["Invalid authority", "-54"]}}
                for value in errors.values():
                    if isinstance(value, list):
                        for item in reversed(value):
                            code = code_int(item)
                            if code is not None:
                                break
                    if code is not None:
                        break
            if code is None:
                raise GatewayProtocolError(f"Zarinpal returned validation errors: {str(errors)[:250]}")
            return code, errors
        raise GatewayProtocolError('Zarinpal response missing data.code or errors.code')

    @staticmethod
    def _handle_error(code: int, data: dict | None = None):
        exception = ERROR_MAP.get(code)
        if exception:
            raise exception()
        message = data.get('message') if isinstance(data, dict) else None
        raise ZarinpalException(code, message or 'Zarinpal returned an unknown error', '')

    def _check(self, response: dict, *, allow_codes: tuple[int, ...] = (100,)) -> tuple[int, dict]:
        code, data = self._get_response(response)
        if code not in allow_codes:
            self._handle_error(code, data)
        return code, data

    @staticmethod
    def _add_fee(amount: int) -> int:
        """Legacy v0.2.11 helper; returns gross amount in caller units."""
        return money(amount) + legacy_buyer_fee(amount, gateway='zarinpal')

    def _fee_amount(self, buyer_fee: int | Literal['auto'] | None) -> int:
        """Validate a resolved fee. Auto quotes are fetched before building payload."""
        if self.config.fee_type == 'BUYER':
            if buyer_fee is None:
                raise ValueError('Internal error: buyer_fee must be resolved before building the payment')
            return money(buyer_fee, name='buyer_fee', zero=True)
        if buyer_fee is not None:
            raise ValueError('buyer_fee requires config.fee_type=BUYER')
        return 0

    def _auto_fee_from_quote(self, amount: int, quote: FeeCalculation) -> int:
        """Prefer gateway's proposed gross amount; never guess missing quotes.

        A Payer fee is already billed by Zarinpal, so adding a *second* local
        surcharge would double charge the customer.
        """
        base_rials = rial(amount, self.config.currency)
        quoted_base = code_int(quote.amount)
        if quoted_base != base_rials:
            raise GatewayProtocolError('Zarinpal fee quote amount does not match the order')
        fee_type = quote.fee_type
        if not isinstance(fee_type, str):
            raise GatewayProtocolError('Zarinpal fee quote missing fee_type')
        normalized = fee_type.strip().lower()
        if normalized == 'payer':
            return 0
        if normalized != 'merchant':
            raise GatewayProtocolError('Unexpected Zarinpal fee_type in fee quote')
        suggested = code_int(quote.suggested_amount)
        if suggested is None or suggested < base_rials:
            raise GatewayProtocolError('Zarinpal fee quote missing valid suggested_amount')
        # Round UP to avoid undercharging when the quote is not whole toman.
        unit = 10 if self.config.currency == 'IRT' else 1
        payable = (suggested + unit - 1) // unit
        return payable - amount

    def _request_payload(self, amount: int, callback_url: str, description: str,
                         metadata: Optional[PaymentMetadata], cart_data: Optional[PaymentCartData],
                         wages: Optional[List[Wage]], buyer_fee: int | None, referrer_id: Optional[str]) -> tuple[dict, int]:
        money(amount)
        url(callback_url)
        required_string(description, name='description')
        total = amount + self._fee_amount(buyer_fee)
        gateway_amount = rial(total, self.config.currency)
        # Send IRR explicitly. Zarinpal verify() always accepts amount in IRR.
        payload = {'merchant_id': self.merchant_id, 'amount': gateway_amount,
                   'currency': 'IRR', 'callback_url': callback_url, 'description': description}
        if referrer_id is not None:
            payload['referrer_id'] = required_string(referrer_id, name='referrer_id')
        if metadata:
            payload['metadata'] = {k: v for k, v in metadata.to_dict().items() if v is not None}
        if cart_data:
            cart = cart_data.to_dict()
            factor = 10 if self.config.currency == 'IRT' else 1
            for item in cart.get('items', []):
                for key in ('item_amount', 'item_amount_sum'):
                    if item.get(key) is not None:
                        money(item[key], name=key, zero=True)
                        item[key] *= factor
            for section in ('added_costs', 'deductions'):
                if cart.get(section):
                    for k, val in cart[section].items():
                        if val is not None:
                            money(val, name=k, zero=True)
                            cart[section][k] = val * factor
            payload['cart_data'] = cart
        if wages:
            total_wages = sum(money(w.amount, name='wage.amount') for w in wages)
            if total_wages > total:
                raise ValueError('Sum of wages exceeds total payable amount')
            payload['wages'] = [dict(w.to_dict(), amount=rial(w.amount, self.config.currency)) for w in wages]
        return payload, total

    def _request_result(self, response: dict, amount: int, total: int) -> PaymentRequest:
        code, data = self._check(response)
        authority = data.get('authority')
        if not isinstance(authority, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', authority):
            raise GatewayProtocolError('Zarinpal response has invalid authority')
        return PaymentRequest(authority=authority, code=code,
                              payment_url=self._get_custom_endpoint(authority),
                              fee_type=data.get('fee_type'), fee=data.get('fee'),
                              amount=amount, payable_amount=total,
                              amount_rials=rial(total, self.config.currency),
                              buyer_fee=total - amount)

    def _remember_payment(self, result: PaymentRequest) -> PaymentRequest:
        self._recent_payments[result.authority] = (
            result.amount, result.payable_amount, result.amount_rials)
        if len(self._recent_payments) > 256:
            self._recent_payments.pop(next(iter(self._recent_payments)))
        return result

    def _verify_payload(self, authority: str, amount: int, *, amount_is_rials: bool = False) -> dict:
        authority = required_string(authority, name='authority')
        money(amount)
        if amount_is_rials:
            if authority in self._recent_payments:
                expected = self._recent_payments[authority][2]
                if expected != amount:
                    raise PaymentAmountMismatch(expected, amount)
            gateway_amount = amount
        elif authority in self._recent_payments:
            original, payable, actual_rials = self._recent_payments[authority]
            if amount not in (original, payable, actual_rials):
                raise PaymentAmountMismatch(actual_rials, rial(amount, self.config.currency))
            gateway_amount = actual_rials
        else:
            # No reliable way to infer an older order's original currency or
            # surcharge without persistent order data. Retain the v0.3.x IRT
            # contract, with a public explicit-IRR switch for legacy workarounds.
            gateway_amount = rial(amount, self.config.currency)
        return {'merchant_id': self.merchant_id,
                'authority': authority, 'amount': gateway_amount}

    def _verify_result(self, response: dict, allow_already_verified: bool) -> PaymentVerification:
        code, data = self._check(response, allow_codes=(100, 101) if allow_already_verified else (100,))
        wages = data.get('wages')
        return PaymentVerification(code=code, ref_id=data.get('ref_id'),
                                   card_pan=data.get('card_pan'), card_hash=data.get('card_hash'),
                                   fee_type=data.get('fee_type'), fee=data.get('fee'),
                                   wages=[Wage.from_dict(w) for w in wages] if isinstance(wages, list) else None)

    def _unverified_result(self, response: dict) -> UnverifiedTransactions:
        code, data = self._check(response)
        authorities = []
        for item in data.get('authorities', []):
            if not isinstance(item, dict):
                raise GatewayProtocolError('Invalid unverified transaction')
            date = item.get('date')
            if isinstance(date, str):
                try:
                    date = datetime.fromisoformat(date.replace('Z', '+00:00'))
                except ValueError as exc:
                    raise GatewayProtocolError('Invalid transaction date') from exc
            authorities.append(UnverifiedTransaction(authority=item.get('authority'),
                                                     amount=item.get('amount'),
                                                     callback_url=item.get('callback_url'),
                                                     referer=item.get('referer'), date=date))
        return UnverifiedTransactions(code=code, authorities=authorities)

    def _inquiry_result(self, response: dict) -> PaymentStatus:
        _, data = self._check(response)
        try:
            return PaymentStatus(data['status'])
        except (KeyError, ValueError) as exc:
            raise GatewayProtocolError('Unknown Zarinpal transaction status') from exc

    def _fee_result(self, response: dict) -> FeeCalculation:
        _, data = self._check(response)
        return FeeCalculation(amount=data.get('amount'), fee=data.get('fee'),
                              fee_type=data.get('fee_type'), suggested_amount=data.get('suggested_amount'))

    def _payload(self, authority: str) -> dict:
        return {'merchant_id': self.merchant_id, 'authority': required_string(authority, name='authority')}


class ZarinpalClient(BaseClient):
    __type__ = 'SYNC'

    def __init__(self, merchant_id: str, environment: Environment = Environment.PRODUCTION,
                 config: Optional[ZarinpalConfig] = None):
        import requests
        super().__init__(merchant_id, environment, config)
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

    def request(self, amount: int, callback_url: str, description: str,
                metadata: Optional[PaymentMetadata] = None, cart_data: Optional[PaymentCartData] = None,
                wages: Optional[List[Wage]] = None, *, buyer_fee: int | Literal['auto'] | None = None,
                referrer_id: Optional[str] = None) -> PaymentRequest:
        money(amount)
        url(callback_url)
        required_string(description, name='description')
        if self.config.fee_type == 'BUYER' and buyer_fee is None:
            buyer_fee = legacy_buyer_fee(amount, gateway='zarinpal')
        if buyer_fee == 'auto':
            if self.config.fee_type != 'BUYER':
                raise ValueError('buyer_fee requires config.fee_type=BUYER')
            buyer_fee = self.calculate_buyer_fee(amount)
        payload, total = self._request_payload(amount, callback_url, description, metadata, cart_data, wages, buyer_fee, referrer_id)
        return self._remember_payment(self._request_result(self._post('pg/v4/payment/request.json', payload), amount, total))

    def verify(self, authority: str, amount: int, *, allow_already_verified: bool = False,
               amount_is_rials: bool = False) -> PaymentVerification:
        return self._verify_result(self._post('pg/v4/payment/verify.json',
                                              self._verify_payload(authority, amount,
                                                                   amount_is_rials=amount_is_rials)),
                                   allow_already_verified)

    def unverified(self) -> UnverifiedTransactions:
        return self._unverified_result(self._post('pg/v4/payment/unVerified.json', {'merchant_id': self.merchant_id}))

    def reverse(self, authority: str) -> bool:
        # Legacy contract: gateway business rejection -> False; transport errors still raise.
        code, _ = self._get_response(self._post('pg/v4/payment/reverse.json', self._payload(authority)))
        return code == 100

    def inquiry(self, authority: str) -> PaymentStatus:
        return self._inquiry_result(self._post('pg/v4/payment/inquiry.json', self._payload(authority)))

    def calculate_fee(self, amount: int, *, amount_currency: str | None = None) -> FeeCalculation:
        """Fee quote. Legacy direct callers supply rials by default.

        Set ``amount_currency='IRT'`` to supply tomans instead.
        """
        payload = {'merchant_id': self.merchant_id, 'amount': rial(amount, amount_currency or 'IRR')}
        if amount_currency is not None:
            payload['currency'] = 'IRR'
        return self._fee_result(self._post('pg/v4/payment/feeCalculation.json', payload))

    def calculate_buyer_fee(self, amount: int) -> int:
        """Fetch authoritative fee quote and return the needed extra amount."""
        money(amount)
        return self._auto_fee_from_quote(amount, self.calculate_fee(amount, amount_currency=self.config.currency))


class AsyncZarinpalClient(BaseClient):
    __type__ = 'ASYNC'

    def __init__(self, merchant_id: str, environment: Environment = Environment.PRODUCTION,
                 config: Optional[ZarinpalConfig] = None):
        try:
            import aiohttp  # noqa: F401
        except ImportError as exc:
            raise ImportError('Install irgateway[async] for asynchronous clients') from exc
        super().__init__(merchant_id, environment, config)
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

    async def request(self, amount: int, callback_url: str, description: str,
                      metadata: Optional[PaymentMetadata] = None, cart_data: Optional[PaymentCartData] = None,
                      wages: Optional[List[Wage]] = None, *, buyer_fee: int | Literal['auto'] | None = None,
                      referrer_id: Optional[str] = None) -> PaymentRequest:
        money(amount)
        url(callback_url)
        required_string(description, name='description')
        if self.config.fee_type == 'BUYER' and buyer_fee is None:
            buyer_fee = legacy_buyer_fee(amount, gateway='zarinpal')
        if buyer_fee == 'auto':
            if self.config.fee_type != 'BUYER':
                raise ValueError('buyer_fee requires config.fee_type=BUYER')
            buyer_fee = await self.calculate_buyer_fee(amount)
        payload, total = self._request_payload(amount, callback_url, description, metadata, cart_data, wages, buyer_fee, referrer_id)
        return self._remember_payment(self._request_result(await self._post('pg/v4/payment/request.json', payload), amount, total))

    async def verify(self, authority: str, amount: int, *, allow_already_verified: bool = False,
                     amount_is_rials: bool = False) -> PaymentVerification:
        return self._verify_result(await self._post('pg/v4/payment/verify.json',
                                                    self._verify_payload(authority, amount,
                                                                         amount_is_rials=amount_is_rials)),
                                   allow_already_verified)

    async def unverified(self) -> UnverifiedTransactions:
        return self._unverified_result(await self._post('pg/v4/payment/unVerified.json', {'merchant_id': self.merchant_id}))

    async def reverse(self, authority: str) -> bool:
        code, _ = self._get_response(await self._post('pg/v4/payment/reverse.json', self._payload(authority)))
        return code == 100

    async def inquiry(self, authority: str) -> PaymentStatus:
        return self._inquiry_result(await self._post('pg/v4/payment/inquiry.json', self._payload(authority)))

    async def calculate_fee(self, amount: int, *, amount_currency: str | None = None) -> FeeCalculation:
        """Legacy direct callers supply rials by default; use amount_currency='IRT' for tomans."""
        payload = {'merchant_id': self.merchant_id, 'amount': rial(amount, amount_currency or 'IRR')}
        if amount_currency is not None:
            payload['currency'] = 'IRR'
        return self._fee_result(await self._post('pg/v4/payment/feeCalculation.json', payload))

    async def calculate_buyer_fee(self, amount: int) -> int:
        """Fetch authoritative fee quote and return the needed extra amount."""
        money(amount)
        return self._auto_fee_from_quote(amount, await self.calculate_fee(amount, amount_currency=self.config.currency))
