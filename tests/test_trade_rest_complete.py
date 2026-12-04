import json
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError


class FakeSecretProvider:
    def resolve(self, *, invocation_context, required_capabilities):
        from weex_mcp.secret_provider import ResolvedWeexCredential

        return ResolvedWeexCredential(
            key_id="key_trade",
            api_key="AK_TEST",
            api_secret="SK_TEST",
            api_passphrase="PP_TEST",
            permissions=required_capabilities,
            fingerprint=invocation_context.credential_binding.credential_fingerprint,
            valid_until=invocation_context.credential_binding.valid_until,
        )


class FakeMarketRulesAdapter:
    def __init__(self, **extra_rules):
        self.extra_rules = extra_rules

    def get_exchange_info(self, *, market, symbol=None):
        rule = {"symbol": symbol or "BTCUSDT"}
        if market == "spot":
            rule.update({"status": "TRADING", "enableTrade": True, "stepSize": "0.001", "tickSize": "0.1", "minTradeAmount": "0.001"})
        else:
            rule.update({"quantityPrecision": 3, "pricePrecision": 1, "minOrderSize": "0.001", "minLeverage": 1, "maxLeverage": 100})
        return {"market": market, "symbols": [rule | self.extra_rules]}


class FixedFuturesCatalogAdapter:
    def __init__(self, symbol="BTCUSDT"):
        self.symbol = symbol

    def get_exchange_info(self, *, market, symbol=None):
        return {
            "market": market,
            "symbols": [
                {
                    "symbol": self.symbol,
                    "quantityPrecision": 3,
                    "pricePrecision": 1,
                    "minOrderSize": "0.001",
                    "minLeverage": 1,
                    "maxLeverage": 100,
                }
            ],
        }


