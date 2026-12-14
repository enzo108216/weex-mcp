from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .execution_authorization import ExecutionGrant

_MAX_IDENTITY_LENGTH = 256
_TRUST_LEVELS = frozenset({"local_process", "authenticated_user", "service"})
_MARKETS = frozenset({"spot", "futures"})
_UPSTREAM_PERMISSIONS = frozenset(
    {"spotTrading", "futuresTrading", "accountDetails", "transfer"}
)
_EVIDENCE_STATES = frozenset({"verified", "unverified", "denied"})


def _require_identity(name: str, value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} must be a non-empty string.")
    if len(value) > _MAX_IDENTITY_LENGTH:
        raise ValueError(f"{name} is too long.")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise ValueError(f"{name} contains control characters.")


def _require_sha256(name: str, value: str) -> None:
    if (
        not isinstance(value, str)
        or not value.startswith("sha256:")
        or len(value) != 71
        or any(char not in "0123456789abcdef" for char in value[7:])
    ):
        raise ValueError(f"{name} must be a canonical sha256 digest.")


@dataclass(frozen=True)
class VerifiedPrincipal:
    principal_id: str
    tenant_id: str
    authn_method: str
    authenticated_at: int
    trust_level: str

    def __post_init__(self) -> None:
        for name in ("principal_id", "tenant_id", "authn_method"):
            _require_identity(name, getattr(self, name))
        if (
            isinstance(self.authenticated_at, bool)
            or not isinstance(self.authenticated_at, int)
            or self.authenticated_at < 0
        ):
            raise ValueError("authenticated_at must be a non-negative Unix millisecond value.")
        if self.trust_level not in _TRUST_LEVELS:
            raise ValueError("trust_level is invalid.")


@dataclass(frozen=True)
class AccountBinding:
    account_binding_id: str
    profile_id: str
    allowed_markets: frozenset[str]
    route_fingerprint: str

    def __post_init__(self) -> None:
        _require_identity("account_binding_id", self.account_binding_id)
        _require_identity("profile_id", self.profile_id)
        markets = frozenset(self.allowed_markets)
        if not markets or not markets.issubset(_MARKETS):
            raise ValueError("allowed_markets must contain only spot or futures.")
        object.__setattr__(self, "allowed_markets", markets)
        _require_sha256("route_fingerprint", self.route_fingerprint)


@dataclass(frozen=True)
class CredentialBinding:
    binding_id: str
    credential_fingerprint: str
    host_policy_capabilities: frozenset[str]
    upstream_permission_evidence: Mapping[str, str]
    valid_until: int | None

    def __post_init__(self) -> None:
        _require_identity("binding_id", self.binding_id)
        _require_identity("credential_fingerprint", self.credential_fingerprint)
        capabilities = frozenset(self.host_policy_capabilities)
        for capability in capabilities:
            _require_identity("host_policy_capabilities item", capability)
        object.__setattr__(self, "host_policy_capabilities", capabilities)
        evidence = dict(self.upstream_permission_evidence)
        if not set(evidence).issubset(_UPSTREAM_PERMISSIONS) or any(
            state not in _EVIDENCE_STATES for state in evidence.values()
        ):
            raise ValueError("upstream_permission_evidence is invalid.")
        object.__setattr__(
            self,
            "upstream_permission_evidence",
            MappingProxyType(evidence),
        )
        if self.valid_until is not None and (
            isinstance(self.valid_until, bool)
            or not isinstance(self.valid_until, int)
            or self.valid_until < 0
        ):
            raise ValueError("valid_until must be null or a non-negative Unix millisecond value.")

    def safe_audit_dict(self) -> dict[str, Any]:
        return {
            "credential_binding_id": self.binding_id,
            "credential_fingerprint": self.credential_fingerprint,
        }


@dataclass(frozen=True)
class CorrelationContext:
    request_id: str
    session_id: str = ""

    def __post_init__(self) -> None:
        _require_identity("request_id", self.request_id)
        if self.session_id:
            _require_identity("session_id", self.session_id)


@dataclass(frozen=True)
class AuthenticatedInvocationContext:
    principal: VerifiedPrincipal
    account_binding: AccountBinding | None
    credential_binding: CredentialBinding | None
    execution_grant: ExecutionGrant | None
    correlation: CorrelationContext

    def __post_init__(self) -> None:
        if not isinstance(self.principal, VerifiedPrincipal):
            raise ValueError("principal must be a VerifiedPrincipal.")
        if self.account_binding is not None and not isinstance(
            self.account_binding, AccountBinding
        ):
            raise ValueError("account_binding must be an AccountBinding or null.")
        if self.credential_binding is not None and not isinstance(
            self.credential_binding, CredentialBinding
        ):
            raise ValueError("credential_binding must be a CredentialBinding or null.")
        if not isinstance(self.correlation, CorrelationContext):
            raise ValueError("correlation must be a CorrelationContext.")

    def audit_dict(self) -> dict[str, Any]:
        audit: dict[str, Any] = {
            "principal_id": self.principal.principal_id,
            "tenant_id": self.principal.tenant_id,
            "authn_method": self.principal.authn_method,
            "trust_level": self.principal.trust_level,
            "request_id": self.correlation.request_id,
        }
        if self.correlation.session_id:
            audit["session_id"] = self.correlation.session_id
        if self.account_binding is not None:
            audit.update(
                {
                    "account_binding_id": self.account_binding.account_binding_id,
                    "profile_id": self.account_binding.profile_id,
                    "route_fingerprint": self.account_binding.route_fingerprint,
                }
            )
        if self.credential_binding is not None:
            audit.update(
                {
                    "credential_binding_id": self.credential_binding.binding_id,
                    "credential_fingerprint": self.credential_binding.credential_fingerprint,
                }
            )
        return audit
