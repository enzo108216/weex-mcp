from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..adapters.rest_errors import WeexRestBusinessError
from ..adapters.wallet import WeexWalletRestAdapter, _transfer_self_body
from ..execution_authorization import GrantConsumer
from ..invocation_context import AuthenticatedInvocationContext
from ..response import error_response, ok_response
from ..schema_validation import SchemaValidationError, validate_tool_arguments
from ..secret_provider import ResolvedWeexCredential, SecretProviderError
from ..tool_registry import ToolDefinition
from ..trade_execution import (
    Precondition,
    PreparedMutation,
    PreparedMutationError,
    _execution_outcome,
    build_prepared_mutation,
    canonical_object_digest,
    execute_granted_mutation,
)

_WALLET_TOOL = "wallet_transfer_self"
_WALLET_ACTION = "transfer_self"
_REQUIRED_FIELDS = ("from_account_type", "to_account_type", "coin", "amount")
_ACCOUNT_TYPES = ("FUNDING", "SPOT", "UNIMARGIN")
_OUTCOME_UNKNOWN = "WEEX Wallet self-transfer result is unknown; do not retry automatically."
_PREPARE_TTL_MS = 300_000


def wallet_transfer_self_tool() -> ToolDefinition:
    return ToolDefinition(
        name=_WALLET_TOOL,
        module="wallet",
        permission="TRANSFER",
        title="Transfer between accounts under the same WEEX UID",
        description="Submit one transfer between the authenticated user's Funding, Spot, or Futures accounts.",
        input_schema={
            "type": "object",
            "properties": {
                "from_account_type": {
                    "type": "string", "enum": list(_ACCOUNT_TYPES), "description": "The account to debit.",
                },
                "to_account_type": {
                    "type": "string", "enum": list(_ACCOUNT_TYPES), "description": "The account to credit.",
                },
                "coin": {"type": "string", "minLength": 1, "description": "The asset code."},
                "amount": {
                    "type": "string", "minLength": 1, "description": "The exact positive decimal amount as a string.",
                },
                "biz_id": {"type": "string", "description": "Optional upstream business ID; omitted when not supplied."},
                "params": {"type": "string", "description": "Optional transfer remark."},
            },
            "required": list(_REQUIRED_FIELDS),
            "additionalProperties": False,
        },
        annotations={
            "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": True,
        },
    )


def transfer_self(
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    *,
    adapter: WeexWalletRestAdapter,
) -> dict[str, Any]:
    return _transfer_self_result(arguments, lambda: adapter.transfer_self(
        from_account_type=arguments["from_account_type"], to_account_type=arguments["to_account_type"],
        coin=arguments["coin"], amount=arguments["amount"], biz_id=arguments.get("biz_id"),
        params=arguments.get("params"), context=context,
    ))


