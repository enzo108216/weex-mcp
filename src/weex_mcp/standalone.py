from __future__ import annotations

import hashlib
import time
from collections.abc import Callable, Mapping
from uuid import uuid4

from .invocation_context import (
    AccountBinding,
    AuthenticatedInvocationContext,
    CorrelationContext,
    CredentialBinding,
    VerifiedPrincipal,
)
from .secret_provider import ResolvedWeexCredential, SecretProviderError
from .service import McpService, build_default_service
from .settings import Settings, SettingsError
from .tool_registry import ToolRegistry, build_default_registry
from .tools.wallet import wallet_transfer_self_tool

_CREDENTIAL_VARIABLES = (
    "WEEX_MCP_STANDALONE_API_KEY",
    "WEEX_MCP_STANDALONE_API_SECRET",
    "WEEX_MCP_STANDALONE_API_PASSPHRASE",
)
_MARKETS = frozenset({"spot", "futures"})
_ACCOUNT_ID = "standalone"


def _read_standalone_credentials(source: Mapping[str, str]) -> tuple[str, str, str] | None:
    key, secret, passphrase = (source.get(name, "") for name in _CREDENTIAL_VARIABLES)
    values = (key, secret, passphrase)
    if not any(values):
        return None
    missing = [name for name, value in zip(_CREDENTIAL_VARIABLES, values, strict=True) if not value.strip()]
    if missing:
        raise SettingsError(f"Standalone credentials must be configured together; missing {', '.join(missing)}.")
    return key, secret, passphrase


class _StandaloneSecretProvider:
    def __init__(
        self,
        *,
        values: tuple[str, str, str],
        settings: Settings,
        registry: ToolRegistry,
    ) -> None:
        key, secret, passphrase = values
        fingerprint = f"fp_{uuid4().hex}"
        route = hashlib.sha256(f"{settings.spot_base_url}\n{settings.futures_base_url}".encode()).hexdigest()
        self._account = AccountBinding(
            account_binding_id=_ACCOUNT_ID,
            profile_id=_ACCOUNT_ID,
            allowed_markets=_MARKETS,
            route_fingerprint=f"sha256:{route}",
        )
        capabilities: set[str] = set()
        for tool in registry.list_tools():
            module, _, action = tool["name"].partition("_")
            if module in {"account", "trade"}:
                capabilities.update(f"{module}.{market}.{action}" for market in _MARKETS)
        self._binding = CredentialBinding(
            binding_id=_ACCOUNT_ID,
            credential_fingerprint=fingerprint,
            host_policy_capabilities=frozenset(capabilities),
            upstream_permission_evidence={
                permission: "unverified"
                for permission in ("accountDetails", "spotTrading", "futuresTrading")
            },
            valid_until=None,
        )
        self._credential = ResolvedWeexCredential(
            key_id=_ACCOUNT_ID,
            api_key=key,
            api_secret=secret,
            api_passphrase=passphrase,
            permissions=frozenset(),
            fingerprint=fingerprint,
        )

    def context(self, *, local_process: bool) -> AuthenticatedInvocationContext:
        return AuthenticatedInvocationContext(
            principal=VerifiedPrincipal(
                principal_id=_ACCOUNT_ID,
                tenant_id=_ACCOUNT_ID,
                authn_method="local_stdio" if local_process else "service_bearer",
                authenticated_at=int(time.time() * 1000),
                trust_level="local_process" if local_process else "service",
            ),
            account_binding=self._account,
            credential_binding=self._binding,
            execution_grant=None,
            correlation=CorrelationContext(request_id=uuid4().hex),
        )

    def resolve(
        self,
        *,
        invocation_context: AuthenticatedInvocationContext,
        required_capabilities: frozenset[str],
    ) -> ResolvedWeexCredential:
        if (
            invocation_context.account_binding != self._account
            or invocation_context.credential_binding != self._binding
            or invocation_context.principal.principal_id != _ACCOUNT_ID
            or invocation_context.principal.tenant_id != _ACCOUNT_ID
        ):
            raise SecretProviderError("credential_invalid", "Standalone credential binding did not match.")
        return self._credential


def build_standalone_service(
    *,
    settings: Settings,
    environ: Mapping[str, str],
    local_process: bool,
) -> tuple[McpService, Callable[[], AuthenticatedInvocationContext | None]]:
    """Build standalone tools and a fixed local-account context factory."""
    values = _read_standalone_credentials(environ)
    if values is not None and not local_process and not settings.service_auth_token:
        raise SettingsError("Standalone HTTP with credentials requires WEEX_SERVICE_AUTH_TOKEN.")
    trade_enabled = values is not None and settings.trade_enabled
    modules = {"market", "partner"}
    if values is not None:
        modules.add("account")
    if trade_enabled:
        modules.add("trade")
    registry = build_default_registry(
        enabled_modules=modules, pure_trade=True, include_funding_assets=values is not None,
    )
    if values is not None and settings.wallet_enabled:
        tools = [
            definition
            for tool in registry.list_tools()
            if (definition := registry.get_tool(tool["name"])) is not None
        ]
        registry = ToolRegistry([*tools, wallet_transfer_self_tool()])
    provider = (
        _StandaloneSecretProvider(values=values, settings=settings, registry=registry)
        if values is not None
        else None
    )

    def context_factory() -> AuthenticatedInvocationContext | None:
        return provider.context(local_process=local_process) if provider is not None else None

    service = build_default_service(
        settings=settings,
        trade_enabled=trade_enabled,
        runtime_profile="standalone",
        registry=registry,
        secret_provider=provider,
    )
    return service, context_factory