class TradeRestCompleteTests(unittest.TestCase):
    def _plaintext_order(self):
        return {
            "market": "spot",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "side": "BUY",
            "order_type": "MARKET",
            "quantity": "1",
            "client_order_id": "permission-probe-1",
            "credential": {
                "type": "plaintext",
                "api_key": "AK_INLINE",
                "api_secret": "SK_INLINE",
                "api_passphrase": "PP_INLINE",
            },
        }

    def _call_tool(self, service, name, arguments, *, context=None):
        return service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": name,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
            context=context or self._context(),
            protocol_version="2025-11-25",
        )["result"]["structuredContent"]

    def test_preview_rejects_exchange_info_without_required_trading_rules(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.secret_provider import ResolvedWeexCredential

        class Provider:
            def resolve(self, *, invocation_context, required_capabilities):
                return ResolvedWeexCredential(
                    key_id="resolved-key", api_key="AK_TEST", api_secret="SK_TEST", api_passphrase="PP_TEST",
                    permissions=required_capabilities,
                    fingerprint=invocation_context.credential_binding.credential_fingerprint,
                    valid_until=invocation_context.credential_binding.valid_until,
                )

        class IncompleteExchangeInfo:
            def get_exchange_info(self, *, market, symbol=None):
                return {"market": market, "symbols": [{"symbol": symbol or "BTCUSDT"}]}

        adapter = WeexTradeRestAdapter(secret_provider=Provider(), market_adapter=IncompleteExchangeInfo())
        context = authenticated_context(
            tenant_id="t",
            user_id="u",
            session_id="s",
            credential_fingerprint="resolved-fp",
        )
        credential = Provider().resolve(
            invocation_context=context,
            required_capabilities=frozenset(
                {"trade.spot.place_order", "spotTrading"}
            ),
        )
        with self.assertRaises(Exception) as ctx:
            adapter.preview_order(
                arguments={"market": "spot", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY", "order_type": "MARKET", "quantity": "1", "client_order_id": "incomplete-rules-1"},
                credential=credential,
                                context=context,
            )
        self.assertEqual(getattr(ctx.exception, "code", None), "invalid_response")

    def _context(self):
        from tests.context_helpers import authenticated_context

        return authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a")

    def _credential_argument(self):
        return {"type": "credential_ref", "ref": "ref_trade", "key_id": "key_trade", "permissions": ["TRADE"]}

    def _credential(self):
        from weex_mcp.secret_provider import ResolvedWeexCredential

        return ResolvedWeexCredential(
            key_id="key_trade",
            api_key="AK_TEST",
            api_secret="SK_TEST",
            api_passphrase="PP_TEST",
            permissions=frozenset({"spotTrading", "futuresTrading"}),
            fingerprint="fp_credential",
            valid_until=3_000_000_000_000,
        )

    def _preview_record(self, preview_result, *, market, trading_mode):
        from weex_mcp.trade_execution import TradeExecution

        return TradeExecution(
            action=str(preview_result["summary"].get("action") or "order"),
            market=market,
            trading_mode=trading_mode,
            risk_signature=preview_result["risk_signature"],
            summary=preview_result["summary"],
            risk=preview_result["risk"],
        )

    def _adapter(self, response, captured, **settings):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        def transport(prepared, timeout):
            if "/capi/v3/account/symbolConfig" in prepared["url"]:
                return json.dumps(
                    [
                        {
                            "symbol": "BTCUSDT",
                            "marginType": "CROSSED",
                            "separatedType": "SEPARATED",
                            "crossLeverage": "5",
                            "isolatedLongLeverage": "1",
                            "isolatedShortLeverage": "1",
                        }
                    ]
                ).encode()
            captured.update(prepared)
            return json.dumps(response).encode()

        settings.setdefault("market_adapter", FakeMarketRulesAdapter())
        return WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=transport,
            time_func=lambda: 1234.567,
            **settings,
        )

    def test_spot_live_order_request(self):
        captured = {}
        adapter = self._adapter({"orderId": 1001, "clientOrderId": "mcp-client-id"}, captured)
        preview = adapter.preview_order(
            arguments={
                "market": "spot", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
                "order_type": "LIMIT", "quantity": "1", "price": "100", "time_in_force": "GTC", "client_order_id": "mcp-client-id",
            },
            credential=self._credential(), context=self._context(),
        )
        result = adapter.confirm_order(
            execution=self._preview_record(preview, market="spot", trading_mode="live"),
            credential=self._credential(), context=self._context(),
        )

        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["url"], "https://api-spot.weex.com/api/v3/order")
        self.assertNotIn("positionSide", captured["body"])
        self.assertEqual(captured["body"]["timeInForce"], "GTC")
        self.assertTrue(result["success"])

    def test_futures_live_order_request(self):
        captured = {}
        adapter = self._adapter({"orderId": "2001", "clientOrderId": "mcp-client-id", "success": True}, captured)
        preview = adapter.preview_order(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "SELL",
                "position_side": "SHORT", "order_type": "MARKET", "quantity": "0.01", "client_order_id": "mcp-client-id",
            },
            credential=self._credential(), context=self._context(),
        )
        adapter.confirm_order(
            execution=self._preview_record(preview, market="futures", trading_mode="live"),
            credential=self._credential(), context=self._context(),
        )

        self.assertEqual(captured["method"], "POST")
        self.assertEqual(captured["url"], "https://api-contract.weex.com/capi/v3/order")
        self.assertEqual(captured["body"]["positionSide"], "SHORT")
        self.assertEqual(captured["body"]["symbol"], "BTCUSDT")

    def test_futures_demo_orders_follow_the_configured_origin_and_symbol_rules(self):
        response = {"orderId": "2001", "clientOrderId": "mcp-client-id", "success": True}
        cases = (
            ("https://api-sim.weex.com", "BTCUSDT", "BTCUSDT", "BTCUSDT", "/capi/v3/order"),
            ("https://api-sim.weex.com", "ENSUSDT", "ENSUSDT", "ENSUSDT", "/capi/v3/order"),
            ("https://stg-api-contract.weex.tech", "BTCUSDT", "BTCUSDT", "BTCSUSDT", "/capi/v3/sim/order"),
        )
        for origin, symbol, catalog_symbol, wire_symbol, path in cases:
            with self.subTest(origin=origin, symbol=symbol):
                captured = {}
                adapter = self._adapter(
                    response, captured, futures_base_url=origin,
                    market_adapter=FixedFuturesCatalogAdapter(catalog_symbol),
                )
                preview = adapter.preview_order(
                    arguments={
                        "market": "futures", "trading_mode": "demo", "symbol": symbol, "side": "BUY",
                        "position_side": "LONG", "order_type": "LIMIT", "quantity": "0.001",
                        "price": "100", "time_in_force": "FOK", "client_order_id": "mcp-client-id",
                    },
                    credential=self._credential(), context=self._context(),
                )
                self.assertEqual(preview["summary"]["trading_mode"], "demo")
                self.assertEqual(preview["summary"]["endpoint"], path)
                self.assertEqual(preview["summary"]["request_body"]["symbol"], wire_symbol)
                self.assertFalse(captured)
                result = adapter.confirm_order(
                    execution=self._preview_record(preview, market="futures", trading_mode="demo"),
                    credential=self._credential(), context=self._context(),
                )
                self.assertEqual(captured["method"], "POST")
                self.assertEqual(captured["url"], origin + path)
                self.assertEqual(captured["body"]["symbol"], wire_symbol)
                self.assertEqual(captured["body"]["timeInForce"], "FOK")
                self.assertTrue(result["success"])

    def test_official_futures_demo_origin_rejects_live_orders_and_legacy_replay(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError

        response = {"orderId": "2001", "clientOrderId": "mcp-client-id", "success": True}
        arguments = {
            "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
            "position_side": "LONG", "order_type": "MARKET", "quantity": "0.001", "client_order_id": "mcp-client-id",
        }
        captured = {}
        legacy = self._adapter(response, {})
        official_demo = self._adapter(response, captured, futures_base_url="https://api-sim.weex.com")
        with self.assertRaisesRegex(ValueError, "simulation origin"):
            official_demo.preview_order(
                arguments=arguments, credential=self._credential(), context=self._context(),
            )
        for mode in ("live", "demo"):
            with self.subTest(mode=mode):
                old_preview = legacy.preview_order(
                    arguments={**arguments, "trading_mode": mode},
                    credential=self._credential(), context=self._context(),
                )
                with self.assertRaises(TradeMutationError) as error:
                    official_demo.confirm_order(
                        execution=self._preview_record(old_preview, market="futures", trading_mode=mode),
                        credential=self._credential(), context=self._context(),
                    )
                self.assertEqual(error.exception.outcome_class, "not_sent")
                self.assertFalse(error.exception.write_attempted)
        self.assertFalse(captured)

    def test_futures_order_confirm_requires_explicit_success_true(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError

        captured = {}
        adapter = self._adapter({"orderId": "2001", "clientOrderId": "mcp-client-id"}, captured)
        preview = adapter.preview_order(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
                "position_side": "LONG", "order_type": "MARKET", "quantity": "0.01", "client_order_id": "mcp-client-id",
            },
            credential=self._credential(), context=self._context(),
        )

        with self.assertRaises(TradeMutationError) as ctx:
            adapter.confirm_order(
                execution=self._preview_record(preview, market="futures", trading_mode="live"),
                credential=self._credential(), context=self._context(),
            )

        self.assertEqual(ctx.exception.outcome_class, "unknown")

    def test_futures_order_confirm_accepts_outer_success_with_nested_order(self):
        captured = {}
        adapter = self._adapter(
            {"success": True, "data": {"orderId": "2002", "clientOrderId": "mcp-client-id"}},
            captured,
        )
        preview = adapter.preview_order(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
                "position_side": "LONG", "order_type": "MARKET", "quantity": "0.01", "client_order_id": "mcp-client-id",
            },
            credential=self._credential(), context=self._context(),
        )

        result = adapter.confirm_order(
            execution=self._preview_record(preview, market="futures", trading_mode="live"),
            credential=self._credential(), context=self._context(),
        )

        self.assertEqual(result["exchange_order_id"], "2002")
        self.assertTrue(result["success"])

    def test_order_confirmation_rejects_a_mismatched_returned_client_id(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError

        captured = {}
        adapter = self._adapter(
            {"success": True, "data": {"orderId": "2003", "clientOrderId": "another-client-id"}},
            captured,
        )
        preview = adapter.preview_order(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
                "position_side": "LONG", "order_type": "MARKET", "quantity": "0.01", "client_order_id": "mcp-client-id",
            },
            credential=self._credential(), context=self._context(),
        )

        with self.assertRaises(TradeMutationError) as ctx:
            adapter.confirm_order(
                execution=self._preview_record(preview, market="futures", trading_mode="live"),
                credential=self._credential(), context=self._context(),
            )
        self.assertEqual(ctx.exception.outcome_class, "unknown")

    def test_futures_cancel_confirmation_rejects_a_mismatched_returned_identifier(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        captured = {}
        adapter = self._adapter({"success": True, "orderId": "2"}, captured)
        execution = TradeExecution(
            action="cancel_order",
            market="futures",
            trading_mode="live",
            summary={
                "action": "cancel_order",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/order",
                "request_query": {"orderId": "1"},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        with self.assertRaises(TradeMutationError) as ctx:
            adapter.confirm_cancel_order(
                execution=execution,
                credential=self._credential(), context=self._context(),
            )
        self.assertEqual(ctx.exception.outcome_class, "unknown")

    def test_spot_preview_enforces_max_trade_amount_boundary(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        class SpotCatalog:
            def get_exchange_info(self, *, market, symbol=None):
                return {
                    "market": market,
                    "symbols": [{
                        "symbol": symbol or "BTCUSDT",
                        "status": "TRADING",
                        "enableTrade": True,
                        "stepSize": "0.001",
                        "tickSize": "0.1",
                        "minTradeAmount": "0.001",
                        "maxTradeAmount": "2",
                    }],
                }

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=SpotCatalog(),
        )
        base_arguments = {
            "market": "spot", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
            "order_type": "MARKET", "client_order_id": "mcp-client-id",
        }

        preview = adapter.preview_order(
            arguments=base_arguments | {"quantity": "2"},
            credential=self._credential(), context=self._context(),
        )
        self.assertEqual(preview["summary"]["quantity"], "2")

        with self.assertRaises(ValueError) as ctx:
            adapter.preview_order(
                arguments=base_arguments | {"quantity": "2.001"},
                credential=self._credential(), context=self._context(),
            )
        self.assertIn("maximum", str(ctx.exception))

    def test_spot_limit_preview_rejects_live_usdt_order_below_five_usdt(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        class SpotUsdtCatalog:
            def get_exchange_info(self, *, market, symbol=None):
                return {
                    "market": market,
                    "symbols": [
                        {
                            "symbol": symbol or "BTCUSDT",
                            "status": "TRADING",
                            "enableTrade": True,
                            "quoteAsset": "USDT",
                            "stepSize": "0.000001",
                            "tickSize": "0.01",
                            "minTradeAmount": "0.000002",
                        }
                    ],
                }

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=SpotUsdtCatalog(),
        )

        with self.assertRaises(ValueError) as ctx:
            adapter.preview_order(
                arguments={
                    "market": "spot",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "order_type": "LIMIT",
                    "quantity": "0.000002",
                    "price": "58362.79",
                    "time_in_force": "GTC",
                    "client_order_id": "spot-min-value",
                },
                credential=self._credential(),
                                context=self._context(),
            )

        self.assertIn("5 USDT", str(ctx.exception))

    def test_futures_preview_enforces_max_order_size_boundary(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        class FuturesCatalog:
            def get_exchange_info(self, *, market, symbol=None):
                return {
                    "market": market,
                    "symbols": [{
                        "symbol": symbol or "BTCUSDT",
                        "quantityPrecision": 3,
                        "pricePrecision": 1,
                        "minOrderSize": "0.001",
                        "maxOrderSize": "1",
                    }],
                }

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FuturesCatalog(),
        )
        base_arguments = {
            "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
            "position_side": "LONG", "order_type": "MARKET", "client_order_id": "mcp-client-id",
        }

        preview = adapter.preview_order(
            arguments=base_arguments | {"quantity": "1"},
            credential=self._credential(), context=self._context(),
        )
        self.assertEqual(preview["summary"]["quantity"], "1")

        with self.assertRaises(ValueError) as ctx:
            adapter.preview_order(
                arguments=base_arguments | {"quantity": "1.001"},
                credential=self._credential(), context=self._context(),
            )
        self.assertIn("maximum", str(ctx.exception))

    def test_futures_market_open_limit_applies_to_standard_single_orders(self):
        cases = (
            ("https://api-contract.weex.com", "live"),
            ("https://api-sim.weex.com", "demo"),
            ("https://stg-api-sim.weex.tech", "demo"),
        )
        for origin, mode in cases:
            captured = {}
            adapter = self._adapter(
                {}, captured, futures_base_url=origin,
                market_adapter=FakeMarketRulesAdapter(maxOrderSize="0.01", marketOpenLimitSize="0.005"),
            )
            for side, position_side in (("BUY", "LONG"), ("SELL", "SHORT")):
                with self.subTest(origin=origin, side=side, position_side=position_side):
                    arguments = {
                        "market": "futures", "trading_mode": mode, "symbol": "BTCUSDT",
                        "side": side, "position_side": position_side, "order_type": "MARKET",
                        "quantity": "0.005", "client_order_id": "market-open-limit",
                    }
                    preview = adapter.preview_order(
                        arguments=arguments, credential=self._credential(), context=self._context(),
                    )
                    self.assertEqual(preview["summary"]["request_body"]["quantity"], "0.005")
                    with self.assertRaisesRegex(ValueError, "maximum market opening size"):
                        adapter.preview_order(
                            arguments=arguments | {"quantity": "0.006"},
                            credential=self._credential(), context=self._context(),
                        )
            self.assertEqual(captured, {})

    def test_futures_market_open_limit_preserves_other_single_orders(self):
        cases = (
            ("https://api-contract.weex.com", {"side": "SELL", "position_side": "LONG"}),
            ("https://api-contract.weex.com", {"side": "BUY", "position_side": "SHORT"}),
            ("https://api-contract.weex.com", {"order_type": "LIMIT", "price": "69000", "time_in_force": "GTC"}),
            ("https://stg-api-contract.weex.tech", {"trading_mode": "demo"}),
            ("https://api-contract.weex.com", {"market": "spot", "position_side": None}),
        )
        for origin, overrides in cases:
            with self.subTest(origin=origin, order=overrides):
                adapter = self._adapter(
                    {}, {}, futures_base_url=origin,
                    market_adapter=FakeMarketRulesAdapter(maxOrderSize="0.01", marketOpenLimitSize="0.005"),
                )
                arguments = {
                    "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT",
                    "side": "BUY", "position_side": "LONG", "order_type": "MARKET",
                    "quantity": "0.006", "client_order_id": "outside-market-open-limit",
                } | overrides
                preview = adapter.preview_order(
                    arguments=arguments, credential=self._credential(), context=self._context(),
                )
                self.assertEqual(preview["summary"]["request_body"]["quantity"], "0.006")

    def test_futures_market_open_limit_applies_to_each_batch_leg(self):
        captured = {}
        adapter = self._adapter(
            {}, captured,
            market_adapter=FakeMarketRulesAdapter(maxOrderSize="0.01", marketOpenLimitSize="0.005"),
        )
        opening_order = {
            "symbol": "BTCUSDT", "side": "BUY", "position_side": "LONG", "order_type": "MARKET",
            "quantity": "0.005", "client_order_id": "batch-market-open",
        }
        closing_order = opening_order | {
            "side": "SELL", "quantity": "0.006", "client_order_id": "batch-market-close",
        }
        common = {"market": "futures", "trading_mode": "live"}
        preview = adapter.preview_mutation(
            action="batch_order", arguments=common | {"orders": [closing_order, opening_order]},
            credential=self._credential(), context=self._context(),
        )
        body = preview["summary"]["request_body"]
        self.assertEqual([order["quantity"] for order in body["batchOrders"]], ["0.006", "0.005"])
        with self.assertRaisesRegex(ValueError, "maximum market opening size"):
            adapter.preview_mutation(
                action="batch_order",
                arguments=common | {"orders": [closing_order, opening_order | {"quantity": "0.006"}]},
                credential=self._credential(), context=self._context(),
            )
        self.assertEqual(captured, {})

    def test_futures_order_preview_accepts_real_catalog_shape_without_spot_status_fields(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FixedFuturesCatalogAdapter(),
        )
        preview = adapter.preview_order(
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "position_side": "LONG",
                "order_type": "MARKET",
                "quantity": "0.01",
                "client_order_id": "mcp-client-id",
            },
            credential=self._credential(),
                        context=self._context(),
        )

        self.assertEqual(preview["summary"]["request_body"]["symbol"], "BTCUSDT")

    def test_leverage_preview_rejects_unknown_symbol_and_catalog_range_violations(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FixedFuturesCatalogAdapter(),
        )
        base = {
            "market": "futures",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "margin_mode": "cross",
            "leverage": "5",
        }
        for arguments in (
            base | {"symbol": "NOTAREALSYMBOL"},
            base | {"leverage": "0.5"},
            base | {"leverage": "101"},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    adapter.preview_leverage(
                        arguments=arguments,
                        credential=self._credential(),
                                                context=self._context(),
                    )

    def test_margin_mode_preview_rejects_unknown_symbol(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FixedFuturesCatalogAdapter(),
        )
        with self.assertRaises(ValueError):
            adapter.preview_margin_mode(
                arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "NOTAREALSYMBOL",
                    "margin_mode": "cross",
                },
                credential=self._credential(),
                                context=self._context(),
            )

    def test_spot_and_futures_live_cancel_requests(self):
        for market, expected_url, response in (
            ("spot", "https://api-spot.weex.com/api/v3/order?orderId=1001", {"orderId": 1001, "status": "CANCELED"}),
            (
                "futures",
                "https://api-contract.weex.com/capi/v3/order?origClientOrderId=client-1",
                {"orderId": "1001", "origClientOrderId": "client-1", "success": True},
            ),
        ):
            with self.subTest(market=market):
                captured = {}
                adapter = self._adapter(response, captured)
                arguments = {"market": market, "trading_mode": "live", "symbol": "BTCUSDT"}
                arguments["order_id" if market == "spot" else "client_order_id"] = "1001" if market == "spot" else "client-1"
                preview = adapter.preview_cancel_order(
                    arguments=arguments, credential=self._credential(), context=self._context()
                )
                result = adapter.confirm_cancel_order(
                    execution=self._preview_record(preview, market=market, trading_mode="live"), credential=self._credential(),
                    context=self._context(),
                )
                self.assertEqual(captured["method"], "DELETE")
                self.assertEqual(captured["url"], expected_url)
                self.assertTrue(result["success"])

    def test_cancel_request_does_not_require_or_drop_symbol_and_second_identity(self):
        captured = {}
        adapter = self._adapter({"orderId": "1001", "origClientOrderId": "client-1", "success": True}, captured)
        preview = adapter.preview_cancel_order(
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "order_id": "1001",
                "client_order_id": "client-1",
            },
            credential=self._credential(), context=self._context(),
        )
        self.assertEqual(preview["summary"]["request_query"], {"orderId": "1001", "origClientOrderId": "client-1"})
        adapter.confirm_cancel_order(
            execution=self._preview_record(preview, market="futures", trading_mode="live"),
            credential=self._credential(), context=self._context(),
        )
        self.assertIn("?orderId=1001&origClientOrderId=client-1", captured["url"])

    def test_cancel_rejects_non_numeric_or_out_of_range_order_id_before_transport(self):
        for order_id in ("order-1", "9223372036854775808"):
            with self.subTest(order_id=order_id):
                captured = {}
                adapter = self._adapter({"success": True}, captured)
                with self.assertRaises(ValueError):
                    adapter.preview_cancel_order(
                        arguments={"market": "spot", "trading_mode": "live", "order_id": order_id},
                        credential=self._credential(), context=self._context(),
                    )
                self.assertEqual(captured, {})

    def test_futures_cancel_requires_explicit_success_boolean(self):
        captured = {}
        adapter = self._adapter({"data": {"status": "CANCELED"}}, captured)
        preview = adapter.preview_cancel_order(
            arguments={"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "order_id": "1001"},
            credential=self._credential(), context=self._context(),
        )

        from weex_mcp.adapters.trade_guard import TradeMutationError

        with self.assertRaises(TradeMutationError) as ctx:
            adapter.confirm_cancel_order(
                execution=self._preview_record(preview, market="futures", trading_mode="live"),
                credential=self._credential(), context=self._context(),
            )
        self.assertEqual(ctx.exception.outcome_class, "unknown")

    def test_futures_cancel_by_client_id_accepts_staging_identity_only_response(self):
        captured = {}
        adapter = self._adapter(
            {
                "orderId": None,
                "origClientOrderId": "client-1",
                "success": True,
                "errorCode": None,
                "errorMessage": None,
            },
            captured,
        )
        preview = adapter.preview_cancel_order(
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "client_order_id": "client-1",
            },
            credential=self._credential(),
                        context=self._context(),
        )

        result = adapter.confirm_cancel_order(
            execution=self._preview_record(preview, market="futures", trading_mode="live"),
            credential=self._credential(),
                        context=self._context(),
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["client_order_id"], "client-1")
        self.assertIsNone(result["exchange_order_id"])

    def test_spot_cancel_by_client_id_accepts_staging_identity_only_response(self):
        captured = {}
        adapter = self._adapter(
            {
                "origClientOrderId": "client-1",
                "status": "CANCELED",
            },
            captured,
        )
        preview = adapter.preview_cancel_order(
            arguments={
                "market": "spot",
                "trading_mode": "live",
                "client_order_id": "client-1",
            },
            credential=self._credential(),
                        context=self._context(),
        )

        result = adapter.confirm_cancel_order(
            execution=self._preview_record(preview, market="spot", trading_mode="live"),
            credential=self._credential(),
                        context=self._context(),
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["client_order_id"], "client-1")
        self.assertIsNone(result["exchange_order_id"])

    def test_spot_cancel_client_id_only_response_still_requires_matching_identity(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError

        for response in (
            {"status": "CANCELED"},
            {"origClientOrderId": "different-client", "status": "CANCELED"},
        ):
            with self.subTest(response=response):
                adapter = self._adapter(response, {})
                preview = adapter.preview_cancel_order(
                    arguments={
                        "market": "spot",
                        "trading_mode": "live",
                        "client_order_id": "client-1",
                    },
                    credential=self._credential(),
                                        context=self._context(),
                )

                with self.assertRaises(TradeMutationError) as raised:
                    adapter.confirm_cancel_order(
                        execution=self._preview_record(preview, market="spot", trading_mode="live"),
                        credential=self._credential(),
                                                context=self._context(),
                    )

                self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_futures_leverage_requires_requested_leverage_evidence(self):
        captured = {}
        adapter = self._adapter({"data": {"symbol": "BTCUSDT"}}, captured)
        preview = adapter.preview_leverage(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT",
                "margin_mode": "cross", "leverage": "5",
            },
            credential=self._credential(), context=self._context(),
        )

        from weex_mcp.adapters.trade_guard import TradeMutationError

        with self.assertRaises(TradeMutationError) as ctx:
            adapter.confirm_leverage(
                execution=self._preview_record(preview, market="futures", trading_mode="live"),
                credential=self._credential(), context=self._context(),
            )
        self.assertEqual(ctx.exception.outcome_class, "unknown")

    def test_futures_live_leverage_request(self):
        captured = {}
        adapter = self._adapter(
            {
                "symbol": "BTCUSDT",
                "marginType": "CROSSED",
                "crossLeverage": "5",
                "isolatedLongLeverage": "1",
                "isolatedShortLeverage": "1",
            },
            captured,
        )
        preview = adapter.preview_leverage(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT",
                "margin_mode": "cross", "leverage": "5",
            },
            credential=self._credential(), context=self._context(),
        )
        result = adapter.confirm_leverage(
            execution=self._preview_record(preview, market="futures", trading_mode="live"), credential=self._credential(),
            context=self._context(),
        )

        self.assertEqual(captured["url"], "https://api-contract.weex.com/capi/v3/account/leverage")
        self.assertEqual(
            captured["body"],
            {
                "symbol": "BTCUSDT",
                "marginType": "CROSSED",
                "crossLeverage": "5",
                "isolatedLongLeverage": "5",
                "isolatedShortLeverage": "5",
            },
        )
        self.assertTrue(result["success"])

    def test_explicit_atomic_leverage_preview_uses_exact_fields_without_symbol_config_read(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        private_calls = []
        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FixedFuturesCatalogAdapter(),
            transport=lambda prepared, timeout: private_calls.append(prepared) or b"{}",
        )
        preview = adapter.preview_leverage(
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "margin_mode": "cross",
                "cross_leverage": "2",
                "isolated_short_leverage": "4",
            },
            credential=self._credential(),
                        context=self._context(),
        )

        self.assertEqual(private_calls, [])
        self.assertEqual(
            preview["summary"]["request_body"],
            {
                "symbol": "BTCUSDT",
                "marginType": "CROSSED",
                "crossLeverage": "2",
                "isolatedShortLeverage": "4",
            },
        )
        self.assertEqual(preview["summary"]["leverage_mode"], "explicit_atomic")

        for field in (
            "cross_leverage",
            "isolated_long_leverage",
            "isolated_short_leverage",
        ):
            with self.subTest(field=field):
                with self.assertRaises(ValueError):
                    adapter.preview_leverage(
                        arguments={
                            "market": "futures",
                            "trading_mode": "live",
                            "symbol": "BTCUSDT",
                            field: "101",
                        },
                        credential=self._credential(),
                                                context=self._context(),
                    )
        self.assertEqual(private_calls, [])

    def test_explicit_atomic_leverage_confirm_requires_exact_requested_response_evidence(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "cross_leverage": "2",
            "isolated_long_leverage": "3",
        }
        successful_calls = []
        successful = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FixedFuturesCatalogAdapter(),
            transport=lambda prepared, timeout: successful_calls.append(prepared)
            or json.dumps(
                {
                    "symbol": "BTCUSDT",
                    "marginType": "IGNORED_WHEN_NOT_REQUESTED",
                    "crossLeverage": "2",
                    "isolatedLongLeverage": "3",
                }
            ).encode(),
        )
        preview = successful.preview_leverage(
            arguments=arguments,
            credential=self._credential(),
                        context=self._context(),
        )
        result = successful.confirm_leverage(
            execution=self._preview_record(preview, market="futures", trading_mode="live"),
            credential=self._credential(),
                        context=self._context(),
        )
        self.assertTrue(result["success"])
        self.assertEqual(len(successful_calls), 1)
        self.assertEqual(
            successful_calls[0]["body"],
            {"symbol": "BTCUSDT", "crossLeverage": "2", "isolatedLongLeverage": "3"},
        )

        failures = (
            {"symbol": "ETHUSDT", "crossLeverage": "2", "isolatedLongLeverage": "3"},
            {"symbol": "BTCUSDT", "crossLeverage": "2"},
            {"symbol": "BTCUSDT", "crossLeverage": "9", "isolatedLongLeverage": "3"},
        )
        for response in failures:
            with self.subTest(response=response):
                calls = []
                adapter = WeexTradeRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    market_adapter=FixedFuturesCatalogAdapter(),
                    transport=lambda prepared, timeout, response=response, calls=calls: calls.append(prepared)
                    or json.dumps(response).encode(),
                )
                failed_preview = adapter.preview_leverage(
                    arguments=arguments,
                    credential=self._credential(),
                                        context=self._context(),
                )
                with self.assertRaises(TradeMutationError) as ctx:
                    adapter.confirm_leverage(
                        execution=self._preview_record(
                            failed_preview, market="futures", trading_mode="live"
                        ),
                        credential=self._credential(),
                                                context=self._context(),
                    )
                self.assertEqual(ctx.exception.outcome_class, "unknown")
                self.assertTrue(ctx.exception.write_attempted)
                self.assertEqual(len(calls), 1)

        margin_arguments = arguments | {"margin_mode": "isolated"}
        margin_calls = []
        margin_adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FixedFuturesCatalogAdapter(),
            transport=lambda prepared, timeout: margin_calls.append(prepared)
            or json.dumps(
                {
                    "symbol": "BTCUSDT",
                    "marginType": "CROSSED",
                    "crossLeverage": "2",
                    "isolatedLongLeverage": "3",
                }
            ).encode(),
        )
        margin_preview = margin_adapter.preview_leverage(
            arguments=margin_arguments,
            credential=self._credential(),
                        context=self._context(),
        )
        with self.assertRaises(TradeMutationError) as margin_ctx:
            margin_adapter.confirm_leverage(
                execution=self._preview_record(
                    margin_preview, market="futures", trading_mode="live"
                ),
                credential=self._credential(),
                                context=self._context(),
            )
        self.assertEqual(margin_ctx.exception.outcome_class, "unknown")
        self.assertEqual(len(margin_calls), 1)

    def test_leverage_preview_rejects_nested_symbol_config_failure_under_success_code(self):
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        def transport(prepared, timeout):
            return json.dumps(
                {
                    "code": "0",
                    "data": {
                        "success": False,
                        "symbol": "BTCUSDT",
                        "marginType": "CROSSED",
                        "crossLeverage": "5",
                        "isolatedLongLeverage": "1",
                        "isolatedShortLeverage": "1",
                    },
                }
            ).encode()

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FakeMarketRulesAdapter(),
            transport=transport,
        )

        with self.assertRaises(WeexRestBusinessError) as context:
            adapter.preview_leverage(
                arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "leverage": "5",
                    "margin_mode": "cross",
                },
                credential=self._credential(),
                                context=self._context(),
            )

        self.assertEqual(context.exception.code, "upstream_rejected")

    def test_leverage_preview_rejects_non_positive_current_symbol_leverages(self):
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        for invalid_field in ("crossLeverage", "isolatedLongLeverage", "isolatedShortLeverage"):
            with self.subTest(invalid_field=invalid_field):
                configuration = {
                    "symbol": "BTCUSDT",
                    "marginType": "CROSSED",
                    "crossLeverage": "1",
                    "isolatedLongLeverage": "1",
                    "isolatedShortLeverage": "1",
                }
                configuration[invalid_field] = "0"

                def transport(prepared, timeout, *, response=configuration):
                    return json.dumps({"code": "0", "data": response}).encode()

                adapter = WeexTradeRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    market_adapter=FakeMarketRulesAdapter(),
                    transport=transport,
                )

                with self.assertRaises(WeexRestBusinessError) as context:
                    adapter.preview_leverage(
                        arguments={
                            "market": "futures",
                            "trading_mode": "live",
                            "symbol": "BTCUSDT",
                            "leverage": "5",
                            "margin_mode": "cross",
                        },
                        credential=self._credential(),
                                                context=self._context(),
                    )

                self.assertEqual(context.exception.code, "invalid_response")

    def test_futures_isolated_leverage_preserves_other_symbol_leverages(self):
        captured = {}
        adapter = self._adapter(
            {
                "symbol": "BTCUSDT",
                "marginType": "ISOLATED",
                "crossLeverage": "5",
                "isolatedLongLeverage": "3",
                "isolatedShortLeverage": "1",
            },
            captured,
        )
        preview = adapter.preview_leverage(
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "margin_mode": "isolated",
                "position_side": "LONG",
                "leverage": "3",
            },
            credential=self._credential(),
                        context=self._context(),
        )
        result = adapter.confirm_leverage(
            execution=self._preview_record(preview, market="futures", trading_mode="live"),
            credential=self._credential(),
                        context=self._context(),
        )

        self.assertEqual(
            captured["body"],
            {
                "symbol": "BTCUSDT",
                "marginType": "ISOLATED",
                "crossLeverage": "5",
                "isolatedLongLeverage": "3",
                "isolatedShortLeverage": "1",
            },
        )
        self.assertTrue(result["success"])

    def test_futures_leverage_fails_closed_when_symbol_config_is_incomplete(self):
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        def transport(prepared, timeout):
            return json.dumps([{"symbol": "BTCUSDT", "marginType": "CROSSED"}]).encode()

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            market_adapter=FakeMarketRulesAdapter(),
            transport=transport,
            time_func=lambda: 1234.567,
        )

        with self.assertRaises(WeexRestBusinessError) as ctx:
            adapter.preview_leverage(
                arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "margin_mode": "cross",
                    "leverage": "2",
                },
                credential=self._credential(),
                                context=self._context(),
            )

        self.assertEqual(ctx.exception.code, "invalid_response")

    def test_trade_default_transport_never_converts_http_error_body_into_success(self):
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError
        from weex_mcp.adapters.trade_rest import _default_transport

        error_body = b'{"code":"0","data":{"success":true}}'
        http_error = HTTPError(
            url="https://api-contract.weex.com/capi/v3/account/leverage",
            code=400,
            msg="Bad Request",
            hdrs=None,
            fp=BytesIO(error_body),
        )
        prepared = {
            "url": "https://api-contract.weex.com/capi/v3/account/leverage",
            "method": "POST",
            "data": b"{}",
            "headers": {},
        }

        with patch(
            "weex_mcp.adapters.trade_rest._NO_REDIRECT_OPENER.open",
            side_effect=http_error,
        ):
            with self.assertRaises(WeexRestBusinessError) as context:
                _default_transport(prepared, 5.0)

        self.assertEqual(context.exception.code, "http_400")

    def test_trade_default_transport_preserves_business_code_on_http_error(self):
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError
        from weex_mcp.adapters.trade_rest import _default_transport

        http_error = HTTPError(
            url="https://api-contract.weex.com/capi/v3/account/leverage",
            code=400,
            msg="Bad Request",
            hdrs=None,
            fp=BytesIO(b'{"code":"-1141","msg":"Parameter cannot be empty."}'),
        )
        prepared = {
            "url": "https://api-contract.weex.com/capi/v3/account/leverage",
            "method": "POST",
            "data": b"{}",
            "headers": {},
        }

        with patch(
            "weex_mcp.adapters.trade_rest._NO_REDIRECT_OPENER.open",
            side_effect=http_error,
        ):
            with self.assertRaises(WeexRestBusinessError) as context:
                _default_transport(prepared, 5.0)

        self.assertEqual(context.exception.code, "-1141")

    def test_direct_staging_trade_adapter_uses_staging_market_origins(self):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        adapter = WeexTradeRestAdapter(
            secret_provider=FakeSecretProvider(),
            spot_base_url="https://stg-spotpro-openapi.weex.tech",
            futures_base_url="https://stg-api-contract.weex.tech",
        )

        self.assertEqual(
            adapter.market_adapter.spot_base_url,
            "https://stg-spotpro-openapi.weex.tech",
        )
        self.assertEqual(
            adapter.market_adapter.futures_base_url,
            "https://stg-api-contract.weex.tech",
        )

    def test_futures_live_margin_mode_request(self):
        captured = {}
        adapter = self._adapter({"code": "0", "msg": "success", "requestTime": 1234567}, captured)
        preview = adapter.preview_margin_mode(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT",
                "margin_mode": "cross", "separated_type": "SEPARATED",
            },
            credential=self._credential(), context=self._context(),
        )
        result = adapter.confirm_margin_mode(
            execution=self._preview_record(preview, market="futures", trading_mode="live"), credential=self._credential(),
            context=self._context(),
        )

        self.assertEqual(captured["url"], "https://api-contract.weex.com/capi/v3/account/marginType")
        self.assertEqual(captured["body"], {"symbol": "BTCUSDT", "marginType": "CROSSED", "separatedType": "SEPARATED"})
        self.assertTrue(result["success"])

    def test_explicit_split_margin_mode_requires_matching_readback_after_one_write(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter

        requested = {"symbol": "BTCUSDT", "marginType": "ISOLATED", "separatedType": "SEPARATED"}
        for config in (
            requested | {"separatedType": "COMBINED"},
            requested | {"marginType": "CROSSED"},
            requested | {"symbol": "ETHUSDT"},
            requested,
        ):
            with self.subTest(config=config):
                calls = []

                def transport(prepared, timeout, *, recorded=calls, configuration=config):
                    recorded.append(prepared)
                    if prepared["method"] == "POST":
                        return b'{"code":"200","msg":"success"}'
                    return json.dumps([configuration]).encode()

                adapter = WeexTradeRestAdapter(
                    secret_provider=FakeSecretProvider(), market_adapter=FixedFuturesCatalogAdapter(),
                    transport=transport,
                )
                preview = adapter.preview_margin_mode(
                    arguments={
                        "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT",
                        "margin_mode": "isolated", "separated_type": "SEPARATED",
                    },
                    credential=self._credential(), context=self._context(),
                )
                execution = self._preview_record(preview, market="futures", trading_mode="live")
                if config == requested:
                    result = adapter.confirm_margin_mode(
                        execution=execution, credential=self._credential(), context=self._context(),
                    )
                    self.assertTrue(result["success"])
                else:
                    with self.assertRaises(TradeMutationError) as raised:
                        adapter.confirm_margin_mode(
                            execution=execution, credential=self._credential(), context=self._context(),
                        )
                    self.assertEqual(raised.exception.outcome_class, "unknown")
                    self.assertTrue(raised.exception.write_attempted)
                self.assertEqual([request["method"] for request in calls], ["POST", "GET"])
                self.assertTrue(calls[1]["url"].endswith("/capi/v3/account/symbolConfig?symbol=BTCUSDT"))

    def test_futures_live_margin_mode_accepts_documented_http_style_success_code(self):
        captured = {}
        adapter = self._adapter({"code": "200", "msg": "success", "requestTime": 1234567}, captured)
        preview = adapter.preview_margin_mode(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT",
                "margin_mode": "cross",
            },
            credential=self._credential(), context=self._context(),
        )

        result = adapter.confirm_margin_mode(
            execution=self._preview_record(preview, market="futures", trading_mode="live"), credential=self._credential(),
            context=self._context(),
        )

        self.assertEqual(captured["url"], "https://api-contract.weex.com/capi/v3/account/marginType")
        self.assertTrue(result["success"])

    def test_margin_mode_rejects_nonempty_garbage_response_without_success_evidence(self):
        captured = {}
        adapter = self._adapter({"data": {"garbage": "x"}}, captured)
        preview = adapter.preview_margin_mode(
            arguments={
                "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT",
                "margin_mode": "isolated",
            },
            credential=self._credential(), context=self._context(),
        )

        from weex_mcp.adapters.trade_guard import TradeMutationError

        with self.assertRaises(TradeMutationError) as ctx:
            adapter.confirm_margin_mode(
                execution=self._preview_record(preview, market="futures", trading_mode="live"),
                credential=self._credential(), context=self._context(),
            )
        self.assertEqual(ctx.exception.outcome_class, "unknown")

    def test_spot_demo_and_demo_mutations_are_rejected(self):
        captured = {}
        adapter = self._adapter({}, captured)
        with self.assertRaises(ValueError):
            adapter.preview_order(
                arguments={
                    "market": "spot", "trading_mode": "demo", "symbol": "BTCUSDT", "side": "BUY",
                    "order_type": "MARKET", "quantity": "1",
                },
                credential=self._credential(), context=self._context(),
            )
        with self.assertRaises(ValueError):
            adapter.preview_cancel_order(
                arguments={"market": "futures", "trading_mode": "demo", "symbol": "BTCUSDT", "order_id": "1"},
                credential=self._credential(), context=self._context(),
            )
        self.assertEqual(captured, {})


