from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from ..adapters.rest_errors import WeexRestBusinessError
from ..adapters.trade_guard import (
    TradeAdapterError,
    TradeGuardAdapter,
    TradeMutationError,
    mutation_outcome,
    safe_outcome_identity,
)
from ..approval_token import ApprovalTokenCodec, ApprovalTokenError
from ..execution_authorization import (
    ExecutionAuthorizationError,
    ExecutionAuthorizer,
    GrantConsumer,
    VerifiedExecutionAuthorization,
)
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
_GENERIC_MUTATION_ACTIONS = {
    "batch_order",
    "batch_cancel",
    "cancel_scope",
    "conditional_order",
    "conditional_cancel",
    "tp_sl",
    "close_positions",
    "position_margin",
    "auto_append_margin",
}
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
# T7 migration fixture: retained internally until T9 removes approval-token runtime.
_CONFIRM_TOOL_ACTIONS = {
    "trade_confirm_order": "order",
    "trade_confirm_cancel_order": "cancel_order",
    "trade_confirm_leverage": "update_leverage",
    "trade_confirm_margin_mode": "change_margin_mode",
    **{f"trade_confirm_{action}": action for action in _GENERIC_MUTATION_ACTIONS},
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
) -> PreparedMutation:
    return _prepare_direct_execution(
        tool_name=tool_name,
        arguments=arguments,
        context=context,
        adapter=adapter,
        now_ms=now_ms,
    )[0]


def _prepare_direct_execution(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
    now_ms: int,
) -> tuple[PreparedMutation, TradeExecution, ResolvedWeexCredential]:
    spec = _DIRECT_PREPARE_SPECS.get(tool_name)
    if spec is None:
        raise PreparedMutationError("unknown direct mutation tool")
    _validate_direct_arguments(tool_name, arguments)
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
) -> dict[str, Any]:
    prepared_state: dict[str, Any] = {}
    adapter_state: dict[str, Any] = {}

    def capture_issued(issued: Any) -> None:
        mutation = getattr(issued, "prepared_mutation", None)
        if isinstance(mutation, PreparedMutation):
            prepared_state["original_mutation"] = mutation

    def final_prepare() -> PreparedMutation:
        mutation, execution, credential = _prepare_direct_execution(
            tool_name=tool_name,
            arguments=arguments,
            context=context,
            adapter=adapter,
            now_ms=now(),
        )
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
    return direct_tool_response(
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
        values = {"GTC", "IOC", "FOK"}
        if market == "futures":
            values.add("POST_ONLY")
        _require_direct_enum(order, "time_in_force", values)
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
    if tool_name == "trade_close_positions":
        if policy == "POSITION_SNAPSHOT" and (
            "position_snapshot" not in facts or "observed_count" in facts
        ):
            raise PreparedMutationError("exact close requires a position snapshot")
        if policy == "DYNAMIC_EXECUTION_SET" and (
            "observed_count" not in facts or "position_snapshot" in facts
        ):
            raise PreparedMutationError("dynamic close requires an observed count")
    if tool_name == "trade_place_order":
        if arguments.get("market") == "futures" and "position_side" not in risk_facts:
            raise PreparedMutationError("futures order risk lacks position_side")
        if arguments.get("order_type") == "LIMIT" and "price" not in risk_facts:
            raise PreparedMutationError("limit order risk lacks price")
    if tool_name == "trade_place_conditional_order":
        conditional_type = str(arguments.get("conditional_type") or "").upper()
        if conditional_type in {"STOP", "TAKE_PROFIT"} and "price" not in risk_facts:
            raise PreparedMutationError("conditional order risk lacks price")
    if tool_name == "trade_place_tp_sl":
        if arguments.get("quantity_mode") == "exact" and "quantity" not in risk_facts:
            raise PreparedMutationError("exact TP/SL risk lacks quantity")
        if arguments.get("quantity_mode") == "full_position" and "quantity" in risk_facts:
            raise PreparedMutationError("full-position TP/SL risk contains quantity")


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


def confirm_action_for_tool(name: str) -> str | None:
    return _CONFIRM_TOOL_ACTIONS.get(name)


def not_sent_outcome_for_confirm(
    name: str,
    arguments: dict[str, Any],
    *,
    include_items: bool,
    error_code: str | None = None,
) -> dict[str, Any] | None:
    action = confirm_action_for_tool(name)
    if action is None:
        return None
    return _confirm_outcome(
        action=action,
        arguments=arguments,
        outcome_class="not_sent",
        write_attempted=False,
        error_code=error_code,
        include_items=include_items,
    )


def preview_order(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
) -> dict[str, Any]:
    return _preview_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        action="order",
        required_fields=_ORDER_REQUIRED_FIELDS,
        preview_method="preview_order",
    )


