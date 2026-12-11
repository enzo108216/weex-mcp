from __future__ import annotations

import json
import math
import re
from typing import Any

from .audit import redact_secrets

_ACCOUNT_EXCHANGE_ID_FIELDS = frozenset({
    "orderId", "order_id", "positionId", "position_id", "isolatedPositionId", "isolated_position_id",
    "algoId", "algo_id", "actualOrderId", "actual_order_id", "separatedOpenOrderId", "separated_open_order_id",
})


def _json_safe_exchange_id(value: Any) -> Any:
    return str(value) if type(value) is int and abs(value) > 2**53 - 1 else value


def _normalize_account_ids(value: Any, *, position_records: bool = False) -> Any:
    """Keep known exchange identifiers exact across the JSON boundary."""
    if isinstance(value, list):
        return [_normalize_account_ids(item) for item in value]
    if isinstance(value, dict):
        result = {
            key: _json_safe_exchange_id(item) if key in _ACCOUNT_EXCHANGE_ID_FIELDS else _normalize_account_ids(item)
            for key, item in value.items()
        }
        positions = result.get("positions")
        if position_records and isinstance(positions, list):
            for item in positions:
                if isinstance(item, dict) and "id" in item:
                    item["id"] = _json_safe_exchange_id(item["id"])
        return result
    return value


def ok_response(**fields: Any) -> dict[str, Any]:
    result: dict[str, Any] = {"ok": True}
    result.update(_remove_raw_fields(fields))
    return redact_secrets(result)


