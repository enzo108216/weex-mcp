from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError, URLError

from ..adapters.rest_errors import SUCCESS_CODES, WeexRestBusinessError
from ..adapters.trade_guard import (
    TradeAdapterError,
    TradeGuardAdapter,
    TradeMutationError,
    mutation_outcome,
    safe_outcome_identity,
)
from ..execution_authorization import GrantConsumer
from ..invocation_context import (
    AuthenticatedInvocationContext,
    CredentialBinding,
)
from ..response import direct_tool_response, error_response, ok_response
from ..secret_provider import (
    ResolvedWeexCredential,
    SecretProviderError,
    validate_resolved_credential,
)
from ..trade_execution import (
    DIRECT_PRECONDITION_POLICIES,
    Precondition,
    PreparedMutation,
    PreparedMutationError,
    TradeExecution,
    build_prepared_mutation,
    canonical_object_digest,
    execute_granted_mutation,
)

_ORDER_REQUIRED_FIELDS = (
    "market",
    "trading_mode",
    "symbol",
    "side",
    "order_type",
    "quantity",
    "client_order_id",
)
_CANCEL_REQUIRED_FIELDS = ("market", "trading_mode")
_LEVERAGE_BASE_REQUIRED_FIELDS = ("market", "trading_mode", "symbol")
_EXPLICIT_LEVERAGE_FIELDS = (
    "cross_leverage",
    "isolated_long_leverage",
    "isolated_short_leverage",
)
_MARGIN_MODE_REQUIRED_FIELDS = ("market", "trading_mode", "symbol", "margin_mode")
_GENERIC_MUTATION_REQUIRED_FIELDS = {
    "batch_order": ("market", "trading_mode", "orders"),
    "batch_cancel": ("market", "trading_mode"),
    "cancel_scope": ("market", "trading_mode", "order_kind", "scope"),
    "conditional_order": (
        "market",
        "trading_mode",
        "symbol",
        "side",
        "position_side",
        "conditional_type",
        "quantity",
        "trigger_price",
        "client_algo_id",
    ),
    "conditional_cancel": ("market", "trading_mode", "order_id"),
    "tp_sl": ("market", "trading_mode", "operation", "trigger_price"),
    "close_positions": ("market", "trading_mode", "scope"),
    "position_margin": (
        "market",
        "trading_mode",
        "isolated_position_id",
        "amount",
        "adjustment",
    ),
    "auto_append_margin": ("market", "trading_mode", "position_id", "enabled"),
}
_ACTION_CAPABILITIES = {
    "order": "place_order",
    "cancel_order": "cancel_order",
    "update_leverage": "update_leverage",
    "change_margin_mode": "set_margin_mode",
    "batch_order": "place_batch_orders",
    "batch_cancel": "cancel_batch_orders",
    "cancel_scope": "cancel_open_orders",
    "conditional_order": "place_conditional_order",
    "conditional_cancel": "cancel_conditional_order",
    "close_positions": "close_positions",
    "position_margin": "adjust_position_margin",
    "auto_append_margin": "set_auto_append_margin",
}
_ACCOUNT_DETAILS_ACTIONS = frozenset(
    {
        "cancel_order",
        "update_leverage",
        "set_margin_mode",
        "cancel_batch_orders",
        "cancel_open_orders",
        "cancel_conditional_order",
        "place_tp_sl",
        "modify_tp_sl",
        "close_positions",
        "adjust_position_margin",
        "set_auto_append_margin",
    }
)
_DIRECT_PREPARE_SPECS = {
    "trade_place_order": ("place_order", "order", _ORDER_REQUIRED_FIELDS, "preview_order"),
    "trade_cancel_order": ("cancel_order", "cancel_order", _CANCEL_REQUIRED_FIELDS, "preview_cancel_order"),
    "trade_update_leverage": ("update_leverage", "update_leverage", _LEVERAGE_BASE_REQUIRED_FIELDS, "preview_leverage"),
    "trade_set_margin_mode": ("set_margin_mode", "change_margin_mode", _MARGIN_MODE_REQUIRED_FIELDS, "preview_margin_mode"),
    "trade_place_batch_orders": ("place_batch_orders", "batch_order", _GENERIC_MUTATION_REQUIRED_FIELDS["batch_order"], "preview_mutation"),
    "trade_cancel_batch_orders": ("cancel_batch_orders", "batch_cancel", _GENERIC_MUTATION_REQUIRED_FIELDS["batch_cancel"], "preview_mutation"),
    "trade_cancel_open_orders": ("cancel_open_orders", "cancel_scope", _GENERIC_MUTATION_REQUIRED_FIELDS["cancel_scope"], "preview_mutation"),
    "trade_place_conditional_order": ("place_conditional_order", "conditional_order", _GENERIC_MUTATION_REQUIRED_FIELDS["conditional_order"], "preview_mutation"),
    "trade_cancel_conditional_order": ("cancel_conditional_order", "conditional_cancel", _GENERIC_MUTATION_REQUIRED_FIELDS["conditional_cancel"], "preview_mutation"),
    "trade_place_tp_sl": ("place_tp_sl", "tp_sl", _GENERIC_MUTATION_REQUIRED_FIELDS["tp_sl"], "preview_mutation"),
    "trade_modify_tp_sl": ("modify_tp_sl", "tp_sl", _GENERIC_MUTATION_REQUIRED_FIELDS["tp_sl"], "preview_mutation"),
    "trade_close_positions": ("close_positions", "close_positions", _GENERIC_MUTATION_REQUIRED_FIELDS["close_positions"], "preview_mutation"),
    "trade_adjust_position_margin": ("adjust_position_margin", "position_margin", _GENERIC_MUTATION_REQUIRED_FIELDS["position_margin"], "preview_mutation"),
    "trade_set_auto_append_margin": ("set_auto_append_margin", "auto_append_margin", _GENERIC_MUTATION_REQUIRED_FIELDS["auto_append_margin"], "preview_mutation"),
}
_DIRECT_CONFIRM_METHODS = {
    "trade_place_order": "confirm_order",
    "trade_cancel_order": "confirm_cancel_order",
    "trade_update_leverage": "confirm_leverage",
    "trade_set_margin_mode": "confirm_margin_mode",
    "trade_place_batch_orders": "confirm_mutation",
    "trade_cancel_batch_orders": "confirm_mutation",
    "trade_cancel_open_orders": "confirm_mutation",
    "trade_place_conditional_order": "confirm_mutation",
    "trade_cancel_conditional_order": "confirm_mutation",
    "trade_place_tp_sl": "confirm_mutation",
    "trade_modify_tp_sl": "confirm_mutation",
    "trade_close_positions": "confirm_mutation",
    "trade_adjust_position_margin": "confirm_mutation",
    "trade_set_auto_append_margin": "confirm_mutation",
}
_PREPARE_TTL_MS = 300_000
_POSITIVE_DECIMAL_RE = re.compile(
    r"^(?:0\.[0-9]*[1-9]|[1-9][0-9]*(?:\.[0-9]*[1-9])?)$"
)
_NONNEGATIVE_DECIMAL_RE = re.compile(
    r"^(?:0|[1-9][0-9]*(?:\.[0-9]*[1-9])?|0\.[0-9]*[1-9])$"
)
_CANONICAL_ORDER_ID_RE = re.compile(r"^(?:0|[1-9][0-9]*)$")
_CANONICAL_SHA256_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
_DIRECT_REQUIRED_FIELDS = {
    "trade_place_order": {
        "market",
        "trading_mode",
        "symbol",
        "side",
        "order_type",
        "quantity",
        "client_order_id",
    },
    "trade_cancel_order": {"market", "trading_mode"},
    "trade_update_leverage": {"market", "trading_mode", "symbol"},
    "trade_set_margin_mode": {
        "market",
        "trading_mode",
        "symbol",
        "margin_mode",
    },
    "trade_place_batch_orders": {"market", "trading_mode", "orders"},
    "trade_cancel_batch_orders": {"market", "trading_mode"},
    "trade_cancel_open_orders": {
        "market",
        "trading_mode",
        "order_kind",
        "scope",
    },
    "trade_place_conditional_order": {
        "market",
        "trading_mode",
        "symbol",
        "side",
        "position_side",
        "conditional_type",
        "quantity",
        "trigger_price",
        "client_algo_id",
    },
    "trade_cancel_conditional_order": {
        "market",
        "trading_mode",
        "order_id",
    },
    "trade_place_tp_sl": {
        "market",
        "trading_mode",
        "symbol",
        "client_algo_id",
        "plan_type",
        "trigger_price",
        "position_side",
        "quantity_mode",
    },
    "trade_modify_tp_sl": {
        "market",
        "trading_mode",
        "order_id",
        "trigger_price",
    },
    "trade_close_positions": {"market", "trading_mode", "scope"},
    "trade_adjust_position_margin": {
        "market",
        "trading_mode",
        "isolated_position_id",
        "amount",
        "adjustment",
    },
    "trade_set_auto_append_margin": {
        "market",
        "trading_mode",
        "position_id",
        "enabled",
    },
}
_DIRECT_OPTIONAL_FIELDS = {
    "trade_place_order": {
        "position_side",
        "price",
        "time_in_force",
        "tp_trigger_price",
        "sl_trigger_price",
        "tp_working_type",
        "sl_working_type",
    },
    "trade_cancel_order": {"order_id", "client_order_id"},
    "trade_update_leverage": {
        "margin_mode",
        "position_side",
        "leverage",
        "cross_leverage",
        "isolated_long_leverage",
        "isolated_short_leverage",
    },
    "trade_set_margin_mode": {"separated_type"},
    "trade_place_batch_orders": set(),
    "trade_cancel_batch_orders": {"order_ids", "client_order_ids"},
    "trade_cancel_open_orders": {"symbol"},
    "trade_place_conditional_order": {
        "price",
        "preset_take_profit_price",
        "preset_stop_loss_price",
        "tp_working_type",
        "sl_working_type",
    },
    "trade_cancel_conditional_order": set(),
    "trade_place_tp_sl": {
        "quantity",
        "execute_price",
        "trigger_price_type",
    },
    "trade_modify_tp_sl": {"execute_price", "trigger_price_type"},
    "trade_close_positions": {"position_id", "symbol"},
    "trade_adjust_position_margin": set(),
    "trade_set_auto_append_margin": set(),
}
_PRECONDITION_FACT_FIELDS = {
    "trade_place_order": ({"symbol", "trading_mode", "rules_version"}, set()),
    "trade_cancel_order": ({"request_identity", "current_status", "observed_at"}, set()),
    "trade_update_leverage": ({"symbol", "current_margin_mode", "current_leverage", "observed_at"}, set()),
    "trade_set_margin_mode": ({"symbol", "current_margin_mode", "observed_at"}, set()),
    "trade_place_batch_orders": ({"trading_mode", "rules_version"}, set()),
    "trade_cancel_batch_orders": ({"items", "observed_at"}, set()),
    "trade_cancel_open_orders": ({"observed_count", "observed_at", "selector_digest"}, set()),
    "trade_place_conditional_order": ({"symbol", "rules_version"}, set()),
    "trade_cancel_conditional_order": ({"request_identity", "current_status", "observed_at"}, set()),
    "trade_place_tp_sl": ({"position_snapshot", "rules_version"}, set()),
    "trade_modify_tp_sl": ({"request_identity", "current_status", "observed_at"}, set()),
    "trade_close_positions": ({"observed_at", "selector_digest"}, {"position_snapshot", "observed_count"}),
    "trade_adjust_position_margin": ({"position_snapshot", "current_margin", "observed_at"}, set()),
    "trade_set_auto_append_margin": ({"position_snapshot", "current_enabled", "observed_at"}, set()),
}
_RISK_FACT_FIELDS = {
    "trade_place_order": ({"market", "trading_mode", "symbol", "side", "order_type", "quantity"}, {"position_side", "price"}),
    "trade_cancel_order": ({"request_identity"}, set()),
    "trade_update_leverage": ({"symbol", "target"}, set()),
    "trade_set_margin_mode": ({"symbol", "target"}, set()),
    "trade_place_batch_orders": ({"market", "trading_mode", "items"}, set()),
    "trade_cancel_batch_orders": ({"market", "items"}, set()),
    "trade_cancel_open_orders": ({"scope", "order_kind", "observed_count", "observed_at", "dynamic_scope"}, {"symbol"}),
    "trade_place_conditional_order": ({"symbol", "side", "position_side", "quantity", "trigger_price"}, {"price"}),
    "trade_cancel_conditional_order": ({"request_identity"}, set()),
    "trade_place_tp_sl": ({"symbol", "position_side", "trigger_price", "plan_type", "quantity_mode"}, {"quantity"}),
    "trade_modify_tp_sl": ({"request_identity", "trigger_price"}, set()),
    "trade_close_positions": ({"scope", "observed_at"}, {"symbol", "request_identity", "observed_count", "dynamic_scope"}),
    "trade_adjust_position_margin": ({"request_identity", "adjustment", "amount"}, set()),
    "trade_set_auto_append_margin": ({"request_identity", "target"}, set()),
}