def preview_cancel_order(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
) -> dict[str, Any]:
    if not arguments.get("order_id") and not arguments.get("client_order_id"):
        return _with_clarification(
            error_response(
                "missing_fields",
                "Trade cancel preview requires order_id or client_order_id.",
                details={"fields": ["order_id", "client_order_id"]},
                audit=context.audit_dict(),
            )
        )
    return _preview_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        action="cancel_order",
        required_fields=_CANCEL_REQUIRED_FIELDS,
        preview_method="preview_cancel_order",
    )


def preview_leverage(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
) -> dict[str, Any]:
    return _preview_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        action="update_leverage",
        required_fields=_leverage_required_fields(arguments),
        preview_method="preview_leverage",
    )


def preview_margin_mode(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
) -> dict[str, Any]:
    return _preview_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        action="change_margin_mode",
        required_fields=_MARGIN_MODE_REQUIRED_FIELDS,
        preview_method="preview_margin_mode",
    )


def confirm_order(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
    execution_authorizer: ExecutionAuthorizer,
) -> dict[str, Any]:
    result = _confirm_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        execution_authorizer=execution_authorizer,
        action="order",
        required_fields=_ORDER_REQUIRED_FIELDS,
        preview_method="preview_order",
        confirm_method="confirm_order",
    )
    return _ensure_prewrite_outcome(result, action="order", arguments=arguments)


def confirm_cancel_order(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
    execution_authorizer: ExecutionAuthorizer,
) -> dict[str, Any]:
    if not arguments.get("order_id") and not arguments.get("client_order_id"):
        result = error_response(
            "missing_fields",
            "Trade cancel confirmation requires order_id or client_order_id.",
            details={"fields": ["order_id", "client_order_id"]},
            audit=context.audit_dict(),
        )
        return _ensure_prewrite_outcome(result, action="cancel_order", arguments=arguments)
    result = _confirm_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        execution_authorizer=execution_authorizer,
        action="cancel_order",
        required_fields=_CANCEL_REQUIRED_FIELDS,
        preview_method="preview_cancel_order",
        confirm_method="confirm_cancel_order",
    )
    return _ensure_prewrite_outcome(result, action="cancel_order", arguments=arguments)


def confirm_leverage(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
    execution_authorizer: ExecutionAuthorizer,
) -> dict[str, Any]:
    result = _confirm_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        execution_authorizer=execution_authorizer,
        action="update_leverage",
        required_fields=_leverage_required_fields(arguments),
        preview_method="preview_leverage",
        confirm_method="confirm_leverage",
    )
    return _ensure_prewrite_outcome(result, action="update_leverage", arguments=arguments)


def confirm_margin_mode(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
    execution_authorizer: ExecutionAuthorizer,
) -> dict[str, Any]:
    result = _confirm_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        execution_authorizer=execution_authorizer,
        action="change_margin_mode",
        required_fields=_MARGIN_MODE_REQUIRED_FIELDS,
        preview_method="preview_margin_mode",
        confirm_method="confirm_margin_mode",
    )
    return _ensure_prewrite_outcome(result, action="change_margin_mode", arguments=arguments)


def preview_mutation(
    arguments: dict[str, Any],
    *,
    action: str,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
) -> dict[str, Any]:
    if action not in _GENERIC_MUTATION_ACTIONS:
        return error_response("invalid_arguments", "Unsupported trade mutation action.", audit=context.audit_dict())
    return _preview_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        action=action,
        required_fields=_GENERIC_MUTATION_REQUIRED_FIELDS[action],
        preview_method="preview_mutation",
    )


