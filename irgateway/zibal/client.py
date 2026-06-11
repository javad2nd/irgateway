import socket
from typing import Optional, List, Tuple
from urllib.parse import urljoin

from .errors import ERROR_MAP, ZibalException
from .types import (
    PaymentRequest, PaymentVerification,
    ZibalConfig, MultiplexingInfo
)

try:
    import requests
    from requests.adapters import HTTPAdapter

    REQUESTS_AVAILABLE = True
except ImportError:
    REQUESTS_AVAILABLE = False

try:
    import aiohttp

    AIOHTTP_AVAILABLE = True
except ImportError:
    AIOHTTP_AVAILABLE = False


class ZibalBaseClient:
    """Base client containing shared logic between sync and async Zibal clients."""

    def __init__(
            self,
            merchant: str,
            config: Optional[ZibalConfig] = None,
    ):
        """
        Initialize base client for Zibal.

        Args:
            merchant: Zibal merchant ID (can be 'zibal' for sandbox)
            config: Optional configuration override
        """
        self.merchant = merchant
        self.config = config or ZibalConfig()
        self._base_url = self.config.api_base_url

    def _get_endpoint(self, path: str) -> str:
        """Construct full API endpoint URL."""
        return urljoin(self._base_url, path)

    def _get_start_pay_url(self, track_id: int) -> str:
        """Get payment gateway start URL."""
        if self.config.startpay_endpoint:
            return self.config.startpay_endpoint.format(track_id=str(track_id))
        return f"https://gateway.zibal.ir/start/{track_id}"

    @staticmethod
    def _get_response(response: dict) -> Tuple[Optional[int], dict]:
        """Normalize API response structure for Zibal."""
        result_code = response.get('result')
        return result_code, response

    @staticmethod
    def _handle_error(code: Optional[int], message: str = None):
        """Raise appropriate exception based on error code."""
        if code and code in ERROR_MAP:
            raise ERROR_MAP[code]()
        raise ZibalException(code, message or "خطای نامشخص در درگاه زیبال", "")

    @staticmethod
    def _add_fee(amount: int) -> int:
        fee = amount * 0.01
        fee = max(fee, 2000)
        fee = min(fee, 20000)

        fee *= 1.12

        return int(amount + fee)


class ZibalClient(ZibalBaseClient):
    """Synchronous client for Zibal Payment Gateway."""
    __type__ = 'SYNC'

    def __init__(
            self,
            merchant: str,
            config: Optional[ZibalConfig] = None,
    ):
        if not REQUESTS_AVAILABLE:
            raise ImportError("Install 'requests' to use synchronous client: pip install requests")

        super().__init__(merchant, config)
        self._session = requests.Session()

        class IPv4HTTPAdapter(HTTPAdapter):
            def init_poolmanager(self, *args, **kwargs):
                kwargs['socket_family'] = socket.AF_INET
                return super().init_poolmanager(*args, **kwargs)

        self._session.mount('http://', IPv4HTTPAdapter())
        self._session.mount('https://', IPv4HTTPAdapter())

        self._session.headers.update({
            "Content-Type": "application/json",
            "Accept": "application/json"
        })

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self):
        self._session.close()

    def request(
            self,
            amount: int,
            callback_url: str,
            description: str = "پرداخت",
            order_id: Optional[str] = None,
            mobile: Optional[str] = None,
            multiplexing_infos: Optional[List[MultiplexingInfo]] = None,
    ) -> PaymentRequest:
        payload = {
            "merchant": self.merchant,
            "amount": (self._add_fee(amount) if self.config.fee_type == 'BUYER' else amount) * 10,
            "callbackUrl": callback_url,
            "description": description,
        }

        if order_id:
            payload["orderId"] = order_id
        if mobile:
            payload["mobile"] = mobile
        if multiplexing_infos:
            payload["multiplexingInfos"] = [m.to_dict() for m in multiplexing_infos]

        response = self._session.post(
            self._get_endpoint("request"),
            json=payload,
            timeout=self.config.timeout
        )
        code, data = self._get_response(response.json())

        if code != 100:
            self._handle_error(code, data.get("message"))

        track_id = data["trackId"]
        payment_url = self._get_start_pay_url(track_id)

        return PaymentRequest(
            track_id=track_id,
            code=code,
            payment_url=payment_url,
            message=data.get("message")
        )

    def verify(self, track_id: int) -> PaymentVerification:
        payload = {
            "merchant": self.merchant,
            "trackId": track_id,
        }

        response = self._session.post(
            self._get_endpoint("verify"),
            json=payload,
            timeout=self.config.timeout
        )
        code, data = self._get_response(response.json())

        if code != 100:
            self._handle_error(code, data.get("message"))

        return PaymentVerification(
            code=code,
            ref_number=data.get("refNumber"),
            card_number=data.get("cardNumber"),
            amount=data.get("amount"),
            order_id=data.get("orderId"),
            message=data.get("message")
        )


class AsyncZibalClient(ZibalBaseClient):
    """Asynchronous client for Zibal Payment Gateway."""
    __type__ = 'ASYNC'

    def __init__(
            self,
            merchant: str,
            config: Optional[ZibalConfig] = None,
    ):
        if not AIOHTTP_AVAILABLE:
            raise ImportError("Install 'aiohttp' to use async client: pip install aiohttp")

        super().__init__(merchant, config)
        self._session: Optional[aiohttp.ClientSession] = None

    async def _ensure_session(self):
        if self._session is None or self._session.closed:
            connector = aiohttp.TCPConnector(family=socket.AF_INET)
            timeout = aiohttp.ClientTimeout(total=self.config.timeout)
            self._session = aiohttp.ClientSession(
                connector=connector,
                timeout=timeout,
                headers={"Content-Type": "application/json", "Accept": "application/json"}
            )

    async def __aenter__(self):
        await self._ensure_session()
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def close(self):
        if self._session and not self._session.closed:
            await self._session.close()

    async def request(
            self,
            amount: int,
            callback_url: str,
            description: str = "پرداخت",
            order_id: Optional[str] = None,
            mobile: Optional[str] = None,
            multiplexing_infos: Optional[List[MultiplexingInfo]] = None,
    ) -> PaymentRequest:
        await self._ensure_session()

        payload = {
            "merchant": self.merchant,
            "amount": (self._add_fee(amount) if self.config.fee_type == 'BUYER' else amount) * 10,
            "callbackUrl": callback_url,
            "description": description,
        }

        if order_id:
            payload["orderId"] = order_id
        if mobile:
            payload["mobile"] = mobile
        if multiplexing_infos:
            payload["multiplexingInfos"] = [m.to_dict() for m in multiplexing_infos]

        async with self._session.post(self._get_endpoint("request"), json=payload) as resp:
            result = await resp.json()
            code, data = self._get_response(result)

            if code != 100:
                self._handle_error(code, data.get("message"))

            track_id = data["trackId"]
            return PaymentRequest(
                track_id=track_id,
                code=code,
                payment_url=self._get_start_pay_url(track_id),
                message=data.get("message")
            )

    async def verify(self, track_id: int) -> PaymentVerification:
        await self._ensure_session()

        payload = {
            "merchant": self.merchant,
            "trackId": track_id,
        }

        async with self._session.post(self._get_endpoint("verify"), json=payload) as resp:
            result = await resp.json()
            code, data = self._get_response(result)

            if code != 100:
                self._handle_error(code, data.get("message"))

            return PaymentVerification(
                code=code,
                ref_number=data.get("refNumber"),
                card_number=data.get("cardNumber"),
                amount=data.get("amount"),
                order_id=data.get("orderId"),
                message=data.get("message")
            )
