from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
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
    card_number: Optional[str] = None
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
    timeout: int = 30
    fee_type: Literal['MERCHANT', 'BUYER'] = 'BUYER'
    currency: Literal['IRT', 'IRR'] = 'IRT'
    fee_policy: ZibalFeePolicy = field(default_factory=ZibalFeePolicy)

    def __post_init__(self):
        from irgateway._core import money, url
        money(self.timeout, name='timeout')
        if self.fee_type not in ('MERCHANT', 'BUYER'):
            raise ValueError('fee_type must be MERCHANT or BUYER')
        if self.currency not in ('IRT', 'IRR'):
            raise ValueError('currency must be IRT or IRR')
        if not isinstance(self.fee_policy, ZibalFeePolicy):
            raise ValueError('fee_policy must be a ZibalFeePolicy instance')
        url(self.api_base_url, name='api_base_url')