if __name__ == "__main__":
    unittest.main()



class StageStandardDemoOriginTests(unittest.TestCase):
    def test_stage_sim_is_standard_demo_but_other_routes_do_not_change(self):
        from weex_mcp.adapters.trade_rest import build_trade_request_binding

        args = {
            "market": "futures", "trading_mode": "demo", "symbol": "BTCUSDT",
            "side": "BUY", "position_side": "LONG", "order_type": "LIMIT",
            "quantity": "0.001", "price": "57023.11", "time_in_force": "FOK",
            "client_order_id": "stage-demo-binding-test",
        }
        for origin, path, symbol in [
            ("https://stg-api-sim.weex.tech", "/capi/v3/order", "BTCUSDT"),
            ("https://api-sim.weex.com", "/capi/v3/order", "BTCUSDT"),
            ("https://stg-api-contract.weex.tech", "/capi/v3/sim/order", "BTCSUSDT"),
        ]:
            with self.subTest(origin=origin):
                found = build_trade_request_binding("order", args, futures_base_url=origin)
                self.assertEqual(found["path"], path)
                self.assertEqual(found["body"]["symbol"], symbol)
        with self.assertRaises(ValueError):
            build_trade_request_binding(
                "order", {**args, "trading_mode": "live"},
                futures_base_url="https://stg-api-sim.weex.tech",
            )
