from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from ..invocation_context import AuthenticatedInvocationContext
from ..secret_provider import SecretProvider, SecretProviderError, resolve_bound_credential
from .account import SPOT_BASE_URL, _default_transport, _signed_rest_request
from .rest_errors import WeexHttpResponse, raw_rest_payload


class WeexBrokerManagementRestAdapter:
    """One signed Spot REST request with the Broker Host's bound credential."""

    def __init__(
        self,
        *,
        secret_provider: SecretProvider,
        spot_base_url: str = SPOT_BASE_URL,
        timeout_seconds: float = 5.0,
        locale: str = "en-US",
        time_func: Callable[[], float] | None = None,
        transport: Callable[[dict[str, Any], float], bytes | WeexHttpResponse] | None = None,
    ) -> None:
        self.secret_provider = secret_provider
        self.spot_base_url = spot_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.locale = locale
        self.time_func = time_func or time.time
        self.transport = transport or _default_transport

    def request(
        self,
        *,
        method: str,
        path: str,
        query: dict[str, Any],
        body: dict[str, Any],
        context: AuthenticatedInvocationContext,
    ) -> Any:
        account = context.account_binding
        if account is None or "spot" not in account.allowed_markets:
            raise SecretProviderError("permission_denied", "Broker management requires a bound Spot account.")
        credential = resolve_bound_credential(
            self.secret_provider, invocation_context=context, required_capabilities=frozenset(),
        )
        return raw_rest_payload(_signed_rest_request(
            base_url=self.spot_base_url,
            method=method,
            path=path,
            query=query,
            body=body,
            credential=credential,
            timeout_seconds=self.timeout_seconds,
            locale=self.locale,
            time_func=self.time_func,
            transport=self.transport,
            user_agent="weex-mcp/0.1 broker-management",
            parse_float=str if path == "/api/v3/wallet/transfer/history" else None,
        ))
