#!/usr/bin/env python3
"""Run bounded real Trade confirm acceptance against the local MCP server."""

from __future__ import annotations

import argparse
import getpass
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from uuid import uuid4

if __package__:
    from ._acceptance_http import call_mcp_tool, read_service_token
else:
    from _acceptance_http import call_mcp_tool, read_service_token

MAX_NOTIONAL_USDT = Decimal("10")
CONFIRMATION = {"accepted": True}
ALLOWED_TOOL_PREFIXES = ("market_get_", "account_get_", "trade_preview_", "trade_confirm_")
DISALLOWED_TOOLS = {
    "account_get_transfer_records",
    "trade_preview_cancel_scope",
    "trade_confirm_cancel_scope",
}
RESULT_PATH = Path("/tmp/wwld-15863-trade-write.json")
CREDENTIAL_ORDER = ("K2", "K1", "K3", "K4")
SYMBOL = "ETHUSDT"
QUANTITY = "0.0001"


@dataclass(frozen=True)
class Case:
    name: str
    preview_tool: str
    confirm_tool: str
    arguments: dict[str, Any]
    cleanup: str | None = None
    requires_live_position: bool = False
    requires_isolated_position: bool = False


def read_credential(label: str) -> dict[str, str]:
    return {
        "type": "plaintext",
        "api_key": getpass.getpass(f"{label} api_key: "),
        "api_secret": getpass.getpass(f"{label} api_secret: "),
        "api_passphrase": getpass.getpass(f"{label} api_passphrase: "),
    }


def validate_tool_allowed(name: str) -> None:
    if not name.startswith(ALLOWED_TOOL_PREFIXES) or name in DISALLOWED_TOOLS:
        raise RuntimeError(f"unsafe tool blocked by write acceptance driver: {name}")


def call_tool(token: str, name: str, arguments: dict[str, Any], request_id: int) -> dict[str, Any]:
    validate_tool_allowed(name)
    return call_mcp_tool(token, name, arguments, request_id, timeout=30)


def confirm_arguments(arguments: dict[str, Any], preview_id: str) -> dict[str, Any]:
    return dict(arguments) | {"preview_id": preview_id, "confirmation": dict(CONFIRMATION)}


def decimal_value(value: Any, field: str) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} is not a valid decimal.") from None
    if not result.is_finite() or result <= 0:
        raise ValueError(f"{field} must be positive.")
    return result


def ensure_order_limit(order: dict[str, Any], prices: dict[str, Decimal]) -> None:
    symbol = str(order.get("symbol") or "").upper()
    quantity = decimal_value(order.get("quantity"), "quantity")
    order_type = str(order.get("order_type") or "").upper()
    if order_type == "LIMIT":
        price = decimal_value(order.get("price"), "price")
    else:
        price = prices.get(symbol)
        if price is None:
            raise ValueError(f"Cannot calculate notional for {symbol} market order.")
    notional = quantity * price
    if notional > MAX_NOTIONAL_USDT:
        raise ValueError(f"Order notional {notional} exceeds 10 USDT limit.")


def enforce_case_limit(arguments: dict[str, Any], prices: dict[str, Decimal]) -> None:
    if "orders" in arguments:
        for item in arguments["orders"]:
            ensure_order_limit(item, prices)
    elif "quantity" in arguments and "symbol" in arguments:
        ensure_order_limit(arguments, prices)


def summarize_result(result: dict[str, Any]) -> dict[str, Any]:
    error = result.get("error") if isinstance(result.get("error"), dict) else {}
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    raw_result = result.get("result") if isinstance(result.get("result"), dict) else {}
    output = {
        "ok": result.get("ok") is True,
        "preview_id_issued": isinstance(result.get("preview_id"), str) and bool(result.get("preview_id")),
        "error_code": error.get("code"),
        "error_message": error.get("message"),
        "error_details": error.get("details"),
    }
    exchange_result = raw_result or data.get("result") if isinstance(data, dict) else {}
    if isinstance(exchange_result, dict):
        for source, target in (
            ("exchange_order_id", "exchange_order_id"),
            ("client_order_id", "client_order_id"),
            ("status", "status"),
        ):
            if exchange_result.get(source) not in (None, ""):
                output[target] = exchange_result[source]
    return output


