from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from .adapters.account import AccountAdapter, _normalize_demo_symbol_for_display
from .adapters.market import FUTURES_STANDARD_DEMO_ORIGINS
from .invocation_context import AuthenticatedInvocationContext
from .tools.account import (
    get_conditional_orders,
    get_orders,
    get_position,
    get_positions,
    get_symbol_config,
)
from .tools.trade import (
    _validate_direct_arguments,
    _validate_direct_prepare_details,
)
from .tools.wallet import (
    _WALLET_ACTION,
    _WALLET_TOOL,
    _validate_wallet_arguments,
    _wallet_reconciliation_template,
    _wallet_risk_facts,
)
from .trade_execution import (
    Precondition,
    PreparedMutation,
    PreparedMutationError,
    canonical_payload_bytes,
    verify_prepared_mutation,
)

_EVIDENCE_DOMAIN = b"weex-mcp/reconciliation-evidence/v1\0"
_PREPARED_FIELDS = frozenset(
    {
        "contract_version",
        "tool_name",
        "action",
        "market",
        "trading_mode",
        "canonical_arguments",
        "canonical_arguments_digest",
        "risk_facts_digest",
        "route_fingerprint",
        "credential_fingerprint",
        "precondition",
        "risk_facts",
        "reconciliation_template",
        "expires_at",
        "execution_binding_digest",
        "prepared_artifact_digest",
    }
)
_PRECONDITION_FIELDS = frozenset(
    {"policy", "digest", "observed_at", "expires_at", "facts"}
)
_ACTIONS = {
    "trade_place_order": "place_order",
    "trade_cancel_order": "cancel_order",
    "trade_update_leverage": "update_leverage",
    "trade_set_margin_mode": "set_margin_mode",
    "trade_place_batch_orders": "place_batch_orders",
    "trade_cancel_batch_orders": "cancel_batch_orders",
    "trade_cancel_open_orders": "cancel_open_orders",
    "trade_place_conditional_order": "place_conditional_order",
    "trade_cancel_conditional_order": "cancel_conditional_order",
    "trade_place_tp_sl": "place_tp_sl",
    "trade_modify_tp_sl": "modify_tp_sl",
    "trade_close_positions": "close_positions",
    "trade_adjust_position_margin": "adjust_position_margin",
    "trade_set_auto_append_margin": "set_auto_append_margin",
    _WALLET_TOOL: _WALLET_ACTION,
}
_RESULT_STATUSES = frozenset(
    {"RESOLVED_ACCEPTED", "UNRESOLVED", "MANUAL_REVIEW_REQUIRED"}
)
_QUERY_ERRORS = frozenset(
    {
        "read_failed",
        "invalid_response",
        "identity_not_found",
        "identity_ambiguous",
        "search_incomplete",
        "state_mismatch",
    }
)
_MANUAL_REASONS = frozenset(
    {
        "dynamic_execution_set",
        "concurrent_delta_causality",
        "missing_unique_operation_identity",
        "partial_unknown_items",
        "post_send_state_ambiguous",
    }
)
_SAFE_STATUS_VALUES = frozenset(
    {
        "ACTIVE",
        "CANCELED",
        "CANCELING",
        "CANCELLED",
        "CLOSED",
        "COMPLETED",
        "EXPIRED",
        "FAIL",
        "FAILED",
        "FILLED",
        "FINISHED",
        "NEW",
        "OPEN",
        "PARTIALLY_FILLED",
        "PENDING",
        "PENDING_CANCEL",
        "REJECTED",
        "TRIGGERED",
        "UNTRIGGERED",
    }
)
_NEGATIVE_ACCEPTANCE_STATUSES = frozenset({"REJECTED", "FAIL", "FAILED"})
_ORDER_PLACEMENTS = frozenset({"trade_place_order", "trade_place_batch_orders"})
_ALGO_PLACEMENTS = frozenset({"trade_place_conditional_order", "trade_place_tp_sl"})
_ORDER_ACTIONS_REQUIRING_STATUS = frozenset(
    {
        "trade_place_order",
        "trade_place_batch_orders",
        "trade_place_conditional_order",
        "trade_place_tp_sl",
        "trade_modify_tp_sl",
    }
)
_OBSERVATION_FIELDS = frozenset(
    {
        "market",
        "trading_mode",
        "symbol",
        "order_id",
        "client_order_id",
        "client_algo_id",
        "position_id",
        "scope",
        "order_kind",
        "status",
        "margin_mode",
        "position_side",
        "plan_type",
        "quantity_mode",
        "enabled",
        "amount",
        "trigger_price",
        "target",
    }
)
_TARGET_FIELDS = frozenset(
    {
        "margin_mode",
        "separated_type",
        "position_side",
        "leverage",
        "cross_leverage",
        "isolated_long_leverage",
        "isolated_short_leverage",
        "enabled",
    }
)
_IDENTITY_FIELDS = frozenset(
    {
        "client_order_id",
        "order_id",
        "client_algo_id",
        "position_id",
        "symbol",
        "scope",
        "order_kind",
    }
)


@dataclass(frozen=True)
class ReconciliationResult:
    tool_name: str
    prepared_artifact_digest: str
    status: str
    result: str | None
    observed_at: int
    evidence: dict[str, Any]
    evidence_digest: str

    def __post_init__(self) -> None:
        if self.tool_name not in _ACTIONS:
            raise ValueError("reconciliation tool_name is invalid")
        _require_sha256("prepared_artifact_digest", self.prepared_artifact_digest)
        if self.status not in _RESULT_STATUSES:
            raise ValueError("reconciliation status is invalid")
        expected_result = "ACCEPTED" if self.status == "RESOLVED_ACCEPTED" else None
        if self.result != expected_result:
            raise ValueError("reconciliation result does not match status")
        _require_timestamp("observed_at", self.observed_at)
        evidence = _copy_object(self.evidence, name="evidence")
        _validate_evidence(evidence, wallet=self.tool_name == _WALLET_TOOL)
        evidence_kind = evidence["kind"]
        if (self.status == "MANUAL_REVIEW_REQUIRED") != (
            evidence_kind == "manual"
        ):
            raise ValueError("manual reconciliation status and evidence disagree")
        if evidence_kind == "per_item" and self.status != "UNRESOLVED":
            raise ValueError("per-item reconciliation must remain unresolved")
        if self.status == "RESOLVED_ACCEPTED" and (
            evidence_kind != "query"
            or evidence["completeness"] not in {"deterministic", "state_based"}
            or evidence["matched"] is not True
            or evidence["search_complete"] is not True
            or evidence["error_code"] is not None
        ):
            raise ValueError("resolved reconciliation lacks conclusive query evidence")
        object.__setattr__(self, "evidence", evidence)
        _require_sha256("evidence_digest", self.evidence_digest)
        expected_digest = _evidence_digest(
            tool_name=self.tool_name,
            prepared_artifact_digest=self.prepared_artifact_digest,
            status=self.status,
            result=self.result,
            observed_at=self.observed_at,
            evidence=evidence,
        )
        if self.evidence_digest != expected_digest:
            raise ValueError("reconciliation evidence digest mismatch")

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool_name": self.tool_name,
            "prepared_artifact_digest": self.prepared_artifact_digest,
            "status": self.status,
            "result": self.result,
            "observed_at": self.observed_at,
            "evidence": deepcopy(self.evidence),
            "evidence_digest": self.evidence_digest,
        }


