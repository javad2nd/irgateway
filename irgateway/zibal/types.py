from __future__ import annotations
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, List, Literal
from irgateway._models import DictMixin



@dataclass
class PaymentRequest(DictMixin):
    code: int
    track_id: int
    message: str
    payment_url: str
    amount: Optional[int] = None
    payable_amount: Optional[int] = None
    amount_rials: Optional[int] = None
    buyer_fee: Optional[int] = None  # Local additional charge in configured caller currency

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
    card_number: Optional[str] = field(default=None, repr=False)
    amount: Optional[int] = None
    order_id: Optional[str] = None
    multiplexing: Optional[List[MultiplexingInfo]] = None
    status: Optional[int] = None
    paid_at: Optional[str] = None

    @property
    def already_verified(self) -> bool:
        return self.code == 201

    @property
    def is_success(self) -> bool:
        return self.code == 100


@dataclass(frozen=True)
class ZibalFeePolicy(DictMixin):
    """Published standard IPG tariff, denominated in IRT (toman).

    Rate is in basis points (100 = 1%); VAT is applied to the commission,
    not to the customer's purchase. These are public LIST prices, not a
    merchant-specific API quote. Override for negotiated or changed pricing.
    """
    rate_bps: int = 100
    minimum_irt: int = 2_000
    maximum_irt: int = 20_000
    vat_bps: int = 1_000

    def __post_init__(self):
        from irgateway._core import money
        money(self.rate_bps, name='rate_bps', zero=True)
        money(self.minimum_irt, name='minimum_irt', zero=True)
        money(self.maximum_irt, name='maximum_irt', zero=True)
        money(self.vat_bps, name='vat_bps', zero=True)
        if self.maximum_irt < self.minimum_irt:
            raise ValueError('maximum_irt must be >= minimum_irt')
        if self.rate_bps * (10_000 + self.vat_bps) >= 100_000_000:
            raise ValueError('rate_bps and vat_bps result in a non-converging gross-up')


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

    Sandbox testing: use merchant='zibal' when creating the client.
    All monetary inputs use currency (default IRT); API payloads always use IRR.
    fee_type='BUYER' requires buyer_fee=int or buyer_fee='auto' when requesting.
    fee_policy controls the tariff used for an *estimate* in auto mode.
    """
    api_base_url: str = 'https://gateway.zibal.ir/v1/'
    startpay_endpoint: str = 'https://gateway.zibal.ir/start/{track_id}'
    timeout: int | float = 30
    fee_type: Literal['MERCHANT', 'BUYER'] = 'BUYER'
    currency: Literal['IRT', 'IRR'] = 'IRT'
    fee_policy: ZibalFeePolicy = field(default_factory=ZibalFeePolicy)
    # None keeps each transport's historical default (requests honours proxy
    # environment variables, aiohttp does not); set explicitly to unify.
    trust_env: Optional[bool] = None
    # Opt-in retries for read-only calls only (inquiry). Mutating calls are
    # never retried automatically. Default 0 = legacy behaviour.
    read_retries: int = 0
    # Opt-in: reject http:// endpoints/callbacks. Default False preserves
    # the historical behaviour (local/sandbox callbacks keep working).
    require_https: bool = False
    # Hard cap on gateway response size; protects memory from a broken or
    # hostile endpoint/proxy.
    max_response_bytes: int = 1_048_576
    # Opt-in fail-closed verify: when True, verify() without
    # expected_amount for a payment this client did not create raises
    # before contacting the gateway. Default False preserves legacy calls.
    require_expected_amount: bool = False

    def __post_init__(self):
        import re
        from irgateway._core import money, timeout_value, url
        timeout_value(self.timeout, name='timeout')
        if self.fee_type not in ('MERCHANT', 'BUYER'):
            raise ValueError('fee_type must be MERCHANT or BUYER')
        if self.currency not in ('IRT', 'IRR'):
            raise ValueError('currency must be IRT or IRR')
        if not isinstance(self.fee_policy, ZibalFeePolicy):
            raise ValueError('fee_policy must be a ZibalFeePolicy instance')
        if self.trust_env is not None and not isinstance(self.trust_env, bool):
            raise ValueError('trust_env must be True, False or None')
        money(self.read_retries, name='read_retries', zero=True)
        if not isinstance(self.require_https, bool):
            raise ValueError('require_https must be a boolean')
        if not isinstance(self.require_expected_amount, bool):
            raise ValueError('require_expected_amount must be a boolean')
        money(self.max_response_bytes, name='max_response_bytes')
        url(self.api_base_url, name='api_base_url', require_https=self.require_https)
        if self.startpay_endpoint:
            # A template without {track_id} would send every payer to the
            # same URL; unknown placeholders would leak through literally.
            placeholders = re.findall(r'\{[^}]*\}', self.startpay_endpoint)
            if placeholders != ['{track_id}']:
                raise ValueError(
                    'startpay_endpoint must contain exactly one {track_id} placeholder')
            url(self.startpay_endpoint.replace('{track_id}', '1'),
                name='startpay_endpoint', require_https=self.require_https)


class ZibalPaymentStatus(Enum):
    """Zibal transaction status codes (inquiry/verify ``status`` field)."""
    WAITING = -1
    INTERNAL_ERROR = -2
    PAID_VERIFIED = 1
    PAID_UNVERIFIED = 2
    CANCELLED = 3
    INVALID_CARD = 4
    INSUFFICIENT_FUNDS = 5
    INCORRECT_PIN = 6
    TOO_MANY_REQUESTS = 7
    DAILY_COUNT_LIMIT = 8
    DAILY_AMOUNT_LIMIT = 9
    INVALID_CARD_ISSUER = 10
    SWITCH_ERROR = 11
    CARD_INACCESSIBLE = 12


@dataclass
class ZibalInquiry(DictMixin):
    """Typed result of ``inquiry_typed()``; ``inquiry()`` keeps returning
    the raw gateway dictionary exactly as before."""
    code: int
    status: Optional[ZibalPaymentStatus] = None
    status_code: Optional[int] = None
    amount: Optional[int] = None  # raw rials, as returned by the API
    order_id: Optional[str] = None
    ref_number: Optional[int] = None
    card_number: Optional[str] = field(default=None, repr=False)
    paid_at: Optional[str] = None
    message: str = ''
