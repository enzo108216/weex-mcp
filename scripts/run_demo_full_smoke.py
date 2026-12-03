#!/usr/bin/env python3
"""Run an end-to-end WEEX futures-demo smoke through the local MCP service.

Credentials are read with getpass and only stored in this process. The private
transport has a hard allowlist so an accidental live Account/Trade request is
blocked before any network call.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
from uuid import uuid4

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))

from weex_mcp.adapters.account import WeexAccountRestAdapter
from weex_mcp.adapters.market import WeexMarketRestAdapter
from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
from weex_mcp.audit import MemoryAuditSink
from weex_mcp.secret_provider import RequestSecretProvider
from weex_mcp.service import McpService, build_default_service
from weex_mcp.settings import Settings
from weex_mcp.tenant_context import TenantContext

ALLOWED_DEMO_PRIVATE_REQUESTS = frozenset(
    {
        ("GET", "/capi/v3/account/accountConfig"),
        ("GET", "/capi/v3/sim/balance"),
        ("GET", "/capi/v3/sim/position/allPosition"),
        ("GET", "/capi/v3/sim/order/history"),
        ("POST", "/capi/v3/sim/order"),
    }
)


REQUIRED_DEMO_TOOLS = frozenset(
    {
        "market_get_symbol_price", "market_get_depth", "market_get_klines", "market_get_exchange_info",
        "account_get_balance", "account_get_positions", "account_get_orders", "account_get_trades", "account_get_bills",
        "trade_preview_order", "trade_confirm_order", "trade_preview_cancel_order",
        "trade_preview_leverage", "trade_preview_margin_mode",
    }
)


class SmokeFailure(RuntimeError):
    pass


class DemoOnlyPrivateTransport:
    """Prepared-request transport that blocks every non-demo private path."""

    allowed_requests = ALLOWED_DEMO_PRIVATE_REQUESTS

    def __init__(self, *, delegate: Callable[[dict[str, Any], float], bytes] | None = None):
        self._delegate = delegate or _send_prepared
        self.calls: list[tuple[str, str]] = []

    def __call__(self, prepared: dict[str, Any], timeout_seconds: float) -> bytes:
        method = str(prepared.get("method") or "").upper()
        path = urlsplit(str(prepared.get("url") or "")).path
        request_key = (method, path)
        if request_key not in self.allowed_requests:
            raise RuntimeError(f"blocked non-demo private request: {method} {path}")
        self.calls.append(request_key)
        return self._delegate(prepared, timeout_seconds)


def _send_prepared(prepared: dict[str, Any], timeout_seconds: float) -> bytes:
    request = Request(
        url=prepared["url"],
        method=prepared["method"],
        data=prepared.get("data"),
        headers=dict(prepared.get("headers") or {}),
    )
    with urlopen(request, timeout=timeout_seconds) as response:
        return response.read()


def assert_secret_free(value: Any, secrets: Iterable[str]) -> None:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
    if any(secret and secret in encoded for secret in secrets):
        raise RuntimeError("credential material was found in the smoke report")


def _credential_argument(*, api_key: str, api_secret: str, api_passphrase: str) -> dict[str, Any]:
    return {
        "type": "plaintext",
        "api_key": api_key,
        "api_secret": api_secret,
        "api_passphrase": api_passphrase,
    }


def _call_tool(
    service: McpService,
    context: TenantContext,
    name: str,
    arguments: dict[str, Any],
    *,
    request_id: str | None = None,
) -> dict[str, Any]:
    response = service.handle_jsonrpc(
        {
            "jsonrpc": "2.0",
            "id": request_id or f"smoke_{uuid4().hex[:12]}",
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        context=context,
    )
    if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
        raise SmokeFailure(f"{name} returned an invalid MCP response")
    return dict(response["result"])


def _expect_ok(result: dict[str, Any], *, tool: str) -> dict[str, Any]:
    if result.get("ok") is not True:
        error = result.get("error") if isinstance(result.get("error"), dict) else {}
        raise SmokeFailure(f"{tool} failed: {error.get('code', 'unknown')} - {error.get('message', 'unknown error')}")
    return result


def _expect_local_rejection(result: dict[str, Any], *, tool: str) -> str:
    if result.get("ok") is not False:
        raise SmokeFailure(f"{tool} unexpectedly succeeded for an unsupported demo capability")
    error = result.get("error") if isinstance(result.get("error"), dict) else {}
    code = str(error.get("code") or "")
    if code not in {"invalid_arguments", "missing_fields"}:
        raise SmokeFailure(f"{tool} returned unexpected rejection code: {code or 'missing'}")
    return code


def _data(result: dict[str, Any]) -> dict[str, Any]:
    value = result.get("data")
    return dict(value) if isinstance(value, dict) else {}


def _walk_mappings(value: Any):
    if isinstance(value, Mapping):
        yield value
        for item in value.values():
            yield from _walk_mappings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _walk_mappings(item)


def _exchange_order_id(value: Any) -> str | None:
    if type(value) not in (str, int):
        return None
    text = str(value)
    if not (0 < len(text) <= 19 and text.isascii() and text.isdigit() and text[0] != "0"):
        return None
    return text if int(text) <= 2**63 - 1 else None


def _find_order(history_result: dict[str, Any], *, order_id: str, client_order_id: str) -> dict[str, Any] | None:
    rows = _data(history_result).get("orders")
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise SmokeFailure("demo order history was not a valid list")
    found = None
    for row in rows:
        order_ids = [_exchange_order_id(row[key]) for key in ("orderId", "order_id") if key in row]
        client_ids = [row[key] for key in ("clientOrderId", "client_order_id", "newClientOrderId") if key in row]
        if order_id not in order_ids and client_order_id not in client_ids:
            continue
        if (
            found is not None or not order_ids or not client_ids
            or any(value != order_id for value in order_ids)
            or any(value != client_order_id for value in client_ids)
        ):
            raise SmokeFailure("demo order history contained conflicting identities")
        found = row
    return found


def _order_status(order: Mapping[str, Any] | None) -> str:
    if order is None:
        return "NOT_FOUND"
    for key in ("status", "state", "orderStatus", "order_status"):
        if order.get(key) not in (None, ""):
            return str(order[key]).upper()
    return "UNKNOWN"


def _demo_display_symbol(value: Any) -> str:
    if not isinstance(value, str) or not value.isascii() or not value.isalnum():
        return ""
    symbol = value.upper()
    return symbol[:-5] + "USDT" if symbol.endswith("SUSDT") else symbol


def _demo_quantity(value: Any) -> Decimal | None:
    if type(value) not in (str, int):
        return None
    try:
        quantity = Decimal(value)
    except InvalidOperation:
        return None
    return quantity if quantity.is_finite() and quantity >= 0 else None


def _position_exposure(positions_result: dict[str, Any], *, base_symbol: str) -> list[dict[str, str]]:
    target = _demo_display_symbol(base_symbol)
    positions = _data(positions_result).get("positions")
    if not isinstance(positions, list) or any(not isinstance(item, dict) for item in positions):
        raise SmokeFailure("demo positions were not a valid list")
    exposure: list[dict[str, str]] = []
    for item in positions:
        symbols = {_demo_display_symbol(item[key]) for key in ("symbol", "contractCode") if item.get(key) is not None}
        if len(symbols) != 1 or "" in symbols:
            raise SmokeFailure("demo position had an unverified symbol")
        symbol = next(iter(symbols))
        if symbol != target:
            continue
        quantities = [
            _demo_quantity(item[key]) for key in ("positionAmt", "positionAmount", "position", "quantity", "size", "total")
            if item.get(key) is not None
        ]
        if not quantities or None in quantities or len(set(quantities)) != 1:
            raise SmokeFailure("target demo position had an unverified quantity")
        if quantities[0] == 0:
            continue
        sides = {str(item[key]).upper() for key in ("positionSide", "holdSide", "side") if item.get(key) is not None}
        if sides not in ({"LONG"}, {"SHORT"}):
            raise SmokeFailure("target demo position had an unverified side")
        exposure.append({"symbol": symbol, "side": next(iter(sides)), "quantity": str(quantities[0])})
    return sorted(exposure, key=lambda item: (item["symbol"], item["side"], item["quantity"]))


def _history_call(service: McpService, context: TenantContext, credential: dict[str, Any], *, demo_symbol: str) -> dict[str, Any]:
    return _expect_ok(
        _call_tool(
            service,
            context,
            "account_get_orders",
            {
                "market": "futures",
                "trading_mode": "demo",
                "status": "history",
                "symbol": demo_symbol,
                "limit": "20",
                "page": "0",
                "credential": credential,
            },
        ),
        tool="account_get_orders",
    )


def _wait_for_order(
    service: McpService,
    context: TenantContext,
    credential: dict[str, Any],
    *,
    demo_symbol: str,
    order_id: str,
    confirmation: dict[str, Any],
    attempts: int = 12,
) -> dict[str, Any] | None:
    expected_quantity = _demo_quantity(confirmation["quantity"])
    deadline = time.monotonic() + attempts * 0.5
    for attempt in range(attempts):
        if attempt and time.monotonic() >= deadline:
            break
        history = _history_call(service, context, credential, demo_symbol=demo_symbol)
        found = _find_order(history, order_id=order_id, client_order_id=confirmation["client_order_id"])
        if found is not None:
            if (
                not expected_quantity
                or _demo_display_symbol(found.get("symbol")) != _demo_display_symbol(confirmation["symbol"])
                or found.get("side") != confirmation["side"]
                or found.get("positionSide") != confirmation["position_side"]
            ):
                raise SmokeFailure("demo history did not match the submitted symbol and side")
            if found.get("status") not in ("NEW", "PARTIALLY_FILLED"):
                return found
            if found.get("executedQty") is not None:
                executed = _demo_quantity(found["executedQty"])
                if executed is None or executed > expected_quantity:
                    raise SmokeFailure("demo history showed an invalid executed quantity")
        if attempt + 1 < attempts:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))
    return None


def _require_demo_fill(
    service: McpService,
    context: TenantContext,
    credential: dict[str, Any],
    *,
    demo_symbol: str,
    result: dict[str, Any],
    confirmation: dict[str, Any],
) -> dict[str, Any]:
    exchange = result.get("result")
    client_id = confirmation["client_order_id"]
    if not isinstance(exchange, dict) or exchange.get("client_order_id") != client_id:
        raise SmokeFailure("demo order receipt did not identify the submitted order")
    order_id = _exchange_order_id(exchange.get("exchange_order_id"))
    if order_id is None:
        raise SmokeFailure("demo order receipt did not identify the submitted order")
    order = _wait_for_order(
        service, context, credential, demo_symbol=demo_symbol, order_id=order_id, confirmation=confirmation,
    )
    if order is None:
        raise SmokeFailure("submitted demo order did not reach a terminal status in history")
    expected_quantity = _demo_quantity(confirmation["quantity"])
    if (
        order.get("status") != "FILLED"
        or _demo_quantity(order.get("executedQty")) != expected_quantity
    ):
        raise SmokeFailure("demo history did not prove a full fill for the submitted symbol and side")
    return order


def _submit_demo_market_order(
    service: McpService,
    context: TenantContext,
    credential: dict[str, Any],
    *,
    symbol: str,
    side: str,
    position_side: str,
    quantity: str,
    label: str,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    client_order_id = f"mcpfull{label}{uuid4().hex[:12]}"
    order_arguments = {
        "market": "futures",
        "trading_mode": "demo",
        "symbol": symbol,
        "side": side,
        "position_side": position_side,
        "order_type": "MARKET",
        "quantity": quantity,
        "client_order_id": client_order_id,
        "credential": credential,
    }
    preview = _expect_ok(
        _call_tool(
            service,
            context,
            "trade_preview_order",
            order_arguments,
        ),
        tool="trade_preview_order",
    )
    confirmation = order_arguments | {
        "preview_id": preview["preview_id"],
        "confirmation": {"accepted": True},
    }
    unknown = f"{label} confirm outcome unknown for {symbol} {side} {position_side}; client order ID {client_order_id}"
    try:
        confirmed = _call_tool(service, context, "trade_confirm_order", confirmation)
    except OSError as exc:
        if not isinstance(exc, TimeoutError) and not isinstance(getattr(exc, "reason", None), TimeoutError):
            raise
        raise SmokeFailure(f"{unknown} (transport timeout)") from None
    outcome = confirmed.get("outcome")
    if isinstance(outcome, dict) and outcome.get("class") == "unknown":
        raise SmokeFailure(unknown)
    return preview, _expect_ok(confirmed, tool="trade_confirm_order"), confirmation


def run_full_smoke(*, api_key: str, api_secret: str, api_passphrase: str, symbol: str, quantity: str) -> dict[str, Any]:
    secrets = (api_key, api_secret, api_passphrase)
    if any(not value for value in secrets):
        raise SmokeFailure("all three credential values are required")
    expected_quantity = _demo_quantity(quantity)
    if not expected_quantity:
        raise SmokeFailure("demo quantity must be positive")

    provider = RequestSecretProvider()
    private_transport = DemoOnlyPrivateTransport()
    market_adapter = WeexMarketRestAdapter(timeout_seconds=10.0)
    account_adapter = WeexAccountRestAdapter(
        secret_provider=provider,
        timeout_seconds=10.0,
        transport=private_transport,
    )
    trade_adapter = WeexTradeRestAdapter(
        secret_provider=provider,
        timeout_seconds=10.0,
        transport=private_transport,
        market_adapter=market_adapter,
    )
    audit_sink = MemoryAuditSink()
    service = build_default_service(
        settings=Settings(trade_enabled=True, market_timeout_seconds=10.0, account_timeout_seconds=10.0),
        market_adapter=market_adapter,
        account_adapter=account_adapter,
        secret_provider=provider,
        trade_adapter=trade_adapter,
        audit_sink=audit_sink,
    )
    context = TenantContext(tenant_id="demo-smoke", user_id="demo-smoke", session_id=f"session-{uuid4().hex[:12]}")
    credential = _credential_argument(
        api_key=api_key,
        api_secret=api_secret,
        api_passphrase=api_passphrase,
    )
    normalized_symbol = symbol.upper().replace("-", "").replace("/", "")
    demo_symbol = normalized_symbol[:-4] + "SUSDT" if normalized_symbol.endswith("USDT") else normalized_symbol

    listed = service.handle_jsonrpc({"jsonrpc": "2.0", "id": "smoke-list", "method": "tools/list", "params": {}}, context=context)
    listing = listed.get("result") if isinstance(listed, dict) else None
    tools = listing.get("tools") if isinstance(listing, dict) else None
    if not isinstance(tools, list) or any(not isinstance(tool, dict) or not isinstance(tool.get("name"), str) for tool in tools):
        raise SmokeFailure("tools/list returned an invalid catalog")
    tool_names = {tool["name"] for tool in tools}
    missing = REQUIRED_DEMO_TOOLS - tool_names
    if missing:
        raise SmokeFailure(f"tools/list is missing required demo tools: {', '.join(sorted(missing))}")

    market_results: dict[str, dict[str, Any]] = {}
    for market in ("spot", "futures"):
        calls = {
            "price": ("market_get_symbol_price", {"market": market, "symbol": normalized_symbol}),
            "depth": ("market_get_depth", {"market": market, "symbol": normalized_symbol, "limit": "15"}),
            "klines": (
                "market_get_klines",
                {"market": market, "symbol": normalized_symbol, "interval": "1m", **({"limit": "20"} if market == "futures" else {})},
            ),
            "exchange_info": ("market_get_exchange_info", {"market": market, "symbol": normalized_symbol}),
        }
        market_results[market] = {}
        for label, (tool, arguments) in calls.items():
            result = _expect_ok(_call_tool(service, context, tool, arguments), tool=tool)
            data = _data(result)
            market_results[market][label] = {
                "ok": True,
                "source": data.get("source"),
                "items": len(data.get("bids", [])) if label == "depth" else len(data.get("klines", [])) if label == "klines" else len(data.get("symbols", [])) if label == "exchange_info" else 1,
            }

    initial_balance = _expect_ok(
        _call_tool(service, context, "account_get_balance", {"market": "futures", "trading_mode": "demo", "credential": credential}),
        tool="account_get_balance",
    )
    initial_positions = _expect_ok(
        _call_tool(service, context, "account_get_positions", {"market": "futures", "trading_mode": "demo", "credential": credential}),
        tool="account_get_positions",
    )
    try:
        initial_exposure = _position_exposure(initial_positions, base_symbol=normalized_symbol)
    except SmokeFailure as exc:
        raise SmokeFailure(f"could not verify the target demo baseline: {exc}") from exc
    if initial_exposure:
        raise SmokeFailure("target demo baseline is not flat; use a dedicated, flat position before opening")
    initial_history = _history_call(service, context, credential, demo_symbol=demo_symbol)

    unsupported_cases = [
        ("account_get_balance", {"market": "spot", "trading_mode": "demo", "credential": credential}),
        ("account_get_positions", {"market": "spot", "trading_mode": "demo", "credential": credential}),
        ("account_get_orders", {"market": "spot", "trading_mode": "demo", "status": "history", "symbol": normalized_symbol, "credential": credential}),
        ("account_get_trades", {"market": "futures", "trading_mode": "demo", "symbol": demo_symbol, "credential": credential}),
        ("account_get_bills", {"market": "futures", "trading_mode": "demo", "bill_type": "income", "credential": credential}),
        ("trade_preview_order", {"market": "spot", "trading_mode": "demo", "symbol": normalized_symbol, "side": "BUY", "order_type": "MARKET", "quantity": quantity, "client_order_id": "unsupported-spot-demo", "credential": credential}),
        ("trade_preview_cancel_order", {"market": "futures", "trading_mode": "demo", "symbol": normalized_symbol, "order_id": "unsupported-demo-order", "credential": credential}),
        ("trade_preview_leverage", {"market": "futures", "trading_mode": "demo", "symbol": normalized_symbol, "margin_mode": "cross", "leverage": "2", "credential": credential}),
        ("trade_preview_margin_mode", {"market": "futures", "trading_mode": "demo", "symbol": normalized_symbol, "margin_mode": "cross", "credential": credential}),
    ]
    unsupported_results = []
    for tool, arguments in unsupported_cases:
        call_count = len(private_transport.calls)
        code = _expect_local_rejection(_call_tool(service, context, tool, arguments), tool=tool)
        if len(private_transport.calls) != call_count:
            raise SmokeFailure(f"{tool} reached a private endpoint before rejecting unsupported demo capability")
        unsupported_results.append({"tool": tool, "error_code": code, "network_calls": 0})

    try:
        _, open_result, open_confirmation = _submit_demo_market_order(
            service,
            context,
            credential,
            symbol=normalized_symbol,
            side="BUY",
            position_side="LONG",
            quantity=quantity,
            label="open",
        )
        open_order = _require_demo_fill(
            service, context, credential, demo_symbol=demo_symbol, result=open_result, confirmation=open_confirmation,
        )
        opened_exposure: list[dict[str, str]] = []
        deadline = time.monotonic() + 6.0
        for attempt in range(12):
            if attempt and time.monotonic() >= deadline:
                break
            opened_positions = _expect_ok(
                _call_tool(service, context, "account_get_positions", {"market": "futures", "trading_mode": "demo", "credential": credential}),
                tool="account_get_positions after open",
            )
            opened_exposure = _position_exposure(opened_positions, base_symbol=normalized_symbol)
            if opened_exposure or attempt == 11:
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(0.5, remaining))
        if (
            len(opened_exposure) != 1 or opened_exposure[0]["side"] != "LONG"
            or _demo_quantity(opened_exposure[0]["quantity"]) != expected_quantity
        ):
            raise SmokeFailure("target demo position delta did not match the verified open fill")

        _, close_result, close_confirmation = _submit_demo_market_order(
            service,
            context,
            credential,
            symbol=normalized_symbol,
            side="SELL",
            position_side="LONG",
            quantity=quantity,
            label="close",
        )
        close_order = _require_demo_fill(
            service, context, credential, demo_symbol=demo_symbol, result=close_result, confirmation=close_confirmation,
        )

        for attempt in range(12):
            final_positions = _expect_ok(
                _call_tool(service, context, "account_get_positions", {"market": "futures", "trading_mode": "demo", "credential": credential}),
                tool="account_get_positions final",
            )
            final_exposure = _position_exposure(final_positions, base_symbol=normalized_symbol)
            if final_exposure == initial_exposure:
                break
            if attempt < 11:
                time.sleep(0.5)
        else:
            raise SmokeFailure("target symbol exposure did not return to the initial snapshot after cleanup")
    except Exception as exc:
        raise SmokeFailure(f"demo order sequence requires manual review: {exc}") from exc

    open_exchange = dict(open_result.get("result") or {})
    close_exchange = dict(close_result.get("result") or {})
    report = {
        "ok": True,
        "scope": "local_mcp_with_weex_futures_demo",
        "tools": {"count": len(tools), "required_tools_available": True},
        "market": market_results,
        "account": {
            "balance_items": len(_data(initial_balance).get("balances", [])),
            "initial_position_items": len(list(_walk_mappings(_data(initial_positions).get("positions")))),
            "initial_history_mappings": len(list(_walk_mappings(_data(initial_history).get("orders")))),
        },
        "unsupported_demo": unsupported_results,
        "trade": {
            "open": {
                "exchange_order_id": open_exchange.get("exchange_order_id"),
                "client_order_id": open_exchange.get("client_order_id"),
                "history_status": _order_status(open_order),
            },
            "stateless_confirmation": {
                "server_side_cache": False,
                "replay_tested": False,
                "client_order_id_required": True,
            },
            "cleanup": {
                "exchange_order_id": close_exchange.get("exchange_order_id"),
                "client_order_id": close_exchange.get("client_order_id"),
                "history_status": _order_status(close_order),
            },
            "position": {
                "before": initial_exposure,
                "after": final_exposure,
                "restored": True,
            },
        },
        "private_requests": [{"method": method, "path": path} for method, path in private_transport.calls],
        "private_request_allowlist_enforced": all(call in ALLOWED_DEMO_PRIVATE_REQUESTS for call in private_transport.calls),
        "audit_events": len(audit_sink.events),
        "secret_leak_check": "passed",
    }
    assert_secret_free(report, secrets)
    return report


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run a full local MCP smoke against the WEEX futures demo API.")
    parser.add_argument("--execute-demo-orders", action="store_true", help="Required acknowledgement that two demo MARKET orders will be submitted.")
    parser.add_argument("--symbol", default="BTCUSDT")
    parser.add_argument("--quantity", default="0.001")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    if not args.execute_demo_orders:
        print("Refusing to run: pass --execute-demo-orders to authorize the demo open/cleanup pair.", file=sys.stderr)
        return 2
    api_key = getpass.getpass("WEEX demo API key: ")
    api_secret = getpass.getpass("WEEX demo secret key: ")
    api_passphrase = getpass.getpass("WEEX demo passphrase: ")
    secrets = (api_key, api_secret, api_passphrase)
    try:
        report = run_full_smoke(
            api_key=api_key,
            api_secret=api_secret,
            api_passphrase=api_passphrase,
            symbol=args.symbol,
            quantity=args.quantity,
        )
        assert_secret_free(report, secrets)
        print(json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    except BaseException as exc:
        failure = {"ok": False, "error_type": exc.__class__.__name__, "message": str(exc), "secret_leak_check": "passed"}
        try:
            assert_secret_free(failure, secrets)
        except RuntimeError:
            failure["message"] = "smoke failed; details suppressed because they contained credential material"
        print(json.dumps(failure, ensure_ascii=False, indent=2, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