def reconcile_prepared_mutation(
    *,
    prepared_mutation: PreparedMutation | Mapping[str, Any],
    invocation_context: AuthenticatedInvocationContext,
    now_ms: int,
    account_adapter: AccountAdapter,
) -> ReconciliationResult:
    prepared = _coerce_prepared_mutation(prepared_mutation)
    _verify_reconciliation_binding(
        prepared=prepared,
        invocation_context=invocation_context,
        now_ms=now_ms,
    )
    expected_template = _expected_reconciliation_template(prepared)
    if prepared.reconciliation_template != expected_template:
        raise PreparedMutationError(
            "prepared reconciliation template does not match the mutation"
        )

    strategy = expected_template["strategy"]
    if strategy == "manual_review":
        evidence = {
            "kind": "manual",
            "reason": expected_template["reason"],
            "selector": deepcopy(expected_template["selector"]),
            "identity": deepcopy(expected_template["identity"]),
            "completeness": "unprovable",
        }
        return _build_result(
            prepared=prepared,
            status="MANUAL_REVIEW_REQUIRED",
            observed_at=now_ms,
            evidence=evidence,
        )

    if strategy == "per_item":
        items = [
            {
                "index": item["index"],
                "identity": deepcopy(item["identity"]),
                "query": _query_evidence(
                    prepared=prepared,
                    query=item["reconciliation"],
                    invocation_context=invocation_context,
                    account_adapter=account_adapter,
                    now_ms=now_ms,
                    item_index=item["index"],
                ),
            }
            for item in expected_template["items"]
        ]
        return _build_result(
            prepared=prepared,
            status="UNRESOLVED",
            observed_at=now_ms,
            evidence={
                "kind": "per_item",
                "completeness": "partial",
                "items": items,
            },
        )

    evidence = _query_evidence(
        prepared=prepared,
        query=expected_template,
        invocation_context=invocation_context,
        account_adapter=account_adapter,
        now_ms=now_ms,
    )
    resolved = (
        expected_template["completeness"] in {"deterministic", "state_based"}
        and evidence["matched"] is True
        and evidence["search_complete"] is True
        and evidence["error_code"] is None
    )
    return _build_result(
        prepared=prepared,
        status="RESOLVED_ACCEPTED" if resolved else "UNRESOLVED",
        observed_at=now_ms,
        evidence=evidence,
    )


