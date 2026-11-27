from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any, NoReturn, Protocol, runtime_checkable

from .trade_execution import PreparedMutation

_GRANT_STATES = frozenset(
    {
        "ISSUED",
        "CLAIMED",
        "NOT_SENT_TERMINAL",
        "DEFINITIVE_REJECTION",
        "ACCEPTED",
        "REVIEW_REQUIRED",
    }
)
_TERMINAL_GRANT_STATES = frozenset(
    {
        "NOT_SENT_TERMINAL",
        "DEFINITIVE_REJECTION",
        "ACCEPTED",
        "REVIEW_REQUIRED",
    }
)
_TERMINAL_RECEIPT_REASONS = frozenset(
    {"grant_expired", "prepared_expired", "revoked"}
)
_NOT_SENT_TERMINAL_OUTCOME = {
    "class": "not_sent",
    "grant_disposition": "not_sent_terminal",
    "write_attempted": False,
}
NOT_SENT_TERMINAL_OUTCOME_DIGEST = "sha256:" + hashlib.sha256(
    json.dumps(
        _NOT_SENT_TERMINAL_OUTCOME,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
).hexdigest()


class GrantConsumerError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class ExecutionGrant:
    grant_id: str
    state: str
    principal_id: str
    account_binding_id: str
    credential_fingerprint: str
    tool_name: str
    prepared_artifact_digest: str
    execution_binding_digest: str
    issued_at: int
    expires_at: int
    claim_id: str | None = None
    terminal_state: str | None = None
    outcome_digest: str | None = None

    def __post_init__(self) -> None:
        for field in (
            "grant_id",
            "principal_id",
            "account_binding_id",
            "credential_fingerprint",
            "tool_name",
        ):
            if not isinstance(getattr(self, field), str) or not getattr(self, field):
                raise ValueError(f"{field} must be a non-empty string.")
        if self.state not in _GRANT_STATES:
            raise ValueError("grant state is invalid.")
        _require_sha256("prepared_artifact_digest", self.prepared_artifact_digest)
        _require_sha256("execution_binding_digest", self.execution_binding_digest)
        for field in ("issued_at", "expires_at"):
            value = getattr(self, field)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValueError(f"{field} must be a non-negative integer.")
        if self.expires_at <= self.issued_at:
            raise ValueError("grant expiry must be after issue time.")
        if self.state == "CLAIMED" and not self.claim_id:
            raise ValueError("claimed grant requires claim_id.")
        if self.state in _TERMINAL_GRANT_STATES:
            if self.terminal_state != self.state:
                raise ValueError("terminal_state must match grant state.")
            if self.outcome_digest is None:
                raise ValueError("terminal grant requires outcome_digest.")
            _require_sha256("outcome_digest", self.outcome_digest)


@dataclass(frozen=True)
class IssuedGrant:
    grant: ExecutionGrant
    prepared_mutation: PreparedMutation
    confirmed_at: int

    def __post_init__(self) -> None:
        if self.grant.state != "ISSUED":
            raise ValueError("issued grant must be in ISSUED state.")
        if (
            self.grant.prepared_artifact_digest
            != self.prepared_mutation.prepared_artifact_digest
            or self.grant.execution_binding_digest
            != self.prepared_mutation.execution_binding_digest
        ):
            raise ValueError("issued grant does not match prepared mutation.")
        if (
            isinstance(self.confirmed_at, bool)
            or not isinstance(self.confirmed_at, int)
            or self.confirmed_at < 0
        ):
            raise ValueError("confirmed_at must be a non-negative integer.")


@dataclass(frozen=True)
class GrantClaim:
    grant_id: str
    claim_id: str
    state: str
    claimed_at: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.grant_id, str)
            or not self.grant_id
            or not isinstance(self.claim_id, str)
            or not self.claim_id
        ):
            raise ValueError("grant_id and claim_id are required.")
        if self.state != "CLAIMED":
            raise ValueError("grant claim state must be CLAIMED.")
        if (
            isinstance(self.claimed_at, bool)
            or not isinstance(self.claimed_at, int)
            or self.claimed_at < 0
        ):
            raise ValueError("claimed_at must be a non-negative integer.")