def error_response(
    code: str,
    message: str,
    *,
    details: Any | None = None,
    audit: dict[str, Any] | None = None,
    outcome: dict[str, Any] | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if details is not None:
        error["details"] = details
    result: dict[str, Any] = {"ok": False, "error": error}
    if audit:
        result["audit"] = audit
    if outcome is not None:
        result["outcome"] = outcome
    return redact_secrets(result)


def jsonrpc_result(request_id: Any, result: dict[str, Any], *, redact: bool = True) -> dict[str, Any]:
    # Tool schemas are static contract declarations.  Their property names can
    # legitimately contain words such as ``ciphertext`` or ``signature`` and
    # must not be mistaken for secret values by the payload redactor.
    safe_result = redact_secrets(result) if redact else result
    safe_result.setdefault("resultType", "complete")
    return {"jsonrpc": "2.0", "id": request_id, "result": safe_result}


def jsonrpc_error(request_id: Any, code: int, message: str, *, data: Any | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = redact_secrets(data)
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def mcp_call_tool_result(
    payload: dict[str, Any],
    *,
    redact: bool = True,
    transport_meta: dict[str, Any] | None = None,
) -> dict[str, Any]:
    business_payload = _without_transport_fields(payload) if transport_meta else payload
    safe_payload = redact_secrets(business_payload) if redact else business_payload
    result = dict(safe_payload)
    result["structuredContent"] = safe_payload
    result["content"] = [{"type": "text", "text": json.dumps(safe_payload, ensure_ascii=False, sort_keys=True)}]
    result["isError"] = not bool(safe_payload.get("ok"))
    result["resultType"] = "complete"
    if transport_meta is not None:
        result["_meta"] = {"com.weex/transport": transport_meta}
    return result


def build_transport_meta(
    *,
    request_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    if not isinstance(request_id, str) or not request_id:
        raise ValueError("transport request_id must be a non-empty string")
    meta: dict[str, Any] = {
        "version": 1,
        "request_id": request_id,
        "attempt_count": 1,
    }
    data = payload.get("data")
    if isinstance(data, dict):
        http_status = data.get("http_status")
        if (
            isinstance(http_status, int)
            and not isinstance(http_status, bool)
            and 100 <= http_status <= 599
        ):
            meta["http_status"] = http_status
        rate_limit = data.get("rate_limit")
        safe_rate_limit = _safe_rate_limit(rate_limit)
        if safe_rate_limit is not None:
            meta["rate_limit"] = safe_rate_limit
    return meta


def _safe_rate_limit(value: Any) -> dict[str, dict[str, int | float]] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, dict[str, int | float]] = {}
    for field in ("used", "remaining"):
        raw = value.get(field)
        if not isinstance(raw, dict):
            continue
        projected: dict[str, int | float] = {}
        for key, amount in raw.items():
            if (
                isinstance(key, str)
                and key
                and isinstance(amount, (int, float))
                and not isinstance(amount, bool)
                and math.isfinite(amount)
                and amount >= 0
            ):
                projected[key] = amount
        result[field] = projected
    return result or None


def _remove_raw_fields(value: Any) -> Any:
    if isinstance(value, list):
        return [_remove_raw_fields(item) for item in value]
    if isinstance(value, dict):
        return {
            key: _remove_raw_fields(item)
            for key, item in value.items()
            if key != "raw"
        }
    return value


def _without_transport_fields(payload: dict[str, Any]) -> dict[str, Any]:
    projected = dict(payload)
    data = projected.get("data")
    if isinstance(data, dict):
        projected_data = dict(data)
        projected_data.pop("http_status", None)
        projected_data.pop("rate_limit", None)
        projected["data"] = projected_data
    return projected


def direct_tool_response(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    outcome: dict[str, Any],
    reconciliation_template: dict[str, Any] | None,
    adapter_result: dict[str, Any] | None,
    adapter_outcome: dict[str, Any] | None,
) -> dict[str, Any]:
    action = tool_name.removeprefix("trade_")
    outcome_class = str(outcome.get("class") or "unknown")
    response: dict[str, Any] = {
        "ok": outcome_class == "accepted",
        "action": action,
        "outcome": dict(outcome),
    }
    if outcome_class == "accepted":
        try:
            response["result"] = _direct_result(
                tool_name=tool_name,
                arguments=arguments,
                outcome_class=outcome_class,
                adapter_result=adapter_result,
                adapter_outcome=adapter_outcome,
                include_status=True,
            )
        except (KeyError, TypeError, ValueError):
            response["result"] = _direct_result(
                tool_name=tool_name,
                arguments=arguments,
                outcome_class=outcome_class,
                adapter_result=None,
                adapter_outcome=None,
                include_status=True,
            )
            response["warning"] = {
                "code": "internal_projection_error",
                "message": "Accepted, but the full result projection was unavailable.",
            }
        return response

    response["error"] = _direct_error(outcome_class)
    if outcome_class == "definitive_rejection" and tool_name in {
        "trade_place_batch_orders",
        "trade_cancel_batch_orders",
        "trade_place_tp_sl",
    }:
        response["result"] = _direct_result(
            tool_name=tool_name,
            arguments=arguments,
            outcome_class=outcome_class,
            adapter_result=adapter_result,
            adapter_outcome=adapter_outcome,
            include_status=False,
        )
    elif outcome_class == "partial":
        response["result"] = _direct_result(
            tool_name=tool_name,
            arguments=arguments,
            outcome_class=outcome_class,
            adapter_result=adapter_result,
            adapter_outcome=adapter_outcome,
            include_status=False,
        )
    if outcome_class in {"unknown", "partial"}:
        if not isinstance(reconciliation_template, dict):
            raise ValueError("review-required outcome lacks reconciliation")
        response["reconciliation"] = reconciliation_template
    return response


def _direct_error(outcome_class: str) -> dict[str, Any]:
    values = {
        "invocation_rejected": (
            "execution_not_authorized",
            "authorization",
            "A matching host execution grant is required.",
        ),
        "not_sent": (
            "stale_precondition",
            "stale_precondition",
            "The authorized mutation was not sent because its precondition changed.",
        ),
        "definitive_rejection": (
            "upstream_rejection",
            "upstream_rejection",
            "WEEX explicitly rejected the mutation.",
        ),
        "unknown": (
            "write_outcome_unknown",
            "transport",
            "The mutation outcome is unknown and requires review.",
        ),
        "partial": (
            "partial_write",
            "transport",
            "The mutation was only partially resolved and requires review.",
        ),
    }
    code, category, message = values.get(outcome_class, values["unknown"])
    return {
        "code": code,
        "message": message,
        "category": category,
        "retryable": False,
    }


def _direct_result(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    outcome_class: str,
    adapter_result: dict[str, Any] | None,
    adapter_outcome: dict[str, Any] | None,
    include_status: bool,
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    if include_status:
        result["status"] = _direct_status(
            tool_name=tool_name,
            adapter_result=adapter_result,
        )
    if tool_name == "trade_place_order":
        result.update(
            {
                "request_identity": {
                    "client_order_id": arguments["client_order_id"]
                },
                "symbol": arguments["symbol"],
                "market": arguments["market"],
            }
        )
    elif tool_name == "trade_cancel_order":
        result.update(
            {
                "request_identity": _order_identity(arguments),
                "market": arguments["market"],
            }
        )
    elif tool_name == "trade_update_leverage":
        result.update(
            {
                "symbol": arguments["symbol"],
                "target": _selected(
                    arguments,
                    (
                        "margin_mode",
                        "position_side",
                        "leverage",
                        "cross_leverage",
                        "isolated_long_leverage",
                        "isolated_short_leverage",
                    ),
                ),
            }
        )
    elif tool_name == "trade_set_margin_mode":
        result.update(
            {
                "symbol": arguments["symbol"],
                "target": _selected(arguments, ("margin_mode", "separated_type")),
            }
        )
    elif tool_name in {
        "trade_place_batch_orders",
        "trade_cancel_batch_orders",
        "trade_place_tp_sl",
    }:
        items = _direct_items(
            tool_name=tool_name,
            arguments=arguments,
            outcome_class=outcome_class,
            adapter_result=adapter_result,
            adapter_outcome=adapter_outcome,
        )
        result["items"] = items
        result["counts"] = _item_counts(items)
        if tool_name == "trade_place_tp_sl":
            result.update(
                {
                    "request_identity": {
                        "client_algo_id": arguments["client_algo_id"]
                    },
                    "symbol": arguments["symbol"],
                    "plan_type": arguments["plan_type"],
                    "quantity_mode": arguments["quantity_mode"],
                }
            )
            if "quantity" in arguments:
                result["quantity"] = arguments["quantity"]
            if len(items) == 1 and "upstream_order_id" in items[0]:
                result["upstream_order_id"] = items[0]["upstream_order_id"]
    elif tool_name == "trade_cancel_open_orders":
        identity = {
            "scope": arguments["scope"],
            "order_kind": arguments["order_kind"],
        }
        if "symbol" in arguments:
            identity["symbol"] = arguments["symbol"]
            result["symbol"] = arguments["symbol"]
        result.update(
            {
                "request_identity": identity,
                "scope": arguments["scope"],
                "order_kind": arguments["order_kind"],
                "noop": result.get("status") == "accepted_noop",
            }
        )
        scope_items = _scope_items(
            tool_name=tool_name,
            arguments=arguments,
            adapter_result=adapter_result,
            adapter_outcome=adapter_outcome,
        )
        if scope_items:
            result["items"] = scope_items
            result["affected_count"] = sum(
                item["status"] == "accepted" for item in scope_items
            )
        if result["noop"]:
            result["affected_count"] = 0
    elif tool_name == "trade_place_conditional_order":
        result.update(
            {
                "request_identity": {
                    "client_algo_id": arguments["client_algo_id"]
                },
                "symbol": arguments["symbol"],
            }
        )
    elif tool_name == "trade_cancel_conditional_order":
        result["request_identity"] = {"order_id": arguments["order_id"]}
    elif tool_name == "trade_modify_tp_sl":
        result.update(
            {
                "request_identity": {"order_id": arguments["order_id"]},
                "trigger_price": arguments["trigger_price"],
            }
        )
        for field in ("execute_price", "trigger_price_type"):
            if field in arguments:
                result[field] = arguments[field]
    elif tool_name == "trade_close_positions":
        identity = {"scope": arguments["scope"]}
        for field in ("position_id", "symbol"):
            if field in arguments:
                identity[field] = arguments[field]
        result.update(
            {
                "request_identity": identity,
                "scope": arguments["scope"],
                "noop": result.get("status") == "accepted_noop",
            }
        )
        scope_items = _scope_items(
            tool_name=tool_name,
            arguments=arguments,
            adapter_result=adapter_result,
            adapter_outcome=adapter_outcome,
        )
        if scope_items:
            result["items"] = scope_items
            result["affected_count"] = sum(
                item["status"] == "accepted" for item in scope_items
            )
        if "symbol" in arguments:
            result["symbol"] = arguments["symbol"]
        if result["noop"]:
            result["affected_count"] = 0
    elif tool_name == "trade_adjust_position_margin":
        result.update(
            {
                "request_identity": {
                    "position_id": arguments["isolated_position_id"]
                },
                "adjustment": arguments["adjustment"],
                "amount": arguments["amount"],
            }
        )
    elif tool_name == "trade_set_auto_append_margin":
        result.update(
            {
                "request_identity": {"position_id": arguments["position_id"]},
                "enabled": arguments["enabled"],
            }
        )
    else:
        raise ValueError("unknown direct tool")
    if outcome_class == "accepted" and tool_name in {"trade_place_order", "trade_place_conditional_order"}:
        single = tool_name == "trade_place_order"
        order_id = _accepted_placement_order_id(
            adapter_result,
            adapter_outcome,
            client_order_id=arguments["client_order_id" if single else "client_algo_id"],
            order_id_field="exchange_order_id" if single else "order_id",
        )
        if order_id is not None:
            result["upstream_order_id"] = order_id
            if single and arguments.get("market") == "spot":
                _copy_spot_transact_time(result, adapter_result)
    elif outcome_class == "accepted" and tool_name in {"trade_cancel_order", "trade_cancel_conditional_order"}:
        conditional = tool_name == "trade_cancel_conditional_order"
        spot = not conditional and arguments.get("market") == "spot"
        witnessed_status = isinstance(adapter_result, dict) and adapter_result.get("final_order_status") in (
            "CANCELED", "CANCELLED",
        )
        # The Spot adapter supplies final status only when the response verifies
        # the requested identity, not when a client ID is filled from the request.
        order_id = (
            _accepted_cancel_order_id(
                adapter_result,
                adapter_outcome,
                identity=result["request_identity"],
                order_id_field="order_id" if conditional else "exchange_order_id",
            )
            if not spot or witnessed_status else None
        )
        if order_id is not None:
            result["upstream_order_id"] = order_id
        if spot and witnessed_status and (
            order_id is not None
            or _matches_accepted_cancel_client(adapter_result, adapter_outcome, result["request_identity"])
        ):
            _copy_final_cancel_status(result, adapter_result)
    return result


def _direct_status(
    *,
    tool_name: str,
    adapter_result: dict[str, Any] | None,
) -> str:
    if tool_name not in {"trade_cancel_open_orders", "trade_close_positions"}:
        return "accepted"
    items = adapter_result.get("items") if isinstance(adapter_result, dict) else None
    return "accepted_noop" if isinstance(items, list) and not items else "accepted"


def _direct_items(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    outcome_class: str,
    adapter_result: dict[str, Any] | None,
    adapter_outcome: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    identities: list[dict[str, Any]]
    if tool_name == "trade_place_batch_orders":
        identities = [
            {"client_order_id": order["client_order_id"]}
            for order in arguments["orders"]
        ]
    elif tool_name == "trade_cancel_batch_orders":
        field = "order_ids" if "order_ids" in arguments else "client_order_ids"
        identity_field = "order_id" if field == "order_ids" else "client_order_id"
        identities = [{identity_field: value} for value in arguments[field]]
    else:
        identities = [{"client_algo_id": arguments["client_algo_id"]}]
    adapter_items_value = (
        adapter_outcome.get("items") if isinstance(adapter_outcome, dict) else None
    )
    adapter_items: list[Any] = (
        adapter_items_value if isinstance(adapter_items_value, list) else []
    )
    # The adapter may reject the whole request before returning any item
    # receipts. In that case every submitted identity shares the rejection.
    whole_batch_rejection = (
        outcome_class == "definitive_rejection" and adapter_result is None and adapter_outcome is None
    )
    items = []
    for index, identity in enumerate(identities):
        item_class = outcome_class
        adapter_item = adapter_items[index] if index < len(adapter_items) else None
        if tool_name == "trade_place_batch_orders" and not whole_batch_rejection and (
            not isinstance(adapter_item, dict) or adapter_item.get("client_order_id") != identity["client_order_id"]
        ):
            item_class = "unknown"
        elif isinstance(adapter_item, dict):
            candidate = adapter_item.get("class")
            if candidate in {"accepted", "definitive_rejection", "unknown"}:
                item_class = candidate
        if item_class not in {"accepted", "definitive_rejection", "unknown"}:
            item_class = "unknown"
        item: dict[str, Any] = {
            "index": index,
            "request_identity": identity,
            "outcome": {"class": item_class, "write_attempted": True},
            "status": item_class,
        }
        if tool_name in {"trade_place_batch_orders", "trade_cancel_batch_orders"}:
            _copy_batch_exchange_evidence(
                item, adapter_result, adapter_item, placement=tool_name == "trade_place_batch_orders",
                spot=arguments.get("market") == "spot",
            )
        elif tool_name == "trade_place_tp_sl" and item_class == "accepted" and len(adapter_items) == 1:
            result_items = adapter_result.get("items") if isinstance(adapter_result, dict) else None
            # The TP/SL endpoint confirms a singleton without echoing the client ID.
            if isinstance(result_items, list) and len(result_items) == 1:
                row = result_items[0]
                if isinstance(row, dict) and row.get("ok") is True:
                    order_id = _accepted_placement_order_id(
                        row, adapter_item, client_order_id=identity["client_algo_id"],
                        order_id_field="order_id", allow_missing_client_id=True,
                    )
                    if order_id is not None:
                        item["upstream_order_id"] = order_id
        if item_class != "accepted":
            item["error"] = _direct_error(
                "definitive_rejection"
                if item_class == "definitive_rejection"
                else "unknown"
            )
        if item_class == "unknown":
            item["reconciliation"] = {
                "strategy": "manual_review",
                "reason": "partial_unknown_items",
                "selector": dict(identity),
                "identity": dict(identity),
                "completeness": "unprovable",
            }
        items.append(item)
    return items


def _copy_batch_exchange_evidence(
    item: dict[str, Any],
    adapter_result: dict[str, Any] | None,
    adapter_item: Any,
    *,
    placement: bool,
    spot: bool,
) -> None:
    item_class = item["status"]
    if not isinstance(adapter_item, dict) or item_class not in {"accepted", "definitive_rejection"}:
        return
    accepted = item_class == "accepted"
    identity = item["request_identity"]
    identity_field, identity_value = next(iter(identity.items()))
    outcome_field = "operation_reference" if identity_field == "order_id" else identity_field
    if adapter_item.get(outcome_field) != identity_value:
        return
    result_items = adapter_result.get("items") if isinstance(adapter_result, dict) else None
    if not isinstance(result_items, list):
        return
    match_field = "requested_order_id" if identity_field == "order_id" else identity_field
    matches = [row for row in result_items if isinstance(row, dict) and row.get(match_field) == identity_value]
    if len(matches) != 1 or matches[0].get("ok") is not accepted:
        return
    matched = matches[0]
    if placement:
        if spot:
            symbol = matched.get("symbol")
            if isinstance(symbol, str) and symbol:
                identity["symbol"] = symbol
            _copy_spot_transact_time(item, matched)
        if not accepted:
            _copy_batch_placement_rejection(item, matched, adapter_item)
            return
        order_id = _accepted_placement_order_id(
            matched, adapter_item, client_order_id=identity_value, order_id_field="order_id",
        )
    elif accepted:
        if spot:
            _copy_final_cancel_status(item, matched)
        order_id = _accepted_cancel_order_id(matched, adapter_item, identity=identity, order_id_field="order_id")
    else:
        order_id = None
    if order_id is not None:
        item["upstream_order_id"] = order_id


def _copy_batch_placement_rejection(
    item: dict[str, Any], row: dict[str, Any], adapter_item: dict[str, Any],
) -> None:
    error = row.get("error")
    code = adapter_item.get("error_code")
    if not isinstance(error, dict) or not isinstance(code, str) or error.get("code") != code:
        return
    # Preserve only the documented symbolic diagnostic and V3 numeric codes.
    # The message is optional; never relay unrecognized upstream text.
    known_message = "insufficient balance" if code == "INSUFFICIENT_BALANCE" else None
    if known_message is None and re.fullmatch(r"-[1-9][0-9]{3,9}", code) is None:
        return
    compatibility = item.setdefault("compatibility", {})
    compatibility["upstream_error_code"] = code
    message = error.get("message")
    if known_message is not None and isinstance(message, str) and message.strip().lower() == known_message:
        compatibility["upstream_error_message"] = known_message


def _accepted_placement_order_id(
    adapter_result: dict[str, Any] | None,
    adapter_outcome: Any,
    *,
    client_order_id: str,
    order_id_field: str,
    allow_missing_client_id: bool = False,
) -> str | None:
    if (
        not isinstance(adapter_result, dict)
        or not isinstance(adapter_outcome, dict)
        or adapter_outcome.get("class") != "accepted"
        or adapter_outcome.get("write_attempted") is not True
    ):
        return None
    for evidence in (adapter_result, adapter_outcome):
        observed_id = evidence.get("client_order_id")
        if observed_id != client_order_id and not (observed_id is None and allow_missing_client_id):
            return None
    return _bound_exchange_order_id(adapter_result.get(order_id_field), adapter_outcome)


def _accepted_cancel_order_id(
    adapter_result: dict[str, Any] | None,
    adapter_outcome: dict[str, Any] | None,
    *,
    identity: dict[str, str],
    order_id_field: str,
) -> str | None:
    if "client_order_id" in identity:
        return _accepted_placement_order_id(
            adapter_result, adapter_outcome,
            client_order_id=identity["client_order_id"], order_id_field=order_id_field,
        )
    if not isinstance(adapter_result, dict) or not isinstance(adapter_outcome, dict):
        return None
    if adapter_outcome.get("class") != "accepted" or adapter_outcome.get("write_attempted") is not True:
        return None
    order_id = adapter_result.get(order_id_field)
    return _bound_exchange_order_id(order_id, adapter_outcome) if order_id == identity.get("order_id") else None


def _bound_exchange_order_id(value: Any, adapter_outcome: dict[str, Any]) -> str | None:
    if isinstance(value, str) and re.fullmatch(r"0|[1-9][0-9]*", value) and adapter_outcome.get("operation_reference") == value:
        return value
    return None


def _matches_accepted_cancel_client(
    adapter_result: dict[str, Any] | None,
    adapter_outcome: dict[str, Any] | None,
    identity: dict[str, str],
) -> bool:
    client_id = identity.get("client_order_id")
    return (
        client_id is not None
        and isinstance(adapter_result, dict)
        and isinstance(adapter_outcome, dict)
        and adapter_outcome.get("class") == "accepted"
        and adapter_outcome.get("write_attempted") is True
        and adapter_result.get("client_order_id") == adapter_outcome.get("client_order_id") == client_id
    )


def _copy_spot_transact_time(output: dict[str, Any], evidence: dict[str, Any] | None) -> None:
    value = evidence.get("transact_time") if isinstance(evidence, dict) else None
    if type(value) is int and 0 <= value <= 9_223_372_036_854_775_807:
        output["compatibility"] = {"transact_time": value}


def _copy_final_cancel_status(output: dict[str, Any], evidence: dict[str, Any] | None) -> None:
    status = evidence.get("final_order_status") if isinstance(evidence, dict) else None
    if status in ("CANCELED", "CANCELLED"):
        output["final_order_status"] = status


def _item_counts(items: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "accepted": sum(item["status"] == "accepted" for item in items),
        "rejected": sum(
            item["status"] == "definitive_rejection" for item in items
        ),
        "unknown": sum(item["status"] == "unknown" for item in items),
    }


def _scope_items(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    adapter_result: dict[str, Any] | None,
    adapter_outcome: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    raw_items = (
        adapter_outcome.get("items") if isinstance(adapter_outcome, dict) else None
    )
    if not isinstance(raw_items, list):
        return []
    result_items = (
        adapter_result.get("items") if isinstance(adapter_result, dict) else None
    )
    if not isinstance(result_items, list):
        result_items = []
    items = []
    for index, raw_item in enumerate(raw_items):
        if not isinstance(raw_item, dict):
            continue
        item_class = raw_item.get("class")
        if item_class not in {"accepted", "definitive_rejection", "unknown"}:
            item_class = "unknown"
        result_item = result_items[index] if index < len(result_items) else None
        identity: dict[str, Any] = {"scope": arguments["scope"]}
        if isinstance(raw_item.get("client_order_id"), str):
            identity["client_order_id"] = raw_item["client_order_id"]
        elif tool_name == "trade_close_positions":
            position_id = (
                result_item.get("position_id")
                if isinstance(result_item, dict)
                else None
            )
            if isinstance(position_id, str) and position_id:
                identity["position_id"] = position_id
            elif arguments.get("scope") == "position":
                identity["position_id"] = arguments["position_id"]
        elif isinstance(raw_item.get("operation_reference"), str):
            identity["order_id"] = raw_item["operation_reference"]
        elif "symbol" in arguments:
            identity["symbol"] = arguments["symbol"]
        item: dict[str, Any] = {
            "index": index,
            "request_identity": identity,
            "outcome": {"class": item_class, "write_attempted": True},
            "status": item_class,
        }
        if tool_name == "trade_close_positions":
            upstream_order_id = (
                result_item.get("order_id")
                if isinstance(result_item, dict)
                else None
            )
        else:
            upstream_order_id = raw_item.get("operation_reference")
        if isinstance(upstream_order_id, str) and upstream_order_id:
            item["upstream_order_id"] = upstream_order_id
            if (
                tool_name == "trade_cancel_open_orders"
                and arguments.get("market") == "spot"
                and item_class == "accepted"
                and isinstance(result_item, dict)
                and result_item.get("ok") is True
                and result_item.get("order_id") == upstream_order_id
            ):
                _copy_final_cancel_status(item, result_item)
        if item_class != "accepted":
            item["error"] = _direct_error(
                "definitive_rejection"
                if item_class == "definitive_rejection"
                else "unknown"
            )
        if item_class == "unknown":
            item["reconciliation"] = {
                "strategy": "manual_review",
                "reason": "partial_unknown_items",
                "selector": dict(identity),
                "identity": dict(identity),
                "completeness": "unprovable",
            }
        items.append(item)
    return items


def _order_identity(arguments: dict[str, Any]) -> dict[str, Any]:
    if "order_id" in arguments:
        return {"order_id": arguments["order_id"]}
    return {"client_order_id": arguments["client_order_id"]}


def _selected(
    arguments: dict[str, Any],
    fields: tuple[str, ...],
) -> dict[str, Any]:
    return {field: arguments[field] for field in fields if field in arguments}
