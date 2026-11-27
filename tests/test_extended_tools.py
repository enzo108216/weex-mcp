import unittest


class FakeMarketAdapter:
    def get_symbol_price(self, *, market, symbol, price_type=None):
        return {"market": market, "symbol": symbol, "price": "1"}

    def get_depth(self, *, market, symbol, limit=None):
        return {"market": market, "symbol": symbol, "bids": [], "asks": [], "limit": limit}

    def get_klines(self, *, market, symbol, interval, start_time=None, end_time=None, limit=None):
        return {"market": market, "symbol": symbol, "interval": interval, "klines": []}

    def get_exchange_info(self, *, market, symbol=None):
        return {"market": market, "symbol": symbol, "symbols": []}


class FakeAccountAdapter:
    def get_balance(self, *, market, trading_mode, context):
        return {"market": market, "trading_mode": trading_mode, "balances": []}

    def get_positions(self, *, market, trading_mode, context, symbol=None):
        return {"market": market, "trading_mode": trading_mode, "positions": [], "symbol": symbol}

    def get_orders(self, *, market, trading_mode, context, status, **filters):
        return {"market": market, "trading_mode": trading_mode, "orders": [], "status": status, "filters": filters}

    def get_trades(self, *, market, trading_mode, context, **filters):
        return {"market": market, "trading_mode": trading_mode, "trades": [], "filters": filters}

    def get_bills(self, *, market, trading_mode, context, **filters):
        return {"market": market, "trading_mode": trading_mode, "bills": [], "filters": filters}


class ExtendedToolTests(unittest.TestCase):
    def _context(self):
        from tests.context_helpers import authenticated_context

        return authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a")

    def test_tools_list_contains_local_market_account_trade_surface(self):
        from weex_mcp.tool_registry import build_default_registry

        names = {tool["name"] for tool in build_default_registry().list_tools()}

        expected = {
            "market_get_symbol_price",
            "market_get_depth",
            "market_get_klines",
            "market_get_exchange_info",
            "account_get_balance",
            "account_get_positions",
            "account_get_orders",
            "account_get_trades",
            "account_get_bills",
            "trade_place_order",
            "trade_cancel_order",
            "trade_update_leverage",
            "trade_set_margin_mode",
        }
        self.assertTrue(expected.issubset(names))

    def test_market_depth_tool_uses_public_adapter_without_credential(self):
        from weex_mcp.service import build_default_service

        service = build_default_service(market_adapter=FakeMarketAdapter())
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "extended_market_1",
                "method": "tools/call",
                "params": {
                    "name": "market_get_depth",
                    "arguments": {"market": "spot", "symbol": "BTCUSDT", "limit": "15"},
                },
            },
            context=self._context(),
        )

        self.assertTrue(response["result"]["ok"])
        self.assertEqual(response["result"]["data"]["limit"], "15")

    def test_market_depth_missing_required_fields_returns_missing_fields(self):
        from weex_mcp.service import build_default_service

        service = build_default_service(market_adapter=FakeMarketAdapter())
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "extended_market_missing",
                "method": "tools/call",
                "params": {
                    "name": "market_get_depth",
                    "arguments": {"market": "spot"},
                },
            },
            context=self._context(),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "missing_fields")
        self.assertEqual(response["result"]["error"]["details"]["fields"], ["symbol"])

    def test_spot_kline_tool_rejects_futures_only_limit_before_adapter(self):
        from weex_mcp.service import build_default_service

        calls = []

        class RecordingAdapter(FakeMarketAdapter):
            def get_klines(self, **kwargs):
                calls.append(kwargs)
                return {"klines": []}

        response = build_default_service(market_adapter=RecordingAdapter()).handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "spot-kline-limit",
                "method": "tools/call",
                "params": {
                    "name": "market_get_klines",
                    "arguments": {
                        "market": "spot",
                        "symbol": "BTCUSDT",
                        "interval": "1m",
                        "limit": "10",
                    },
                },
            },
            context=self._context(),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "invalid_arguments")
        self.assertEqual(calls, [])

    def test_account_positions_tool_uses_user_data_adapter(self):
        from weex_mcp.service import build_default_service

        service = build_default_service(account_adapter=FakeAccountAdapter())
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "extended_account_1",
                "method": "tools/call",
                "params": {
                    "name": "account_get_positions",
                    "arguments": {
                        "market": "futures",
                        "trading_mode": "demo",
                        "symbol": "BTCUSDT",
                    },
                },
            },
            context=self._context(),
        )

        self.assertTrue(response["result"]["ok"])
        self.assertEqual(response["result"]["data"]["symbol"], "BTCUSDT")

    def test_account_balance_missing_required_fields_returns_missing_fields(self):
        from weex_mcp.service import build_default_service

        service = build_default_service(account_adapter=FakeAccountAdapter())
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "extended_account_missing",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {},
                },
            },
            context=self._context(),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "missing_fields")
        self.assertEqual(response["result"]["error"]["details"]["fields"], ["market", "trading_mode"])

    def test_account_tools_forward_endpoint_specific_pagination_and_bill_filters(self):
        from weex_mcp.service import build_default_service

        service = build_default_service(account_adapter=FakeAccountAdapter())
        orders = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "account-orders-page",
                "method": "tools/call",
                "params": {
                    "name": "account_get_orders",
                    "arguments": {
                        "market": "futures",
                        "trading_mode": "live",
                        "status": "history",
                        "page": "2",
                    },
                },
            },
            context=self._context(),
        )
        bills = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "account-bill-filters",
                "method": "tools/call",
                "params": {
                    "name": "account_get_bills",
                    "arguments": {
                        "market": "futures",
                        "trading_mode": "live",
                        "bill_type": "income",
                        "asset": "USDT",
                        "income_type": "position_funding",
                        "next_key_id": "99",
                        "next_key_time": "88",
                    },
                },
            },
            context=self._context(),
        )
        spot_bills = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "account-spot-bill-time-window",
                "method": "tools/call",
                "params": {
                    "name": "account_get_bills",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "bill_type": "account",
                        "after": "1700000000000",
                        "before": "1700000001000",
                    },
                },
            },
            context=self._context(),
        )

        self.assertEqual(orders["result"]["data"]["filters"]["page"], "2")
        for field, value in {
            "asset": "USDT",
            "income_type": "position_funding",
            "next_key_id": "99",
            "next_key_time": "88",
        }.items():
            self.assertEqual(bills["result"]["data"]["filters"][field], value)
        self.assertTrue(spot_bills["result"]["ok"], spot_bills["result"])
        self.assertEqual(spot_bills["result"]["data"]["filters"]["after"], "1700000000000")
        self.assertEqual(spot_bills["result"]["data"]["filters"]["before"], "1700000001000")
