from __future__ import annotations

import unittest
from unittest.mock import patch
from urllib.parse import urlsplit


class RequestDescriptionTests(unittest.TestCase):
    def settings(self):
        from weex_mcp.settings import Settings

        return Settings(
            trade_enabled=True,
            spot_base_url="https://local-spot.weex.tech",
            futures_base_url="https://local-futures.weex.tech",
            request_locale="zh-CN",
        )

    def test_local_library_describes_market_account_and_trade_without_io(self):
        from weex_mcp.local import describe_request

        with (
            patch(
                "weex_mcp.adapters.account._sign",
                side_effect=AssertionError("account signing must not run"),
            ),
            patch(
                "weex_mcp.adapters.trade_rest._prepare_signed_request",
                side_effect=AssertionError("trade signing must not run"),
            ),
        ):
            market = describe_request(
                settings=self.settings(),
                name="market_get_symbol_price",
                arguments={"market": "spot", "symbol": "BTCUSDT"},
            )
            account = describe_request(
                settings=self.settings(),
                name="account_get_balance",
                arguments={"market": "futures", "trading_mode": "live"},
            )
            trade = describe_request(
                settings=self.settings(),
                name="trade_place_order",
                arguments={
                    "market": "spot",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "order_type": "MARKET",
                    "quantity": "1",
                    "client_order_id": "dry-run-1",
                },
            )

        self.assertEqual(market["method"], "GET")
        self.assertEqual(
            market["url"],
            "https://local-spot.weex.tech/api/v3/market/ticker/price?symbol=BTCUSDT",
        )
        self.assertEqual(market["query"], {"symbol": "BTCUSDT"})
        self.assertEqual(market["body"], {})
        self.assertEqual(market["headers"]["User-Agent"], "weex-mcp/0.1 public-market")
        self.assertNotIn("ACCESS-SIGN", market["headers"])

        self.assertEqual(account["method"], "GET")
        self.assertEqual(
            account["url"],
            "https://local-futures.weex.tech/capi/v3/account/balance",
        )
        self.assertEqual(account["headers"]["ACCESS-SIGN"], "***")
        self.assertEqual(
            account["headers"]["User-Agent"],
            "weex-mcp/0.1 account-readonly",
        )
        self.assertEqual(
            account["headers"]["ACCESS-TIMESTAMP"],
            "<generated-at-send>",
        )
        self.assertNotIn("credential", account)

        self.assertEqual(trade["method"], "POST")
        self.assertEqual(
            trade["url"],
            "https://local-spot.weex.tech/api/v3/order",
        )
        self.assertEqual(trade["body"]["newClientOrderId"], "dry-run-1")
        self.assertEqual(trade["headers"]["User-Agent"], "weex-mcp/0.1 trade")
        self.assertEqual(trade["headers"]["ACCESS-SIGN"], "***")

    def test_embedded_spot_order_description_matches_the_live_catalog(self):
        from weex_mcp.local import RequestDescriptionError, build_embedded_service, describe_request
        from weex_mcp.secret_provider import UnconfiguredSecretProvider

        settings = self.settings()
        service = build_embedded_service(settings=settings, secret_provider=UnconfiguredSecretProvider())
        discovery = service.handle_jsonrpc({"jsonrpc": "2.0", "id": "discover", "method": "server/discover", "params": {}})
        manifest = discovery["result"]["_meta"]["com.weex/mcp"]["compatibility"]
        selectors = {
            "market": "spot",
            "trading_mode": "live",
            "order_id": "123",
            "client_order_id": "fixture-1",
        }
        cases = (
            ("account_get_orders", {**selectors, "status": "single"}, "GET", {"orderId": "123"}),
            ("trade_cancel_order", selectors, "DELETE", {"orderId": "123", "origClientOrderId": "fixture-1"}),
        )
        with (
            patch("weex_mcp.adapters.account._sign", side_effect=AssertionError("must not sign")),
            patch("weex_mcp.adapters.trade_rest._prepare_signed_request", side_effect=AssertionError("must not sign")),
        ):
            for name, arguments, method, query in cases:
                with self.subTest(name=name):
                    description = describe_request(
                        settings=settings, name=name, arguments=arguments, runtime_profile="embedded",
                    )
                    self.assertEqual(description["method"], method)
                    self.assertEqual(urlsplit(description["url"]).path, "/api/v3/order")
                    self.assertEqual(description["query"], query)
                    self.assertEqual(description["headers"]["ACCESS-SIGN"], "***")
                    self.assertEqual(description["_meta"]["com.weex/mcp"]["compatibility"], manifest)
                    with self.assertRaises(RequestDescriptionError) as rejected:
                        describe_request(settings=settings, name=name, arguments=arguments)
                    self.assertEqual(rejected.exception.code, "invalid_arguments")

    def test_description_rejects_a_server_runtime_profile(self):
        from weex_mcp.local import RequestDescriptionError, describe_request

        with self.assertRaises(RequestDescriptionError) as rejected:
            describe_request(
                settings=self.settings(),
                name="market_get_symbol_price",
                arguments={"market": "spot", "symbol": "BTCUSDT"},
                runtime_profile="standalone",
            )
        self.assertEqual(rejected.exception.code, "invalid_runtime_profile")

    def test_spot_transfer_description_preserves_string_query_values_in_seconds(self):
        from weex_mcp.local import describe_request

        with patch("weex_mcp.adapters.account._sign", side_effect=AssertionError("must not sign")):
            result = describe_request(
                settings=self.settings(),
                name="account_get_transfer_records",
                arguments={
                    "market": "spot", "trading_mode": "live", "limit": "1000",
                    "after": "1799913600000", "before": "1800000000000",
                },
            )

        self.assertEqual(result["query"], {"limit": "1000", "after": "1800000000", "before": "1799913600"})
        self.assertEqual(
            result["url"],
            "https://local-spot.weex.tech/api/v3/account/transferRecords?limit=1000&after=1800000000&before=1799913600",
        )
        self.assertEqual(result["headers"]["ACCESS-SIGN"], "***")

    def test_spot_transfer_description_rejects_non_whole_second_bounds(self):
        from weex_mcp.local import RequestDescriptionError, describe_request

        for field in ("after", "before"):
            with self.subTest(field=field):
                with self.assertRaisesRegex(RequestDescriptionError, "whole-second") as rejected:
                    describe_request(
                        settings=self.settings(),
                        name="account_get_transfer_records",
                        arguments={"market": "spot", "trading_mode": "live", field: "1800000000001"},
                    )
                self.assertEqual(rejected.exception.code, "invalid_arguments")

    def test_only_spot_transfer_schema_documents_whole_second_bounds(self):
        from weex_mcp.tool_registry import build_default_registry

        schemas = {
            tool["name"]: tool["inputSchema"]["properties"]
            for tool in build_default_registry(enabled_modules={"account"}).list_tools()
        }
        transfer = schemas["account_get_transfer_records"]
        bills = schemas["account_get_bills"]
        for field, role in (("after", "lower"), ("before", "upper")):
            with self.subTest(field=field):
                self.assertIn(f"Inclusive {role} bound in Unix milliseconds", transfer[field]["description"])
                self.assertIn("multiples of 1000", transfer[field]["description"])
                self.assertNotIn("multiples of 1000", bills[field]["description"])

    def test_official_demo_describes_standard_routes_without_signing_or_transport(self):
        from weex_mcp.local import RequestDescriptionError, describe_request
        from weex_mcp.settings import Settings

        settings = Settings(trade_enabled=True, futures_base_url="https://api-sim.weex.com")
        with (
            patch("weex_mcp.adapters.account._sign", side_effect=AssertionError("must not sign")),
            patch("weex_mcp.adapters.trade_rest._prepare_signed_request",
                  side_effect=AssertionError("must not sign")),
        ):
            mode = {"market": "futures", "trading_mode": "demo"}
            balance = describe_request(settings=settings, name="account_get_balance", arguments=mode)
            positions = describe_request(settings=settings, name="account_get_positions", arguments=mode)
            history = describe_request(settings=settings, name="account_get_orders", arguments={
                **mode, "status": "history", "symbol": "ENSUSDT",
            })
            arguments = {
                **mode, "symbol": "ENSUSDT", "side": "BUY", "position_side": "LONG",
                "order_type": "MARKET", "quantity": "1", "client_order_id": "demo-native",
            }
            order = describe_request(settings=settings, name="trade_place_order", arguments=arguments)
            with self.assertRaises(RequestDescriptionError):
                describe_request(settings=settings, name="trade_place_order", arguments={
                    **arguments, "trading_mode": "live",
                })

        self.assertEqual(urlsplit(balance["url"]).path, "/capi/v3/account/balance")
        self.assertEqual(urlsplit(positions["url"]).path, "/capi/v3/account/position/allPosition")
        self.assertEqual(urlsplit(history["url"]).path, "/capi/v3/order/history")
        self.assertEqual(history["query"]["symbol"], "ENSUSDT")
        self.assertEqual(order["url"], "https://api-sim.weex.com/capi/v3/order")
        self.assertEqual(order["body"]["symbol"], "ENSUSDT")
        self.assertEqual(order["headers"]["ACCESS-SIGN"], "***")

    def test_official_demo_rejects_noncanonical_origin_spellings(self):
        from weex_mcp.settings import Settings, SettingsError

        for value in ("https://API-SIM.WEEX.COM", "https://api-sim.weex.com:443",
                      "https://api-sim.weex.com.", "https://api-sim.weex。com"):
            with self.subTest(value=value), self.assertRaisesRegex(SettingsError, "canonical"):
                Settings(futures_base_url=value)
        with self.assertRaisesRegex(SettingsError, "WEEX_SPOT_BASE_URL"):
            Settings(spot_base_url="https://api-sim.weex.com")

    def test_spot_post_only_uses_the_limit_order_wire_value_for_single_and_batch(self):
        from weex_mcp.local import describe_request

        order = {
            "symbol": "BTCUSDT",
            "side": "BUY",
            "order_type": "LIMIT",
            "quantity": "1",
            "price": "100",
            "time_in_force": "POST_ONLY",
            "client_order_id": "post-only",
        }
        mode = {"market": "spot", "trading_mode": "live"}
        single = describe_request(settings=self.settings(), name="trade_place_order", arguments={**mode, **order})
        batch = describe_request(
            settings=self.settings(), name="trade_place_batch_orders", arguments={**mode, "orders": [order]},
        )
        self.assertEqual(single["body"]["timeInForce"], "POST_ONLY")
        self.assertEqual(batch["body"]["orderList"][0]["timeInForce"], "POST_ONLY")

    def test_description_rejects_sensitive_and_non_request_tools(self):
        from weex_mcp.local import describe_request
        from weex_mcp.request_description import RequestDescriptionError

        cases = (
            (
                "account_get_balance",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "credential": {
                        "type": "credential_ref",
                        "key_id": "key",
                        "ref": "ref",
                    },
                },
            ),
            ("trade_" + "confirm_order", {}),
            ("partner_verify_referrals", {}),
            ("broker_oauth_generate_authorization_url", {}),
            ("unknown_tool", {}),
        )
        for name, arguments in cases:
            with self.subTest(name=name):
                with self.assertRaises(RequestDescriptionError):
                    describe_request(
                        settings=self.settings(),
                        name=name,
                        arguments=arguments,
                    )

    def test_description_rejects_simple_leverage_that_requires_live_state(self):
        from weex_mcp.local import describe_request
        from weex_mcp.request_description import RequestDescriptionError

        with self.assertRaises(RequestDescriptionError) as exc_info:
            describe_request(
                settings=self.settings(),
                name="trade_update_leverage",
                arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "margin_mode": "CROSS",
                    "leverage": "5",
                },
            )

        self.assertEqual(exc_info.exception.code, "description_requires_live_state")

    def test_all_local_read_and_direct_trade_routes_are_describable(self):
        from weex_mcp.local import describe_request

        read_cases = {
            "market_get_symbol_price": ({"market": "spot", "symbol": "BTCUSDT"}, "/api/v3/market/ticker/price"),
            "market_get_depth": ({"market": "spot", "symbol": "BTCUSDT", "limit": "15"}, "/api/v3/market/depth"),
            "market_get_klines": ({"market": "spot", "symbol": "BTCUSDT", "interval": "1m"}, "/api/v3/market/klines"),
            "market_get_exchange_info": ({"market": "spot", "symbol": "BTCUSDT"}, "/api/v3/exchangeInfo"),
            "market_get_server_time": ({"market": "futures"}, "/capi/v3/market/time"),
            "market_ping": ({"market": "spot"}, "/api/v3/ping"),
            "market_get_ticker_24h": ({"market": "spot", "symbol": "BTCUSDT"}, "/api/v3/market/ticker/24hr"),
            "market_get_book_ticker": ({"market": "futures", "symbol": "BTCUSDT"}, "/capi/v3/market/ticker/bookTicker"),
            "market_get_recent_trades": ({"market": "futures", "symbol": "BTCUSDT", "limit": "10"}, "/capi/v3/market/trades"),
            "market_get_funding_rate": ({"market": "futures", "mode": "current", "symbol": "BTCUSDT"}, "/capi/v3/market/premiumIndex"),
            "market_get_open_interest": ({"market": "futures", "symbol": "BTCUSDT"}, "/capi/v3/market/openInterest"),
            "market_get_advanced_klines": ({"market": "futures", "kind": "history", "symbol": "BTCUSDT", "interval": "1m"}, "/capi/v3/market/historyKlines"),
            "market_get_catalog": ({"market": "spot", "catalog": "coins"}, "/api/v3/coins"),
            "account_get_balance": ({"market": "spot", "trading_mode": "live"}, "/api/v3/account"),
            "account_get_positions": ({"market": "futures", "trading_mode": "live"}, "/capi/v3/account/position/allPosition"),
            "account_get_position": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT"}, "/capi/v3/account/position/singlePosition"),
            "account_get_orders": ({"market": "futures", "trading_mode": "live", "status": "open"}, "/capi/v3/openOrders"),
            "account_get_trades": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT"}, "/capi/v3/userTrades"),
            "account_get_bills": ({"market": "futures", "trading_mode": "live", "bill_type": "income"}, "/capi/v3/account/income"),
            "account_get_config": ({"market": "spot", "trading_mode": "live"}, "/api/v3/account"),
            "account_get_commission_rate": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT"}, "/capi/v3/account/commissionRate"),
            "account_get_symbol_config": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT"}, "/capi/v3/account/symbolConfig"),
            "account_get_conditional_orders": ({"market": "futures", "trading_mode": "live", "status": "open"}, "/capi/v3/openAlgoOrders"),
            "account_get_transfer_records": ({"market": "spot", "trading_mode": "live"}, "/api/v3/account/transferRecords"),
        }
        trade_cases = {
            "trade_place_order": ({"market": "spot", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY", "order_type": "MARKET", "quantity": "1", "client_order_id": "order-1"}, "/api/v3/order"),
            "trade_cancel_order": ({"market": "futures", "trading_mode": "live", "order_id": "1"}, "/capi/v3/order"),
            "trade_update_leverage": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "cross_leverage": "5"}, "/capi/v3/account/leverage"),
            "trade_set_margin_mode": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "margin_mode": "CROSS"}, "/capi/v3/account/marginType"),
            "trade_place_batch_orders": ({"market": "futures", "trading_mode": "live", "orders": [{"symbol": "BTCUSDT", "side": "BUY", "position_side": "LONG", "order_type": "MARKET", "quantity": "1", "client_order_id": "batch-1"}]}, "/capi/v3/batchOrders"),
            "trade_cancel_batch_orders": ({"market": "spot", "trading_mode": "live", "order_ids": ["1"]}, "/api/v3/order/batch"),
            "trade_cancel_open_orders": ({"market": "spot", "trading_mode": "live", "order_kind": "normal", "scope": "symbol", "symbol": "BTCUSDT"}, "/api/v3/openOrders"),
            "trade_place_conditional_order": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "SELL", "position_side": "LONG", "conditional_type": "STOP_MARKET", "quantity": "1", "trigger_price": "100", "client_algo_id": "algo-1"}, "/capi/v3/algoOrder"),
            "trade_cancel_conditional_order": ({"market": "futures", "trading_mode": "live", "order_id": "1"}, "/capi/v3/algoOrder"),
            "trade_place_tp_sl": ({"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "client_algo_id": "algo-2", "plan_type": "TAKE_PROFIT", "trigger_price": "100", "position_side": "LONG", "quantity_mode": "exact", "quantity": "1"}, "/capi/v3/placeTpSlOrder"),
            "trade_modify_tp_sl": ({"market": "futures", "trading_mode": "live", "order_id": "1", "trigger_price": "100"}, "/capi/v3/modifyTpSlOrder"),
            "trade_close_positions": ({"market": "futures", "trading_mode": "live", "scope": "all"}, "/capi/v3/closePositions"),
            "trade_adjust_position_margin": ({"market": "futures", "trading_mode": "live", "isolated_position_id": "1", "amount": "1", "adjustment": "increase"}, "/capi/v3/account/positionMargin"),
            "trade_set_auto_append_margin": ({"market": "futures", "trading_mode": "live", "position_id": "1", "enabled": True}, "/capi/v3/account/modifyAutoAppendMargin"),
        }

        self.assertEqual(len(read_cases), 24)
        self.assertEqual(len(trade_cases), 14)
        for name, (arguments, path) in {**read_cases, **trade_cases}.items():
            with self.subTest(name=name):
                description = describe_request(
                    settings=self.settings(),
                    name=name,
                    arguments=arguments,
                )
                self.assertEqual(urlsplit(description["url"]).path, path)
                manifest = description["_meta"]["com.weex/mcp"]["compatibility"]
                self.assertEqual(manifest["runtime_profile"], "local_user")
                self.assertTrue(manifest["trade_enabled"])


if __name__ == "__main__":
    unittest.main()
