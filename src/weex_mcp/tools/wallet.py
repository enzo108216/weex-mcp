from __future__ import annotations

from typing import Any

from ..adapters.rest_errors import WeexRestBusinessError
from ..adapters.wallet import WeexWalletRestAdapter
from ..invocation_context import AuthenticatedInvocationContext
from ..response import error_response, ok_response
from ..secret_provider import SecretProviderError
from ..tool_registry import ToolDefinition

_REQUIRED_FIELDS = ("from_account_type", "to_account_type", "coin", "amount")
_ACCOUNT_TYPES = ("FUNDING", "SPOT", "UNIMARGIN")
_OUTCOME_UNKNOWN = "WEEX Wallet self-transfer result is unknown; do not retry automatically."


def wallet_transfer_self_tool() -> ToolDefinition:
    return ToolDefinition(
        name="wallet_transfer_self",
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
    missing = [field for field in _REQUIRED_FIELDS if not arguments.get(field)]
    if missing:
        return error_response("missing_fields", "Wallet self-transfer is missing required fields.", details={"fields": missing})
    biz_id = arguments.get("biz_id")
    details = {"biz_id": biz_id} if biz_id is not None else {}
    try:
        data = adapter.transfer_self(
            from_account_type=arguments["from_account_type"],
            to_account_type=arguments["to_account_type"],
            coin=arguments["coin"],
            amount=arguments["amount"],
            biz_id=biz_id,
            params=arguments.get("params"),
            context=context,
        )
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