def prepare_mutation(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
    now_ms: int,
    allow_dual_cancel: bool = False,
) -> PreparedMutation:
    return _prepare_direct_execution(
        tool_name=tool_name,
        arguments=arguments,
        context=context,
        adapter=adapter,
        now_ms=now_ms,
        allow_dual_cancel=allow_dual_cancel,
    )[0]


def _prepare_direct_execution(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
    now_ms: int,
    allow_dual_cancel: bool = False,
    on_read_failure: Callable[[Exception], None] | None = None,
) -> tuple[PreparedMutation, TradeExecution, ResolvedWeexCredential]:
    spec = _DIRECT_PREPARE_SPECS.get(tool_name)
    if spec is None:
        raise PreparedMutationError("unknown direct mutation tool")
    _validate_direct_arguments(tool_name, arguments, allow_dual_cancel=allow_dual_cancel)
    direct_action, legacy_action, required_fields, preview_method = spec
    if tool_name == "trade_close_positions" and callable(
        getattr(adapter, "_preview_direct_close_positions", None)
    ):
        preview_method = "_preview_direct_close_positions"
    legacy_arguments = _legacy_prepare_arguments(
        tool_name=tool_name,
        arguments=arguments,
    )
    prepared = _prepare_execution(
        legacy_arguments,
        context=context,
        adapter=adapter,
        action=legacy_action,
        required_fields=required_fields,
        preview_method=preview_method,
        allow_empty_close_positions=(
            tool_name == "trade_close_positions"
            and arguments.get("scope") == "all"
        ),
        on_read_failure=on_read_failure,
    )
    if isinstance(prepared, dict):
        error_value = prepared.get("error")
        error: dict[str, Any] = error_value if isinstance(error_value, dict) else {}
        raise PreparedMutationError(
            str(error.get("code") or "prepare_failed")
        )
    execution, resolved, _binding = prepared
    fact_builder = getattr(adapter, "prepare_direct_facts", None)
    if not callable(fact_builder):
        raise PreparedMutationError("trade adapter does not provide prepare facts")
    details = fact_builder(
        tool_name=tool_name,
        arguments=dict(arguments),
        legacy_arguments=legacy_arguments,
        execution=execution,
        credential=resolved,
        context=context,
        observed_at=now_ms,
    )
    if not isinstance(details, dict):
        raise PreparedMutationError("trade adapter returned invalid prepare facts")
    policy = str(details.get("policy") or "")
    facts = details.get("precondition_facts")
    risk_facts = details.get("risk_facts")
    reconciliation = details.get("reconciliation_template")
    digest_input = details.get("precondition_digest_input", facts)
    if (
        not isinstance(facts, dict)
        or not isinstance(risk_facts, dict)
        or not isinstance(reconciliation, dict)
        or not isinstance(digest_input, dict)
    ):
        raise PreparedMutationError("trade adapter prepare facts are incomplete")
    _validate_direct_prepare_details(
        tool_name=tool_name,
        arguments=arguments,
        policy=policy,
        facts=facts,
        risk_facts=risk_facts,
    )
    if context.account_binding is None or context.credential_binding is None:
        raise PreparedMutationError("complete invocation context is required")
    precondition = Precondition(
        policy=policy,
        digest=canonical_object_digest(digest_input),
        observed_at=now_ms,
        expires_at=now_ms + _PREPARE_TTL_MS,
        facts=facts,
    )
    mutation = build_prepared_mutation(
        tool_name=tool_name,
        action=direct_action,
        market=str(arguments.get("market") or "").strip().lower(),
        trading_mode=str(arguments.get("trading_mode") or "").strip().lower(),
        canonical_arguments=dict(arguments),
        route_fingerprint=context.account_binding.route_fingerprint,
        credential_fingerprint=context.credential_binding.credential_fingerprint,
        precondition=precondition,
        risk_facts=risk_facts,
        reconciliation_template=reconciliation,
        binding_valid_until=context.credential_binding.valid_until,
        resolved_valid_until=resolved.valid_until,
        prepare_expires_at=now_ms + _PREPARE_TTL_MS,
    )
    return mutation, execution, resolved


def _execute_direct_mutation(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
    grant_consumer: GrantConsumer,
    now: Callable[[], int],
    allow_dual_cancel: bool = False,
    report_batch_preflight_error: bool = False,
) -> dict[str, Any]:
    prepared_state: dict[str, Any] = {}
    adapter_state: dict[str, Any] = {}
    preflight_error: dict[str, Any] | None = None

    def capture_issued(issued: Any) -> None:
        mutation = getattr(issued, "prepared_mutation", None)
        if isinstance(mutation, PreparedMutation):
            prepared_state["original_mutation"] = mutation

    def capture_read_failure(exc: Exception) -> None:
        nonlocal preflight_error
        preflight_error = _batch_cancel_read_error(exc)

    def final_prepare() -> PreparedMutation:
        now_ms = now()
        on_read_failure = (
            capture_read_failure if report_batch_preflight_error and tool_name == "trade_cancel_batch_orders" else None
        )
        try:
            mutation, execution, credential = _prepare_direct_execution(
                tool_name=tool_name,
                arguments=arguments,
                context=context,
                adapter=adapter,
                now_ms=now_ms,
                allow_dual_cancel=allow_dual_cancel,
                on_read_failure=on_read_failure,
            )
        except (WeexRestBusinessError, TimeoutError, URLError) as exc:
            if on_read_failure is not None:
                on_read_failure(exc)
            raise
        prepared_state["execution"] = execution
        prepared_state["credential"] = credential
        prepared_state["mutation"] = mutation
        return mutation

    def write(_mutation: PreparedMutation) -> dict[str, Any]:
        execution = prepared_state.get("execution")
        credential = prepared_state.get("credential")
        if not isinstance(execution, TradeExecution) or not isinstance(
            credential,
            ResolvedWeexCredential,
        ):
            return _direct_execution_outcome("unknown", True)
        confirm_method = _DIRECT_CONFIRM_METHODS[tool_name]
        direct_confirm = getattr(adapter, "_confirm_direct_mutation", None)
        if confirm_method == "confirm_mutation" and callable(direct_confirm):
            confirm = direct_confirm
        else:
            confirm = getattr(adapter, confirm_method)
        result = confirm(
            execution=execution,
            credential=credential,
            context=context,
        )
        if not isinstance(result, dict):
            return _direct_execution_outcome("unknown", True)
        adapter_outcome = _validated_direct_adapter_outcome(
            action=execution.action,
            execution=execution,
            result=result,
        )
        adapter_state["result"] = result
        adapter_state["outcome"] = adapter_outcome
        return _project_adapter_outcome(
            adapter_outcome,
            expected_action=execution.action,
        )

    outcome = execute_granted_mutation(
        tool_name=tool_name,
        arguments=arguments,
        invocation_context=context,
        grant_consumer=grant_consumer,
        final_prepare=final_prepare,
        write=write,
        now=now,
        on_load=capture_issued,
    )
    mutation = prepared_state.get("mutation") or prepared_state.get(
        "original_mutation"
    )
    reconciliation_template = (
        mutation.reconciliation_template
        if isinstance(mutation, PreparedMutation)
        else None
    )
    response = direct_tool_response(
        tool_name=tool_name,
        arguments=arguments,
        outcome=outcome,
        reconciliation_template=reconciliation_template,
        adapter_result=(
            adapter_state.get("result")
            if isinstance(adapter_state.get("result"), dict)
            else None
        ),
        adapter_outcome=(
            adapter_state.get("outcome")
            if isinstance(adapter_state.get("outcome"), dict)
            else None
        ),
    )
    # The read diagnostic must not override an unproven grant settlement.
    if preflight_error is not None and outcome == _direct_execution_outcome("not_sent", False):
        response["error"] = preflight_error
    return response