def extract_order_identity(result: dict[str, Any]) -> dict[str, str]:
    raw_result = result.get("result") if isinstance(result.get("result"), dict) else {}
    order_id = raw_result.get("exchange_order_id") or raw_result.get("order_id")
    client_id = raw_result.get("client_order_id") or raw_result.get("client_algo_id")
    output: dict[str, str] = {}
    if order_id not in (None, ""):
        output["order_id"] = str(order_id)
    if client_id not in (None, ""):
        output["client_order_id"] = str(client_id)
    return output


def _confirmation_action(case: Case) -> str:
    name = case.confirm_tool.removeprefix("trade_confirm_")
    return {"leverage": "update_leverage", "margin_mode": "change_margin_mode"}.get(name, name)


def _confirmation_receipt(
    result: dict[str, Any], *, action: str | None,
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    summary = result.get("confirm")
    raw = result.get("confirm_raw")
    if not isinstance(summary, dict) or not isinstance(raw, dict) or type(raw.get("ok")) is not bool:
        return None
    outcome = raw.get("outcome")
    if not isinstance(outcome, dict) or summary.get("ok") is not raw["ok"]:
        return None
    classification = outcome.get("class")
    if (
        classification not in ("accepted", "partial", "definitive_rejection", "not_sent", "unknown")
        or not isinstance(outcome.get("action"), str)
        or (action is not None and outcome["action"] != action)
        or outcome.get("write_attempted") is not (classification != "not_sent")
        or (classification in {"accepted", "partial"} and raw["ok"] is not True)
        or (classification == "not_sent" and raw["ok"] is not False)
    ):
        return None
    payload = raw.get("result")
    if classification in {"accepted", "partial"} and (
        not isinstance(payload, dict) or payload.get("success") is not True
    ):
        return None
    return outcome, payload if isinstance(payload, dict) else {}


def _order_id(value: Any) -> str | None:
    if type(value) is not int and not isinstance(value, str):
        return None
    text = str(value)
    return text if text.isascii() and text.isdigit() and not text.startswith("0") else None


def _items_by_client(value: Any) -> dict[str, dict[str, Any]] | None:
    if not isinstance(value, list):
        return None
    items: dict[str, dict[str, Any]] = {}
    for item in value:
        client_id = item.get("client_order_id") if isinstance(item, dict) else None
        if not isinstance(client_id, str) or not client_id or client_id in items:
            return None
        items[client_id] = item
    return items


def _accepted_batch_receipts(
    outcome: dict[str, Any], payload: dict[str, Any], *, expected: dict[str, str | None],
) -> dict[str, tuple[str, Any]] | None:
    outcomes = _items_by_client(outcome.get("items"))
    results = _items_by_client(payload.get("items"))
    if outcomes is None or results is None or outcomes.keys() != expected.keys() or results.keys() != expected.keys():
        return None
    accepted: dict[str, tuple[str, Any]] = {}
    for client_id, expected_order_id in expected.items():
        typed, item = outcomes[client_id], results[client_id]
        if typed.get("action") != outcome["action"] or typed.get("write_attempted") is not True:
            return None
        if typed.get("class") == "definitive_rejection" and item.get("ok") is False:
            continue
        if typed.get("class") != "accepted" or item.get("ok") is not True:
            return None
        result_id, typed_id = item.get("order_id"), typed.get("operation_reference")
        order_id = expected_order_id or _order_id(result_id)
        if (
            order_id is None
            or (expected_order_id is None and _order_id(typed_id) != order_id)
            or any(value is not None and _order_id(value) != order_id for value in (result_id, typed_id))
        ):
            return None
        accepted[client_id] = (order_id, item.get("status"))
    if outcome["class"] == "accepted" and len(accepted) == len(expected):
        return accepted
    if outcome["class"] == "partial" and 0 < len(accepted) < len(expected):
        return accepted
    return None


def get_price(token: str, symbol: str, request_id: int) -> Decimal:
    result = call_tool(
        token,
        "market_get_symbol_price",
        {"market": "futures", "symbol": symbol},
        request_id,
    )
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    price = data.get("price") or data.get("lastPrice") or data.get("last_price")
    if price in (None, "") and isinstance(data.get("raw"), dict):
        raw = data["raw"]
        price = raw.get("price") or raw.get("lastPrice") or raw.get("last")
    return decimal_value(price, f"{symbol} price")


def nonzero_position(item: dict[str, Any]) -> bool:
    for field in ("positionAmt", "quantity", "size", "availableQty", "holdVol"):
        if item.get(field) in (None, ""):
            continue
        try:
            return Decimal(str(item[field])) != 0
        except InvalidOperation:
            return False
    return False


def position_id(item: dict[str, Any] | None) -> str | None:
    if item is None:
        return None
    value = item.get("positionId") or item.get("isolatedPositionId") or item.get("id")
    return str(value) if value not in (None, "") else None


def is_isolated(item: dict[str, Any]) -> bool:
    return str(item.get("marginType") or item.get("marginMode") or "").upper() == "ISOLATED"


def load_position_context(token: str, credential: dict[str, str], request_id: int) -> dict[str, str]:
    result = call_tool(
        token,
        "account_get_positions",
        {"market": "futures", "trading_mode": "live", "symbol": SYMBOL, "credential": credential},
        request_id,
    )
    data = result.get("data") if isinstance(result.get("data"), dict) else {}
    positions = data.get("positions") if isinstance(data.get("positions"), list) else []
    open_positions = [item for item in positions if isinstance(item, dict) and nonzero_position(item)]
    any_position = next((item for item in open_positions if position_id(item)), None)
    isolated = next((item for item in open_positions if position_id(item) and is_isolated(item)), None)
    return {
        "open_position_id": position_id(any_position) or "",
        "open_position_symbol": str((any_position or {}).get("symbol") or ""),
        "isolated_position_id": position_id(isolated) or "",
    }


def base_cases(run_id: str, price: Decimal) -> list[Case]:
    qty = QUANTITY
    order_client = f"wwld{run_id}o"
    batch_client = f"wwld{run_id}b"
    conditional_client = f"wwld{run_id}c"
    tp_sl_client = f"wwld{run_id}t"
    safe_limit = str((price * Decimal("0.5")).quantize(Decimal("0.01")))
    safe_trigger = str((price * Decimal("1.5")).quantize(Decimal("0.01")))
    limit_order = {
        "market": "futures",
        "trading_mode": "demo",
        "symbol": SYMBOL,
        "side": "BUY",
        "position_side": "LONG",
        "order_type": "LIMIT",
        "quantity": qty,
        "price": safe_limit,
        "time_in_force": "GTC",
        "client_order_id": order_client,
    }
    batch_order = {
        "symbol": SYMBOL,
        "side": "BUY",
        "position_side": "LONG",
        "order_type": "LIMIT",
        "quantity": qty,
        "price": safe_limit,
        "time_in_force": "GTC",
        "client_order_id": batch_client,
    }
    return [
        Case(
            "order_futures_live_limit",
            "trade_preview_order",
            "trade_confirm_order",
            limit_order | {"trading_mode": "live", "client_order_id": order_client + "l"},
            cleanup="cancel_order",
        ),
        Case(
            "leverage_futures_live",
            "trade_preview_leverage",
            "trade_confirm_leverage",
            {"market": "futures", "trading_mode": "live", "symbol": SYMBOL, "margin_mode": "cross", "leverage": "2"},
        ),
        Case(
            "margin_mode_futures_live",
            "trade_preview_margin_mode",
            "trade_confirm_margin_mode",
            {"market": "futures", "trading_mode": "live", "symbol": SYMBOL, "margin_mode": "cross"},
        ),
        Case(
            "batch_order_futures_live_limit",
            "trade_preview_batch_order",
            "trade_confirm_batch_order",
            {"market": "futures", "trading_mode": "live", "orders": [batch_order]},
            cleanup="batch_cancel",
        ),
        Case(
            "conditional_order_futures_live",
            "trade_preview_conditional_order",
            "trade_confirm_conditional_order",
            {
                "market": "futures",
                "trading_mode": "live",
                "symbol": SYMBOL,
                "side": "BUY",
                "position_side": "LONG",
                "conditional_type": "STOP_MARKET",
                "quantity": qty,
                "trigger_price": safe_trigger,
                "client_algo_id": conditional_client,
            },
            cleanup="conditional_cancel",
        ),
        Case(
            "tp_sl_place_futures_live",
            "trade_preview_tp_sl",
            "trade_confirm_tp_sl",
            {
                "market": "futures",
                "trading_mode": "live",
                "operation": "place",
                "symbol": SYMBOL,
                "client_algo_id": tp_sl_client,
                "plan_type": "TAKE_PROFIT",
                "trigger_price": safe_trigger,
                "quantity": qty,
                "position_side": "LONG",
            },
            cleanup="conditional_cancel",
        ),
        Case(
            "position_margin_futures_live",
            "trade_preview_position_margin",
            "trade_confirm_position_margin",
            {"market": "futures", "trading_mode": "live", "amount": "0.01", "adjustment": "increase"},
            requires_isolated_position=True,
        ),
        Case(
            "auto_append_margin_futures_live",
            "trade_preview_auto_append_margin",
            "trade_confirm_auto_append_margin",
            {"market": "futures", "trading_mode": "live", "enabled": True},
            requires_isolated_position=True,
        ),
        Case(
            "close_positions_futures_live",
            "trade_preview_close_positions",
            "trade_confirm_close_positions",
            {"market": "futures", "trading_mode": "live", "scope": "position"},
            requires_live_position=True,
        ),
    ]


def contextualize_case(case: Case, context: dict[str, str]) -> Case | None:
    arguments = dict(case.arguments)
    if case.requires_live_position:
        if not context.get("open_position_id"):
            return None
        arguments["position_id"] = context["open_position_id"]
        if context.get("open_position_symbol"):
            arguments["symbol"] = context["open_position_symbol"]
    if case.requires_isolated_position:
        if not context.get("isolated_position_id"):
            return None
        if case.confirm_tool == "trade_confirm_position_margin":
            arguments["isolated_position_id"] = context["isolated_position_id"]
        else:
            arguments["position_id"] = context["isolated_position_id"]
    return Case(
        name=case.name,
        preview_tool=case.preview_tool,
        confirm_tool=case.confirm_tool,
        arguments=arguments,
        cleanup=case.cleanup,
        requires_live_position=case.requires_live_position,
        requires_isolated_position=case.requires_isolated_position,
    )


def classify_failure(summary: dict[str, Any]) -> str:
    code = str(summary.get("error_code") or "")
    message = str(summary.get("error_message") or "")
    if code in {"permission_denied", "credential_resolution_failed", "missing_credentials"}:
        return "权限问题"
    if code in {"invalid_arguments", "missing_fields", "approval_mismatch", "approval_token_invalid"}:
        return "实现问题"
    if code in {"upstream_error"} or message:
        return "官方api问题"
    return "未分类"


def _confirmation_reconciliation(case: Case) -> dict[str, Any]:
    details: dict[str, Any] = {"phase": "confirm", "outcome": "unknown"}
    for field in ("market", "trading_mode", "symbol", "client_order_id", "client_algo_id", "order_id",
                  "position_id", "isolated_position_id"):
        value = case.arguments.get(field)
        if isinstance(value, str) and value:
            details[field] = value
    orders = _items_by_client(case.arguments.get("orders"))
    if orders:
        details["orders"] = [
            {"client_order_id": client_id, "symbol": order["symbol"]}
            for client_id, order in orders.items() if isinstance(order.get("symbol"), str)
        ]
    return details


def run_preview_confirm(
    *,
    token: str,
    case: Case,
    credential: dict[str, str],
    prices: dict[str, Decimal],
    request_id: int,
) -> tuple[dict[str, Any], int]:
    enforce_case_limit(case.arguments, prices)
    preview = call_tool(token, case.preview_tool, case.arguments | {"credential": credential}, request_id)
    request_id += 1
    preview_summary = summarize_result(preview)
    if not preview_summary["ok"] or not preview_summary["preview_id_issued"]:
        return {"preview": preview_summary, "confirm": None, "classification": classify_failure(preview_summary)}, request_id
    try:
        confirm = call_tool(
            token,
            case.confirm_tool,
            confirm_arguments(case.arguments | {"credential": credential}, str(preview["preview_id"])),
            request_id,
        )
    except OSError as exc:
        if not isinstance(exc, TimeoutError) and not isinstance(getattr(exc, "reason", None), TimeoutError):
            raise
        return {
            "preview": preview_summary,
            "confirm": {"ok": False, "error_code": "confirm_transport_timeout"},
            "reconciliation": _confirmation_reconciliation(case),
        }, request_id + 1
    request_id += 1
    confirm_summary = summarize_result(confirm)
    result = {
        "preview": preview_summary,
        "confirm": confirm_summary,
        "identity": extract_order_identity(confirm),
        "confirm_raw": confirm,
        "classification": None if confirm_summary["ok"] else classify_failure(confirm_summary),
    }
    outcome = confirm.get("outcome")
    if isinstance(outcome, dict) and outcome.get("class") == "unknown":
        result["reconciliation"] = _confirmation_reconciliation(case)
    return result, request_id


def make_case(name: str, action: str, arguments: dict[str, Any]) -> Case:
    return Case(name, f"trade_preview_{action}", f"trade_confirm_{action}", arguments)


def _single_receipt_order_id(
    outcome: dict[str, Any], payload: dict[str, Any], *, client_id: str,
    expected_order_id: str | None = None, require_client: bool,
) -> str | None:
    if outcome["action"] == "tp_sl":
        outcomes, items = outcome.get("items"), payload.get("items")
        if (
            not isinstance(outcomes, list) or len(outcomes) != 1 or not isinstance(outcomes[0], dict)
            or not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict)
        ):
            return None
        outcome, payload = outcomes[0], items[0]
        if (
            outcome.get("class") != "accepted" or outcome.get("action") != "tp_sl"
            or outcome.get("write_attempted") is not True or payload.get("ok") is not True
        ):
            return None
    result_id, exchange_id = payload.get("order_id"), payload.get("exchange_order_id")
    typed_id = outcome.get("operation_reference")
    order_id = expected_order_id or _order_id(exchange_id) or _order_id(result_id)
    clients = (payload.get("client_order_id"), payload.get("client_algo_id"), outcome.get("client_order_id"))
    if (
        order_id is None
        or ((expected_order_id is None or not require_client) and _order_id(typed_id) != order_id)
        or any(value is not None and _order_id(value) != order_id for value in (result_id, exchange_id, typed_id))
        or any(value is not None and value != client_id for value in clients)
        or (require_client and (payload.get("client_order_id") != client_id or outcome.get("client_order_id") != client_id))
    ):
        return None
    return order_id