def confirm_mutation(
    arguments: dict[str, Any],
    *,
    action: str,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
    execution_authorizer: ExecutionAuthorizer,
) -> dict[str, Any]:
    if action not in _GENERIC_MUTATION_ACTIONS:
        result = error_response("invalid_arguments", "Unsupported trade mutation action.", audit=context.audit_dict())
        return _ensure_prewrite_outcome(result, action=action, arguments=arguments)
    result = _confirm_trade_action(
        arguments,
        context=context,
        trade_enabled=trade_enabled,
        approval_codec=approval_codec,
        adapter=adapter,
        execution_authorizer=execution_authorizer,
        action=action,
        required_fields=_GENERIC_MUTATION_REQUIRED_FIELDS[action],
        preview_method="preview_mutation",
        confirm_method="confirm_mutation",
    )
    return _ensure_prewrite_outcome(result, action=action, arguments=arguments)


def _preview_trade_action(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
    action: str,
    required_fields: tuple[str, ...],
    preview_method: str,
) -> dict[str, Any]:
    if not trade_enabled:
        return error_response("module_disabled", "Trade module is disabled.", audit=context.audit_dict())
    prepared = _prepare_execution(
        arguments,
        context=context,
        adapter=adapter,
        action=action,
        required_fields=required_fields,
        preview_method=preview_method,
    )
    if isinstance(prepared, dict):
        return _with_clarification(prepared)
    execution, resolved, credential = prepared
    try:
        token = approval_codec.issue(
            action=action,
            credential_fingerprint=resolved.fingerprint,
            summary=execution.summary,
            risk=execution.risk,
            risk_signature=execution.risk_signature,
        )
        claims = approval_codec.verify(token)
    except ApprovalTokenError as exc:
        return error_response(exc.code, exc.message, audit=context.audit_dict())
    return ok_response(
        request_id=context.correlation.request_id,
        preview_id=token,
        expires_at=claims["expires_at"],
        summary=execution.summary,
        risk=execution.risk,
        user_confirmation={
            "accepted": True,
            "reply_instruction": (
                "To accept the stated risks and continue, resubmit the complete original parameters, "
                "the preview_id, and confirmation.accepted=true."
            ),
        },
        audit=context.audit_dict() | credential.safe_audit_dict(),
    )


