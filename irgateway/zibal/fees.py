"""Published Zibal IPG fee estimate (not a merchant-specific API quote)."""
from __future__ import annotations

from irgateway._core import money
from .types import ZibalFeePolicy


def _ceil_div(numerator: int, denominator: int) -> int:
    return (numerator + denominator - 1) // denominator


def estimate_buyer_fee(amount: int, *, currency: str = 'IRT',
                       policy: ZibalFeePolicy | None = None) -> int:
    """Estimate the surcharge needed to cover the public IPG fee, incl. VAT.

    The gateway's fee is assessed against the *total charged*, so calculate
    the minimum fee whose inclusion in the payment also covers the fee on it.
    All values are integers in the caller's currency (IRT or IRR).

    Default public policy (2026-10-22): 1%, min 2,000 IRT, max 20,000 IRT;
    10% VAT on the fee. Contracts can differ; caller must disclose pricing.
    """
    money(amount)
    if currency not in ('IRT', 'IRR'):
        raise ValueError('currency must be IRR or IRT')
    if policy is None:
        policy = ZibalFeePolicy()
    if not isinstance(policy, ZibalFeePolicy):
        raise ValueError('policy must be a ZibalFeePolicy instance')
    factor = 10 if currency == 'IRR' else 1
    minimum, maximum = policy.minimum_irt * factor, policy.maximum_irt * factor

    def commission_on(gross: int) -> int:
        variable = _ceil_div(gross * policy.rate_bps, 10_000)
        before_vat = min(max(variable, minimum), maximum)
        return _ceil_div(before_vat * (10_000 + policy.vat_bps), 10_000)

    surcharge = commission_on(amount)
    # Monotone function with strictly <100% fee rate; in practice 1-3 steps.
    # This is not a network retry and cannot mutate a payment.
    while True:
        required = commission_on(amount + surcharge)
        if required <= surcharge:
            return surcharge
        surcharge = required
