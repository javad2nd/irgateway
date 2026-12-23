"""Lightweight serialization helpers shared by the gateway response models."""
from __future__ import annotations
from dataclasses import asdict, is_dataclass
from datetime import datetime
from enum import Enum
import json
from ._core import dataclass_from_dict

# Fields added after v0.2.11; hidden from the default (legacy) to_dict()
# shape so stored records and bot code keep seeing the original key sets.
_LEGACY_HIDDEN = {
    'PaymentRequest': ('amount', 'payable_amount', 'amount_rials', 'buyer_fee'),
    'ZarinpalConfig': ('currency', 'trust_env', 'read_retries',
                       'require_https', 'max_response_bytes'),
    'ZibalConfig': ('currency', 'fee_policy', 'trust_env', 'read_retries',
                    'require_https', 'max_response_bytes',
                    'require_expected_amount'),
}


class DictMixin:
    def to_dict(self, *, include_extended: bool = False) -> dict:
        def convert(value):
            if isinstance(value, datetime):
                return value.isoformat()
            if isinstance(value, Enum):
                return value.value
            if isinstance(value, dict):
                return {k: convert(v) for k, v in value.items()}
            if isinstance(value, (list, tuple)):
                return [convert(v) for v in value]
            return value
        if not is_dataclass(self):
            raise TypeError('to_dict only works with dataclasses')
        result = convert(asdict(self))
        if not include_extended:
            model_name = type(self).__name__
            for key in _LEGACY_HIDDEN.get(model_name, ()):
                result.pop(key, None)
            if model_name == 'PaymentVerification' and 'track_id' not in result and 'status' in result:
                # Zibal's original PaymentVerification dictionary format.
                result.pop('status', None)
                result.pop('paid_at', None)
        return result

    @classmethod
    def from_dict(cls, data: dict):
        return dataclass_from_dict(cls, data)

    def to_json(self, indent: int | None = None, ensure_ascii: bool = False, *,
                include_extended: bool = False) -> str:
        return json.dumps(self.to_dict(include_extended=include_extended),
                          indent=indent, ensure_ascii=ensure_ascii, default=str)

    def __str__(self) -> str:
        return self.to_json(indent=4)