def _read_conditional_order(
    token: str, *, credential: dict[str, str], symbol: str, order_id: str, client_id: str,
    request_id: int, status: str,
) -> dict[str, Any] | None:
    response = call_tool(
        token,
        "account_get_conditional_orders",
        {"market": "futures", "trading_mode": "live", "status": status, "symbol": symbol,
         "limit": "100", "credential": credential},
        request_id,
    )
    data = response.get("data")
    rows = data.get("conditional_orders") if isinstance(data, dict) else None
    if response.get("ok") is not True or not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return None
    matches = [row for row in rows if _order_id(row.get("algoId")) == order_id or row.get("clientAlgoId") == client_id]
    if (
        len(matches) == 1
        and _order_id(matches[0].get("algoId")) == order_id
        and matches[0].get("clientAlgoId") == client_id
        and matches[0].get("symbol") == symbol
    ):
        return matches[0]
    return None


def _is_canceled(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in {"canceled", "cancelled"}


def _normal_order_canceled_without_fill(
    token: str, *, credential: dict[str, str], symbol: str, order_id: str, client_id: str, request_id: int,
) -> bool:
    response = call_tool(
        token, "account_get_orders",
        {"market": "futures", "trading_mode": "live", "status": "single", "order_id": order_id, "credential": credential},
        request_id,
    )
    data = response.get("data")
    order = data.get("orders") if isinstance(data, dict) else None
    if isinstance(order, list) and len(order) == 1:
        order = order[0]
    if not (
        response.get("ok") is True and isinstance(order, dict)
        and _order_id(order.get("orderId")) == order_id and order.get("clientOrderId") == client_id
        and order.get("symbol") == symbol and _is_canceled(order.get("status"))
    ):
        return False
    executed = order.get("executedQty")
    if type(executed) not in (str, int):
        return False
    try:
        quantity = Decimal(executed)
    except InvalidOperation:
        return False
    return quantity.is_finite() and quantity == 0


def _verify_cleanup(
    token: str, *, action: str, result: dict[str, Any], targets: dict[str, tuple[str, str]],
    credential: dict[str, str], request_id: int,
) -> tuple[bool, int]:
    receipt = _confirmation_receipt(result, action=action)
    if receipt is None or receipt[0]["class"] != "accepted":
        return False, request_id
    outcome, payload = receipt
    if action == "batch_cancel":
        accepted = _accepted_batch_receipts(outcome, payload, expected={key: pair[0] for key, pair in targets.items()})
        if not accepted or accepted.keys() != targets.keys():
            return False, request_id
        statuses = {key: pair[1] for key, pair in accepted.items()}
    else:
        client_id, (order_id, _) = next(iter(targets.items()))
        if _single_receipt_order_id(
            outcome, payload, client_id=client_id, expected_order_id=order_id, require_client=action == "cancel_order",
        ) is None:
            return False, request_id
        statuses = {client_id: payload.get("status")}
    for client_id, status in statuses.items():
        if not (
            _is_canceled(status) or status in ("cancel_submitted", "cancel_pending")
            or (action == "conditional_cancel" and status == "accepted")
        ):
            return False, request_id
        order_id, symbol = targets[client_id]
        request_id += 1
        if action == "conditional_cancel":
            order = _read_conditional_order(
                token, credential=credential, symbol=symbol, order_id=order_id,
                client_id=client_id, request_id=request_id, status="history",
            )
            if order is None or not _is_canceled(order.get("algoStatus")):
                return False, request_id
            trigger_time = order.get("triggerTime")
            actual_id = order.get("actualOrderId")
            if type(trigger_time) not in (str, int) or str(trigger_time) != "0":
                return False, request_id
            if actual_id not in (None, "", "0") and not (type(actual_id) is int and actual_id == 0):
                return False, request_id
        elif not _normal_order_canceled_without_fill(
            token, credential=credential, symbol=symbol, order_id=order_id, client_id=client_id, request_id=request_id,
        ):
            return False, request_id
    return True, request_id


def cleanup_for_result(
    *,
    token: str,
    source_case: Case,
    source_result: dict[str, Any],
    credential: dict[str, str],
    prices: dict[str, Decimal],
    request_id: int,
) -> tuple[list[dict[str, Any]], int]:
    action = source_case.cleanup
    if action not in {"cancel_order", "batch_cancel", "conditional_cancel"}:
        return [], request_id
    case_name = f"{action}_futures_live"
    no_proof = [{"case": case_name, "skipped": "no confirmed order identity from this run; review manually"}]
    receipt = _confirmation_receipt(source_result, action=_confirmation_action(source_case))
    if receipt is None:
        return no_proof, request_id
    outcome, payload = receipt
    base = {"market": "futures", "trading_mode": "live"}
    if action == "batch_cancel":
        requested = _items_by_client(source_case.arguments.get("orders"))
        if not requested or any(not isinstance(item.get("symbol"), str) or not item["symbol"] for item in requested.values()):
            return no_proof, request_id
        verified = _accepted_batch_receipts(outcome, payload, expected=dict.fromkeys(requested))
        if not verified:
            return no_proof, request_id
        # Use our generated IDs, never an exchange ID taken only from a batch receipt.
        arguments = base | {"client_order_ids": list(verified)}
        targets = {client_id: (pair[0], requested[client_id]["symbol"]) for client_id, pair in verified.items()}
    else:
        client_id = source_case.arguments.get("client_order_id" if action == "cancel_order" else "client_algo_id")
        symbol = source_case.arguments.get("symbol")
        if (
            outcome["class"] != "accepted" or not isinstance(client_id, str) or not client_id
            or not isinstance(symbol, str) or not symbol
        ):
            return no_proof, request_id
        order_id = _single_receipt_order_id(outcome, payload, client_id=client_id, require_client=action == "cancel_order")
        if order_id is None:
            return no_proof, request_id
        targets = {client_id: (order_id, symbol)}
        if action == "conditional_cancel":
            owned = _read_conditional_order(
                token, credential=credential, symbol=symbol, order_id=order_id, client_id=client_id,
                request_id=request_id, status="open",
            )
            request_id += 1
            if owned is None:
                return no_proof, request_id
            arguments = base | {"order_id": order_id}
        else:
            arguments = base | {"client_order_id": client_id}

    case = make_case(case_name, action, arguments)
    result, request_id = run_preview_confirm(
        token=token, case=case, credential=credential, prices=prices, request_id=request_id,
    )
    if "reconciliation" in result:
        client_field = "client_algo_id" if action == "conditional_cancel" else "client_order_id"
        result["reconciliation"]["targets"] = [
            {client_field: client_id, "order_id": order_id, "symbol": symbol}
            for client_id, (order_id, symbol) in targets.items()
        ]
    terminal, request_id = _verify_cleanup(
        token, action=action, result=result, targets=targets, credential=credential, request_id=request_id,
    )
    return [{"case": case.name, "result": result, "terminal": terminal}], request_id


def _needs_manual_review(
    result: dict[str, Any], cleanup_rows: list[dict[str, Any]], *, action: str | None = None,
) -> bool:
    if result.get("confirm") is None and "confirm_raw" not in result:
        return False  # Failed preview, no write attempted.
    receipt = _confirmation_receipt(result, action=action)
    if receipt is None or receipt[0]["class"] in {"unknown", "partial"}:
        return True
    if receipt[0]["class"] in {"not_sent", "definitive_rejection"}:
        return False
    return any(cleanup.get("terminal") is not True for cleanup in cleanup_rows)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run real Trade acceptance only on an isolated test account.")
    parser.add_argument(
        "--confirm-isolated-live-account",
        action="store_true",
        help="Confirm that all supplied accounts and positions are dedicated to this live acceptance run.",
    )
    if not parser.parse_args(argv).confirm_isolated_live_account:
        parser.error("--confirm-isolated-live-account is required")
    token = read_service_token()
    run_id = uuid4().hex[:24]
    price = get_price(token, SYMBOL, 1)
    prices = {SYMBOL: price}
    completed: set[str] = set()
    output: list[dict[str, Any]] = []
    request_id = 100
    planned_cases = base_cases(run_id, price)
    expected_cases = {case.name for case in planned_cases}
    expected_cases.update(f"{case.cleanup}_futures_live" for case in planned_cases if case.cleanup is not None)
    runnable_cases = []
    for case in planned_cases:
        if case.confirm_tool in {
            "trade_confirm_leverage", "trade_confirm_margin_mode", "trade_confirm_position_margin",
            "trade_confirm_auto_append_margin", "trade_confirm_close_positions",
        }:
            row = {"case": case.name, "skipped": "no verified fixture for restoring account configuration or exposure"}
            output.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
        else:
            runnable_cases.append(case)
    runnable_expected = expected_cases - {row["case"] for row in output}
    stop_writes = False
    for label in CREDENTIAL_ORDER:
        if stop_writes or runnable_expected <= completed:
            break
        credential = read_credential(label)
        request_id += 1
        context = (
            load_position_context(token, credential, request_id)
            if any(case.requires_live_position or case.requires_isolated_position for case in runnable_cases)
            else {}
        )
        for raw_case in runnable_cases:
            if raw_case.name in completed:
                continue
            case = contextualize_case(raw_case, context)
            if case is None:
                output.append({"case": raw_case.name, "credential": label, "skipped": "missing required live/isolated position"})
                print(json.dumps(output[-1], ensure_ascii=False), flush=True)
                continue
            row: dict[str, Any] = {"case": case.name, "credential": label}
            try:
                result, request_id = run_preview_confirm(
                    token=token,
                    case=case,
                    credential=credential,
                    prices=prices,
                    request_id=request_id + 1,
                )
                row["result"] = result
                cleanup_rows, request_id = cleanup_for_result(
                    token=token,
                    source_case=case,
                    source_result=result,
                    credential=credential,
                    prices=prices,
                    request_id=request_id + 1,
                )
                if cleanup_rows:
                    row["cleanup"] = cleanup_rows
                stop_writes = _needs_manual_review(result, cleanup_rows, action=_confirmation_action(case))
            except Exception as exc:
                stop_writes = True
                failure = {
                    "exception": f"{type(exc).__name__}: {exc}",
                    "classification": "实现问题" if isinstance(exc, ValueError) else "官方api问题",
                }
                row["cleanup_error" if "result" in row else "result"] = failure
            if stop_writes:
                row["manual_review_required"] = True
            output.append(row)
            print(json.dumps(row, ensure_ascii=False), flush=True)
            receipt = _confirmation_receipt(row["result"], action=_confirmation_action(case))
            if not stop_writes and receipt is not None and receipt[0]["class"] == "accepted":
                completed.add(raw_case.name)
            for cleanup in row.get("cleanup", []):
                if cleanup.get("terminal") is True:
                    completed.add(str(cleanup["case"]))
            if stop_writes:
                break
    RESULT_PATH.write_text(json.dumps(output, ensure_ascii=False, indent=2))
    missing = sorted(expected_cases - completed)
    print(json.dumps({"total_cases": len(expected_cases), "passed": len(completed), "missing": missing, "result_path": str(RESULT_PATH), "manual_review_required": stop_writes}, ensure_ascii=False))
    return 1 if missing or stop_writes else 0


if __name__ == "__main__":
    raise SystemExit(main())
