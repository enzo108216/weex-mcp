from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class TradeExecution:
    action: str
    market: str
    trading_mode: str
    summary: dict[str, Any]
    risk: dict[str, Any]
    risk_signature: str
    # Host-only deadline check. Never part of the signed or public payload.
    _write_deadline_error: Callable[[], tuple[str, str] | None] | None = field(
        default=None, kw_only=True, repr=False, compare=False,
    )


def canonical_payload_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_payload_bytes(payload)).hexdigest()
