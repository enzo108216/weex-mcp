from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from ..invocation_context import AuthenticatedInvocationContext
from ..secret_provider import ResolvedWeexCredential, SecretProvider, SecretProviderError, resolve_bound_credential
from .account import SPOT_BASE_URL, PreparedTransport, _default_transport, _signed_rest_request
from .rest_errors import WeexRestBusinessError

_TRANSFER_SELF_PATH = "/api/v3/wallet/transfer/self"
_WALLET_USER_AGENT = "weex-mcp/0.1 wallet"


def _transfer_self_body(
    *, from_account_type: str, to_account_type: str, coin: str, amount: str,
    biz_id: str | None = None, params: str | None = None,
) -> dict[str, str]:
    body = {"fromAccountType": from_account_type, "toAccountType": to_account_type,
            "coin": coin, "amount": amount}
    if biz_id is not None:
        body["bizId"] = biz_id
    if params is not None:
        body["params"] = params
    return body


class WeexWalletRestAdapter:
    """Submit self-transfers using the bound account on the configured Spot origin."""

    def __init__(
        self,
        *,
        secret_provider: SecretProvider,
        spot_base_url: str = SPOT_BASE_URL,
        timeout_seconds: float = 5.0,
        locale: str = "en-US",
        transport: PreparedTransport | None = None,
        time_func: Callable[[], float] | None = None,
        required_capabilities: frozenset[str] = frozenset(),
    ) -> None:
        self.secret_provider = secret_provider
        self.spot_base_url = spot_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.locale = locale
        self.transport = transport or _default_transport
        self.time_func = time_func or time.time
        self._required_capabilities = required_capabilities

    def transfer_self(
        self,
        *,
        from_account_type: str,
        to_account_type: str,
        coin: str,
        amount: str,
        context: AuthenticatedInvocationContext,
        biz_id: str | None = None,
        params: str | None = None,
    ) -> dict[str, Any]:
        credential = self._resolve_transfer_credential(context)
        return self._submit_transfer_self(credential=credential, body=_transfer_self_body(
            from_account_type=from_account_type, to_account_type=to_account_type, coin=coin, amount=amount,
            biz_id=biz_id, params=params,
        ))

    def _resolve_transfer_credential(self, context: AuthenticatedInvocationContext) -> ResolvedWeexCredential:
        account = context.account_binding
        if account is not None and "spot" not in account.allowed_markets:
            raise SecretProviderError("permission_denied", "Account binding does not allow the Spot route.")
        return resolve_bound_credential(
            self.secret_provider, invocation_context=context, required_capabilities=self._required_capabilities,
        )

    def _submit_transfer_self(
        self, *, credential: ResolvedWeexCredential, body: dict[str, str],
    ) -> dict[str, Any]:
        response = _signed_rest_request(
            base_url=self.spot_base_url,
            method="POST",
            path=_TRANSFER_SELF_PATH,
            query={},
            body=body,
            credential=credential,
            timeout_seconds=self.timeout_seconds,
            locale=self.locale,
            time_func=self.time_func,
            transport=self.transport,
            user_agent=_WALLET_USER_AGENT,
        )
        payload = response.payload
        code = payload.get("code") if isinstance(payload, dict) else None
        data = payload.get("data") if isinstance(payload, dict) else None
        receipt_id = data.get("bizId") if isinstance(data, dict) else None
        # OpenAPI may add the openapi_ prefix to a caller-supplied business ID.
        requested_part = body.get("bizId", "").strip().removeprefix("openapi_")
        if (
            not ((type(code) is int and code == 0) or code == "0")
            or not isinstance(data, dict)
            or data.get("result") is not True
            or not isinstance(receipt_id, str)
            or not receipt_id.strip()
            or (requested_part and receipt_id.removeprefix("openapi_") != requested_part)
        ):
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX Wallet did not confirm the self-transfer.",
                http_status=response.http_status,
            )
        result: dict[str, Any] = {"bizId": receipt_id, "result": True}
        if "transferId" in data and (data["transferId"] is None or isinstance(data["transferId"], str)):
            result["transferId"] = data["transferId"]
        return result