def _batch_cancel_read_error(failure: Exception) -> dict[str, Any] | None:
    category = "transport"
    if isinstance(failure, WeexRestBusinessError):
        if failure.code == "stale_precondition":
            return None
        code = failure.safe_details()["upstream_code"]
        if code == "invalid_response":
            category = "schema"
        elif re.fullmatch(r"http_[0-9]{3}", code) is None:
            category = "upstream_rejection"
    elif isinstance(failure, HTTPError):
        code = f"http_{failure.code}"
    elif isinstance(failure, TimeoutError) or (
        isinstance(failure, URLError) and isinstance(failure.reason, TimeoutError)
    ):
        code = "read_timeout"
    elif isinstance(failure, URLError):
        code = "read_transport_error"
    else:
        return None
    return {
        "code": code,
        "message": "The batch cancellation was not sent because the WEEX preflight read failed.",
        "category": category,
        "retryable": False,
    }


def _execute_pure_mutation(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
) -> dict[str, Any]:
    spec = _DIRECT_PREPARE_SPECS.get(tool_name)
    if spec is None:
        return error_response("unknown_tool", "Unknown tool.")
    submit = getattr(adapter, "_submit_pure_mutation", None)
    if not callable(submit):
        return error_response("adapter_not_configured", "Trade adapter cannot submit a standalone mutation.")
    action = spec[1]
    try:
        _validate_direct_arguments(tool_name, arguments, allow_dual_cancel=True)
        wire_arguments = _legacy_prepare_arguments(tool_name=tool_name, arguments=arguments)
        if tool_name == "trade_update_leverage" and not _has_explicit_leverage(wire_arguments):
            return error_response(
                "invalid_arguments", "Trade tools without preview require explicit leverage fields.",
            )
        credential = _resolve_adapter_credential(
            adapter,
            arguments=wire_arguments,
            action=action,
            context=context,
            require_account_details=False,
        )
    except SecretProviderError as exc:
        return error_response(exc.code, exc.safe_message())
    except TradeAdapterError as exc:
        return error_response(exc.code, "Trade adapter could not resolve the request credential.")
    except ValueError:
        return error_response("invalid_arguments", "Trade arguments do not match the upstream request.")
    credential_values = tuple(sorted(
        (credential.api_key, credential.api_secret, credential.api_passphrase),
        key=len,
        reverse=True,
    ))
    try:
        payload = submit(
            action=action,
            arguments=wire_arguments,
            credential=credential,
            context=context,
        )
    except SecretProviderError as exc:
        return error_response(exc.code, exc.safe_message())
    except TradeMutationError as exc:
        details: dict[str, Any] = {
            field: exc.details[field] for field in ("upstream_code", "http_status") if field in exc.details
        }
        cause = exc.__cause__
        if action in {"batch_order", "batch_cancel"} and isinstance(cause, WeexRestBusinessError):
            # An aggregate rejection can still contain per-item receipts.
            if isinstance(cause.payload, (dict, list)):
                details["upstream_result"] = ok_response(data=_safe_pure_trade_data(cause.payload, credential_values))["data"]
        details = _safe_pure_trade_data(details, credential_values)
        if exc.outcome_class == "unknown":
            return error_response(
                "write_outcome_unknown", "WEEX trade result is unknown; do not retry automatically.",
                details=details or None,
            )
        message = (
            "WEEX explicitly rejected the trade request."
            if exc.outcome_class == "definitive_rejection"
            else "The trade request was not sent."
        )
        return error_response(exc.code, message, details=details or None)
    except ValueError:
        return error_response("invalid_arguments", "Trade arguments do not match the upstream request.")
    except Exception:
        return error_response(
            "write_outcome_unknown", "WEEX trade result is unknown; do not retry automatically.",
        )
    return _pure_trade_response(
        action=action, arguments=arguments, payload=payload, credential_values=credential_values,
    )


def _pure_trade_response(
    *, action: str, arguments: dict[str, Any], payload: Any, credential_values: tuple[str, ...],
) -> dict[str, Any]:
    unknown = "WEEX trade result is unknown; do not retry automatically."
    if not isinstance(payload, (dict, list)) or payload == {}:
        return error_response("write_outcome_unknown", unknown)

    data = payload.get("data", payload) if isinstance(payload, dict) else payload
    if action == "order":
        order_id = data.get("orderId") if isinstance(data, dict) else None
        if not (
            (type(order_id) is int and order_id > 0)
            or (isinstance(order_id, str) and order_id != "0" and _CANONICAL_ORDER_ID_RE.fullmatch(order_id))
        ):
            return error_response("write_outcome_unknown", unknown)

    projected = ok_response(data=_safe_pure_trade_data(payload, credential_values))
    rows = data.get("orderList") if isinstance(data, dict) else data
    if isinstance(rows, list):
        empty_allowed = action == "cancel_scope" or (
            action == "close_positions" and arguments.get("scope") in {"symbol", "all"}
        )
        details = {"upstream_result": projected["data"]}
        if (not rows and not empty_allowed) or any(not isinstance(item, dict) or not item for item in rows):
            return error_response("write_outcome_unknown", unknown, details=details)
        if any(_pure_trade_item_failed(item) for item in rows):
            return error_response(
                "upstream_error", "WEEX reported a failed trade item; see the upstream results.",
                details=details,
            )
    return projected


def _pure_trade_item_failed(item: dict[str, Any]) -> bool:
    if item.get("success") is False:
        return True
    for name in ("errorCode", "code"):
        value = item.get(name)
        if type(value) in (str, int) and (code := str(value).strip()) and code not in SUCCESS_CODES:
            return True
    return False


_PURE_TRADE_ID_FIELDS = frozenset({"orderId", "successOrderId", "positionId", "isolatedPositionId", "algoId"})
_MAX_SAFE_JSON_INTEGER = 2**53 - 1