def _coerce_prepared_mutation(
    value: PreparedMutation | Mapping[str, Any],
) -> PreparedMutation:
    if isinstance(value, PreparedMutation):
        prepared = value
    elif isinstance(value, Mapping):
        _require_exact_keys("prepared mutation", value, _PREPARED_FIELDS)
        precondition_value = value["precondition"]
        if not isinstance(precondition_value, Mapping):
            raise PreparedMutationError("prepared precondition must be an object")
        _require_exact_keys(
            "prepared precondition",
            precondition_value,
            _PRECONDITION_FIELDS,
        )
        try:
            precondition = Precondition(
                policy=precondition_value["policy"],
                digest=precondition_value["digest"],
                observed_at=precondition_value["observed_at"],
                expires_at=precondition_value["expires_at"],
                facts=_copy_object(
                    precondition_value["facts"],
                    name="precondition facts",
                ),
            )
            prepared = PreparedMutation(
                contract_version=value["contract_version"],
                tool_name=value["tool_name"],
                action=value["action"],
                market=value["market"],
                trading_mode=value["trading_mode"],
                canonical_arguments=_copy_object(
                    value["canonical_arguments"],
                    name="canonical arguments",
                ),
                canonical_arguments_digest=value["canonical_arguments_digest"],
                risk_facts_digest=value["risk_facts_digest"],
                route_fingerprint=value["route_fingerprint"],
                credential_fingerprint=value["credential_fingerprint"],
                precondition=precondition,
                risk_facts=_copy_object(value["risk_facts"], name="risk facts"),
                reconciliation_template=_copy_object(
                    value["reconciliation_template"],
                    name="reconciliation template",
                ),
                expires_at=value["expires_at"],
                execution_binding_digest=value["execution_binding_digest"],
                prepared_artifact_digest=value["prepared_artifact_digest"],
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise PreparedMutationError("prepared mutation mapping is invalid") from exc
    else:
        raise PreparedMutationError(
            "prepared mutation must be a PreparedMutation or strict mapping"
        )

    try:
        verify_prepared_mutation(prepared)
    except (TypeError, ValueError) as exc:
        if isinstance(exc, PreparedMutationError):
            raise
        raise PreparedMutationError("prepared mutation is invalid") from exc
    if prepared.contract_version != "1":
        raise PreparedMutationError("prepared mutation contract version is invalid")
    if prepared.tool_name == _WALLET_TOOL:
        _validate_wallet_arguments(prepared.canonical_arguments)
        if (
            prepared.precondition.policy != "STATIC"
            or prepared.precondition.facts != prepared.canonical_arguments
            or prepared.risk_facts != _wallet_risk_facts(prepared.canonical_arguments)
        ):
            raise PreparedMutationError("prepared Wallet facts do not match the transfer")
        return prepared
    try:
        _validate_direct_arguments(
            prepared.tool_name,
            prepared.canonical_arguments,
            allow_dual_cancel=prepared.tool_name == "trade_cancel_order",
        )
        _validate_direct_prepare_details(
            tool_name=prepared.tool_name,
            arguments=prepared.canonical_arguments,
            policy=prepared.precondition.policy,
            facts=prepared.precondition.facts,
            risk_facts=prepared.risk_facts,
        )
    except PreparedMutationError:
        raise
    except (KeyError, TypeError, ValueError) as exc:
        raise PreparedMutationError(
            "prepared mutation contract is invalid"
        ) from exc
    return prepared


def _verify_reconciliation_binding(
    *,
    prepared: PreparedMutation,
    invocation_context: AuthenticatedInvocationContext,
    now_ms: int,
) -> None:
    _require_timestamp("now_ms", now_ms)
    if not isinstance(invocation_context, AuthenticatedInvocationContext):
        raise ValueError("authenticated invocation context is required")
    account_binding = invocation_context.account_binding
    credential_binding = invocation_context.credential_binding
    if account_binding is None or credential_binding is None:
        raise ValueError("account and credential bindings are required")
    if prepared.action != _ACTIONS.get(prepared.tool_name):
        raise PreparedMutationError("prepared mutation action does not match tool")
    if prepared.market not in {"spot", "futures"}:
        raise PreparedMutationError("prepared mutation market is invalid")
    if prepared.trading_mode not in {"live", "demo"}:
        raise PreparedMutationError("prepared mutation trading mode is invalid")
    if prepared.tool_name == _WALLET_TOOL:
        if (prepared.market, prepared.trading_mode) != ("spot", "live"):
            raise PreparedMutationError("prepared Wallet market binding is inconsistent")
    elif (
        prepared.canonical_arguments.get("market") != prepared.market
        or prepared.canonical_arguments.get("trading_mode")
        != prepared.trading_mode
    ):
        raise PreparedMutationError(
            "prepared mutation market binding is inconsistent"
        )
    if prepared.market not in account_binding.allowed_markets:
        raise ValueError("prepared mutation market is not allowed by account binding")
    if prepared.route_fingerprint != account_binding.route_fingerprint:
        raise ValueError("prepared mutation route binding mismatch")
    if (
        prepared.credential_fingerprint
        != credential_binding.credential_fingerprint
    ):
        raise ValueError("prepared mutation credential binding mismatch")


def _expected_reconciliation_template(
    prepared: PreparedMutation,
) -> dict[str, Any]:
    arguments = prepared.canonical_arguments
    market = prepared.market
    trading_mode = prepared.trading_mode
    tool_name = prepared.tool_name

    if tool_name == _WALLET_TOOL:
        return _wallet_reconciliation_template(arguments)

    if tool_name == "trade_place_order":
        symbol = _normalized_symbol(_required_string(arguments, "symbol"))
        identity = {
            "client_order_id": _required_string(arguments, "client_order_id")
        }
        return _query_template(
            strategy="query_exact_identity",
            read_tool="account_get_orders",
            arguments={
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
                **identity,
            },
            expected={"symbol": symbol, **identity},
            identity=identity,
            completeness="deterministic",
        )

    if tool_name == "trade_cancel_order":
        identity = _order_identity(arguments)
        return _query_template(
            strategy="query_exact_identity",
            read_tool="account_get_orders",
            arguments={"market": market, "trading_mode": trading_mode, **identity},
            expected={**identity, "status": "CANCELED"},
            identity=identity,
            completeness="state_based",
        )

    if tool_name in {"trade_update_leverage", "trade_set_margin_mode"}:
        symbol = _normalized_symbol(_required_string(arguments, "symbol"))
        target_fields = (
            (
                "margin_mode",
                "position_side",
                "leverage",
                "cross_leverage",
                "isolated_long_leverage",
                "isolated_short_leverage",
            )
            if tool_name == "trade_update_leverage"
            else ("margin_mode", "separated_type")
        )
        target = _select_fields(arguments, target_fields)
        return _query_template(
            strategy="query_state",
            read_tool="account_get_symbol_config",
            arguments={
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
            },
            expected={"target": target},
            identity={"symbol": symbol},
            completeness="partial",
        )

    if tool_name in {"trade_place_batch_orders", "trade_cancel_batch_orders"}:
        if tool_name == "trade_place_batch_orders":
            raw_items = arguments.get("orders")
            if not isinstance(raw_items, list) or not raw_items:
                raise PreparedMutationError("batch orders are invalid")
            items = []
            for index, raw_item in enumerate(raw_items):
                if not isinstance(raw_item, dict):
                    raise PreparedMutationError("batch order item is invalid")
                symbol = _normalized_symbol(
                    _required_string(raw_item, "symbol")
                )
                identity = {
                    "client_order_id": _required_string(
                        raw_item,
                        "client_order_id",
                    )
                }
                query = _query_template(
                    strategy="query_exact_identity",
                    read_tool="account_get_orders",
                    arguments={
                        "market": market,
                        "trading_mode": trading_mode,
                        "symbol": symbol,
                        **identity,
                    },
                    expected={"symbol": symbol, **identity},
                    identity=identity,
                    completeness="deterministic",
                )
                items.append(
                    {
                        "index": index,
                        "identity": identity,
                        "reconciliation": query,
                    }
                )
        else:
            identities = _batch_order_identities(arguments)
            items = [
                {
                    "index": index,
                    "identity": identity,
                    "reconciliation": _query_template(
                        strategy="query_exact_identity",
                        read_tool="account_get_orders",
                        arguments={
                            "market": market,
                            "trading_mode": trading_mode,
                            **identity,
                        },
                        expected={**identity, "status": "CANCELED"},
                        identity=identity,
                        completeness="state_based",
                    ),
                }
                for index, identity in enumerate(identities)
            ]
        return {"strategy": "per_item", "completeness": "partial", "items": items}

    if tool_name == "trade_cancel_open_orders":
        scope = _required_enum(arguments, "scope", {"symbol", "all"})
        order_kind = _required_enum(
            arguments,
            "order_kind",
            {"normal", "conditional"},
        )
        selector = {
            "market": market,
            "scope": scope,
            "order_kind": order_kind,
        }
        if arguments.get("symbol") not in (None, ""):
            selector["symbol"] = _normalized_symbol(str(arguments["symbol"]))
        return _manual_template(
            reason="dynamic_execution_set",
            selector=selector,
            identity={"scope": scope, "order_kind": order_kind},
        )

    if tool_name == "trade_place_conditional_order":
        symbol = _normalized_symbol(_required_string(arguments, "symbol"))
        identity = {
            "client_algo_id": _required_string(arguments, "client_algo_id")
        }
        return _query_template(
            strategy="query_exact_identity",
            read_tool="account_get_conditional_orders",
            arguments={
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
                **identity,
            },
            expected={"symbol": symbol, **identity},
            identity=identity,
            completeness="deterministic",
        )

    if tool_name in {"trade_cancel_conditional_order", "trade_modify_tp_sl"}:
        identity = {"order_id": _required_canonical_id(arguments, "order_id")}
        expected: dict[str, Any] = dict(identity)
        if tool_name == "trade_cancel_conditional_order":
            expected["status"] = "CANCELED"
            strategy = "query_exact_identity"
        else:
            expected["trigger_price"] = _required_decimal_text(
                arguments,
                "trigger_price",
            )
            strategy = "query_state"
        return _query_template(
            strategy=strategy,
            read_tool="account_get_conditional_orders",
            arguments={"market": market, "trading_mode": trading_mode, **identity},
            expected=expected,
            identity=identity,
            completeness="state_based",
        )

    if tool_name == "trade_place_tp_sl":
        symbol = _normalized_symbol(_required_string(arguments, "symbol"))
        identity = {
            "client_algo_id": _required_string(arguments, "client_algo_id")
        }
        query = _query_template(
            strategy="query_exact_identity",
            read_tool="account_get_conditional_orders",
            arguments={
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
                **identity,
            },
            expected={"symbol": symbol, **identity},
            identity=identity,
            completeness="deterministic",
        )
        return {
            "strategy": "per_item",
            "completeness": "partial",
            "items": [
                {"index": 0, "identity": identity, "reconciliation": query}
            ],
        }

    if tool_name == "trade_close_positions":
        scope = _required_enum(arguments, "scope", {"position", "symbol", "all"})
        if scope == "position":
            identity = {
                "position_id": _required_canonical_id(arguments, "position_id")
            }
            read_arguments: dict[str, Any] = {
                "market": market,
                "trading_mode": trading_mode,
                "scope": scope,
                **identity,
            }
            if arguments.get("symbol") not in (None, ""):
                read_arguments["symbol"] = _normalized_symbol(
                    str(arguments["symbol"])
                )
            return _query_template(
                strategy="query_state",
                read_tool="account_get_positions",
                arguments=read_arguments,
                expected={**identity, "status": "closed"},
                identity=identity,
                completeness="partial",
            )
        selector = {"market": market, "scope": scope}
        identity = {"scope": scope}
        if arguments.get("symbol") not in (None, ""):
            symbol = _normalized_symbol(str(arguments["symbol"]))
            selector["symbol"] = symbol
            identity["symbol"] = symbol
        return _manual_template(
            reason="dynamic_execution_set",
            selector=selector,
            identity=identity,
        )

    if tool_name == "trade_adjust_position_margin":
        position_id = _required_canonical_id(arguments, "isolated_position_id")
        adjustment = _required_enum(
            arguments,
            "adjustment",
            {"increase", "decrease"},
        )
        amount = _required_decimal_text(arguments, "amount")
        return _manual_template(
            reason="concurrent_delta_causality",
            selector={
                "market": market,
                "position_id": position_id,
                "adjustment": adjustment,
                "amount": amount,
            },
            identity={"position_id": position_id},
        )

    if tool_name == "trade_set_auto_append_margin":
        position_id = _required_canonical_id(arguments, "position_id")
        enabled = arguments.get("enabled")
        if not isinstance(enabled, bool):
            raise PreparedMutationError("enabled is invalid")
        identity = {"position_id": position_id}
        return _query_template(
            strategy="query_state",
            read_tool="account_get_position",
            arguments={"market": market, "trading_mode": trading_mode, **identity},
            expected={**identity, "enabled": enabled},
            identity=identity,
            completeness="partial",
        )

    raise PreparedMutationError("prepared mutation tool is unsupported")


def _query_template(
    *,
    strategy: str,
    read_tool: str,
    arguments: dict[str, Any],
    expected: dict[str, Any],
    identity: dict[str, Any],
    completeness: str,
) -> dict[str, Any]:
    return {
        "strategy": strategy,
        "read_tool": read_tool,
        "arguments": arguments,
        "expected": expected,
        "identity": identity,
        "completeness": completeness,
    }


def _manual_template(
    *,
    reason: str,
    selector: dict[str, Any],
    identity: dict[str, Any],
) -> dict[str, Any]:
    return {
        "strategy": "manual_review",
        "reason": reason,
        "selector": selector,
        "identity": identity,
        "completeness": "unprovable",
    }


def _uses_legacy_demo_route(prepared: PreparedMutation, account_adapter: AccountAdapter) -> bool:
    return (
        prepared.trading_mode == "demo"
        and getattr(account_adapter, "futures_base_url", None) not in FUTURES_STANDARD_DEMO_ORIGINS
    )


def _query_evidence(
    *,
    prepared: PreparedMutation,
    query: dict[str, Any],
    invocation_context: AuthenticatedInvocationContext,
    account_adapter: AccountAdapter,
    now_ms: int,
    item_index: int | None = None,
) -> dict[str, Any]:
    items, search_complete, read_error = _read_query_items(
        prepared=prepared,
        query=query,
        invocation_context=invocation_context,
        account_adapter=account_adapter,
    )
    identity = query["identity"]
    legacy_demo = _uses_legacy_demo_route(prepared, account_adapter)
    matches = [item for item in items if _identity_matches(item, identity, demo=legacy_demo)]
    observation: dict[str, Any] | None = None
    matched = False
    error_code = read_error
    if error_code is None:
        if len(matches) > 1:
            error_code = "identity_ambiguous"
        elif not matches:
            error_code = (
                "identity_not_found" if search_complete else "search_incomplete"
            )
        else:
            observation = _safe_observation(
                matches[0],
                expected=query["expected"],
                prepared=prepared,
            )
            if observation is None:
                error_code = "invalid_response"
            else:
                matched = _state_matches(query["expected"], observation, demo=legacy_demo)
                status = observation.get("status")
                if status in _NEGATIVE_ACCEPTANCE_STATUSES or (
                    status is None and prepared.tool_name in _ORDER_ACTIONS_REQUIRING_STATUS
                ) or (
                    prepared.tool_name == "trade_modify_tp_sl"
                    and not _matches_tp_sl_execution_target(prepared.canonical_arguments, matches[0])
                ):
                    matched = False
                    error_code = "state_mismatch"
                elif prepared.tool_name in _ORDER_PLACEMENTS:
                    arguments = prepared.canonical_arguments
                    if item_index is not None:
                        arguments = arguments["orders"][item_index]
                    matched = matched and _matches_order_placement(
                        arguments,
                        matches[0],
                        earliest_creation_ms=prepared.precondition.observed_at,
                        now_ms=now_ms,
                    )
                    # These read queries have only a caller-reusable client ID.
                    # Even a fresh match cannot be tied to this dispatch.
                    if not search_complete:
                        error_code = "search_incomplete"
                    else:
                        error_code = "identity_ambiguous" if matched else "state_mismatch"
                elif prepared.tool_name in _ALGO_PLACEMENTS:
                    # The algo listing does not identify all placement terms
                    # (for example STOP vs. TAKE_PROFIT) or this dispatch.
                    if not search_complete:
                        error_code = "search_incomplete"
                    else:
                        error_code = "identity_ambiguous" if matched else "state_mismatch"
                    matched = False
                elif not search_complete:
                    error_code = "search_incomplete"
                elif not matched:
                    error_code = "state_mismatch"
    return {
        "kind": "query",
        "strategy": query["strategy"],
        "read_tool": query["read_tool"],
        "completeness": query["completeness"],
        "identity": deepcopy(identity),
        "matched": matched,
        "search_complete": search_complete,
        "observation": observation,
        "error_code": error_code,
    }


def _read_query_items(
    *,
    prepared: PreparedMutation,
    query: dict[str, Any],
    invocation_context: AuthenticatedInvocationContext,
    account_adapter: AccountAdapter,
) -> tuple[list[dict[str, Any]], bool, str | None]:
    read_tool = query["read_tool"]
    arguments = query["arguments"]
    identity = query["identity"]
    if read_tool == "account_get_orders":
        return _read_orders(
            prepared=prepared,
            arguments=arguments,
            identity=identity,
            invocation_context=invocation_context,
            account_adapter=account_adapter,
        )
    if read_tool == "account_get_conditional_orders":
        return _read_conditional_orders(
            prepared=prepared,
            arguments=arguments,
            invocation_context=invocation_context,
            account_adapter=account_adapter,
        )
    if read_tool == "account_get_symbol_config":
        response = get_symbol_config(
            {
                "market": prepared.market,
                "trading_mode": prepared.trading_mode,
                "symbol": arguments["symbol"],
            },
            invocation_context,
            adapter=account_adapter,
        )
        return _resource_items(response, "symbol_configs", complete=True)
    if read_tool == "account_get_positions":
        response = get_positions(
            {
                "market": prepared.market,
                "trading_mode": prepared.trading_mode,
                **(
                    {"symbol": arguments["symbol"]}
                    if arguments.get("symbol")
                    else {}
                ),
            },
            invocation_context,
            adapter=account_adapter,
        )
        return _resource_items(response, "positions", complete=True)
    if read_tool == "account_get_position":
        symbol = _position_snapshot_symbol(prepared, identity)
        if symbol is None:
            return [], False, "invalid_response"
        response = get_position(
            {
                "market": prepared.market,
                "trading_mode": prepared.trading_mode,
                "symbol": symbol,
            },
            invocation_context,
            adapter=account_adapter,
        )
        return _resource_items(response, "positions", complete=True)
    return [], False, "invalid_response"


def _read_orders(
    *,
    prepared: PreparedMutation,
    arguments: dict[str, Any],
    identity: dict[str, Any],
    invocation_context: AuthenticatedInvocationContext,
    account_adapter: AccountAdapter,
) -> tuple[list[dict[str, Any]], bool, str | None]:
    if "order_id" in identity or prepared.market == "spot":
        read_arguments = {
            "market": prepared.market,
            "trading_mode": prepared.trading_mode,
            "status": "single",
            **identity,
        }
        response = get_orders(
            read_arguments,
            invocation_context,
            adapter=account_adapter,
        )
        return _resource_items(response, "orders", complete=True)

    symbol = arguments.get("symbol") or _prepared_symbol(prepared)
    statuses = ["history"] if prepared.trading_mode == "demo" else ["open", "history"]
    collected: list[dict[str, Any]] = []
    complete = True
    error: str | None = None
    for status in statuses:
        # Standard futures history caps requested limits at 100, including the official simulation origin.
        limit = 1000 if _uses_legacy_demo_route(prepared, account_adapter) else 100
        response = get_orders(
            {
                "market": prepared.market,
                "trading_mode": prepared.trading_mode,
                "status": status,
                **({"symbol": symbol} if symbol else {}),
                "page": "0",
                "limit": str(limit),
            },
            invocation_context,
            adapter=account_adapter,
        )
        items, page_complete, page_error = _resource_items(
            response,
            "orders",
            complete=None,
            limit=limit,
        )
        collected.extend(items)
        complete = complete and page_complete
        error = error or page_error
    return collected, complete if error is None else False, error


def _read_conditional_orders(
    *,
    prepared: PreparedMutation,
    arguments: dict[str, Any],
    invocation_context: AuthenticatedInvocationContext,
    account_adapter: AccountAdapter,
) -> tuple[list[dict[str, Any]], bool, str | None]:
    symbol = arguments.get("symbol") or _prepared_symbol(prepared)
    statuses = ["history", "open"] if prepared.tool_name == "trade_cancel_conditional_order" else ["open", "history"]
    collected: list[dict[str, Any]] = []
    complete = True
    error: str | None = None
    for status in statuses:
        limit = 100 if status == "open" else 1000
        read_arguments = {
            "market": prepared.market,
            "trading_mode": prepared.trading_mode,
            "status": status,
            **({"symbol": symbol} if symbol else {}),
            "limit": str(limit),
        }
        if status == "open":
            read_arguments["page"] = "1"
        response = get_conditional_orders(
            read_arguments,
            invocation_context,
            adapter=account_adapter,
        )
        items, page_complete, page_error = _resource_items(
            response,
            "conditional_orders",
            complete=None,
            limit=limit,
        )
        collected.extend(items)
        complete = complete and page_complete
        error = error or page_error
    return collected, complete if error is None else False, error


def _resource_items(
    response: Any,
    resource: str,
    *,
    complete: bool | None,
    limit: int | None = None,
) -> tuple[list[dict[str, Any]], bool, str | None]:
    if not isinstance(response, dict) or not isinstance(response.get("ok"), bool):
        return [], False, "invalid_response"
    if response["ok"] is not True:
        return [], False, "read_failed"
    data = response.get("data")
    if not isinstance(data, dict):
        return [], False, "invalid_response"
    raw_items = data.get(resource)
    if isinstance(raw_items, dict):
        items = [raw_items]
    elif isinstance(raw_items, list) and all(
        isinstance(item, dict) for item in raw_items
    ):
        items = list(raw_items)
    else:
        return [], False, "invalid_response"
    if complete is not None:
        return items, complete, None
    has_more = data.get("has_more")
    if has_more is not None and not isinstance(has_more, bool):
        return items, False, "invalid_response"
    if isinstance(has_more, bool):
        page_complete = not has_more
    elif limit is not None:
        page_complete = len(items) < limit
    else:
        page_complete = False
    return items, page_complete, None


def _identity_matches(
    item: dict[str, Any], identity: dict[str, Any], *, demo: bool
) -> bool:
    for field, expected in identity.items():
        observed = _observed_field(item, field, expected=identity)
        if observed is None or not _value_matches(field, expected, observed, demo=demo):
            return False
    return True


def _safe_observation(
    item: dict[str, Any],
    *,
    expected: dict[str, Any],
    prepared: PreparedMutation,
) -> dict[str, Any] | None:
    observation: dict[str, Any] = {
        "market": prepared.market,
        "trading_mode": prepared.trading_mode,
    }
    for field in (
        "symbol",
        "order_id",
        "client_order_id",
        "client_algo_id",
        "position_id",
        "status",
        "margin_mode",
        "position_side",
        "plan_type",
        "quantity_mode",
        "enabled",
        "amount",
        "trigger_price",
    ):
        value = _observed_field(item, field, expected=expected)
        if value is not None:
            observation[field] = value
    target = expected.get("target")
    if target is not None:
        if not isinstance(target, dict):
            return None
        observed_target = _observed_target(item, target)
        if observed_target is None:
            return None
        observation["target"] = observed_target
    if any(
        field != "target" and field not in observation
        for field in expected
    ):
        return None
    return observation


def _observed_field(
    item: dict[str, Any],
    field: str,
    *,
    expected: dict[str, Any],
) -> Any | None:
    aliases = {
        "symbol": ("symbol",),
        "order_id": ("order_id", "orderId", "algoId"),
        "client_order_id": (
            "client_order_id",
            "clientOrderId",
            "origClientOrderId",
        ),
        "client_algo_id": (
            "client_algo_id",
            "clientAlgoId",
            "clientOrderId",
        ),
        "position_id": (
            "position_id",
            "positionId",
            "isolatedPositionId",
            "id",
        ),
        "status": ("status", "orderStatus", "algoStatus", "state"),
        "margin_mode": ("margin_mode", "marginMode", "marginType"),
        "position_side": ("position_side", "positionSide", "holdSide"),
        "plan_type": ("plan_type", "planType"),
        "quantity_mode": ("quantity_mode", "quantityMode"),
        "enabled": (
            "enabled",
            "isAutoAppendIsolatedMargin",
            "autoAppendMargin",
        ),
        "amount": ("amount", "isolatedMargin", "margin"),
        "trigger_price": ("trigger_price", "triggerPrice"),
    }
    if field == "status" and expected.get("status") is not None:
        raw_status = _first_value(item, aliases[field])
        normalized = _safe_status(raw_status)
        if normalized is not None:
            return normalized
        if str(expected["status"]).upper() == "CLOSED":
            size = _safe_decimal(
                _first_value(
                    item,
                    ("size", "positionAmt", "position_size", "holdVolume"),
                )
            )
            if size is not None:
                return "CLOSED" if Decimal(size) == 0 else "OPEN"
        return None
    raw = _first_value(item, aliases.get(field, (field,)))
    if field == "symbol":
        return _safe_symbol(raw)
    if field in {"order_id", "position_id"}:
        return _safe_canonical_id(raw)
    if field in {"client_order_id", "client_algo_id"}:
        return _safe_identity_text(raw)
    if field == "status":
        return _safe_status(raw)
    if field == "margin_mode":
        return _safe_margin_mode(raw)
    if field == "position_side":
        return _safe_enum(raw, {"LONG", "SHORT"})
    if field == "plan_type":
        return _safe_enum(raw, {"TAKE_PROFIT", "STOP_LOSS"})
    if field == "quantity_mode":
        return _safe_enum(raw, {"exact", "full_position"}, upper=False)
    if field == "enabled":
        return raw if isinstance(raw, bool) else None
    if field in {"amount", "trigger_price"}:
        return _safe_positive_decimal(raw)
    return None


def _observed_target(
    item: dict[str, Any],
    expected: dict[str, Any],
) -> dict[str, Any] | None:
    target: dict[str, Any] = {}
    for field in expected:
        value: Any | None
        if field == "margin_mode":
            value = _safe_margin_mode(
                _first_value(item, ("margin_mode", "marginMode", "marginType"))
            )
        elif field == "separated_type":
            value = _safe_enum(
                _first_value(item, ("separated_type", "separatedType")),
                {"COMBINED", "SEPARATED"},
            )
        elif field == "position_side":
            value = _safe_enum(
                _first_value(item, ("position_side", "positionSide", "holdSide")),
                {"LONG", "SHORT"},
            )
        elif field == "enabled":
            raw = _first_value(
                item,
                ("enabled", "isAutoAppendIsolatedMargin", "autoAppendMargin"),
            )
            value = raw if isinstance(raw, bool) else None
        else:
            aliases: dict[str, tuple[str, ...]] = {
                "cross_leverage": ("cross_leverage", "crossLeverage"),
                "isolated_long_leverage": (
                    "isolated_long_leverage",
                    "isolatedLongLeverage",
                ),
                "isolated_short_leverage": (
                    "isolated_short_leverage",
                    "isolatedShortLeverage",
                ),
            }
            names: tuple[str, ...]
            if field == "leverage":
                margin_mode = str(expected.get("margin_mode") or "").upper()
                position_side = str(expected.get("position_side") or "").upper()
                if margin_mode == "CROSS":
                    names = ("leverage", "crossLeverage", "cross_leverage")
                elif position_side == "LONG":
                    names = (
                        "leverage",
                        "isolatedLongLeverage",
                        "isolated_long_leverage",
                    )
                elif position_side == "SHORT":
                    names = (
                        "leverage",
                        "isolatedShortLeverage",
                        "isolated_short_leverage",
                    )
                else:
                    names = ("leverage",)
            else:
                names = aliases.get(field, (field,))
            value = _safe_positive_decimal(_first_value(item, names))
        if value is None:
            return None
        target[field] = value
    return target


def _matches_tp_sl_execution_target(arguments: dict[str, Any], item: dict[str, Any]) -> bool:
    # V3 applies these defaults on modification. Keep the frozen template and
    # safe evidence shape while checking the other fields of the applied target.
    price = _safe_decimal(_first_value(item, ("price", "execute_price", "executePrice")))
    trigger_type = _safe_enum(
        _first_value(item, ("workingType", "trigger_price_type", "triggerPriceType")),
        {"CONTRACT_PRICE", "MARK_PRICE"},
    )
    return (
        price is not None
        and Decimal(price) == Decimal(arguments.get("execute_price", "0"))
        and trigger_type == arguments.get("trigger_price_type", "CONTRACT_PRICE")
    )


def _matches_order_placement(
    arguments: dict[str, Any],
    item: dict[str, Any],
    *,
    earliest_creation_ms: int,
    now_ms: int,
) -> bool:
    order_id = _safe_canonical_id(_first_value(item, ("orderId", "order_id")))
    # For these order resources `time` is order creation, not update time.
    created_at = _safe_canonical_id(item.get("time"))
    if (
        order_id in (None, "0")
        or created_at is None
        or len(created_at) > len(str(now_ms))
        or not earliest_creation_ms <= int(created_at) <= now_ms
    ):
        return False
    order_type = arguments["order_type"]
    if (
        _safe_enum(item.get("side"), {"BUY", "SELL"}) != arguments["side"]
        or _safe_enum(_first_value(item, ("type", "orderType", "order_type")), {"LIMIT", "MARKET"})
        != order_type
        or _safe_positive_decimal(_first_value(item, ("origQty", "orig_qty"))) != arguments["quantity"]
    ):
        return False
    if "position_side" in arguments and _observed_field(
        item, "position_side", expected=arguments
    ) != arguments["position_side"]:
        return False
    if order_type == "LIMIT" and (
        _safe_positive_decimal(item.get("price")) != arguments["price"]
        or _safe_enum(_first_value(item, ("timeInForce", "time_in_force")), {"GTC", "IOC", "FOK", "POST_ONLY"})
        != arguments["time_in_force"]
    ):
        return False
    for field, wire in (("tp", "tpTriggerPrice"), ("sl", "slTriggerPrice")):
        trigger = f"{field}_trigger_price"
        if trigger in arguments and _safe_positive_decimal(item.get(wire)) != arguments[trigger]:
            return False
        working_type = f"{field}_working_type"
        if working_type in arguments and _safe_enum(
            _first_value(item, (f"{field}WorkingType", f"{field.title()}WorkingType", working_type)),
            {"CONTRACT_PRICE", "MARK_PRICE"},
        ) != arguments[working_type]:
            return False
    return True


def _state_matches(
    expected: dict[str, Any], observed: dict[str, Any], *, demo: bool
) -> bool:
    for field, expected_value in expected.items():
        observed_value = observed.get(field)
        if field == "target":
            if not isinstance(expected_value, dict) or not isinstance(
                observed_value,
                dict,
            ):
                return False
            if not _state_matches(expected_value, observed_value, demo=demo):
                return False
        elif observed_value is None or not _value_matches(
            field,
            expected_value,
            observed_value,
            demo=demo,
        ):
            return False
    return True


def _value_matches(field: str, expected: Any, observed: Any, *, demo: bool) -> bool:
    if field == "symbol":
        expected_symbol, observed_symbol = _safe_symbol(expected), _safe_symbol(observed)
        if demo and expected_symbol is not None and observed_symbol is not None:
            return _normalize_demo_symbol_for_display(expected_symbol) == _normalize_demo_symbol_for_display(observed_symbol)
        return expected_symbol == observed_symbol
    if field == "status":
        expected_status = _safe_status(expected)
        observed_status = _safe_status(observed)
        if expected_status in {"CANCELED", "CANCELLED"}:
            return observed_status in {"CANCELED", "CANCELLED"}
        return expected_status == observed_status
    if field in {
        "amount",
        "trigger_price",
        "leverage",
        "cross_leverage",
        "isolated_long_leverage",
        "isolated_short_leverage",
    }:
        expected_decimal = _safe_decimal(expected)
        observed_decimal = _safe_decimal(observed)
        return (
            expected_decimal is not None
            and observed_decimal is not None
            and Decimal(expected_decimal) == Decimal(observed_decimal)
        )
    if field == "margin_mode":
        return _safe_margin_mode(expected) == _safe_margin_mode(observed)
    return expected == observed


def _position_snapshot_symbol(
    prepared: PreparedMutation,
    identity: dict[str, Any],
) -> str | None:
    snapshot = prepared.precondition.facts.get("position_snapshot")
    if not isinstance(snapshot, dict):
        return None
    if _safe_canonical_id(snapshot.get("position_id")) != identity.get(
        "position_id"
    ):
        return None
    return _safe_symbol(snapshot.get("symbol"))


def _prepared_symbol(prepared: PreparedMutation) -> str | None:
    value = prepared.canonical_arguments.get("symbol")
    if value not in (None, ""):
        return _safe_symbol(value)
    snapshot = prepared.precondition.facts.get("position_snapshot")
    if isinstance(snapshot, dict):
        return _safe_symbol(snapshot.get("symbol"))
    return None


def _build_result(
    *,
    prepared: PreparedMutation,
    status: str,
    observed_at: int,
    evidence: dict[str, Any],
) -> ReconciliationResult:
    result = "ACCEPTED" if status == "RESOLVED_ACCEPTED" else None
    digest = _evidence_digest(
        tool_name=prepared.tool_name,
        prepared_artifact_digest=prepared.prepared_artifact_digest,
        status=status,
        result=result,
        observed_at=observed_at,
        evidence=evidence,
    )
    return ReconciliationResult(
        tool_name=prepared.tool_name,
        prepared_artifact_digest=prepared.prepared_artifact_digest,
        status=status,
        result=result,
        observed_at=observed_at,
        evidence=evidence,
        evidence_digest=digest,
    )


def _evidence_digest(
    *,
    tool_name: str,
    prepared_artifact_digest: str,
    status: str,
    result: str | None,
    observed_at: int,
    evidence: dict[str, Any],
) -> str:
    payload = {
        "tool_name": tool_name,
        "prepared_artifact_digest": prepared_artifact_digest,
        "status": status,
        "result": result,
        "observed_at": observed_at,
        "evidence": evidence,
    }
    digest = hashlib.sha256(
        _EVIDENCE_DOMAIN + canonical_payload_bytes(payload)
    ).hexdigest()
    return f"sha256:{digest}"


def _validate_evidence(evidence: dict[str, Any], *, wallet: bool = False) -> None:
    if wallet and evidence.get("kind") != "manual":
        raise ValueError("Wallet evidence requires manual review.")
    kind = evidence.get("kind")
    if kind == "query":
        _require_exact_keys(
            "query evidence",
            evidence,
            frozenset(
                {
                    "kind",
                    "strategy",
                    "read_tool",
                    "completeness",
                    "identity",
                    "matched",
                    "search_complete",
                    "observation",
                    "error_code",
                }
            ),
        )
        if evidence["strategy"] not in {"query_exact_identity", "query_state"}:
            raise ValueError("query evidence strategy is invalid")
        if evidence["read_tool"] not in {
            "account_get_orders",
            "account_get_conditional_orders",
            "account_get_symbol_config",
            "account_get_positions",
            "account_get_position",
        }:
            raise ValueError("query evidence read_tool is invalid")
        if evidence["completeness"] not in {
            "deterministic",
            "state_based",
            "partial",
        }:
            raise ValueError("query evidence completeness is invalid")
        _validate_identity(evidence["identity"])
        if not isinstance(evidence["matched"], bool) or not isinstance(
            evidence["search_complete"],
            bool,
        ):
            raise ValueError("query evidence flags are invalid")
        observation = evidence["observation"]
        if observation is not None:
            if not isinstance(observation, dict) or not set(
                observation
            ).issubset(_OBSERVATION_FIELDS):
                raise ValueError("query evidence observation is invalid")
            _validate_safe_state(observation, allow_target=True)
        if evidence["error_code"] is not None and evidence[
            "error_code"
        ] not in _QUERY_ERRORS:
            raise ValueError("query evidence error_code is invalid")
        return
    if kind == "per_item":
        _require_exact_keys(
            "per-item evidence",
            evidence,
            frozenset({"kind", "completeness", "items"}),
        )
        if evidence["completeness"] != "partial":
            raise ValueError("per-item evidence completeness is invalid")
        items = evidence["items"]
        if not isinstance(items, list) or not items:
            raise ValueError("per-item evidence items are invalid")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("per-item evidence item is invalid")
            _require_exact_keys(
                "per-item evidence item",
                item,
                frozenset({"index", "identity", "query"}),
            )
            if (
                isinstance(item["index"], bool)
                or not isinstance(item["index"], int)
                or item["index"] < 0
            ):
                raise ValueError("per-item evidence index is invalid")
            _validate_identity(item["identity"])
            if not isinstance(item["query"], dict):
                raise ValueError("per-item query evidence is invalid")
            _validate_evidence(item["query"])
        return
    if kind == "manual":
        _require_exact_keys(
            "manual evidence",
            evidence,
            frozenset(
                {"kind", "reason", "selector", "identity", "completeness"}
            ),
        )
        if evidence["reason"] not in _MANUAL_REASONS:
            raise ValueError("manual evidence reason is invalid")
        if evidence["completeness"] != "unprovable":
            raise ValueError("manual evidence completeness is invalid")
        if wallet:
            identity = evidence["identity"]
            if (
                not isinstance(identity, dict)
                or identity.get("wallet_scope") != "same_uid"
                or not set(identity).issubset({"wallet_scope", "biz_id"})
                or ("biz_id" in identity and not isinstance(identity["biz_id"], str))
                or evidence["selector"] != {"market": "spot"}
                or evidence["reason"] != "post_send_state_ambiguous"
            ):
                raise ValueError("manual Wallet evidence is invalid")
            return
        _validate_identity(evidence["identity"])
        selector = evidence["selector"]
        if not isinstance(selector, dict) or not set(selector).issubset(
            {
                "market",
                "scope",
                "order_kind",
                "symbol",
                "order_id",
                "client_order_id",
                "client_algo_id",
                "position_id",
                "adjustment",
                "amount",
            }
        ):
            raise ValueError("manual evidence selector is invalid")
        _validate_safe_selector(selector)
        return
    raise ValueError("reconciliation evidence kind is invalid")


def _validate_identity(value: Any) -> None:
    if not isinstance(value, dict) or not value or not set(value).issubset(
        _IDENTITY_FIELDS
    ):
        raise ValueError("reconciliation identity is invalid")
    _validate_safe_state(value, allow_target=False)


def _validate_safe_state(value: dict[str, Any], *, allow_target: bool) -> None:
    for field, item in value.items():
        if field == "market" and item not in {"spot", "futures"}:
            raise ValueError("safe state market is invalid")
        if field == "trading_mode" and item not in {"live", "demo"}:
            raise ValueError("safe state trading_mode is invalid")
        if field == "symbol" and _safe_symbol(item) != item:
            raise ValueError("safe state symbol is invalid")
        if field in {"order_id", "position_id"} and _safe_canonical_id(item) != item:
            raise ValueError(f"safe state {field} is invalid")
        if field in {"client_order_id", "client_algo_id"} and _safe_identity_text(item) != item:
            raise ValueError(f"safe state {field} is invalid")
        if field == "scope" and item not in {"position", "symbol", "all"}:
            raise ValueError("safe state scope is invalid")
        if field == "order_kind" and item not in {"normal", "conditional"}:
            raise ValueError("safe state order_kind is invalid")
        if field == "status" and _safe_status(item) != item:
            raise ValueError("safe state status is invalid")
        if field == "margin_mode" and _safe_margin_mode(item) != item:
            raise ValueError("safe state margin_mode is invalid")
        if field == "position_side" and item not in {"LONG", "SHORT"}:
            raise ValueError("safe state position_side is invalid")
        if field == "plan_type" and item not in {"TAKE_PROFIT", "STOP_LOSS"}:
            raise ValueError("safe state plan_type is invalid")
        if field == "quantity_mode" and item not in {"exact", "full_position"}:
            raise ValueError("safe state quantity_mode is invalid")
        if field == "enabled" and not isinstance(item, bool):
            raise ValueError("safe state enabled is invalid")
        if field in {"amount", "trigger_price"} and _safe_positive_decimal(item) != item:
            raise ValueError(f"safe state {field} is invalid")
        if field == "target":
            if (
                not allow_target
                or not isinstance(item, dict)
                or not set(item).issubset(_TARGET_FIELDS)
            ):
                raise ValueError("safe state target is invalid")
            _validate_safe_target(item)


def _validate_safe_target(value: dict[str, Any]) -> None:
    for field, item in value.items():
        if field == "margin_mode" and item not in {"CROSS", "ISOLATED"}:
            raise ValueError("safe target margin_mode is invalid")
        if field == "separated_type" and item not in {"COMBINED", "SEPARATED"}:
            raise ValueError("safe target separated_type is invalid")
        if field == "position_side" and item not in {"LONG", "SHORT"}:
            raise ValueError("safe target position_side is invalid")
        if field == "enabled" and not isinstance(item, bool):
            raise ValueError("safe target enabled is invalid")
        if field in {
            "leverage",
            "cross_leverage",
            "isolated_long_leverage",
            "isolated_short_leverage",
        } and _safe_positive_decimal(item) != item:
            raise ValueError(f"safe target {field} is invalid")


def _validate_safe_selector(value: dict[str, Any]) -> None:
    state_fields = {
        key: item
        for key, item in value.items()
        if key not in {"adjustment", "amount"}
    }
    _validate_safe_state(state_fields, allow_target=False)
    adjustment = value.get("adjustment")
    if adjustment is not None and adjustment not in {"increase", "decrease"}:
        raise ValueError("safe selector adjustment is invalid")
    amount = value.get("amount")
    if amount is not None and _safe_positive_decimal(amount) != amount:
        raise ValueError("safe selector amount is invalid")


def _copy_object(value: Any, *, name: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise PreparedMutationError(f"{name} must be an object")
    copied = _copy_json(value)
    if not isinstance(copied, dict):
        raise PreparedMutationError(f"{name} must be an object")
    return copied


def _copy_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise PreparedMutationError("prepared mapping keys must be strings")
            result[key] = _copy_json(item)
        return result
    if isinstance(value, list):
        return [_copy_json(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    raise PreparedMutationError("prepared mapping contains a non-JSON value")


def _require_exact_keys(
    name: str,
    value: Mapping[str, Any],
    expected: frozenset[str],
) -> None:
    if set(value) != expected:
        raise PreparedMutationError(f"{name} fields are invalid")


def _select_fields(
    source: dict[str, Any],
    fields: tuple[str, ...],
) -> dict[str, Any]:
    return {
        field: source[field]
        for field in fields
        if field in source and source[field] is not None
    }


def _order_identity(arguments: dict[str, Any]) -> dict[str, str]:
    has_order_id = arguments.get("order_id") not in (None, "")
    has_client_id = arguments.get("client_order_id") not in (None, "")
    if not (has_order_id or has_client_id):
        raise PreparedMutationError("order identity is invalid")
    # The cancellation uses the exchange order ID when both selectors exist.
    if has_order_id:
        return {"order_id": _required_canonical_id(arguments, "order_id")}
    return {
        "client_order_id": _required_string(arguments, "client_order_id")
    }


def _batch_order_identities(
    arguments: dict[str, Any],
) -> list[dict[str, str]]:
    order_ids = arguments.get("order_ids")
    client_ids = arguments.get("client_order_ids")
    if isinstance(order_ids, list) and order_ids and client_ids is None:
        return [
            {"order_id": _canonical_id(value, "order_ids item")}
            for value in order_ids
        ]
    if isinstance(client_ids, list) and client_ids and order_ids is None:
        return [
            {"client_order_id": _nonempty_text(value, "client_order_ids item")}
            for value in client_ids
        ]
    raise PreparedMutationError("batch cancellation identities are invalid")


def _required_string(arguments: dict[str, Any], field: str) -> str:
    return _nonempty_text(arguments.get(field), field)


def _required_canonical_id(arguments: dict[str, Any], field: str) -> str:
    return _canonical_id(arguments.get(field), field)


def _required_decimal_text(arguments: dict[str, Any], field: str) -> str:
    value = arguments.get(field)
    if not isinstance(value, str) or _safe_positive_decimal(value) != value:
        raise PreparedMutationError(f"{field} is invalid")
    return value


def _required_enum(
    arguments: dict[str, Any],
    field: str,
    values: set[str],
) -> str:
    value = arguments.get(field)
    if not isinstance(value, str) or value not in values:
        raise PreparedMutationError(f"{field} is invalid")
    return value


def _nonempty_text(value: Any, name: str) -> str:
    if (
        not isinstance(value, str)
        or not value
        or len(value) > 256
        or any(ord(char) < 0x20 or ord(char) == 0x7F for char in value)
    ):
        raise PreparedMutationError(f"{name} is invalid")
    return value


def _canonical_id(value: Any, name: str) -> str:
    if not isinstance(value, str) or re.fullmatch(r"(?:0|[1-9][0-9]*)", value) is None:
        raise PreparedMutationError(f"{name} is invalid")
    return value


def _normalized_symbol(value: str) -> str:
    normalized = value.strip().upper().replace("-", "").replace("/", "").replace("_", "").replace(" ", "")
    if not normalized or not normalized.isalnum() or len(normalized) > 256:
        raise PreparedMutationError("symbol is invalid")
    return normalized


def _first_value(item: dict[str, Any], fields: tuple[str, ...]) -> Any | None:
    for field in fields:
        value = item.get(field)
        if value not in (None, ""):
            return value
    return None


def _safe_symbol(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return _normalized_symbol(value)
    except PreparedMutationError:
        return None


def _safe_canonical_id(value: Any) -> str | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    normalized = str(value)
    return normalized if re.fullmatch(r"(?:0|[1-9][0-9]*)", normalized) else None


def _safe_identity_text(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        return _nonempty_text(value, "identity")
    except PreparedMutationError:
        return None


def _safe_status(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().upper().replace("-", "_").replace(" ", "_")
    return normalized if normalized in _SAFE_STATUS_VALUES else None


def _safe_margin_mode(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().upper()
    if normalized in {"CROSS", "CROSSED"}:
        return "CROSS"
    if normalized == "ISOLATED":
        return "ISOLATED"
    return None


def _safe_enum(
    value: Any,
    values: set[str],
    *,
    upper: bool = True,
) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.strip().upper() if upper else value.strip().lower()
    return normalized if normalized in values else None


def _safe_decimal(value: Any) -> str | None:
    if isinstance(value, bool) or value in (None, ""):
        return None
    try:
        decimal = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None
    if not decimal.is_finite() or decimal < 0:
        return None
    normalized = format(decimal, "f")
    if "." in normalized:
        normalized = normalized.rstrip("0").rstrip(".")
    return normalized or "0"


def _safe_positive_decimal(value: Any) -> str | None:
    normalized = _safe_decimal(value)
    if normalized is None or Decimal(normalized) <= 0:
        return None
    return normalized


def _require_sha256(name: str, value: Any) -> None:
    if (
        not isinstance(value, str)
        or re.fullmatch(r"sha256:[0-9a-f]{64}", value) is None
    ):
        raise ValueError(f"{name} must be a canonical sha256 digest")


def _require_timestamp(name: str, value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative Unix millisecond value")


__all__ = ["ReconciliationResult", "reconcile_prepared_mutation"]
