"""Shared transport, money and validation utilities for payment gateways.

All amounts are integral; HTTP failures never cause an implicit retry of a
mutating operation. Read-only operations may retry only when the caller opted
in through ``config.read_retries`` (default 0, the historical behaviour).
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import fields, is_dataclass
from datetime import datetime
from typing import Any, TypeVar, get_args, get_origin, get_type_hints, Union
from urllib.parse import urlsplit

__all__ = [
    'GatewayTransportError', 'GatewayProtocolError', 'GatewayHTTPError',
    'PaymentAmountMismatch',
]


class GatewayTransportError(Exception):
    """Request outcome is unknown. Reconcile via inquiry before retrying a mutation."""


class GatewayProtocolError(Exception):
    """The gateway returned a malformed or unrecognized response."""


class GatewayHTTPError(GatewayTransportError):
    """An unexpected HTTP status was returned by the gateway."""

    def __init__(self, status: int):
        self.status = status
        super().__init__(f"Gateway HTTP status {status}")


class PaymentAmountMismatch(Exception):
    """The verified amount does not match the locally recorded payable amount."""

    def __init__(self, expected_rials: int, actual_rials: int):
        self.expected_rials = expected_rials
        self.actual_rials = actual_rials
        super().__init__(f"Payment amount mismatch: expected {expected_rials} IRR, received {actual_rials} IRR")


def money(value: int, *, name: str = 'amount', zero: bool = False) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < (0 if zero else 1):
        raise ValueError(f"{name} must be a {'non-negative' if zero else 'positive'} integer")
    return value


def timeout_value(value: int | float, *, name: str = 'timeout') -> int | float:
    """Accept int or float timeouts (historically int-only); reject nonsense."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{name} must be a positive number of seconds')
    if not math.isfinite(value) or value <= 0:
        raise ValueError(f'{name} must be a positive number of seconds')
    return value


def rial(amount: int, currency: str = 'IRT') -> int:
    money(amount)
    if currency not in ('IRR', 'IRT'):
        raise ValueError('currency must be IRR or IRT')
    return amount * (10 if currency == 'IRT' else 1)


def url(value: str, *, name: str = 'callback_url', require_https: bool = False) -> str:
    if not isinstance(value, str) or not value.strip() or any(c.isspace() for c in value):
        raise ValueError(f'{name} must be a valid http(s) URL')
    parts = urlsplit(value)
    schemes = ('https',) if require_https else ('https', 'http')
    if parts.scheme not in schemes or not parts.hostname or parts.username or parts.password:
        raise ValueError(f'{name} must be a valid {"https" if require_https else "http(s)"} URL')
    return value


DEFAULT_MAX_RESPONSE_BYTES = 1_048_576


def emit_event(hook: Any, event: dict) -> None:
    """Observability hook: never let a caller's hook break a payment call,
    and never include merchant credentials or payloads in the event."""
    if hook is None:
        return
    try:
        hook(event)
    except Exception:
        pass


