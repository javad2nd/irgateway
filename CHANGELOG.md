# Changelog

## 0.3.2 — 2026-10-22 (backward-compatibility release)

- Restore `fee_type='BUYER'` as the **default** for both gateway configurations (matching v0.2.11).
- With `BUYER`, omitting `buyer_fee` reproduces the old deterministic fee estimate and sends **only one payment request**, without a new fee-quote dependency; explicit `buyer_fee='auto'` still opts in to the newer provider-aware logic.
- Restore `reverse()` boolean contract: recognizable business errors return `False`; network/HTTP/protocol failures remain exceptional.
- Restore v0.2.11 `PaymentRequest` and config `to_dict()` key sets by default, with `include_extended=True` to access additional model fields. Public attributes (`payable_amount`, `amount_rials`, `buyer_fee`) are preserved.
- Keep `calculate_fee(amount)` Zarinpal argument in its legacy raw-IRR units; offer `amount_currency='IRT'` for explicitly passing toman, and use it internally for the fee calculator.
- Add bounded, in-memory authority-to-amount assistance for the **same client instance**: old calls to `verify(authority, original_price)` will send the real charged amount if the authority belongs to a successful local request; reject mismatch before contacting the gateway.
- Add explicit `verify(authority, stored_rials, amount_is_rials=True)` for correct reconciliation of old transactions across processes/restarts. No automatic guessing from stale prices.
- Preserve `verify`, `request` positional argument order in Sync and Async, and add offline regression tests for legacy calls.
- Remaining exception: historical paid amounts cannot be safely recovered from a base price after a restart; application DB or provider transaction records are still required.


## 0.3.1 — 2026-10-22

- Add opt-in `buyer_fee="auto"` for synchronous and asynchronous `request()` on both gateways, when `config.fee_type="BUYER"`.
- Zarinpal: obtain the quote from the official `feeCalculation` API; use quoted gross `suggested_amount` for Merchant-paid tariffs and avoid a second local surcharge when fee_type=Payer. Fail closed on missing or invalid quote.
- Zibal: add integer-only, VAT-inclusive, grossed-up estimate based on the published standard tariff (1%, 2,000–20,000 toman, plus 10% VAT on commission), with configurable `ZibalFeePolicy` for custom contracts.
- Expose `calculate_buyer_fee(amount)` on both clients (awaitable for Async clients) and pure `estimate_buyer_fee()` for Zibal.
- Return `PaymentRequest.buyer_fee` as the local additional charge, separate from original and payable amount.
- Preserve explicit integer `buyer_fee` and the former v0.3.1 MERCHANT default; auto is **not** enabled silently.
- Add unit tests for currency conversion, caps/floor, quote failures, Payer semantics, custom policies and Async parity.

## 0.3.0 — 2026-10-22

### Correctness and safeguards
- Normalize request and verification amounts to IRR, configurable user inputs IRT/IRR; no float arithmetic.
- Convert cart, wages and Zibal multiplexing amounts to IRR along with the base amount.
- Remove guessed automatic gateway fees; require explicit customer surcharge in BUYER mode.
- Add final payable amounts and rials to payment request results to support persistence and correct verification.
- Add Zibal expected-amount verification and amount-mismatch exceptions.
- Preserve duplicate verification semantics: code 101/201 are not treated as newly paid orders.
- Centralize HTTP handling, request timeouts, JSON structure validation and gateway-specific exceptions.
- Surface Zarinpal reverse errors rather than silently returning False.
- Handle Zarinpal numeric response codes delivered as strings and multiple error structures.
- Add Zibal inquiry and Zarinpal referrer_id handling.
- Validate monetary input, callback URLs, payout sum, and cart item totals.
- Fix nested dataclass deserialization including datetime fields.

### Tooling and documentation
- Declare requests and optional async aiohttp dependencies and Python >=3.10.
- Rewrite usage instructions for both gateways, safe callbacks, and migration notes.
- Add offline pytest suite covering sync and async paths and failure scenarios.

### Not included / limitations
- No automatic retries for mutating endpoints; callers must reconcile unknown outcomes.
- No internal ledger, exactly-once fulfillment or database; application must provide those.
- No live payment or sandbox integration test against real merchant credentials.
- Zibal dynamically rendered API docs could not be fully inspected, so obscure optional fields and endpoints were not added speculatively.