def _safe_pure_trade_data(value: Any, credential_values: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        for secret in credential_values:
            value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [_safe_pure_trade_data(item, credential_values) for item in value]
    if isinstance(value, dict):
        return {
            key: (
                str(item) if key in _PURE_TRADE_ID_FIELDS and type(item) is int and abs(item) > _MAX_SAFE_JSON_INTEGER
                else _safe_pure_trade_data(item, credential_values)
            )
            for key, item in value.items()
        }
    return value


def _validated_direct_adapter_outcome(
    *,
    action: str,
    execution: TradeExecution,
    result: dict[str, Any],
) -> dict[str, Any]:
    adapter_outcome = result.get("_outcome")
    if isinstance(adapter_outcome, dict):
        if (
            not {"class", "write_attempted", "action"}.issubset(adapter_outcome)
            or adapter_outcome.get("action") != action
        ):
            return mutation_outcome(
                outcome_class="unknown",
                write_attempted=True,
                action=action,
            )
    elif not isinstance(result.get("items"), list) and not _has_confirm_success_evidence(
        result
    ):
        return mutation_outcome(
            outcome_class="unknown",
            write_attempted=True,
            action=action,
        )
    return _confirmed_result_outcome(
        action=action,
        execution=execution,
        result=result,
        adapter_outcome=adapter_outcome,
    )


def _project_adapter_outcome(
    value: Any,
    *,
    expected_action: str,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        return _direct_execution_outcome("unknown", True)
    outcome_class = value.get("class")
    write_attempted = value.get("write_attempted")
    if (
        not isinstance(outcome_class, str)
        or outcome_class
        not in {"not_sent", "definitive_rejection", "accepted", "unknown", "partial"}
        or not isinstance(write_attempted, bool)
        or value.get("action") != expected_action
    ):
        return _direct_execution_outcome("unknown", True)
    return _direct_execution_outcome(outcome_class, write_attempted)


def _direct_execution_outcome(
    outcome_class: str,
    write_attempted: bool,
) -> dict[str, Any]:
    disposition = {
        "invocation_rejected": "unchanged",
        "not_sent": "not_sent_terminal",
        "definitive_rejection": "definitive_rejection",
        "accepted": "accepted",
        "unknown": "review_required",
        "partial": "review_required",
    }[outcome_class]
    return {
        "class": outcome_class,
        "write_attempted": write_attempted,
        "grant_disposition": disposition,
    }


def _validate_direct_arguments(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    allow_dual_cancel: bool = False,
) -> None:
    if not isinstance(arguments, dict):
        raise PreparedMutationError("direct mutation arguments must be an object")
    required = _DIRECT_REQUIRED_FIELDS[tool_name]
    allowed = required | _DIRECT_OPTIONAL_FIELDS[tool_name]
    if not required.issubset(arguments) or not set(arguments).issubset(allowed):
        raise PreparedMutationError("direct mutation arguments do not match the tool")

    if tool_name == "trade_place_order":
        allowed_markets = {"spot", "futures"}
        allowed_modes = {"live", "demo"}
    elif tool_name in {
        "trade_cancel_order",
        "trade_place_batch_orders",
        "trade_cancel_batch_orders",
        "trade_cancel_open_orders",
    }:
        allowed_markets = {"spot", "futures"}
        allowed_modes = {"live"}
    else:
        allowed_markets = {"futures"}
        allowed_modes = {"live"}
    market = _require_direct_enum(arguments, "market", allowed_markets)
    trading_mode = _require_direct_enum(arguments, "trading_mode", allowed_modes)
    if market == "spot" and trading_mode != "live":
        raise PreparedMutationError("Spot direct mutations only support live trading")

    for field in ("symbol", "client_order_id", "client_algo_id"):
        if field in arguments:
            _require_direct_string(arguments, field)
    for field in (
        "order_id",
        "position_id",
        "isolated_position_id",
    ):
        if field in arguments:
            _require_direct_pattern(arguments, field, _CANONICAL_ORDER_ID_RE)
    for field in (
        "quantity",
        "price",
        "tp_trigger_price",
        "sl_trigger_price",
        "leverage",
        "cross_leverage",
        "isolated_long_leverage",
        "isolated_short_leverage",
        "trigger_price",
        "preset_take_profit_price",
        "preset_stop_loss_price",
        "amount",
    ):
        if field in arguments:
            _require_direct_pattern(arguments, field, _POSITIVE_DECIMAL_RE)
    if "execute_price" in arguments:
        _require_direct_pattern(
            arguments,
            "execute_price",
            _NONNEGATIVE_DECIMAL_RE,
        )

    for field, values in (
        ("side", {"BUY", "SELL"}),
        ("position_side", {"LONG", "SHORT"}),
        ("margin_mode", {"CROSS", "ISOLATED"}),
        ("separated_type", {"COMBINED", "SEPARATED"}),
        ("order_kind", {"normal", "conditional"}),
        (
            "conditional_type",
            {"STOP", "TAKE_PROFIT", "STOP_MARKET", "TAKE_PROFIT_MARKET"},
        ),
        ("plan_type", {"TAKE_PROFIT", "STOP_LOSS"}),
        ("quantity_mode", {"exact", "full_position"}),
        ("trigger_price_type", {"MARK_PRICE", "CONTRACT_PRICE"}),
        ("tp_working_type", {"MARK_PRICE", "CONTRACT_PRICE"}),
        ("sl_working_type", {"MARK_PRICE", "CONTRACT_PRICE"}),
        ("adjustment", {"increase", "decrease"}),
    ):
        if field in arguments:
            _require_direct_enum(arguments, field, values)

    if tool_name == "trade_place_order":
        _validate_direct_order(arguments, market=market, nested=False)
    elif tool_name == "trade_cancel_order":
        if allow_dual_cancel:
            if "order_id" not in arguments and "client_order_id" not in arguments:
                raise PreparedMutationError("order_id or client_order_id is required")
        else:
            _require_exactly_one(arguments, "order_id", "client_order_id")
    elif tool_name == "trade_update_leverage":
        explicit = {
            "cross_leverage",
            "isolated_long_leverage",
            "isolated_short_leverage",
        }
        explicit_present = bool(explicit & set(arguments))
        cross = (
            arguments.get("margin_mode") == "CROSS"
            and "leverage" in arguments
            and "position_side" not in arguments
            and not explicit_present
        )
        isolated = (
            arguments.get("margin_mode") == "ISOLATED"
            and "position_side" in arguments
            and "leverage" in arguments
            and not explicit_present
        )
        explicit_mode = (
            explicit_present
            and "position_side" not in arguments
            and "leverage" not in arguments
        )
        if sum((cross, isolated, explicit_mode)) != 1:
            raise PreparedMutationError("leverage arguments do not match one variant")
    elif tool_name == "trade_place_batch_orders":
        orders = arguments.get("orders")
        maximum = 10 if market == "spot" else 5
        if not isinstance(orders, list) or not 1 <= len(orders) <= maximum:
            raise PreparedMutationError("orders do not match the batch contract")
        for order in orders:
            if not isinstance(order, dict):
                raise PreparedMutationError("batch order must be an object")
            _validate_direct_order(order, market=market, nested=True)
    elif tool_name == "trade_cancel_batch_orders":
        _require_exactly_one(arguments, "order_ids", "client_order_ids")
        field = "order_ids" if "order_ids" in arguments else "client_order_ids"
        values = arguments[field]
        if (
            not isinstance(values, list)
            or not 1 <= len(values) <= 10
            or not all(isinstance(value, str) for value in values)
            or len(values) != len(set(values))
        ):
            raise PreparedMutationError("batch cancellation identities are invalid")
        for value in values:
            candidate = {field[:-1]: value}
            if field == "order_ids":
                _require_direct_pattern(candidate, "order_id", _CANONICAL_ORDER_ID_RE)
            else:
                _require_direct_string(candidate, "client_order_id")
    elif tool_name == "trade_cancel_open_orders":
        scope = _require_direct_enum(arguments, "scope", {"symbol", "all"})
        order_kind = str(arguments["order_kind"])
        if market == "spot":
            valid = (
                order_kind == "normal"
                and scope == "symbol"
                and "symbol" in arguments
            )
        elif scope == "symbol":
            valid = "symbol" in arguments
        else:
            valid = "symbol" not in arguments
        if not valid:
            raise PreparedMutationError("open-order scope does not match one variant")
    elif tool_name == "trade_place_conditional_order":
        conditional_type = str(arguments["conditional_type"])
        has_price = "price" in arguments
        if has_price != (conditional_type in {"STOP", "TAKE_PROFIT"}):
            raise PreparedMutationError("conditional order price does not match its type")
        _require_companion(arguments, "tp_working_type", "preset_take_profit_price")
        _require_companion(arguments, "sl_working_type", "preset_stop_loss_price")
    elif tool_name == "trade_place_tp_sl":
        quantity_mode = str(arguments["quantity_mode"])
        if (quantity_mode == "exact") != ("quantity" in arguments):
            raise PreparedMutationError("TP/SL quantity does not match quantity_mode")
        if (
            quantity_mode == "full_position"
            and "execute_price" in arguments
            and arguments["execute_price"] != "0"
        ):
            raise PreparedMutationError("full-position TP/SL execute_price must be zero")
    elif tool_name == "trade_close_positions":
        scope = _require_direct_enum(
            arguments,
            "scope",
            {"position", "symbol", "all"},
        )
        valid = (
            scope == "position"
            and "position_id" in arguments
        ) or (
            scope == "symbol"
            and "symbol" in arguments
            and "position_id" not in arguments
        ) or (
            scope == "all"
            and "symbol" not in arguments
            and "position_id" not in arguments
        )
        if not valid:
            raise PreparedMutationError("position close scope does not match one variant")
    elif tool_name == "trade_set_auto_append_margin" and not isinstance(
        arguments["enabled"],
        bool,
    ):
        raise PreparedMutationError("enabled must be a boolean")


def _validate_direct_order(
    order: dict[str, Any],
    *,
    market: str,
    nested: bool,
) -> None:
    fields = {
        "symbol",
        "side",
        "position_side",
        "order_type",
        "quantity",
        "price",
        "time_in_force",
        "client_order_id",
        "tp_trigger_price",
        "sl_trigger_price",
        "tp_working_type",
        "sl_working_type",
    }
    required = {"symbol", "side", "order_type", "quantity", "client_order_id"}
    if market == "futures":
        required.add("position_side")
    if not required.issubset(order) or (
        nested and not set(order).issubset(fields)
    ):
        raise PreparedMutationError("batch order does not match the item contract")
    for field in ("symbol", "client_order_id"):
        _require_direct_string(order, field)
    _require_direct_enum(order, "side", {"BUY", "SELL"})
    order_type = _require_direct_enum(order, "order_type", {"MARKET", "LIMIT"})
    if "position_side" in order:
        _require_direct_enum(order, "position_side", {"LONG", "SHORT"})
    for field in (
        "quantity",
        "price",
        "tp_trigger_price",
        "sl_trigger_price",
    ):
        if field in order:
            _require_direct_pattern(order, field, _POSITIVE_DECIMAL_RE)
    for field in ("tp_working_type", "sl_working_type"):
        if field in order:
            _require_direct_enum(order, field, {"MARK_PRICE", "CONTRACT_PRICE"})
    if market == "spot" and any(
        field in order
        for field in (
            "position_side",
            "tp_trigger_price",
            "sl_trigger_price",
            "tp_working_type",
            "sl_working_type",
        )
    ):
        raise PreparedMutationError("Spot order contains futures-only fields")
    if order_type == "MARKET":
        if "price" in order or "time_in_force" in order:
            raise PreparedMutationError("market order contains limit-only fields")
    elif "price" not in order or "time_in_force" not in order:
        raise PreparedMutationError("limit order requires price and time_in_force")
    if "time_in_force" in order:
        _require_direct_enum(order, "time_in_force", {"GTC", "IOC", "FOK", "POST_ONLY"})
    _require_companion(order, "tp_working_type", "tp_trigger_price")
    _require_companion(order, "sl_working_type", "sl_trigger_price")


def _require_direct_string(arguments: dict[str, Any], field: str) -> str:
    value = arguments.get(field)
    if not isinstance(value, str) or not value:
        raise PreparedMutationError(f"{field} must be a non-empty string")
    return value


def _require_direct_enum(
    arguments: dict[str, Any],
    field: str,
    allowed: set[str],
) -> str:
    value = _require_direct_string(arguments, field)
    if value not in allowed:
        raise PreparedMutationError(f"{field} is not an allowed value")
    return value


def _require_direct_pattern(
    arguments: dict[str, Any],
    field: str,
    pattern: re.Pattern[str],
) -> str:
    value = _require_direct_string(arguments, field)
    if pattern.fullmatch(value) is None:
        raise PreparedMutationError(f"{field} is not canonical")
    return value


def _require_exactly_one(
    arguments: dict[str, Any],
    first: str,
    second: str,
) -> None:
    if (first in arguments) == (second in arguments):
        raise PreparedMutationError(f"exactly one of {first} and {second} is required")


def _require_companion(
    arguments: dict[str, Any],
    field: str,
    companion: str,
) -> None:
    if field in arguments and companion not in arguments:
        raise PreparedMutationError(f"{field} requires {companion}")


def _validate_direct_prepare_details(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    policy: str,
    facts: dict[str, Any],
    risk_facts: dict[str, Any],
) -> None:
    if policy not in DIRECT_PRECONDITION_POLICIES[tool_name]:
        raise PreparedMutationError("prepare policy does not match direct tool")
    pre_required, pre_optional = _PRECONDITION_FACT_FIELDS[tool_name]
    risk_required, risk_optional = _RISK_FACT_FIELDS[tool_name]
    if not pre_required.issubset(facts) or not set(facts).issubset(
        pre_required | pre_optional
    ):
        raise PreparedMutationError("precondition facts do not match direct tool")
    if not risk_required.issubset(risk_facts) or not set(risk_facts).issubset(
        risk_required | risk_optional
    ):
        raise PreparedMutationError("risk facts do not match direct tool")
    _validate_precondition_fact_values(tool_name=tool_name, facts=facts)
    _validate_risk_fact_values(tool_name=tool_name, risk_facts=risk_facts)
    _validate_prepare_fact_bindings(
        tool_name=tool_name,
        arguments=arguments,
        policy=policy,
        facts=facts,
        risk_facts=risk_facts,
    )


def _validate_precondition_fact_values(
    *,
    tool_name: str,
    facts: dict[str, Any],
) -> None:
    if "symbol" in facts:
        _require_direct_string(facts, "symbol")
    if "trading_mode" in facts:
        _require_direct_enum(facts, "trading_mode", {"live", "demo"})
    if "rules_version" in facts:
        _require_direct_string(facts, "rules_version")
    if "observed_at" in facts:
        _require_nonnegative_integer(facts["observed_at"], "observed_at")
    if "observed_count" in facts:
        _require_nonnegative_integer(facts["observed_count"], "observed_count")
    if "selector_digest" in facts:
        _require_direct_pattern(facts, "selector_digest", _CANONICAL_SHA256_RE)
    if "current_status" in facts:
        _require_direct_string(facts, "current_status")
    if "current_margin_mode" in facts:
        _require_direct_enum(
            facts,
            "current_margin_mode",
            {"CROSS", "ISOLATED"},
        )
    if "current_leverage" in facts:
        _validate_leverage_values(
            facts["current_leverage"],
            name="current_leverage",
        )
    if "request_identity" in facts:
        _validate_order_request_identity(
            facts["request_identity"],
            allow_client_id=tool_name == "trade_cancel_order",
            name="precondition request_identity",
        )
    if "items" in facts:
        _validate_batch_state_items(facts["items"], name="precondition items")
    if "position_snapshot" in facts:
        _validate_position_snapshot(facts["position_snapshot"])
    if "current_margin" in facts:
        _require_direct_pattern(
            facts,
            "current_margin",
            _NONNEGATIVE_DECIMAL_RE,
        )
    if "current_enabled" in facts and not isinstance(
        facts["current_enabled"],
        bool,
    ):
        raise PreparedMutationError("current_enabled must be a boolean")


def _validate_risk_fact_values(
    *,
    tool_name: str,
    risk_facts: dict[str, Any],
) -> None:
    if "market" in risk_facts:
        _require_direct_enum(risk_facts, "market", {"spot", "futures"})
    if "trading_mode" in risk_facts:
        _require_direct_enum(risk_facts, "trading_mode", {"live", "demo"})
    if "symbol" in risk_facts:
        _require_direct_string(risk_facts, "symbol")
    for field, values in (
        ("side", {"BUY", "SELL"}),
        ("position_side", {"LONG", "SHORT"}),
        ("order_type", {"MARKET", "LIMIT"}),
        ("scope", {"position", "symbol", "all"}),
        ("order_kind", {"normal", "conditional"}),
        ("plan_type", {"TAKE_PROFIT", "STOP_LOSS"}),
        ("quantity_mode", {"exact", "full_position"}),
        ("adjustment", {"increase", "decrease"}),
    ):
        if field in risk_facts:
            _require_direct_enum(risk_facts, field, values)
    for field in ("quantity", "price", "trigger_price", "amount"):
        if field in risk_facts:
            _require_direct_pattern(risk_facts, field, _POSITIVE_DECIMAL_RE)
    for field in ("observed_at", "observed_count"):
        if field in risk_facts:
            _require_nonnegative_integer(risk_facts[field], field)
    if "dynamic_scope" in risk_facts and not isinstance(
        risk_facts["dynamic_scope"],
        bool,
    ):
        raise PreparedMutationError("dynamic_scope must be a boolean")
    if "request_identity" in risk_facts:
        if tool_name in {
            "trade_close_positions",
            "trade_adjust_position_margin",
            "trade_set_auto_append_margin",
        }:
            _validate_position_request_identity(
                risk_facts["request_identity"],
                name="risk request_identity",
            )
        else:
            _validate_order_request_identity(
                risk_facts["request_identity"],
                allow_client_id=tool_name == "trade_cancel_order",
                name="risk request_identity",
            )
    if "target" in risk_facts:
        if tool_name == "trade_update_leverage":
            _validate_leverage_values(risk_facts["target"], name="risk target")
        elif tool_name == "trade_set_margin_mode":
            _validate_margin_mode_target(risk_facts["target"])
        elif tool_name == "trade_set_auto_append_margin":
            _validate_enabled_target(risk_facts["target"])
        else:
            raise PreparedMutationError("risk target is not allowed for tool")
    if "items" in risk_facts:
        _validate_batch_risk_items(risk_facts["items"])


def _validate_prepare_fact_bindings(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    policy: str,
    facts: dict[str, Any],
    risk_facts: dict[str, Any],
) -> None:
    if tool_name == "trade_place_order":
        _require_prepare_equal(
            facts["symbol"],
            _normalize_prepare_symbol(arguments["symbol"]),
            "place-order fact symbol",
        )
        _require_prepare_equal(
            facts["trading_mode"],
            arguments["trading_mode"],
            "place-order fact trading_mode",
        )
        expected_risk = _present_fields(
            arguments,
            (
                "market",
                "trading_mode",
                "symbol",
                "side",
                "position_side",
                "order_type",
                "quantity",
                "price",
            ),
        )
        _require_prepare_equal(
            risk_facts,
            expected_risk,
            "place-order risk facts",
        )
        return

    if tool_name == "trade_cancel_order":
        identity = _canonical_order_identity(arguments)
        _require_prepare_equal(
            facts["request_identity"],
            identity,
            "cancel-order precondition identity",
        )
        _require_prepare_equal(
            risk_facts["request_identity"],
            identity,
            "cancel-order risk identity",
        )
        return

    if tool_name == "trade_update_leverage":
        symbol = _normalize_prepare_symbol(arguments["symbol"])
        target = _present_fields(
            arguments,
            (
                "margin_mode",
                "position_side",
                "leverage",
                "cross_leverage",
                "isolated_long_leverage",
                "isolated_short_leverage",
            ),
        )
        _require_prepare_equal(facts["symbol"], symbol, "leverage fact symbol")
        _require_prepare_equal(
            risk_facts,
            {"symbol": symbol, "target": target},
            "leverage risk facts",
        )
        return

    if tool_name == "trade_set_margin_mode":
        symbol = _normalize_prepare_symbol(arguments["symbol"])
        target = _present_fields(arguments, ("margin_mode", "separated_type"))
        _require_prepare_equal(
            facts["symbol"],
            symbol,
            "margin-mode fact symbol",
        )
        _require_prepare_equal(
            risk_facts,
            {"symbol": symbol, "target": target},
            "margin-mode risk facts",
        )
        return

    if tool_name == "trade_place_batch_orders":
        expected_items = []
        for order in arguments["orders"]:
            expected_items.append(
                {
                    "request_identity": {
                        "client_order_id": order["client_order_id"]
                    },
                    **_present_fields(
                        order,
                        (
                            "symbol",
                            "side",
                            "position_side",
                            "order_type",
                            "quantity",
                            "price",
                        ),
                    ),
                }
            )
        _require_prepare_equal(
            facts["trading_mode"],
            arguments["trading_mode"],
            "batch-order fact trading_mode",
        )
        _require_prepare_equal(
            risk_facts,
            {
                "market": arguments["market"],
                "trading_mode": arguments["trading_mode"],
                "items": expected_items,
            },
            "batch-order risk facts",
        )
        return

    if tool_name == "trade_cancel_batch_orders":
        identities = _canonical_batch_identities(arguments)
        fact_identities = [item["request_identity"] for item in facts["items"]]
        _require_prepare_equal(
            fact_identities,
            identities,
            "batch-cancel precondition identities",
        )
        _require_prepare_equal(
            risk_facts,
            {"market": arguments["market"], "items": facts["items"]},
            "batch-cancel risk facts",
        )
        return

    if tool_name == "trade_cancel_open_orders":
        selector = _canonical_dynamic_selector(arguments)
        _require_prepare_equal(
            facts["selector_digest"],
            canonical_object_digest(selector),
            "cancel-open selector digest",
        )
        expected_risk = {
            "scope": arguments["scope"],
            "order_kind": arguments["order_kind"],
            "observed_count": facts["observed_count"],
            "observed_at": facts["observed_at"],
            "dynamic_scope": True,
            **(
                {"symbol": selector["symbol"]}
                if "symbol" in selector
                else {}
            ),
        }
        _require_prepare_equal(
            risk_facts,
            expected_risk,
            "cancel-open risk facts",
        )
        return

    if tool_name == "trade_place_conditional_order":
        _require_prepare_equal(
            facts["symbol"],
            _normalize_prepare_symbol(arguments["symbol"]),
            "conditional-order fact symbol",
        )
        expected_risk = _present_fields(
            arguments,
            (
                "symbol",
                "side",
                "position_side",
                "quantity",
                "trigger_price",
                "price",
            ),
        )
        _require_prepare_equal(
            risk_facts,
            expected_risk,
            "conditional-order risk facts",
        )
        return

    if tool_name in {"trade_cancel_conditional_order", "trade_modify_tp_sl"}:
        identity = {"order_id": arguments["order_id"]}
        _require_prepare_equal(
            facts["request_identity"],
            identity,
            "conditional precondition identity",
        )
        conditional_risk: dict[str, Any] = {"request_identity": identity}
        if tool_name == "trade_modify_tp_sl":
            conditional_risk["trigger_price"] = arguments["trigger_price"]
        _require_prepare_equal(
            risk_facts,
            conditional_risk,
            "conditional risk facts",
        )
        return

    if tool_name == "trade_place_tp_sl":
        snapshot = facts["position_snapshot"]
        _require_prepare_equal(
            snapshot["symbol"],
            _normalize_prepare_symbol(arguments["symbol"]),
            "TP/SL snapshot symbol",
        )
        _require_prepare_equal(
            snapshot["position_side"],
            arguments["position_side"],
            "TP/SL snapshot side",
        )
        expected_risk = _present_fields(
            arguments,
            (
                "symbol",
                "position_side",
                "trigger_price",
                "plan_type",
                "quantity_mode",
                "quantity",
            ),
        )
        _require_prepare_equal(
            risk_facts,
            expected_risk,
            "TP/SL risk facts",
        )
        return

    if tool_name == "trade_close_positions":
        _validate_close_prepare_bindings(
            arguments=arguments,
            policy=policy,
            facts=facts,
            risk_facts=risk_facts,
        )
        return

    if tool_name == "trade_adjust_position_margin":
        snapshot = facts["position_snapshot"]
        _require_prepare_equal(
            snapshot["position_id"],
            arguments["isolated_position_id"],
            "position-margin snapshot identity",
        )
        _require_prepare_equal(
            snapshot["observed_at"],
            facts["observed_at"],
            "position-margin snapshot observed_at",
        )
        if "margin" in snapshot:
            _require_prepare_equal(
                snapshot["margin"],
                facts["current_margin"],
                "position-margin current margin",
            )
        _require_prepare_equal(
            risk_facts,
            {
                "request_identity": {
                    "position_id": arguments["isolated_position_id"]
                },
                "adjustment": arguments["adjustment"],
                "amount": arguments["amount"],
            },
            "position-margin risk facts",
        )
        return

    if tool_name == "trade_set_auto_append_margin":
        snapshot = facts["position_snapshot"]
        _require_prepare_equal(
            snapshot["position_id"],
            arguments["position_id"],
            "auto-append snapshot identity",
        )
        _require_prepare_equal(
            snapshot["observed_at"],
            facts["observed_at"],
            "auto-append snapshot observed_at",
        )
        if "enabled" not in snapshot:
            raise PreparedMutationError("auto-append snapshot lacks enabled state")
        _require_prepare_equal(
            snapshot["enabled"],
            facts["current_enabled"],
            "auto-append current state",
        )
        _require_prepare_equal(
            risk_facts,
            {
                "request_identity": {"position_id": arguments["position_id"]},
                "target": {"enabled": arguments["enabled"]},
            },
            "auto-append risk facts",
        )
        return

    raise PreparedMutationError("prepare fact binding is not implemented for tool")


def _validate_close_prepare_bindings(
    *,
    arguments: dict[str, Any],
    policy: str,
    facts: dict[str, Any],
    risk_facts: dict[str, Any],
) -> None:
    scope = arguments["scope"]
    expected_policy = (
        "POSITION_SNAPSHOT" if scope == "position" else "DYNAMIC_EXECUTION_SET"
    )
    _require_prepare_equal(policy, expected_policy, "close-position policy")
    selector = {
        "market": "futures",
        "scope": scope,
        **(
            {"symbol": _normalize_prepare_symbol(arguments["symbol"])}
            if "symbol" in arguments
            else {}
        ),
    }
    _require_prepare_equal(
        facts["selector_digest"],
        canonical_object_digest(selector),
        "close-position selector digest",
    )
    if scope == "position":
        if "position_snapshot" not in facts or "observed_count" in facts:
            raise PreparedMutationError("exact close requires a position snapshot")
        snapshot = facts["position_snapshot"]
        _require_prepare_equal(
            snapshot["position_id"],
            arguments["position_id"],
            "close-position snapshot identity",
        )
        _require_prepare_equal(
            snapshot["observed_at"],
            facts["observed_at"],
            "close-position snapshot observed_at",
        )
        if "symbol" in arguments:
            _require_prepare_equal(
                snapshot["symbol"],
                selector["symbol"],
                "close-position snapshot symbol",
            )
        expected_risk = {
            "scope": "position",
            "observed_at": facts["observed_at"],
            "request_identity": {"position_id": arguments["position_id"]},
        }
    else:
        if "observed_count" not in facts or "position_snapshot" in facts:
            raise PreparedMutationError("dynamic close requires an observed count")
        expected_risk = {
            "scope": scope,
            "observed_at": facts["observed_at"],
            "observed_count": facts["observed_count"],
            "dynamic_scope": True,
            **(
                {"symbol": selector["symbol"]}
                if "symbol" in selector
                else {}
            ),
        }
    _require_prepare_equal(
        risk_facts,
        expected_risk,
        "close-position risk facts",
    )


def _validate_leverage_values(value: Any, *, name: str) -> dict[str, Any]:
    required: set[str] = set()
    allowed = {
        "margin_mode",
        "position_side",
        "leverage",
        "cross_leverage",
        "isolated_long_leverage",
        "isolated_short_leverage",
    }
    result = _require_closed_object(value, required=required, optional=allowed, name=name)
    leverage_fields = {
        "leverage",
        "cross_leverage",
        "isolated_long_leverage",
        "isolated_short_leverage",
    }
    if not leverage_fields.intersection(result):
        raise PreparedMutationError(f"{name} lacks leverage state")
    if "margin_mode" in result:
        _require_direct_enum(result, "margin_mode", {"CROSS", "ISOLATED"})
    if "position_side" in result:
        _require_direct_enum(result, "position_side", {"LONG", "SHORT"})
    for field in leverage_fields.intersection(result):
        _require_direct_pattern(result, field, _POSITIVE_DECIMAL_RE)
    return result


def _validate_margin_mode_target(value: Any) -> dict[str, Any]:
    result = _require_closed_object(
        value,
        required={"margin_mode"},
        optional={"separated_type"},
        name="margin-mode target",
    )
    _require_direct_enum(result, "margin_mode", {"CROSS", "ISOLATED"})
    if "separated_type" in result:
        _require_direct_enum(
            result,
            "separated_type",
            {"COMBINED", "SEPARATED"},
        )
    return result


def _validate_enabled_target(value: Any) -> dict[str, Any]:
    result = _require_closed_object(
        value,
        required={"enabled"},
        optional=set(),
        name="enabled target",
    )
    if not isinstance(result["enabled"], bool):
        raise PreparedMutationError("target enabled must be a boolean")
    return result


def _validate_order_request_identity(
    value: Any,
    *,
    allow_client_id: bool,
    name: str,
) -> dict[str, Any]:
    optional = {"client_order_id"} if allow_client_id else set()
    required: set[str] = set() if allow_client_id else {"order_id"}
    result = _require_closed_object(
        value,
        required=required,
        optional={"order_id", *optional},
        name=name,
    )
    if allow_client_id:
        _require_exactly_one(result, "order_id", "client_order_id")
    if "order_id" in result:
        _require_direct_pattern(result, "order_id", _CANONICAL_ORDER_ID_RE)
    if "client_order_id" in result:
        _require_direct_string(result, "client_order_id")
    return result


def _validate_position_request_identity(value: Any, *, name: str) -> dict[str, Any]:
    result = _require_closed_object(
        value,
        required={"position_id"},
        optional=set(),
        name=name,
    )
    _require_direct_pattern(result, "position_id", _CANONICAL_ORDER_ID_RE)
    return result


def _validate_position_snapshot(value: Any) -> dict[str, Any]:
    result = _require_closed_object(
        value,
        required={
            "position_id",
            "symbol",
            "position_side",
            "size",
            "observed_at",
        },
        optional={"margin", "margin_mode", "enabled"},
        name="position snapshot",
    )
    _require_direct_pattern(result, "position_id", _CANONICAL_ORDER_ID_RE)
    _require_direct_string(result, "symbol")
    _require_direct_enum(result, "position_side", {"LONG", "SHORT"})
    _require_direct_pattern(result, "size", _NONNEGATIVE_DECIMAL_RE)
    _require_nonnegative_integer(result["observed_at"], "snapshot observed_at")
    if "margin" in result:
        _require_direct_pattern(result, "margin", _NONNEGATIVE_DECIMAL_RE)
    if "margin_mode" in result:
        _require_direct_enum(result, "margin_mode", {"CROSS", "ISOLATED"})
    if "enabled" in result and not isinstance(result["enabled"], bool):
        raise PreparedMutationError("snapshot enabled must be a boolean")
    return result


def _validate_batch_state_items(value: Any, *, name: str) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise PreparedMutationError(f"{name} must be a non-empty array")
    result = []
    for item in value:
        validated = _require_closed_object(
            item,
            required={"request_identity", "status"},
            optional=set(),
            name=f"{name} item",
        )
        _validate_order_request_identity(
            validated["request_identity"],
            allow_client_id=True,
            name=f"{name} request_identity",
        )
        _require_direct_string(validated, "status")
        result.append(validated)
    return result


def _validate_batch_risk_items(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list) or not value:
        raise PreparedMutationError("risk items must be a non-empty array")
    allowed = {
        "request_identity",
        "symbol",
        "side",
        "position_side",
        "order_type",
        "quantity",
        "price",
        "status",
    }
    result = []
    for item in value:
        validated = _require_closed_object(
            item,
            required={"request_identity"},
            optional=allowed - {"request_identity"},
            name="risk item",
        )
        _validate_order_request_identity(
            validated["request_identity"],
            allow_client_id=True,
            name="risk item request_identity",
        )
        if "symbol" in validated:
            _require_direct_string(validated, "symbol")
        for field, values in (
            ("side", {"BUY", "SELL"}),
            ("position_side", {"LONG", "SHORT"}),
            ("order_type", {"MARKET", "LIMIT"}),
        ):
            if field in validated:
                _require_direct_enum(validated, field, values)
        for field in ("quantity", "price"):
            if field in validated:
                _require_direct_pattern(validated, field, _POSITIVE_DECIMAL_RE)
        if "status" in validated:
            _require_direct_string(validated, "status")
        result.append(validated)
    return result


def _require_closed_object(
    value: Any,
    *,
    required: set[str],
    optional: set[str],
    name: str,
) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise PreparedMutationError(f"{name} must be an object")
    if not required.issubset(value) or not set(value).issubset(required | optional):
        raise PreparedMutationError(f"{name} fields are invalid")
    return value


def _require_nonnegative_integer(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise PreparedMutationError(f"{name} must be a non-negative integer")
    return value


def _normalize_prepare_symbol(value: Any) -> str:
    normalized = (
        str(value or "")
        .strip()
        .upper()
        .replace("-", "")
        .replace("/", "")
        .replace(" ", "")
        .replace("_", "")
    )
    if not normalized or not normalized.isalnum():
        raise PreparedMutationError("prepared symbol is invalid")
    return normalized


def _present_fields(
    value: dict[str, Any],
    fields: tuple[str, ...],
) -> dict[str, Any]:
    return {
        field: value[field]
        for field in fields
        if field in value and value[field] is not None
    }


def _canonical_order_identity(arguments: dict[str, Any]) -> dict[str, Any]:
    if "order_id" in arguments:
        return {"order_id": arguments["order_id"]}
    return {"client_order_id": arguments["client_order_id"]}


def _canonical_batch_identities(arguments: dict[str, Any]) -> list[dict[str, Any]]:
    if "order_ids" in arguments:
        return [{"order_id": value} for value in arguments["order_ids"]]
    return [
        {"client_order_id": value} for value in arguments["client_order_ids"]
    ]


def _canonical_dynamic_selector(arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "market": arguments["market"],
        "scope": arguments["scope"],
        "order_kind": arguments["order_kind"],
        **(
            {"symbol": _normalize_prepare_symbol(arguments["symbol"])}
            if "symbol" in arguments
            else {}
        ),
    }


def _require_prepare_equal(actual: Any, expected: Any, name: str) -> None:
    if actual != expected:
        raise PreparedMutationError(f"{name} does not match canonical arguments")


def _legacy_prepare_arguments(
    *,
    tool_name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    legacy = dict(arguments)
    if tool_name == "trade_place_tp_sl":
        legacy["operation"] = "place"
        if legacy.get("quantity_mode") == "full_position":
            legacy.pop("quantity", None)
            legacy["acknowledge_full_position"] = True
    elif tool_name == "trade_modify_tp_sl":
        legacy["operation"] = "modify"
    elif tool_name == "trade_cancel_open_orders" and legacy.get("scope") == "all":
        legacy["acknowledge_all_symbols"] = True
    elif tool_name == "trade_close_positions" and legacy.get("scope") == "all":
        legacy["acknowledge_all_positions"] = True
    return legacy


def _confirmed_result_outcome(
    *,
    action: str,
    execution: TradeExecution,
    result: dict[str, Any],
    adapter_outcome: Any,
) -> dict[str, Any]:
    is_batch = action in {"batch_order", "batch_cancel"}
    if isinstance(adapter_outcome, dict):
        required = {"class", "write_attempted", "action"}
        if required <= set(adapter_outcome):
            if adapter_outcome.get("action") != action:
                return mutation_outcome(outcome_class="unknown", write_attempted=True, action=action)
            adapter_class = adapter_outcome.get("class")
            if (
                is_batch
                and adapter_class in {"accepted", "partial", "definitive_rejection"}
                and not isinstance(adapter_outcome.get("items"), list)
            ):
                return mutation_outcome(outcome_class="unknown", write_attempted=True, action=action)
            try:
                projected = mutation_outcome(
                    outcome_class=str(adapter_outcome["class"]),
                    write_attempted=adapter_outcome["write_attempted"],
                    action=action,
                    client_order_id=_safe_identity(adapter_outcome.get("client_order_id")),
                    operation_reference=_safe_identity(adapter_outcome.get("operation_reference")),
                    reconcile_identity=_safe_identity(adapter_outcome.get("reconcile_identity")),
                    items=adapter_outcome.get("items") if isinstance(adapter_outcome.get("items"), list) else None,
                )
                if is_batch and projected["class"] != "unknown" and "items" not in projected:
                    return mutation_outcome(outcome_class="unknown", write_attempted=True, action=action)
                return projected
            except ValueError:
                return mutation_outcome(outcome_class="unknown", write_attempted=True, action=action)
    items = result.get("items")
    if isinstance(items, list):
        item_outcomes = _confirmed_item_outcomes(action=action, items=items)
        if item_outcomes is None:
            return mutation_outcome(outcome_class="unknown", write_attempted=True, action=action)
        classes = {item["class"] for item in item_outcomes}
        if classes == {"accepted"}:
            outcome_class = "accepted"
        elif classes == {"definitive_rejection"}:
            outcome_class = "definitive_rejection"
        elif classes <= {"accepted", "definitive_rejection"}:
            outcome_class = "partial"
        else:
            outcome_class = "unknown"
        return mutation_outcome(
            outcome_class=outcome_class,
            write_attempted=True,
            action=action,
            items=item_outcomes,
        )
    if is_batch:
        return mutation_outcome(outcome_class="unknown", write_attempted=True, action=action)
    client_order_id = _safe_identity(result.get("client_order_id"))
    if client_order_id is None and action in {"order", "conditional_order"}:
        client_order_id = _safe_identity(
            (execution.summary.get("request_body") or {}).get("newClientOrderId")
            if isinstance(execution.summary.get("request_body"), dict)
            else None
        )
    operation_reference = _safe_identity(
        result.get("operation_reference")
        or result.get("exchange_order_id")
        or result.get("order_id")
        or result.get("position_id")
    )
    return mutation_outcome(
        outcome_class="accepted",
        write_attempted=True,
        action=action,
        client_order_id=client_order_id,
        operation_reference=operation_reference,
        reconcile_identity=_safe_identity(result.get("reconcile_identity")),
    )


def _confirmed_item_outcomes(*, action: str, items: list[Any]) -> list[dict[str, Any]] | None:
    if not items:
        return None
    outcomes: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        client_order_id = _safe_identity(item.get("client_order_id"))
        operation_reference = _safe_identity(
            item.get("operation_reference")
            or item.get("order_id")
            or item.get("position_id")
            or item.get("requested_order_id")
        )
        if client_order_id is None and operation_reference is None:
            return None
        if item.get("ok") is True:
            item_outcome = mutation_outcome(
                outcome_class="accepted",
                write_attempted=True,
                action=action,
                client_order_id=client_order_id,
                operation_reference=operation_reference,
            )
        elif item.get("ok") is False and isinstance(item.get("error"), dict):
            error_code = _safe_identity(item["error"].get("code"))
            if error_code is None:
                return None
            item_outcome = mutation_outcome(
                outcome_class="definitive_rejection",
                write_attempted=True,
                action=action,
                client_order_id=client_order_id,
                operation_reference=operation_reference,
            )
            item_outcome["error_code"] = error_code
        else:
            return None
        outcomes.append(item_outcome)
    return outcomes


def _safe_identity(value: Any) -> str | None:
    return safe_outcome_identity(value)


def _prepare_execution(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
    action: str,
    required_fields: tuple[str, ...],
    preview_method: str,
    allow_empty_close_positions: bool = False,
    on_read_failure: Callable[[Exception], None] | None = None,
) -> tuple[TradeExecution, ResolvedWeexCredential, CredentialBinding] | dict[str, Any]:
    credential = context.credential_binding
    if credential is None:
        return error_response(
            "credential_missing",
            "Authenticated invocation context has no credential binding.",
            audit=context.audit_dict(),
        )
    audit = context.audit_dict() | credential.safe_audit_dict()
    missing = [field for field in required_fields if _is_missing(arguments, field)]
    if action == "order":
        if str(arguments.get("market") or "").strip().lower() in {"futures", "contract"} and not arguments.get("position_side"):
            missing.append("position_side")
        if str(arguments.get("order_type") or "").strip().upper() == "LIMIT":
            missing.extend(field for field in ("price", "time_in_force") if not arguments.get(field))
    if (
        action == "update_leverage"
        and not _has_explicit_leverage(arguments)
        and str(arguments.get("margin_mode") or "").strip().lower() == "isolated"
        and not arguments.get("position_side")
    ):
        missing.append("position_side")
    if action == "batch_cancel" and not arguments.get("order_ids") and not arguments.get("client_order_ids"):
        missing.extend(("order_ids", "client_order_ids"))
    if action == "cancel_scope":
        scope = str(arguments.get("scope") or "").strip().lower()
        if scope == "symbol" and _is_missing(arguments, "symbol"):
            missing.append("symbol")
        if scope == "all" and arguments.get("acknowledge_all_symbols") is not True:
            missing.append("acknowledge_all_symbols")
    if action == "conditional_order" and str(arguments.get("conditional_type") or "").strip().upper() in {"STOP", "TAKE_PROFIT"} and _is_missing(arguments, "price"):
        missing.append("price")
    if action == "tp_sl":
        operation = str(arguments.get("operation") or "").strip().lower()
        if operation == "place":
            missing.extend(
                field
                for field in ("symbol", "client_algo_id", "plan_type", "position_side")
                if _is_missing(arguments, field)
            )
            if _is_missing(arguments, "quantity") and arguments.get("acknowledge_full_position") is not True:
                missing.append("quantity_or_acknowledge_full_position")
        elif operation == "modify" and _is_missing(arguments, "order_id"):
            missing.append("order_id")
    if action == "close_positions":
        scope = str(arguments.get("scope") or "").strip().lower()
        if scope == "position" and _is_missing(arguments, "position_id"):
            missing.append("position_id")
        if scope == "symbol" and _is_missing(arguments, "symbol"):
            missing.append("symbol")
        if scope == "all" and arguments.get("acknowledge_all_positions") is not True:
            missing.append("acknowledge_all_positions")
    if missing:
        return error_response(
            "missing_fields",
            "Trade request is missing required fields.",
            details={"fields": missing},
            audit=audit,
        )
    try:
        resolved = _resolve_adapter_credential(
            adapter,
            arguments=arguments,
            action=action,
            context=context,
        )
        preview_call = getattr(adapter, preview_method)
        preview_kwargs = {
            "arguments": arguments,
            "credential": resolved,
            "context": context,
        }
        if preview_method == "preview_mutation":
            preview_kwargs["action"] = action
        preview_result = preview_call(**preview_kwargs)
        summary = _validated_preview_summary(
            preview_result,
            action=action,
            arguments=arguments,
            allow_empty_close_positions=allow_empty_close_positions,
        )
        risk = _validated_preview_risk(preview_result)
        execution = TradeExecution(
            action=action,
            market=str(summary["market"]).strip().lower(),
            trading_mode=str(summary["trading_mode"]).strip().lower(),
            summary=summary,
            risk=risk,
            risk_signature=str(preview_result["risk_signature"]),
        )
        resolved = _validate_adapter_access(
            adapter,
            resolved=resolved,
            arguments=arguments,
            action=action,
            context=context,
        )
        return execution, resolved, credential
    except TradeAdapterError as exc:
        return error_response(exc.code, exc.message, audit=audit)
    except SecretProviderError as exc:
        return error_response(exc.code, exc.safe_message(), audit=audit)
    except WeexRestBusinessError as exc:
        if on_read_failure is not None:
            on_read_failure(exc)
        return error_response(
            "upstream_error",
            "WEEX trade API returned an error.",
            details=exc.safe_details(),
            audit=audit,
        )
    except ValueError as exc:
        return error_response("invalid_arguments", str(exc), audit=audit)
    except Exception as exc:
        if on_read_failure is not None and isinstance(exc, (TimeoutError, URLError)):
            on_read_failure(exc)
        return error_response(
            "upstream_error",
            "Trade adapter failed before returning a preview result.",
            details={"reason": exc.__class__.__name__},
            audit=audit,
        )


def _is_missing(arguments: dict[str, Any], field: str) -> bool:
    return field not in arguments or arguments[field] is None or arguments[field] == ""


def _has_explicit_leverage(arguments: dict[str, Any]) -> bool:
    return any(field in arguments for field in _EXPLICIT_LEVERAGE_FIELDS)


def _resolve_adapter_credential(
    adapter: TradeGuardAdapter,
    *,
    arguments: dict[str, Any],
    action: str,
    context: AuthenticatedInvocationContext,
    require_account_details: bool = True,
) -> ResolvedWeexCredential:
    resolver = getattr(adapter, "resolve_credential", None)
    if not callable(resolver):
        raise TradeAdapterError("adapter_not_configured", "Trade adapter must resolve request credentials.")
    try:
        resolved = resolver(
            context=context,
            required_capabilities=_required_trade_capabilities(
                action=action,
                arguments=arguments,
                require_account_details=require_account_details,
            ),
        )
    except (TradeAdapterError, SecretProviderError, ValueError):
        raise
    except Exception as exc:
        raise TradeAdapterError(
            "credential_resolution_failed",
            "Trade adapter failed to resolve the request credential.",
        ) from exc
    if not isinstance(resolved, ResolvedWeexCredential) or not resolved.fingerprint:
        raise TradeAdapterError("credential_resolution_failed", "Trade adapter returned an invalid resolved credential.")
    validate_resolved_credential(context, resolved)
    return resolved


def _required_trade_capabilities(
    *,
    action: str,
    arguments: dict[str, Any],
    require_account_details: bool = True,
) -> frozenset[str]:
    market = str(arguments.get("market") or "").strip().lower()
    if market == "contract":
        market = "futures"
    if market not in {"spot", "futures"}:
        raise ValueError("market must be spot or futures.")
    direct_action = _ACTION_CAPABILITIES.get(action)
    if action == "tp_sl":
        operation = str(arguments.get("operation") or "").strip().lower()
        direct_action = "modify_tp_sl" if operation == "modify" else "place_tp_sl"
    if direct_action is None:
        raise ValueError("Trade action has no Host capability mapping.")
    upstream = "spotTrading" if market == "spot" else "futuresTrading"
    capabilities = {f"trade.{market}.{direct_action}", upstream}
    if require_account_details and direct_action in _ACCOUNT_DETAILS_ACTIONS:
        capabilities.add("accountDetails")
    return frozenset(capabilities)


def _validate_adapter_access(
    adapter: TradeGuardAdapter,
    *,
    resolved: ResolvedWeexCredential,
    arguments: dict[str, Any],
    action: str,
    context: AuthenticatedInvocationContext,
) -> ResolvedWeexCredential:
    access_validator = getattr(adapter, "validate_trade_access", None)
    if callable(access_validator):
        resolved = access_validator(
            arguments=arguments,
            action=action,
            credential=resolved,
            context=context,
        )
        if not isinstance(resolved, ResolvedWeexCredential) or not resolved.fingerprint:
            raise TradeAdapterError("credential_resolution_failed", "Trade adapter returned an invalid verified credential.")
        validate_resolved_credential(context, resolved)
    return resolved


def _validated_preview_summary(
    preview_result: Any,
    *,
    action: str,
    arguments: dict[str, Any],
    allow_empty_close_positions: bool = False,
) -> dict[str, Any]:
    if not isinstance(preview_result, dict):
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter returned an invalid preview result.")
    risk_signature = preview_result.get("risk_signature")
    if not isinstance(risk_signature, str) or not risk_signature.strip():
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter preview did not contain a risk signature.")
    raw_summary = preview_result.get("summary")
    if not isinstance(raw_summary, dict):
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter preview did not contain a summary object.")
    summary = dict(raw_summary)
    expected_market = str(arguments.get("market") or "").strip().lower()
    expected_trading_mode = str(arguments.get("trading_mode") or "").strip().lower()
    if summary.get("action") != action:
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter preview action binding is invalid.")
    if str(summary.get("market") or "").strip().lower() != expected_market:
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter preview market binding is invalid.")
    if str(summary.get("trading_mode") or "").strip().lower() != expected_trading_mode:
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter preview trading mode binding is invalid.")
    if not isinstance(summary.get("endpoint"), str) or not summary["endpoint"].strip():
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter preview did not contain an execution endpoint.")
    query_actions = {"cancel_order", "cancel_scope", "conditional_cancel"}
    binding_field = "request_query" if action in query_actions else "request_body"
    binding = summary.get(binding_field)
    empty_binding_allowed = action == "cancel_scope" or (
        allow_empty_close_positions
        and action == "close_positions"
        and str(arguments.get("scope") or "").strip().lower() == "all"
    )
    if not isinstance(binding, dict) or (not binding and not empty_binding_allowed):
        raise WeexRestBusinessError(
            code="invalid_response",
            message=f"Trade adapter preview did not contain the execution {binding_field}.",
        )
    return summary


def _validated_preview_risk(preview_result: dict[str, Any]) -> dict[str, Any]:
    raw_risk = preview_result.get("risk")
    if not isinstance(raw_risk, dict) or not raw_risk:
        raise WeexRestBusinessError(code="invalid_response", message="Trade adapter preview did not contain a risk object.")
    return dict(raw_risk)


def _has_confirm_success_evidence(result: Any) -> bool:
    return isinstance(result, dict) and result.get("success") is True