def required_string(value: str, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must not be blank')
    return value


_IBAN_RE = re.compile(r'IR\d{24}')
_MOBILE_RE = re.compile(r'(?:\+98|0098|0)?9\d{9}')


def iban(value: str, *, name: str = 'iban') -> str:
    """Validate Iranian IBAN *format* (IR + 24 digits).

    The mod-97 checksum is intentionally not enforced here: placeholder
    IBANs are common in sandbox/testing and the gateway remains the
    authority. Use :func:`is_valid_iban` when the checksum matters.
    """
    if not isinstance(value, str) or not _IBAN_RE.fullmatch(value.strip().upper()):
        raise ValueError(f'{name} must be an Iranian IBAN (IR followed by 24 digits)')
    return value


def is_valid_iban(value: Any) -> bool:
    """Full Iranian IBAN validation including the mod-97 checksum."""
    if not isinstance(value, str):
        return False
    candidate = value.strip().upper().replace(' ', '')
    if not _IBAN_RE.fullmatch(candidate):
        return False
    rearranged = candidate[4:] + candidate[:4]
    numeric = ''.join(str(int(char, 36)) for char in rearranged)
    return int(numeric) % 97 == 1


def mobile(value: str, *, name: str = 'mobile') -> str:
    if not isinstance(value, str) or not _MOBILE_RE.fullmatch(value.strip()):
        raise ValueError(f'{name} must be a valid Iranian mobile number')
    return value


def email(value: str, *, name: str = 'email') -> str:
    if (not isinstance(value, str) or any(c.isspace() for c in value)
            or value.count('@') != 1 or not value.split('@')[0]
            or '.' not in value.split('@')[1]):
        raise ValueError(f'{name} must be a valid email address')
    return value


def code_int(value: Any) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip().lstrip('-').isdigit():
        return int(value)
    return None


def optional_int(value: Any, *, name: str) -> int | None:
    """Gateway integer field: absent is None, present-but-malformed fails."""
    if value is None:
        return None
    parsed = code_int(value)
    if parsed is None:
        raise GatewayProtocolError(f'Gateway response has invalid {name}')
    return parsed


def optional_string(value: Any, *, name: str) -> str | None:
    if value is None or isinstance(value, str):
        return value
    raise GatewayProtocolError(f'Gateway response has invalid {name}')


def decode_json(data: Any) -> dict:
    if not isinstance(data, dict):
        raise GatewayProtocolError('Gateway response must be a JSON object')
    return data


def _check_content_length(headers: Any, max_response_bytes: int) -> None:
    try:
        declared = int(headers.get('Content-Length')) if headers else None
    except (TypeError, ValueError, AttributeError):
        declared = None
    if declared is not None and declared > max_response_bytes:
        raise GatewayProtocolError('Gateway response exceeds the configured size limit')


def _read_sync_json(response: Any, max_response_bytes: int) -> Any:
    _check_content_length(getattr(response, 'headers', None), max_response_bytes)
    iter_content = getattr(response, 'iter_content', None)
    if iter_content is None:
        # Injected/minimal session doubles may only implement .json().
        return response.json()
    body = bytearray()
    for chunk in iter_content(16384):
        if not chunk:
            continue
        if len(body) + len(chunk) > max_response_bytes:
            raise GatewayProtocolError(
                'Gateway response exceeds the configured size limit')
        body.extend(chunk)
    return json.loads(bytes(body))


async def _read_async_json(response: Any, max_response_bytes: int) -> Any:
    _check_content_length(getattr(response, 'headers', None), max_response_bytes)
    content = getattr(response, 'content', None)
    iter_chunked = getattr(content, 'iter_chunked', None)
    if iter_chunked is None:
        return await response.json(content_type=None)
    body = bytearray()
    async for chunk in iter_chunked(16384):
        if not chunk:
            continue
        if len(body) + len(chunk) > max_response_bytes:
            raise GatewayProtocolError(
                'Gateway response exceeds the configured size limit')
        body.extend(chunk)
    return json.loads(bytes(body))


def _close_quietly(response: Any) -> None:
    close = getattr(response, 'close', None)
    if callable(close):
        try:
            close()
        except Exception:
            pass


def sync_post(session: Any, endpoint: str, payload: dict, timeout: int | float,
              *, strict_http: bool = False, proxy: str | None = None,
              max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> dict:
    """POST JSON without following redirects.

    A redirect on a payment POST would silently turn into a GET (or leak the
    payload to another host); a 3xx is surfaced as an HTTP error instead.
    With ``strict_http`` any non-2xx status raises, even when the body is a
    recognizable gateway error payload (used by ``reverse()`` so an unknown
    outcome is never masked as a definite business rejection).
    """
    import requests
    kwargs: dict[str, Any] = {'json': payload, 'timeout': timeout,
                              'allow_redirects': False, 'stream': True}
    if proxy is not None:
        kwargs['proxies'] = {'http': proxy, 'https': proxy}
    try:
        response = session.post(endpoint, **kwargs)
    except requests.RequestException as exc:
        raise GatewayTransportError('Network error; payment outcome is unknown') from exc
    try:
        result = decode_json(_read_sync_json(response, max_response_bytes))
    except GatewayProtocolError:
        _close_quietly(response)
        raise
    except (ValueError, TypeError) as exc:
        _close_quietly(response)
        if not 200 <= response.status_code < 300:
            raise GatewayHTTPError(response.status_code) from exc
        raise GatewayProtocolError('Gateway returned invalid JSON') from exc
    try:
        if not 200 <= response.status_code < 300:
            # Return valid gateway error payloads to the gateway-specific
            # parser, unless the caller asked for strict HTTP semantics.
            if strict_http or not _has_gateway_error(result):
                raise GatewayHTTPError(response.status_code)
        return result
    finally:
        _close_quietly(response)  # return the streamed connection to the pool


async def async_post(session: Any, endpoint: str, payload: dict,
                     *, strict_http: bool = False, proxy: str | None = None,
                     max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES) -> dict:
    import asyncio

    import aiohttp
    kwargs: dict[str, Any] = {'json': payload, 'allow_redirects': False}
    if proxy is not None:
        kwargs['proxy'] = proxy
    try:
        async with session.post(endpoint, **kwargs) as response:
            try:
                result = decode_json(await _read_async_json(response, max_response_bytes))
            except GatewayProtocolError:
                raise
            except (ValueError, TypeError, UnicodeError) as exc:
                if not 200 <= response.status < 300:
                    raise GatewayHTTPError(response.status) from exc
                raise GatewayProtocolError('Gateway returned invalid JSON') from exc
            if not 200 <= response.status < 300 and (strict_http or not _has_gateway_error(result)):
                raise GatewayHTTPError(response.status)
            return result
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
        raise GatewayTransportError('Network error; payment outcome is unknown') from exc


def _has_gateway_error(result: dict) -> bool:
    errors = result.get('errors')
    return ((isinstance(errors, dict) and bool(errors))
            or code_int(result.get('result')) not in (None, 100)
            or (isinstance(result.get('data'), dict)
                and code_int(result['data'].get('code')) not in (None, 100)))


def is_retryable_read_error(exc: BaseException) -> bool:
    """Only transport failures and HTTP 5xx are worth retrying for reads."""
    if isinstance(exc, GatewayHTTPError):
        return exc.status >= 500
    return isinstance(exc, GatewayTransportError)


T = TypeVar('T')


def dataclass_from_dict(cls: type[T], data: dict) -> T:
    """Recursively deserialize supported nested dataclass/Optional/List fields.

    Unknown keys are ignored (forward compatibility). Integer fields accept
    digit strings (gateways and stored JSON both produce them); booleans are
    never silently coerced into integers.
    """
    if not isinstance(data, dict):
        raise TypeError('data must be a mapping')
    hints = get_type_hints(cls)
    kwargs = {}
    for field in fields(cls):
        if field.name in data:
            kwargs[field.name] = _coerce(hints.get(field.name), data[field.name], field.name)
    return cls(**kwargs)


def _coerce(hint: Any, value: Any, name: str = 'field') -> Any:
    if value is None or hint is None:
        return value
    origin = get_origin(hint)
    if origin in (Union, __import__('types').UnionType):
        choices = [t for t in get_args(hint) if t is not type(None)]
        return _coerce(choices[0], value, name) if len(choices) == 1 else value
    if origin is list and isinstance(value, list):
        args = get_args(hint)
        if not args:
            return value
        return [_coerce(args[0], item, name) for item in value]
    if hint is bool:
        if not isinstance(value, bool):
            raise TypeError(f'{name} must be a boolean')
        return value
    if hint is int:
        parsed = code_int(value)
        if parsed is None:
            raise TypeError(f'{name} must be an integer')
        return parsed
    if hint is str:
        if isinstance(value, str):
            return value
        if type(value) is int:
            return str(value)
        raise TypeError(f'{name} must be a string')
    if hint is datetime and isinstance(value, str):
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    if isinstance(hint, type) and is_dataclass(hint) and isinstance(value, dict):
        return dataclass_from_dict(hint, value)
    return value


def legacy_buyer_fee(amount: int, *, gateway: str, currency: str = 'IRT') -> int:
    """Deterministic reproduction of the v0.2.11 default surcharge.

    Kept ONLY for backwards-compatible omission of ``buyer_fee``; unlike an
    authoritative gateway quote this is not a guarantee of the actual fee.
    These rational integer operations avoid floating point drift.

    The v0.2.11 formula was defined on toman (IRT) amounts. For IRR callers
    the same order must produce the same fee, so the thresholds are scaled
    by ten instead of applying the toman formula to a rial number.
    """
    money(amount)
    if currency not in ('IRT', 'IRR'):
        raise ValueError('currency must be IRR or IRT')
    if gateway == 'zarinpal':
        if currency == 'IRT':
            return ((min(amount, 3_200_000) + 100_000) * 28) // 5_000
        return ((min(amount, 32_000_000) + 1_000_000) * 28) // 5_000
    if gateway == 'zibal':
        if currency == 'IRT':
            return (max(200_000, min(amount, 2_000_000)) * 28) // 2_500
        return (max(2_000_000, min(amount, 20_000_000)) * 28) // 2_500
    raise ValueError('Unsupported gateway for legacy fee calculation')