def _transfer_self_result(arguments: dict[str, Any], send: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    missing = [field for field in _REQUIRED_FIELDS if not arguments.get(field)]
    if missing:
        return error_response("missing_fields", "Wallet self-transfer is missing required fields.", details={"fields": missing})
    biz_id = arguments.get("biz_id")
    details = {"biz_id": biz_id} if biz_id is not None else {}
    try:
        data = send()
    except SecretProviderError as exc:
        return error_response(exc.code, exc.safe_message())
    except WeexRestBusinessError as exc:
        code_digits = exc.code.removeprefix("-")
        explicit_code = code_digits.isascii() and code_digits.isdecimal() and bool(code_digits.strip("0"))
        if explicit_code:
            details["upstream_code"] = exc.code
        if exc.http_status is not None:
            details["http_status"] = exc.http_status
        if exc.code == "-2443":
            return error_response("wallet_transfer_pending", "WEEX Wallet self-transfer is processing.", details=details)
        if exc.http_status is not None and (exc.http_status >= 500 or exc.http_status in {408, 429}):
            return error_response("write_outcome_unknown", _OUTCOME_UNKNOWN, details=details)
        if exc.code == "-2445":
            return error_response(
                "wallet_transfer_conflict", "WEEX Wallet rejected the self-transfer business ID.", details=details,
            )
        if explicit_code:
            return error_response("upstream_error", "WEEX Wallet rejected the self-transfer.", details=details)
        return error_response("write_outcome_unknown", _OUTCOME_UNKNOWN, details=details)
    except Exception:
        return error_response("write_outcome_unknown", _OUTCOME_UNKNOWN, details=details)
    return ok_response(data=data)


def _validate_wallet_arguments(arguments: dict[str, Any]) -> None:
    try:
        validate_tool_arguments(arguments, wallet_transfer_self_tool().input_schema)
    except SchemaValidationError as exc:
        raise PreparedMutationError(str(exc)) from exc
    missing = [field for field in _REQUIRED_FIELDS if field not in arguments]
    if missing:
        label = "field" if len(missing) == 1 else "fields"
        raise PreparedMutationError(f"Missing required {label}: {', '.join(missing)}")
    if arguments["from_account_type"] == arguments["to_account_type"]:
        raise PreparedMutationError("Wallet source and destination must be different account types.")
    amount = arguments["amount"]
    if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", amount) is None or not amount.strip("0."):
        raise PreparedMutationError("Wallet amount must be a positive decimal string.")


def _wallet_risk_facts(arguments: dict[str, Any]) -> dict[str, Any]:
    return {"same_uid": True, **{field: arguments[field] for field in _REQUIRED_FIELDS}}


def _wallet_reconciliation_template(arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "strategy": "manual_review",
        "reason": "post_send_state_ambiguous",
        "selector": {"market": "spot"},
        "identity": {"wallet_scope": "same_uid", **({"biz_id": arguments["biz_id"]} if arguments.get("biz_id") else {})},
        "completeness": "unprovable",
    }


def _prepare_wallet_transfer(
    *, arguments: dict[str, Any], context: AuthenticatedInvocationContext,
    adapter: WeexWalletRestAdapter, now_ms: int,
) -> tuple[PreparedMutation, ResolvedWeexCredential]:
    _validate_wallet_arguments(arguments)
    account, binding = context.account_binding, context.credential_binding
    if account is None or binding is None:
        raise PreparedMutationError("Complete invocation context is required.")
    credential = adapter._resolve_transfer_credential(context)
    expires_at = now_ms + _PREPARE_TTL_MS
    precondition = Precondition(
        policy="STATIC",
        digest=canonical_object_digest({"origin": adapter.spot_base_url, "body": _transfer_self_body(**arguments)}),
        observed_at=now_ms, expires_at=expires_at, facts=dict(arguments),
    )
    return build_prepared_mutation(
        tool_name=_WALLET_TOOL, action=_WALLET_ACTION, market="spot", trading_mode="live",
        canonical_arguments=arguments, route_fingerprint=account.route_fingerprint,
        credential_fingerprint=binding.credential_fingerprint, precondition=precondition,
        risk_facts=_wallet_risk_facts(arguments), reconciliation_template=_wallet_reconciliation_template(arguments),
        binding_valid_until=binding.valid_until, resolved_valid_until=credential.valid_until,
        prepare_expires_at=expires_at,
    ), credential


def _execute_granted_transfer_self(
    arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: WeexWalletRestAdapter,
    grant_consumer: GrantConsumer, now: Callable[[], int],
) -> dict[str, Any]:
    try:
        _validate_wallet_arguments(arguments)
    except PreparedMutationError as exc:
        return {
            **error_response("invalid_arguments", str(exc)),
            "action": _WALLET_ACTION, "outcome": _execution_outcome("invocation_rejected", False, "unchanged"),
        }
    credential: ResolvedWeexCredential | None = None
    result: dict[str, Any] | None = None
    preflight_error: dict[str, Any] | None = None

    def final_prepare() -> PreparedMutation:
        nonlocal credential, preflight_error
        try:
            prepared, credential = _prepare_wallet_transfer(arguments=arguments, context=context, adapter=adapter, now_ms=now())
        except SecretProviderError as exc:
            preflight_error = error_response(exc.code, exc.safe_message())
            raise
        return prepared

    def write(prepared: PreparedMutation) -> dict[str, Any]:
        nonlocal result
        assert credential is not None
        body = _transfer_self_body(**prepared.canonical_arguments)
        resolved = credential
        result = _transfer_self_result(arguments, lambda: adapter._submit_transfer_self(credential=resolved, body=body))
        if result["ok"]:
            return _execution_outcome("accepted", True, "accepted")
        if result["error"]["code"] == "upstream_error":
            return _execution_outcome("definitive_rejection", True, "definitive_rejection")
        return _execution_outcome("unknown", True, "review_required")

    outcome = execute_granted_mutation(
        tool_name=_WALLET_TOOL, arguments=arguments, invocation_context=context, grant_consumer=grant_consumer,
        final_prepare=final_prepare, write=write, now=now,
    )
    if outcome["class"] == "invocation_rejected":
        result = error_response("execution_grant_required", "A valid Wallet execution grant is required.")
    elif outcome["class"] == "not_sent":
        result = preflight_error or error_response("not_sent", "The Wallet self-transfer was not sent.")
    elif outcome["class"] == "unknown" and (
        result is None or result["ok"] or result["error"]["code"] == "upstream_error"
    ):
        biz_id = result["data"]["bizId"] if result is not None and result["ok"] else arguments.get("biz_id")
        details = {"biz_id": biz_id} if biz_id is not None else None
        result = error_response("write_outcome_unknown", _OUTCOME_UNKNOWN, details=details)
    assert result is not None
    return {**result, "action": _WALLET_ACTION, "outcome": outcome}
