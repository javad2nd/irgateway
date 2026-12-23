# Changelog

## 0.3.4 — 2026-12-23 (infrastructure hardening, drop-in)

Same contract: upgrading from 0.2.11/0.3.2/0.3.3 changes only the pin.
Defaults preserve legacy behaviour; new safeguards are opt-in except the
response-size cap and malformed-response rejection below.

- Gateway responses are streamed with a hard size cap
  (`config.max_response_bytes`, default 1 MiB) in both transports; an
  oversized or lying `Content-Length` body raises `GatewayProtocolError`
  instead of being loaded into memory. Streamed sync connections are
  closed back into the pool.
- Opt-in `config.require_https=True` rejects http:// API/startpay/callback
  URLs. Default False (legacy/sandbox callbacks keep working).
- Opt-in Zibal `config.require_expected_amount=True` makes `verify()`
  fail closed before any network call when the payment was not created by
  the same client and no `expected_amount` is given. Default False.
- Optional client `event_hook=` observability callback receiving
  `{gateway, operation, ok, error_type, duration_ms}` — never merchant
  credentials, payloads or payment identifiers. Hook errors are swallowed.
- Config is re-validated on every operation, so post-construction mutation
  (e.g. a negative timeout) is caught instead of silently used.
- Recent-payment memory is lock-guarded for shared sync clients; orphaned
  async sessions are bounded. `import irgateway` no longer loads asyncio,
  requests or aiohttp.
- Zarinpal `unverified()` entries without an amount are now a protocol
  error instead of being masked as 0.

## 0.3.3 — 2026-12-21 (drop-in hardening release)

Contract: upgrading from **0.2.11** (or 0.3.2) requires changing the pin and
nothing else. Existing `request`/`verify`/`reverse` calls, payloads, legacy
fee amounts in IRT, exception codes and `to_dict()` key sets are unchanged;
compatibility tests replay the consumer bots' actual call shapes. Everything
new is additive or opt-in, except the definite-bug fixes marked below.

### Bug fixes (behaviour changes, IRT legacy path untouched)

- Legacy default buyer fee is now currency-consistent: the v0.2.11 formula
  was defined on toman, so IRR-configured clients previously charged a
  different (lower) fee for the same order. IRT amounts are byte-identical.
- `reverse()` no longer masks an HTTP failure as `False`: a non-2xx status
  raises `GatewayHTTPError` even when the body is a gateway error payload.
  Recognizable business rejections on HTTP 200 still return `False`.
- Zibal `verify(track_id)` is no longer fail-open for payments created by
  the same client instance: the charged amount is remembered (bounded,
  in-memory) and validated even when `expected_amount` is omitted.
  `expected_amount` may now also be the original plan price for such
  payments; it is still checked against the real charged total.
- Malformed gateway responses raise `GatewayProtocolError` instead of
  leaking `TypeError`/None-typed fields (unverified list, verify wages,
  empty fee quote, successful verify without `ref_id`/`refNumber`).
- Async clients survive event-loop changes instead of raising a raw
  `RuntimeError` from a session bound to a closed loop.
- Payment POSTs no longer follow redirects; a 3xx surfaces as an HTTP error.
- Cart payloads no longer send explicit `null` values.

### Additive / opt-in

- Zarinpal `request(..., expire_in=seconds)`; Zibal
  `request(..., allowed_cards=[...], check_mobile_with_card=True)`.
- Zibal `inquiry_typed()` returning `ZibalInquiry` with a
  `ZibalPaymentStatus` enum; `inquiry()` still returns the raw dict.
  Verification now populates the `multiplexing` field.
- Client constructor keyword options `session=` (injected session stays the
  caller's to close) and `proxy=`; config options `trust_env` (default
  `None` = each transport's historical default) and `read_retries`
  (default 0; retries read-only calls only, never mutations).
- Input validation for IBAN format, Iranian mobile numbers and metadata
  email; `is_valid_iban()` helper with full mod-97 checksum.
- Top-level imports (`from irgateway import ZibalClient, ...`), `__all__`
  exports, `py.typed`, float timeouts, mapped exceptions now carry
  `gateway_message` (and Zarinpal `details`), sensitive fields are redacted
  from `repr()`, and `from_dict()` coerces integer strings.
- Zibal `startpay_endpoint` templates must contain exactly one
  `{track_id}` placeholder.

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