@dataclass(frozen=True)
class GrantTerminalReceipt:
    grant_id: str
    state: str
    terminal_state: str
    resolved_at: int
    reason: str
    outcome_digest: str

    def __post_init__(self) -> None:
        if not isinstance(self.grant_id, str) or not self.grant_id:
            raise ValueError("grant_id is required.")
        if self.state != "NOT_SENT_TERMINAL":
            raise ValueError("terminal receipt state must be NOT_SENT_TERMINAL.")
        if self.terminal_state != "NOT_SENT_TERMINAL":
            raise ValueError("terminal receipt terminal_state must be NOT_SENT_TERMINAL.")
        if (
            isinstance(self.resolved_at, bool)
            or not isinstance(self.resolved_at, int)
            or self.resolved_at < 0
        ):
            raise ValueError("resolved_at must be a non-negative integer.")
        if self.reason not in _TERMINAL_RECEIPT_REASONS:
            raise ValueError("terminal receipt reason is invalid.")
        if self.outcome_digest != NOT_SENT_TERMINAL_OUTCOME_DIGEST:
            raise ValueError("terminal receipt outcome digest is invalid.")


@dataclass(frozen=True)
class GrantRecovery:
    grant_id: str
    state: str
    recovered_at: int
    reason: str

    def __post_init__(self) -> None:
        if not isinstance(self.grant_id, str) or not self.grant_id:
            raise ValueError("grant_id is required.")
        if self.state != "REVIEW_REQUIRED" or self.reason != "unfinalized_claim":
            raise ValueError("grant recovery must require review for an unfinalized claim.")
        if (
            isinstance(self.recovered_at, bool)
            or not isinstance(self.recovered_at, int)
            or self.recovered_at < 0
        ):
            raise ValueError("recovered_at must be a non-negative integer.")


@runtime_checkable
class GrantConsumer(Protocol):
    """Host-owned one-shot grant store consumed only by MCP dispatch.

    ``claim`` provides the tracked contract's strong failure guarantee: an
    exception or invalid return leaves durable grant state unchanged, while a
    durable CLAIMED transition returns a valid ``GrantClaim``. Process loss
    after a durable claim is handled through ``recover``.
    """

    def load(
        self,
        *,
        grant_id: str,
        principal_id: str,
        account_binding_id: str,
        tool_name: str,
    ) -> IssuedGrant: ...

    def claim(
        self,
        *,
        grant_id: str,
        principal_id: str,
        account_binding_id: str,
        tool_name: str,
        prepared_artifact_digest: str,
        execution_binding_digest: str,
        now: int,
    ) -> GrantClaim | GrantTerminalReceipt: ...

    def finalize(
        self,
        *,
        grant_id: str,
        principal_id: str,
        account_binding_id: str,
        tool_name: str,
        claim_id: str,
        terminal_state: str,
        outcome_digest: str,
    ) -> None: ...

    def recover(
        self,
        *,
        grant_id: str,
        principal_id: str,
        account_binding_id: str,
        tool_name: str,
        now: int,
    ) -> GrantRecovery: ...


class FailClosedGrantConsumer:
    def _raise(self) -> NoReturn:
        raise GrantConsumerError(
            "grant_consumer_unconfigured",
            "Grant consumer is not configured.",
        )

    def load(self, **_kwargs: Any) -> IssuedGrant:
        self._raise()

    def claim(self, **_kwargs: Any) -> GrantClaim | GrantTerminalReceipt:
        self._raise()

    def finalize(self, **_kwargs: Any) -> None:
        self._raise()

    def recover(self, **_kwargs: Any) -> GrantRecovery:
        self._raise()


def _require_sha256(name: str, value: str) -> None:
    if (
        not isinstance(value, str)
        or not value.startswith("sha256:")
        or len(value) != 71
        or any(character not in "0123456789abcdef" for character in value[7:])
    ):
        raise ValueError(f"{name} must be a canonical sha256 digest.")


__all__ = [
    "ExecutionGrant",
    "FailClosedGrantConsumer",
    "GrantClaim",
    "GrantConsumer",
    "GrantConsumerError",
    "GrantRecovery",
    "GrantTerminalReceipt",
    "IssuedGrant",
    "NOT_SENT_TERMINAL_OUTCOME_DIGEST",
]