def _ensure_prewrite_outcome(
    result: dict[str, Any],
    *,
    action: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    if "outcome" in result:
        return result
    error = result.get("error")
    error_code = error.get("code") if isinstance(error, dict) else None
    enriched = dict(result)
    enriched["outcome"] = _confirm_outcome(
        action=action,
        arguments=arguments,
        outcome_class="not_sent",
        write_attempted=False,
        error_code=error_code if isinstance(error_code, str) else None,
        include_items=True,
    )
    return enriched


def _confirm_outcome(
    *,
    action: str,
    arguments: dict[str, Any],
    outcome_class: str,
    write_attempted: bool,
    error_code: str | None = None,
    include_items: bool,
) -> dict[str, Any]:
    items = (
        _batch_outcome_items(
            action=action,
            arguments=arguments,
            outcome_class=outcome_class,
            write_attempted=write_attempted,
            error_code=error_code,
        )
        if include_items
        else None
    )
    return mutation_outcome(
        outcome_class=outcome_class,
        write_attempted=write_attempted,
        action=action,
        items=items,
    )


def _batch_outcome_items(
    *,
    action: str,
    arguments: dict[str, Any],
    outcome_class: str,
    write_attempted: bool,
    error_code: str | None,
) -> list[dict[str, Any]] | None:
    identity_field: str
    identities: Any
    if action == "batch_order":
        orders = arguments.get("orders")
        if not isinstance(orders, list) or not orders or not all(isinstance(order, dict) for order in orders):
            return None
        identities = [order.get("client_order_id") for order in orders]
        identity_field = "client_order_id"
    elif action == "batch_cancel":
        order_ids = arguments.get("order_ids")
        client_order_ids = arguments.get("client_order_ids")
        if isinstance(order_ids, list) and order_ids and client_order_ids in (None, []):
            identities = order_ids
            identity_field = "operation_reference"
        elif isinstance(client_order_ids, list) and client_order_ids and order_ids in (None, []):
            identities = client_order_ids
            identity_field = "client_order_id"
        else:
            return None
    else:
        return None
    normalized = [_safe_identity(identity) for identity in identities]
    if any(identity is None for identity in normalized):
        return None
    concrete = [identity for identity in normalized if identity is not None]
    if len(set(concrete)) != len(concrete):
        return None
    items: list[dict[str, Any]] = []
    for identity in concrete:
        item: dict[str, Any] = {
            "class": outcome_class,
            "write_attempted": write_attempted,
            "action": action,
            identity_field: identity,
        }
        if error_code:
            item["error_code"] = error_code
        items.append(item)
    return items


def _confirm_trade_action(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    trade_enabled: bool,
    approval_codec: ApprovalTokenCodec,
    adapter: TradeGuardAdapter,
    execution_authorizer: ExecutionAuthorizer,
    action: str,
    required_fields: tuple[str, ...],
    preview_method: str,
    confirm_method: str,
) -> dict[str, Any]:
    if not trade_enabled:
        return error_response("module_disabled", "Trade module is disabled.", audit=context.audit_dict())
    has_confirmation = "confirmation" in arguments
    has_delegated_authorization = "delegated_authorization" in arguments
    if has_confirmation == has_delegated_authorization:
        return error_response(
            "invalid_arguments",
            "Trade confirmation requires exactly one of confirmation or delegated_authorization.",
            audit=context.audit_dict(),
        )
    preview_id = arguments.get("preview_id")
    legacy_approval_token = arguments.get("approval_token")
    if bool(preview_id) == bool(legacy_approval_token):
        return error_response(
            "invalid_arguments",
            "Trade confirmation requires exactly one of preview_id or approval_token.",
            audit=context.audit_dict(),
        )
    if has_confirmation:
        confirmation_error = _validate_confirmation(arguments.get("confirmation"))
        if confirmation_error is not None:
            return error_response("invalid_arguments", confirmation_error, audit=context.audit_dict())
    else:
        delegated_ref = arguments.get("delegated_authorization")
        if (
            not isinstance(delegated_ref, dict)
            or set(delegated_ref) != {"ref"}
            or not isinstance(delegated_ref.get("ref"), str)
            or not delegated_ref["ref"]
        ):
            return error_response(
                "invalid_arguments",
                "delegated_authorization must contain exactly one non-empty ref.",
                audit=context.audit_dict(),
            )
    try:
        claims = approval_codec.verify(preview_id or legacy_approval_token)
    except ApprovalTokenError as exc:
        return error_response(exc.code, exc.message, audit=context.audit_dict())

    authorization: VerifiedExecutionAuthorization | None = None
    if has_delegated_authorization:
        delegated_credential = _resolve_delegated_credential(
            arguments,
            action=action,
            context=context,
            adapter=adapter,
        )
        if isinstance(delegated_credential, dict):
            return delegated_credential
        resolved_for_authorization, credential_for_authorization = delegated_credential
        authorization_audit = context.audit_dict() | credential_for_authorization.safe_audit_dict()
        signed_execution = _execution_from_signed_claims(
            claims,
            action=action,
            credential_fingerprint=resolved_for_authorization.fingerprint,
            audit=authorization_audit,
        )
        if isinstance(signed_execution, dict):
            return signed_execution
        authorization_result = _authorize_delegated_execution(
            authorizer=execution_authorizer,
            context=context,
            credential_fingerprint=resolved_for_authorization.fingerprint,
            execution=signed_execution,
            delegated_ref=dict(arguments["delegated_authorization"]),
            audit=authorization_audit,
        )
        if isinstance(authorization_result, dict):
            return authorization_result
        authorization = authorization_result

    prepared = _prepare_execution(
        arguments,
        context=context,
        adapter=adapter,
        action=action,
        required_fields=required_fields,
        preview_method=preview_method,
    )
    if isinstance(prepared, dict):
        return prepared
    execution, resolved, credential = prepared
    audit = context.audit_dict() | credential.safe_audit_dict()
    if not _claims_match_execution(claims, execution=execution, credential_fingerprint=resolved.fingerprint):
        return error_response(
            "approval_mismatch",
            "Approval token does not match the confirmed trade request.",
            audit=audit,
        )
    if authorization is not None:
        audit.update(authorization.safe_audit_dict())
    try:
        result = getattr(adapter, confirm_method)(
            execution=execution,
            credential=resolved,
            context=context,
        )
    except TradeMutationError as exc:
        outcome = exc.outcome(action=action)
        if action in {"batch_order", "batch_cancel"} and "items" not in outcome:
            outcome = _confirm_outcome(
                action=action,
                arguments=arguments,
                outcome_class=outcome["class"],
                write_attempted=outcome["write_attempted"],
                error_code=_safe_identity(exc.details.get("upstream_code") or exc.code),
                include_items=True,
            )
        return error_response(
            exc.code,
            exc.message,
            details=exc.details or None,
            audit=audit,
            outcome=outcome,
        )
    except SecretProviderError as exc:
        return error_response(
            exc.code,
            exc.safe_message(),
            audit=audit,
            outcome=_confirm_outcome(
                action=action,
                arguments=arguments,
                outcome_class="unknown",
                write_attempted=True,
                error_code=exc.code,
                include_items=True,
            ),
        )
    except WeexRestBusinessError as exc:
        return error_response(
            "upstream_error",
            "WEEX trade API returned an error.",
            details=exc.safe_details(),
            audit=audit,
            outcome=_confirm_outcome(
                action=action,
                arguments=arguments,
                outcome_class="unknown",
                write_attempted=True,
                error_code=exc.safe_details().get("upstream_code"),
                include_items=True,
            ),
        )
    except ValueError as exc:
        return error_response(
            "upstream_error",
            "Trade adapter failed after the mutation result became uncertain.",
            details={"reason": exc.__class__.__name__},
            audit=audit,
            outcome=_confirm_outcome(
                action=action,
                arguments=arguments,
                outcome_class="unknown",
                write_attempted=True,
                error_code="upstream_error",
                include_items=True,
            ),
        )
    except Exception as exc:
        return error_response(
            "upstream_error",
            "Trade adapter failed after the mutation result became uncertain.",
            details={"reason": exc.__class__.__name__},
            audit=audit,
            outcome=_confirm_outcome(
                action=action,
                arguments=arguments,
                outcome_class="unknown",
                write_attempted=True,
                error_code="upstream_error",
                include_items=True,
            ),
        )
    if not _has_confirm_success_evidence(result):
        return error_response(
            "upstream_error",
            "WEEX did not provide explicit trade success evidence.",
            audit=audit,
            outcome=_confirm_outcome(
                action=action,
                arguments=arguments,
                outcome_class="unknown",
                write_attempted=True,
                error_code="upstream_error",
                include_items=True,
            ),
        )
    public_result = dict(result)
    adapter_outcome = public_result.pop("_outcome", None)
    outcome = _confirmed_result_outcome(action=action, execution=execution, result=public_result, adapter_outcome=adapter_outcome)
    return ok_response(result=public_result, audit=audit, outcome=outcome)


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


def _resolve_delegated_credential(
    arguments: dict[str, Any],
    *,
    action: str,
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
) -> tuple[ResolvedWeexCredential, CredentialBinding] | dict[str, Any]:
    credential = context.credential_binding
    if credential is None:
        return error_response(
            "credential_missing",
            "Authenticated invocation context has no credential binding.",
            audit=context.audit_dict(),
        )
    audit = context.audit_dict() | credential.safe_audit_dict()
    try:
        resolved = _resolve_adapter_credential(
            adapter,
            arguments=arguments,
            action=action,
            context=context,
        )
    except TradeAdapterError as exc:
        return error_response(exc.code, exc.message, audit=audit)
    except SecretProviderError as exc:
        return error_response(exc.code, exc.safe_message(), audit=audit)
    except ValueError as exc:
        return error_response("invalid_arguments", str(exc), audit=audit)
    except Exception as exc:
        return error_response(
            "credential_resolution_failed",
            "Trade adapter failed to resolve the request credential.",
            details={"reason": exc.__class__.__name__},
            audit=audit,
        )
    return resolved, credential


def _execution_from_signed_claims(
    claims: dict[str, Any],
    *,
    action: str,
    credential_fingerprint: str,
    audit: dict[str, Any],
) -> TradeExecution | dict[str, Any]:
    if claims.get("action") != action or claims.get("credential_fingerprint") != credential_fingerprint:
        return error_response(
            "approval_mismatch",
            "Approval token does not match the confirmed trade request.",
            audit=audit,
        )
    summary = claims.get("summary")
    risk = claims.get("risk")
    risk_signature = claims.get("risk_signature")
    if (
        not isinstance(summary, dict)
        or summary.get("action") != action
        or not isinstance(summary.get("market"), str)
        or not summary["market"].strip()
        or not isinstance(summary.get("trading_mode"), str)
        or not summary["trading_mode"].strip()
        or not isinstance(summary.get("endpoint"), str)
        or not summary["endpoint"].strip()
        or not isinstance(risk, dict)
        or not risk
        or not isinstance(risk_signature, str)
        or not risk_signature.strip()
    ):
        return error_response(
            "approval_token_invalid",
            "Approval token is invalid.",
            audit=audit,
        )
    binding_field = "request_query" if action in {"cancel_order", "cancel_scope", "conditional_cancel"} else "request_body"
    binding = summary.get(binding_field)
    if not isinstance(binding, dict) or (not binding and action != "cancel_scope"):
        return error_response(
            "approval_token_invalid",
            "Approval token is invalid.",
            audit=audit,
        )
    return TradeExecution(
        action=action,
        market=summary["market"].strip().lower(),
        trading_mode=summary["trading_mode"].strip().lower(),
        summary=dict(summary),
        risk=dict(risk),
        risk_signature=risk_signature,
    )


def _authorize_delegated_execution(
    *,
    authorizer: ExecutionAuthorizer,
    context: AuthenticatedInvocationContext,
    credential_fingerprint: str,
    execution: TradeExecution,
    delegated_ref: dict[str, Any],
    audit: dict[str, Any],
) -> VerifiedExecutionAuthorization | dict[str, Any]:
    try:
        result = authorizer.authorize(
            context=context,
            credential_fingerprint=credential_fingerprint,
            execution=execution,
            delegated_ref=delegated_ref,
        )
    except ExecutionAuthorizationError as exc:
        return error_response(exc.code, exc.safe_message(), audit=audit)
    except Exception as exc:
        return error_response(
            "execution_authorization_failed",
            "Delegated execution authorization failed.",
            details={"reason": exc.__class__.__name__},
            audit=audit,
        )
    if not isinstance(result, VerifiedExecutionAuthorization):
        return error_response(
            "execution_authorization_invalid",
            "Delegated execution authorizer returned an invalid result.",
            audit=audit,
        )
    return result


def _prepare_execution(
    arguments: dict[str, Any],
    *,
    context: AuthenticatedInvocationContext,
    adapter: TradeGuardAdapter,
    action: str,
    required_fields: tuple[str, ...],
    preview_method: str,
    allow_empty_close_positions: bool = False,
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
        return error_response(
            "upstream_error",
            "WEEX trade API returned an error.",
            details=exc.safe_details(),
            audit=audit,
        )
    except ValueError as exc:
        return error_response("invalid_arguments", str(exc), audit=audit)
    except Exception as exc:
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


def _leverage_required_fields(arguments: dict[str, Any]) -> tuple[str, ...]:
    if _has_explicit_leverage(arguments):
        return _LEVERAGE_BASE_REQUIRED_FIELDS
    return (*_LEVERAGE_BASE_REQUIRED_FIELDS, "margin_mode", "leverage")


def _with_clarification(result: dict[str, Any]) -> dict[str, Any]:
    error = result.get("error")
    if not isinstance(error, dict) or error.get("code") != "missing_fields":
        return result
    details = error.get("details")
    fields = details.get("fields") if isinstance(details, dict) else None
    if not isinstance(fields, list) or not fields:
        return result
    result["clarification_required"] = True
    field_list = ", ".join(str(field) for field in fields)
    result["clarification_prompt"] = f"Please provide the following missing fields: {field_list}."
    return result


def _claims_match_execution(
    claims: dict[str, Any],
    *,
    execution: TradeExecution,
    credential_fingerprint: str,
) -> bool:
    return (
        claims.get("action") == execution.action
        and claims.get("credential_fingerprint") == credential_fingerprint
        and claims.get("summary") == execution.summary
        and claims.get("risk") == execution.risk
        and claims.get("risk_signature") == execution.risk_signature
    )


def _validate_confirmation(raw: Any) -> str | None:
    if not isinstance(raw, dict):
        return "confirmation must be an object."
    if raw.get("accepted") is not True:
        return "confirmation.accepted must be true."
    return None


def _resolve_adapter_credential(
    adapter: TradeGuardAdapter,
    *,
    arguments: dict[str, Any],
    action: str,
    context: AuthenticatedInvocationContext,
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
    if direct_action in _ACCOUNT_DETAILS_ACTIONS:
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
