from __future__ import annotations

import json
import time
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from .audit import make_fingerprint
from .invocation_context import AuthenticatedInvocationContext

_UPSTREAM_PERMISSIONS = frozenset(
    {"spotTrading", "futuresTrading", "accountDetails"}
)


class SecretProviderError(ValueError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message

    def safe_message(self) -> str:
        messages = {
            "secret_provider_unconfigured": "Secret provider is not configured for private WEEX API calls.",
            "credential_invalid": "Credential provider rejected the credential context.",
            "credential_ref_not_found": "Credential reference was not found.",
            "permission_denied": "Credential does not allow the required permission.",
        }
        return messages.get(self.code, "Credential provider failed to resolve credentials.")


@dataclass(frozen=True)
class ResolvedWeexCredential:
    key_id: str
    api_key: str
    api_secret: str
    api_passphrase: str
    permissions: frozenset[str]
    fingerprint: str
    valid_until: int | None = None

    def safe_audit_dict(self) -> dict[str, Any]:
        return {
            "credential_fingerprint": self.fingerprint,
            "permissions": sorted(self.permissions),
            "valid_until": self.valid_until,
        }


@runtime_checkable
class SecretProvider(Protocol):
    def resolve(
        self,
        *,
        invocation_context: AuthenticatedInvocationContext,
        required_capabilities: frozenset[str],
    ) -> ResolvedWeexCredential:
        ...


def resolve_bound_credential(
    provider: SecretProvider,
    *,
    invocation_context: AuthenticatedInvocationContext,
    required_capabilities: frozenset[str],
) -> ResolvedWeexCredential:
    _validate_binding_requirements(
        invocation_context,
        required_capabilities=required_capabilities,
    )
    resolved = provider.resolve(
        invocation_context=invocation_context,
        required_capabilities=required_capabilities,
    )
    validate_resolved_credential(invocation_context, resolved)
    return resolved


class UnconfiguredSecretProvider:
    """Fail-closed provider used until platform secret exchange is configured."""

    def resolve(
        self,
        *,
        invocation_context: AuthenticatedInvocationContext,
        required_capabilities: frozenset[str],
    ) -> ResolvedWeexCredential:
        raise SecretProviderError(
            "secret_provider_unconfigured",
            "Secret provider is not configured for private WEEX API calls.",
        )


class PlaintextSecretProvider:
    """Retained until contraction, but never accepts caller credential material."""

    def resolve(
        self,
        *,
        invocation_context: AuthenticatedInvocationContext,
        required_capabilities: frozenset[str],
    ) -> ResolvedWeexCredential:
        raise SecretProviderError(
            "credential_invalid",
            "Caller-supplied plaintext credentials are not accepted at this boundary.",
        )


class RequestSecretProvider:
    """Legacy composition placeholder that now always fails closed."""

    def __init__(self) -> None:
        self._unconfigured = UnconfiguredSecretProvider()

    def resolve(
        self,
        *,
        invocation_context: AuthenticatedInvocationContext,
        required_capabilities: frozenset[str],
    ) -> ResolvedWeexCredential:
        return self._unconfigured.resolve(
            invocation_context=invocation_context,
            required_capabilities=required_capabilities,
        )


class StaticMappingSecretProvider:
    """Test/development provider backed by an explicit in-memory mapping.

    This is not intended for production persistence; production should inject a
    provider that exchanges short-lived credential refs through the platform
    secret service.
    """

    def __init__(self, credentials_by_ref: dict[str, dict[str, Any]]):
        self._credentials_by_binding = credentials_by_ref

    def resolve(
        self,
        *,
        invocation_context: AuthenticatedInvocationContext,
        required_capabilities: frozenset[str],
    ) -> ResolvedWeexCredential:
        _validate_binding_requirements(
            invocation_context,
            required_capabilities=required_capabilities,
        )
        binding = invocation_context.credential_binding
        assert binding is not None

        record = self._credentials_by_binding.get(binding.binding_id)
        if record is None:
            raise SecretProviderError(
                "credential_ref_not_found",
                "Credential binding was not found.",
            )

        api_key = str(record.get("api_key") or "")
        api_secret = str(record.get("api_secret") or "")
        api_passphrase = str(record.get("api_passphrase") or "")
        if not api_key or not api_secret or not api_passphrase:
            raise SecretProviderError("credential_invalid", "Resolved credential is incomplete.")

        key_id = str(record.get("key_id") or binding.binding_id)
        fingerprint = _credential_version_fingerprint(
            key_id=key_id,
            api_key=api_key,
            api_secret=api_secret,
            api_passphrase=api_passphrase,
        )

        if "valid_until" not in record:
            raise SecretProviderError(
                "credential_invalid",
                "Resolved credential expiry is unknown.",
            )
        valid_until = record.get("valid_until")
        if valid_until is not None and (
            isinstance(valid_until, bool)
            or not isinstance(valid_until, int)
            or valid_until < 0
        ):
            raise SecretProviderError("credential_invalid", "Resolved credential expiry is invalid.")

        permissions = frozenset(
            permission
            for permission in required_capabilities & _UPSTREAM_PERMISSIONS
            if binding.upstream_permission_evidence.get(permission) == "verified"
        )

        resolved = ResolvedWeexCredential(
            key_id=key_id,
            api_key=api_key,
            api_secret=api_secret,
            api_passphrase=api_passphrase,
            permissions=permissions,
            fingerprint=fingerprint,
            valid_until=valid_until,
        )
        validate_resolved_credential(invocation_context, resolved)
        return resolved


def _validate_binding_requirements(
    invocation_context: AuthenticatedInvocationContext,
    *,
    required_capabilities: frozenset[str],
) -> None:
    if not isinstance(invocation_context, AuthenticatedInvocationContext):
        raise SecretProviderError(
            "credential_invalid",
            "Authenticated invocation context is required.",
        )
    account = invocation_context.account_binding
    binding = invocation_context.credential_binding
    if account is None or binding is None:
        raise SecretProviderError(
            "credential_invalid",
            "Account and credential bindings are required.",
        )
    host_capabilities = required_capabilities - _UPSTREAM_PERMISSIONS
    if not host_capabilities.issubset(binding.host_policy_capabilities):
        raise SecretProviderError(
            "permission_denied",
            "Credential binding does not allow the required Host capability.",
        )
    for capability in host_capabilities:
        parts = capability.split(".")
        if len(parts) >= 3 and parts[0] in {"account", "trade"}:
            market = parts[1]
            if market not in account.allowed_markets:
                raise SecretProviderError(
                    "permission_denied",
                    "Account binding does not allow the required market.",
                )
    for permission in required_capabilities & _UPSTREAM_PERMISSIONS:
        evidence = binding.upstream_permission_evidence.get(permission)
        if evidence is None or evidence == "denied":
            raise SecretProviderError(
                "permission_denied",
                "Credential binding does not allow the required upstream permission.",
            )


def validate_resolved_credential(
    invocation_context: AuthenticatedInvocationContext,
    resolved: ResolvedWeexCredential,
) -> None:
    binding = invocation_context.credential_binding
    if binding is None or not isinstance(resolved, ResolvedWeexCredential):
        raise SecretProviderError("credential_invalid", "Resolved credential is invalid.")
    for field in (
        "key_id",
        "api_key",
        "api_secret",
        "api_passphrase",
        "fingerprint",
    ):
        value = getattr(resolved, field)
        if not isinstance(value, str) or not value:
            raise SecretProviderError(
                "credential_invalid",
                "Resolved credential is incomplete.",
            )
    if not isinstance(resolved.permissions, frozenset) or any(
        not isinstance(permission, str) or not permission
        for permission in resolved.permissions
    ):
        raise SecretProviderError(
            "credential_invalid",
            "Resolved credential permissions are invalid.",
        )
    if resolved.fingerprint != binding.credential_fingerprint:
        raise SecretProviderError(
            "credential_invalid",
            "Resolved credential does not match the active credential binding.",
        )
    if resolved.valid_until is not None and (
        isinstance(resolved.valid_until, bool)
        or not isinstance(resolved.valid_until, int)
        or resolved.valid_until < 0
    ):
        raise SecretProviderError(
            "credential_invalid",
            "Resolved credential expiry is invalid.",
        )
    if binding.valid_until is not None and (
        resolved.valid_until is None or resolved.valid_until > binding.valid_until
    ):
        raise SecretProviderError(
            "credential_invalid",
            "Resolved credential expiry exceeds the active binding.",
        )
    now = int(time.time() * 1000)
    if (binding.valid_until is not None and binding.valid_until <= now) or (
        resolved.valid_until is not None and resolved.valid_until <= now
    ):
        raise SecretProviderError("credential_invalid", "Credential binding has expired.")


def _credential_version_fingerprint(
    *,
    key_id: str,
    api_key: str,
    api_secret: str,
    api_passphrase: str,
) -> str:
    canonical = json.dumps(
        {
            "key_id": key_id,
            "api_key": api_key,
            "api_secret": api_secret,
            "api_passphrase": api_passphrase,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return make_fingerprint("resolved_weex_credential_version", canonical)
