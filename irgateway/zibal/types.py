from __future__ import annotations
from dataclasses import dataclass, asdict, is_dataclass
from datetime import datetime
from typing import Optional, List, Literal
from json import dumps


@dataclass(kw_only=True)
class DictMixin:
    def to_dict(self) -> dict:
        if not is_dataclass(self):
            raise TypeError("to_dict only works with dataclasses")

        def convert(value):
            if is_dataclass(value):
                return value.to_dict()
            if isinstance(value, datetime):
                return value.isoformat()
            if isinstance(value, list):
                return [convert(v) for v in value]
            if isinstance(value, dict):
                return {k: convert(v) for k, v in value.items()}
            return value

        return {k: convert(v) for k, v in asdict(self).items()}

    @classmethod
    def from_dict(cls, data: dict):
        return cls(**data)

    def to_json(self, indent: int = None, ensure_ascii: bool = False) -> str:
        return dumps(self.to_dict(), indent=indent, ensure_ascii=ensure_ascii, default=str)

    def __str__(self):
        return self.to_json(indent=4)


@dataclass
class PaymentRequest(DictMixin):
    code: int
    track_id: int
    message: str
    payment_url: str

    @property
    def is_success(self) -> bool:
        return self.code == 100


@dataclass
class MultiplexingInfo(DictMixin):
    iban: str
    amount: int


@dataclass
class PaymentVerification(DictMixin):
    code: int
    message: str
    ref_number: Optional[int] = None
    card_number: Optional[str] = None
    amount: Optional[int] = None
    order_id: Optional[str] = None
    multiplexing: Optional[List[MultiplexingInfo]] = None

    @property
    def is_success(self) -> bool:
        return self.code == 100


@dataclass
class ZibalConfig(DictMixin):
    """
    Configuration settings for integrating with Zibal API.

    Used to initialize clients or SDKs with environment-specific parameters.

    Attributes:
        api_base_url (Optional[str]): The Zibal API prefix where the requests sent.
        startpay_endpoint (Optional[str]): Custom base URL for StartPay redirects (defaults to sandbox/production).
            use track_id placeholder to replace zibal's transaction track_id with.
        timeout (int): HTTP request timeout in seconds (default: 30).
        fee_type (str): who should pay the gateway fee?
            'MERCHANT' or 'BUYER'

    Note: For full setup, include merchant_id and sandbox flag in client instantiation.
    Reference: ZarinPal SDK Documentation - Configuration (e.g., Node.js SDK).
    """
    api_base_url: str = 'https://gateway.zibal.ir/v1/'
    startpay_endpoint: str = 'https://gateway.zibal.ir/start/{track_id}'
    timeout: int = 30
    fee_type: Literal['MERCHANT', 'BUYER'] = 'BUYER'
