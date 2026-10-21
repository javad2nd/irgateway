"""Shared transport, money and validation utilities for payment gateways.

All amounts are integral; HTTP failures never cause an implicit retry.
"""
from __future__ import annotations

import asyncio
from dataclasses import fields, is_dataclass
from datetime import datetime
from typing import Any, TypeVar, get_args, get_origin, get_type_hints, Union
from urllib.parse import urlsplit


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


def rial(amount: int, currency: str = 'IRT') -> int:
    money(amount)
    if currency not in ('IRR', 'IRT'):
        raise ValueError('currency must be IRR or IRT')
    return amount * (10 if currency == 'IRT' else 1)


def url(value: str, *, name: str = 'callback_url') -> str:
    if not isinstance(value, str) or not value.strip() or any(c.isspace() for c in value):
        raise ValueError(f'{name} must be a valid http(s) URL')
    parts = urlsplit(value)
    if parts.scheme not in ('https', 'http') or not parts.hostname or parts.username or parts.password:
        raise ValueError(f'{name} must be a valid http(s) URL')
    return value


def required_string(value: str, *, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} must not be blank')
    return value


def code_int(value: Any) -> int | None:
    if type(value) is int:
        return value
    if isinstance(value, str) and value.strip().lstrip('-').isdigit():
        return int(value)
    return None


def decode_json(data: Any) -> dict:
    if not isinstance(data, dict):
        raise GatewayProtocolError('Gateway response must be a JSON object')
    return data


def sync_post(session: Any, endpoint: str, payload: dict, timeout: int) -> dict:
    import requests
    try:
        response = session.post(endpoint, json=payload, timeout=timeout)
    except requests.RequestException as exc:
        raise GatewayTransportError('Network error; payment outcome is unknown') from exc
    try:
        result = decode_json(response.json())
    except (ValueError, TypeError) as exc:
        if not 200 <= response.status_code < 300:
            raise GatewayHTTPError(response.status_code) from exc
        raise GatewayProtocolError('Gateway returned invalid JSON') from exc
    if not 200 <= response.status_code < 300:
        # Return valid gateway error payloads to the gateway-specific parser.
        if not _has_gateway_error(result):
            raise GatewayHTTPError(response.status_code)
    return result


async def async_post(session: Any, endpoint: str, payload: dict) -> dict:
    import aiohttp
    try:
        async with session.post(endpoint, json=payload) as response:
            try:
                result = decode_json(await response.json(content_type=None))
            except (ValueError, TypeError, UnicodeError) as exc:
                if not 200 <= response.status < 300:
                    raise GatewayHTTPError(response.status) from exc
                raise GatewayProtocolError('Gateway returned invalid JSON') from exc
            if not 200 <= response.status < 300 and not _has_gateway_error(result):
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


T = TypeVar('T')


def dataclass_from_dict(cls: type[T], data: dict) -> T:
    """Recursively deserialize supported nested dataclass/Optional/List fields."""
    if not isinstance(data, dict):
        raise TypeError('data must be a mapping')
    hints = get_type_hints(cls)
    kwargs = {}
    for field in fields(cls):
        if field.name in data:
            kwargs[field.name] = _coerce(hints.get(field.name), data[field.name])
    return cls(**kwargs)


def _coerce(hint: Any, value: Any) -> Any:
    if value is None or hint is None:
        return value
    origin = get_origin(hint)
    if origin in (Union, __import__('types').UnionType):
        choices = [t for t in get_args(hint) if t is not type(None)]
        return _coerce(choices[0], value) if len(choices) == 1 else value
    if origin is list and isinstance(value, list):
        (item_type,) = get_args(hint)
        return [_coerce(item_type, item) for item in value]
    if hint is datetime and isinstance(value, str):
        return datetime.fromisoformat(value.replace('Z', '+00:00'))
    if isinstance(hint, type) and is_dataclass(hint) and isinstance(value, dict):
        return dataclass_from_dict(hint, value)
    return value


def legacy_buyer_fee(amount: int, *, gateway: str) -> int:
    """Deterministic reproduction of the v0.2.11 default surcharge.

    Kept ONLY for backwards-compatible omission of ``buyer_fee``; unlike an
    authoritative gateway quote this is not a guarantee of the actual fee.
    These rational integer operations avoid floating point drift.
    """
    money(amount)
    if gateway == 'zarinpal':
        return ((min(amount, 3_200_000) + 100_000) * 28) // 5_000
    if gateway == 'zibal':
        return (max(200_000, min(amount, 2_000_000)) * 28) // 2_500
    raise ValueError('Unsupported gateway for legacy fee calculation')
