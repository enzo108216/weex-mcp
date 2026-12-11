import json
import unittest


class FakeSecretProvider:
    def resolve(self, *, invocation_context, required_capabilities):
        from weex_mcp.secret_provider import ResolvedWeexCredential

        return ResolvedWeexCredential(
            key_id=invocation_context.credential_binding.binding_id,
            api_key="AK_TEST",
            api_secret="SK_TEST",
            api_passphrase="PP_TEST",
            permissions=required_capabilities,
            fingerprint=invocation_context.credential_binding.credential_fingerprint,
            valid_until=invocation_context.credential_binding.valid_until,
        )


class AccountAdapterTests(unittest.TestCase):
    def test_spot_history_accepts_order_filter_without_symbol(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, _timeout: requests.append(prepared) or b"[]",
        )
        common = {"market": "spot", "trading_mode": "live", "context": authenticated_context()}
        adapter.get_orders(status="history", **common)
        adapter.get_orders(status="history", order_id="123", page="2", **common)
        adapter.get_trades(**common)
        self.assertEqual(
            [(r["url"].split("?")[0], r["query"]) for r in requests],
            [
                ("https://api-spot.weex.com/api/v3/allOrders", {}),
                ("https://api-spot.weex.com/api/v3/allOrders", {"orderId": "123", "page": "2"}),
                ("https://api-spot.weex.com/api/v3/myTrades", {}),
            ],
        )

    def test_spot_history_enforces_200_records_and_90_days_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, _timeout: requests.append(prepared) or b"[]",
        )
        common = {
            "market": "spot", "trading_mode": "live", "context": authenticated_context(), "symbol": "BTCUSDT",
        }
        ninety_days_ms = 90 * 24 * 60 * 60 * 1000
        for method, extra in ((adapter.get_orders, {"status": "history"}), (adapter.get_trades, {})):
            with self.subTest(method=method.__name__):
                method(limit="200", start_time="0", end_time=str(ninety_days_ms), **common, **extra)
                with self.assertRaises(ValueError):
                    method(limit="201", **common, **extra)
                with self.assertRaises(ValueError):
                    method(start_time="0", end_time=str(ninety_days_ms + 1), **common, **extra)
        self.assertEqual(len(requests), 2)

    def test_futures_order_history_enforces_90_day_catalog_window_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared) or b"[]",
        )
        common = {
            "market": "futures",
            "status": "history",
            "context": authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        }
        ninety_days_ms = 90 * 24 * 60 * 60 * 1000

        for trading_mode in ("live", "demo"):
            with self.subTest(trading_mode=trading_mode, boundary="valid"):
                adapter.get_orders(
                    trading_mode=trading_mode,
                    start_time="0",
                    end_time=str(ninety_days_ms),
                    **common,
                )
            with self.subTest(trading_mode=trading_mode, boundary="too_wide"):
                with self.assertRaises(ValueError):
                    adapter.get_orders(
                        trading_mode=trading_mode,
                        start_time="0",
                        end_time=str(ninety_days_ms + 1),
                        **common,
                    )

        self.assertEqual(len(requests), 2)

    def test_futures_income_enforces_100_day_catalog_window_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared) or b'{"items":[]}',
        )
        common = {
            "market": "futures",
            "trading_mode": "live",
            "bill_type": "income",
            "context": authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        }
        one_hundred_days_ms = 100 * 24 * 60 * 60 * 1000

        adapter.get_bills(start_time="0", end_time=str(one_hundred_days_ms), **common)
        with self.assertRaises(ValueError):
            adapter.get_bills(start_time="0", end_time=str(one_hundred_days_ms + 1), **common)

        self.assertEqual(len(requests), 1)

    def test_futures_trade_history_accepts_each_single_time_bound(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        now_ms = 1_800_000_000_000
        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, _timeout: requests.append(prepared) or b"[]",
            time_func=lambda: now_ms / 1000,
        )
        common = {
            "market": "futures",
            "trading_mode": "live",
            "context": authenticated_context(),
        }

        adapter.get_trades(start_time=str(now_ms - 24 * 60 * 60 * 1000), **common)
        adapter.get_trades(end_time=str(now_ms), **common)
        self.assertEqual(requests[0]["query"], {"startTime": str(now_ms - 24 * 60 * 60 * 1000)})
        self.assertEqual(requests[1]["query"], {"endTime": str(now_ms)})
        with self.assertRaises(ValueError):
            adapter.get_trades(end_time="1", **common)
        self.assertEqual(len(requests), 2)
        future_end = now_ms + 24 * 60 * 60 * 1000
        adapter.get_trades(end_time=str(future_end), **common)
        self.assertEqual(requests[2]["query"], {"endTime": str(future_end)})

    def test_futures_income_accepts_single_time_bounds_and_requires_cursor_pair(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, _timeout: requests.append(prepared) or b'{"items":[]}',
        )
        common = {
            "market": "futures",
            "trading_mode": "live",
            "bill_type": "income",
            "context": authenticated_context(),
        }

        adapter.get_bills(start_time="1700000000000", **common)
        adapter.get_bills(end_time="1700000001000", **common)
        self.assertEqual(requests[0]["body"], {"startTime": 1700000000000})
        self.assertEqual(requests[1]["body"], {"endTime": 1700000001000})

        for cursor in ({"next_key_id": "1"}, {"next_key_time": "2"}):
            with self.subTest(cursor=cursor):
                with self.assertRaises(ValueError):
                    adapter.get_bills(**cursor, **common)

    def test_spot_account_bill_forwards_inclusive_start_and_exclusive_end(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, _timeout: requests.append(prepared) or b"[]",
        )
        common = {
            "market": "spot",
            "trading_mode": "live",
            "bill_type": "account",
            "context": authenticated_context(),
        }

        for filters, expected in (
            ({"after": "1700000000000", "before": "1700000001000"}, {"after": 1700000000000, "before": 1700000001000}),
            ({"after": "0"}, {"after": 0}),
            ({"before": "1700000001000"}, {"before": 1700000001000}),
        ):
            with self.subTest(filters=filters):
                adapter.get_bills(**filters, **common)
                self.assertEqual(requests[-1]["url"], "https://api-spot.weex.com/api/v3/account/bills")
                self.assertEqual(requests[-1]["body"], expected)
        with self.assertRaises(ValueError):
            adapter.get_bills(start_time="100", end_time="200", **common)
        with self.assertRaises(ValueError):
            adapter.get_bills(next_key_id="123", next_key_time="1700000000000", **common)
        self.assertEqual(len(requests), 3)

    def test_spot_tax_rejects_invalid_month_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared) or b"[]",
        )
        common = {
            "market": "spot",
            "trading_mode": "live",
            "bill_type": "tax",
            "context": authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        }

        adapter.get_bills(month="2026-08", **common)
        for month in ("2020-12", "2026-8", "2026-00", "2026-13", "not-a-month"):
            with self.subTest(month=month):
                with self.assertRaises(ValueError):
                    adapter.get_bills(month=month, **common)

        self.assertEqual(len(requests), 1)

    def test_futures_income_rejects_unknown_income_type_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, _timeout: requests.append(prepared) or b'{"items":[]}',
        )
        common = {
            "market": "futures",
            "trading_mode": "live",
            "bill_type": "income",
            "context": authenticated_context(),
        }

        adapter.get_bills(income_type="POSITION_FUNDING", **common)
        with self.assertRaises(ValueError):
            adapter.get_bills(income_type="not_a_real_income_type", **common)

        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["body"], {"incomeType": "position_funding"})

    def test_account_adapter_rejects_invalid_catalog_numeric_filters_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared) or b"[]",
        )
        common = {
            "trading_mode": "live",
            "context": authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        }
        invalid_calls = (
            lambda: adapter.get_orders(market="futures", status="single", order_id="not-long", **common),
            lambda: adapter.get_orders(market="futures", status="history", start_time="-1", **common),
            lambda: adapter.get_orders(market="futures", status="history", limit="1001", **common),
            lambda: adapter.get_orders(market="futures", status="open", limit="101", **common),
            lambda: adapter.get_bills(market="futures", bill_type="income", next_key_id="9223372036854775808", **common),
            lambda: adapter.get_bills(market="spot", bill_type="tax", page="0", **common),
        )
        for call in invalid_calls:
            with self.subTest(call=call):
                with self.assertRaises(ValueError):
                    call()
        self.assertEqual(requests, [])

    def test_spot_demo_account_queries_fail_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared) or b"[]",
        )
        common = {
            "market": "spot",
            "trading_mode": "demo",
            "context": authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        }

        calls = (
            lambda: adapter.get_orders(status="history", **common),
            lambda: adapter.get_trades(**common),
            lambda: adapter.get_bills(**common),
        )
        for call in calls:
            with self.subTest(call=call):
                with self.assertRaises(ValueError):
                    call()

        self.assertEqual(requests, [])

    def test_futures_positions_filters_symbol_locally_without_query_parameter(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        captured = {}

        def fake_transport(prepared, timeout_seconds):
            captured.update(prepared)
            return json.dumps(
                [
                    {"symbol": "BTCUSDT", "size": "1"},
                    {"symbol": "ETHUSDT", "size": "2"},
                ]
            ).encode()

        adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
        result = adapter.get_positions(
            market="futures",
            trading_mode="live",
            symbol="BTCUSDT",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(captured["query"], {})
        self.assertEqual(result["positions"], [{"symbol": "BTCUSDT", "size": "1"}])

    def test_single_position_uses_exact_user_data_endpoint_and_positions_envelope(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        captured = {}

        def fake_transport(prepared, timeout_seconds):
            captured.update(prepared)
            return b'[{"symbol":"BTCUSDT","positionAmt":"1"}]'

        adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
        result = adapter.get_position(
            market="futures",
            trading_mode="live",
            symbol="btc/usdt",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["query"], {"symbol": "BTCUSDT"})
        self.assertEqual(
            captured["url"],
            "https://api-contract.weex.com/capi/v3/account/position/singlePosition?symbol=BTCUSDT",
        )
        self.assertEqual(result["market"], "futures")
        self.assertEqual(result["trading_mode"], "live")
        self.assertEqual(result["symbol"], "BTCUSDT")
        self.assertEqual(result["positions"], [{"symbol": "BTCUSDT", "positionAmt": "1"}])
        self.assertEqual(result["endpoint"], "account.get_single_position")
        self.assertNotIn("raw", result)

        empty = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: b"[]",
        ).get_position(
            market="futures",
            trading_mode="live",
            symbol="BTCUSDT",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )
        self.assertEqual(empty["positions"], [])

    def test_single_position_rejects_unsupported_modes_and_untrusted_response_identity(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        context = authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a")
        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared) or b"[]",
        )
        for market, trading_mode in (("spot", "live"), ("futures", "demo")):
            with self.subTest(market=market, trading_mode=trading_mode):
                with self.assertRaises(ValueError):
                    adapter.get_position(
                        market=market,
                        trading_mode=trading_mode,
                        symbol="BTCUSDT",
                                                context=context,
                    )
        self.assertEqual(requests, [])

        invalid_bodies = (
            b"{}",
            b'{"data":{}}',
            b'["BTCUSDT"]',
            b'[{}]',
            b'[{"symbol":"ETHUSDT"}]',
        )
        for body in invalid_bodies:
            with self.subTest(body=body):
                invalid_adapter = WeexAccountRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    transport=lambda prepared, timeout, body=body: body,
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    invalid_adapter.get_position(
                        market="futures",
                        trading_mode="live",
                        symbol="BTCUSDT",
                                                context=context,
                    )
                self.assertEqual(ctx.exception.code, "invalid_response")

    def test_demo_positions_normalize_simulated_symbols_before_filtering(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        captured = {}

        def fake_transport(prepared, timeout_seconds):
            captured.update(prepared)
            return json.dumps([
                {"symbol": "BTCSUSDT", "size": "1"},
                {"symbol": "ETHSUSDT", "size": "2"},
            ]).encode()

        adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
        result = adapter.get_positions(
            market="futures",
            trading_mode="demo",
            symbol="BTCUSDT",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(captured["query"], {})
        self.assertEqual(result["positions"], [{"symbol": "BTCUSDT", "size": "1"}])

    def test_demo_order_history_sends_simulated_symbol_and_filters_display_symbol_locally(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        captured = {}

        def fake_transport(prepared, timeout_seconds):
            captured.update(prepared)
            return json.dumps([
                {"symbol": "BTCSUSDT", "orderId": "1", "status": "FILLED"},
                {"symbol": "ETHSUSDT", "orderId": "2", "status": "FILLED"},
            ]).encode()

        adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
        result = adapter.get_orders(
            market="futures",
            trading_mode="demo",
            status="history",
            symbol="BTCUSDT",
            limit="20",
            page="0",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(captured["query"], {"symbol": "BTCSUSDT", "limit": "20", "page": "0"})
        self.assertEqual(result["orders"], [{"symbol": "BTCUSDT", "orderId": "1", "status": "FILLED"}])

    def test_official_demo_origin_uses_standard_account_routes_and_symbols(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        origin = "https://api-sim.weex.com"
        position = {"symbol": "DOGSUSDT", "size": "1"}
        order = {"symbol": "DOGSUSDT", "orderId": "1", "status": "FILLED"}
        eth_order = {"symbol": "ETHUSDT", "orderId": "2", "status": "FILLED"}
        cases = (
            ("get_balance", {}, {"data": [{"marginCoin": "USDT", "availableBalance": "9"}]},
             "/capi/v3/account/balance", {}, None),
            ("get_positions", {"symbol": "DOGSUSDT"}, [position, {"symbol": "DOGUSDT", "size": "2"}],
             "/capi/v3/account/position/allPosition", {}, ("positions", [position])),
            ("get_orders", {"status": "history", "symbol": "DOGSUSDT"}, [order],
             "/capi/v3/order/history", {"symbol": "DOGSUSDT"}, ("orders", [order])),
            ("get_orders", {"status": "history", "symbol": "ETHUSDT"}, [eth_order],
             "/capi/v3/order/history", {"symbol": "ETHUSDT"}, ("orders", [eth_order])),
        )
        for method, arguments, payload, path, query, resource in cases:
            with self.subTest(method=method, arguments=arguments):
                requests = []
                adapter = WeexAccountRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    futures_base_url=origin,
                    transport=lambda prepared, _timeout, requests=requests, payload=payload: (
                        requests.append(prepared) or json.dumps(payload).encode()
                    ),
                )
                result = getattr(adapter, method)(
                    market="futures", trading_mode="demo", context=authenticated_context(), **arguments,
                )
                self.assertEqual(len(requests), 1)
                self.assertEqual(requests[0]["method"], "GET")
                self.assertEqual(requests[0]["url"].partition("?")[0], origin + path)
                self.assertEqual(requests[0]["query"], query)
                self.assertEqual(result["trading_mode"], "demo")
                if resource is not None:
                    key, expected = resource
                    self.assertEqual(result[key], expected)

    def test_standard_futures_history_limits_the_page_before_resolving_credentials(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        resolutions = []
        requests = []

        class RecordingSecretProvider(FakeSecretProvider):
            def resolve(self, *, invocation_context, required_capabilities):
                resolutions.append(required_capabilities)
                return super().resolve(
                    invocation_context=invocation_context, required_capabilities=required_capabilities,
                )

        for origin, mode in (
            ("https://api-contract.weex.com", "live"),
            ("https://api-sim.weex.com", "demo"),
            ("https://stg-api-sim.weex.tech", "demo"),
        ):
            with self.subTest(origin=origin):
                adapter = WeexAccountRestAdapter(
                    secret_provider=RecordingSecretProvider(),
                    futures_base_url=origin,
                    transport=lambda prepared, _timeout: requests.append(prepared) or b"[]",
                )
                common = {"market": "futures", "trading_mode": mode, "status": "history", "context": authenticated_context()}
                adapter.get_orders(limit="100", **common)
                with self.assertRaisesRegex(ValueError, "limit must be between 1 and 100"):
                    adapter.get_orders(limit="101", **common)
        self.assertEqual(len(resolutions), 3)
        self.assertEqual([request["query"] for request in requests], [{"limit": "100"}] * 3)

    def test_official_demo_history_rejects_a_mixed_page_for_a_requested_symbol(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        requests = []
        mixed_page = [
            {"symbol": "DOGSUSDT", "orderId": "1", "status": "FILLED"},
            {"symbol": "ETHUSDT", "orderId": "2", "status": "FILLED"},
        ]
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            futures_base_url="https://api-sim.weex.com",
            transport=lambda prepared, _timeout: requests.append(prepared) or json.dumps(mixed_page).encode(),
        )
        with self.assertRaises(WeexRestBusinessError) as caught:
            adapter.get_orders(
                market="futures", trading_mode="demo", status="history",
                symbol="DOGSUSDT", limit="2", context=authenticated_context(),
            )
        self.assertEqual(caught.exception.code, "invalid_response")
        self.assertEqual([request["query"] for request in requests], [{"symbol": "DOGSUSDT", "limit": "2"}])

    def test_official_demo_origin_rejects_live_futures_before_credentials_or_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        def unexpected(*args, **kwargs):
            self.fail("A live futures request must not resolve credentials or reach the demo origin.")

        provider = FakeSecretProvider()
        provider.resolve = unexpected
        adapter = WeexAccountRestAdapter(
            secret_provider=provider,
            futures_base_url="https://api-sim.weex.com",
            transport=unexpected,
        )
        for method, arguments in (
            ("get_balance", {}),
            ("get_positions", {}),
            ("get_position", {"symbol": "BTCUSDT"}),
            ("get_orders", {"status": "history"}),
            ("get_trades", {"symbol": "BTCUSDT"}),
            ("get_bills", {}),
            ("get_config", {}),
            ("get_commission_rate", {"symbol": "BTCUSDT"}),
            ("get_symbol_config", {}),
            ("get_conditional_orders", {"status": "open"}),
        ):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "demo trading_mode"):
                getattr(adapter, method)(
                    market="futures", trading_mode="live", context=authenticated_context(), **arguments,
                )

    def test_custom_demo_origin_keeps_legacy_history_path_and_symbol(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            futures_base_url="https://staging.weex.tech",
            transport=lambda prepared, timeout: requests.append(prepared) or b'[]',
        )
        adapter.get_orders(
            market="futures", trading_mode="demo", status="history",
            symbol="ETHUSDT", limit="1000", context=authenticated_context(),
        )
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["url"], "https://staging.weex.tech/capi/v3/sim/order/history?symbol=ETHSUSDT&limit=1000")

    def test_spot_single_order_uses_orig_client_order_id_only(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        captured = {}

        def fake_transport(prepared, timeout_seconds):
            captured.update(prepared)
            return json.dumps({"orderId": "1", "clientOrderId": "client-1", "status": "FILLED"}).encode()

        adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
        adapter.get_orders(
            market="spot",
            trading_mode="live",
            status="single",
            client_order_id="client-1",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(captured["url"], "https://api-spot.weex.com/api/v3/order?origClientOrderId=client-1")
        self.assertEqual(captured["query"], {"origClientOrderId": "client-1"})

    def test_spot_single_order_prefers_exchange_id_when_both_ids_are_given(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        response = {"orderId": 7, "clientOrderId": "client-8", "status": "FILLED"}
        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, _timeout: requests.append(prepared) or json.dumps(response).encode(),
        )
        result = adapter.get_orders(
            market="spot",
            trading_mode="live",
            status="single",
            order_id="7",
            client_order_id="client-7",
            context=authenticated_context(),
        )
        self.assertEqual(result["orders"], response)
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["query"], {"orderId": "7"})

    def test_single_order_requires_exact_response_identity(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        cases = (
            (
                "spot",
                {"order_id": "7"},
                {"orderId": "8", "status": "FILLED"},
            ),
            (
                "spot",
                {"client_order_id": "client-7"},
                {"clientOrderId": "client-8", "status": "FILLED"},
            ),
            (
                "futures",
                {"order_id": "7"},
                {"orderId": 8, "status": "FILLED"},
            ),
            (
                "spot",
                {"order_id": "7"},
                {"clientOrderId": "7", "status": "FILLED"},
            ),
            (
                "spot",
                {"client_order_id": "7"},
                {"orderId": "7", "clientOrderId": 7, "status": "FILLED"},
            ),
            (
                "spot",
                {"order_id": "7", "client_order_id": "client-7"},
                {"orderId": "8", "clientOrderId": "client-7", "status": "FILLED"},
            ),
        )
        for market, filters, response in cases:
            with self.subTest(market=market, filters=filters, response=response):
                adapter = WeexAccountRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    transport=lambda _prepared, _timeout, response=response: json.dumps(response).encode(),
                )
                with self.assertRaises(WeexRestBusinessError) as raised:
                    adapter.get_orders(
                        market=market,
                        trading_mode="live",
                        status="single",
                        context=authenticated_context(),
                        **filters,
                    )
                self.assertEqual(raised.exception.code, "invalid_response")

        matching = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda _prepared, _timeout: b'{"orderId":"7","status":"FILLED"}',
        ).get_orders(
            market="futures",
            trading_mode="live",
            status="single",
            order_id="7",
            context=authenticated_context(),
        )
        self.assertEqual(matching["orders"]["orderId"], "7")

    def test_order_history_uses_catalog_fields_and_includes_page(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        for market in ("spot", "futures"):
            with self.subTest(market=market):
                captured = {}

                def fake_transport(prepared, timeout_seconds, *, _captured=captured):
                    _captured.update(prepared)
                    return b"[]"

                adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
                adapter.get_orders(
                    market=market,
                    trading_mode="live",
                    status="history",
                    symbol="BTCUSDT",
                    start_time="100",
                    end_time="200",
                    limit="10",
                    page="2",
                                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
                )

                self.assertEqual(
                    captured["query"],
                    {"symbol": "BTCUSDT", "startTime": "100", "endTime": "200", "limit": "10", "page": "2"},
                )

    def test_open_and_single_order_queries_only_send_endpoint_catalog_fields(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        cases = (
            ("spot", "open", {"symbol": "BTCUSDT"}),
            (
                "futures",
                "open",
                {"symbol": "BTCUSDT", "orderId": "1", "startTime": "100", "endTime": "200", "limit": "10", "page": "2"},
            ),
            ("futures", "single", {"orderId": "1"}),
        )
        for market, status, expected_query in cases:
            with self.subTest(market=market, status=status):
                captured = {}

                def fake_transport(prepared, timeout_seconds, *, _captured=captured, _status=status):
                    _captured.update(prepared)
                    return b"[]" if _status != "single" else b'{"orderId":"1","status":"FILLED"}'

                adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
                filters = {
                    ("spot", "open"): {"symbol": "BTCUSDT"},
                    ("futures", "open"): {"symbol": "BTCUSDT", "order_id": "1", "start_time": "100", "end_time": "200", "limit": "10", "page": "2"},
                    ("futures", "single"): {"order_id": "1"},
                }[(market, status)]
                adapter.get_orders(
                    market=market,
                    trading_mode="live",
                    status=status,
                    **filters,
                                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
                )

                self.assertEqual(captured["query"], expected_query)

    def test_bill_queries_map_normalized_fields_per_endpoint_catalog(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        cases = (
            (
                "spot",
                "account",
                "/api/v3/account/bills",
                {"coinId": 7, "bizType": "trade_out", "after": 100, "before": 200, "limit": 10},
            ),
            (
                "spot",
                "funding",
                "/api/v3/account/fundingBills",
                {"coinId": 7, "bizType": "trade_out", "startTime": 100, "endTime": 200, "pageIndex": 2, "pageSize": 10},
            ),
            (
                "spot",
                "tax",
                "/api/v3/tax/income",
                {"coin": "USDT", "bizType": "trade_out", "month": "2026-08", "limit": 10, "page": 2},
            ),
            (
                "futures",
                "income",
                "/capi/v3/account/income",
                {
                    "asset": "USDT",
                    "symbol": "BTCUSDT",
                    "incomeType": "position_funding",
                    "startTime": 100,
                    "endTime": 200,
                    "limit": 10,
                    "nextKeyId": 99,
                    "nextKeyTime": 88,
                },
            ),
        )
        for market, bill_type, expected_path, expected_body in cases:
            with self.subTest(market=market, bill_type=bill_type):
                captured = {}

                def fake_transport(prepared, timeout_seconds, *, _captured=captured):
                    _captured.update(prepared)
                    return b"[]"

                adapter = WeexAccountRestAdapter(secret_provider=FakeSecretProvider(), transport=fake_transport)
                bill_filters = {
                    ("spot", "account"): {"coin_id": "7", "biz_type": "trade_out", "after": "100", "before": "200", "limit": "10"},
                    ("spot", "funding"): {"coin_id": "7", "biz_type": "trade_out", "start_time": "100", "end_time": "200", "page": "2", "limit": "10"},
                    ("spot", "tax"): {"asset": "USDT", "biz_type": "trade_out", "month": "2026-08", "limit": "10", "page": "2"},
                    ("futures", "income"): {"asset": "USDT", "symbol": "BTCUSDT", "income_type": "position_funding", "start_time": "100", "end_time": "200", "limit": "10", "next_key_id": "99", "next_key_time": "88"},
                }[(market, bill_type)]
                adapter.get_bills(
                    market=market,
                    trading_mode="live",
                    bill_type=bill_type,
                    **bill_filters,
                                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
                )

                self.assertTrue(captured["url"].endswith(expected_path))
                self.assertEqual(captured["body"], expected_body)

    def test_account_queries_reject_catalog_required_filters_before_transport(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared)
            or b'{"orderId":"1","status":"FILLED"}',
        )
        common = {
            "trading_mode": "live",
            "context": authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        }

        calls = (
            lambda: adapter.get_orders(market="spot", status="single", **common),
            lambda: adapter.get_orders(
                market="futures",
                status="single",
                order_id="1",
                client_order_id="client-1",
                **common,
            ),
            lambda: adapter.get_orders(market="futures", status="single", **common),
        )
        for call in calls:
            with self.subTest(call=call):
                with self.assertRaises(ValueError):
                    call()

        self.assertEqual(requests, [])

    def test_order_query_rejects_filters_not_supported_by_endpoint_instead_of_dropping_them(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        requests = []
        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: requests.append(prepared) or b"[]",
        )
        with self.assertRaises(ValueError):
            adapter.get_orders(
                market="spot",
                trading_mode="live",
                status="open",
                symbol="BTCUSDT",
                order_id="1",
                start_time="100",
                limit="10",
                                context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
            )
        self.assertEqual(requests, [])

    def test_private_resource_normalization_rejects_garbage_objects(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        common = {
            "context": authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        }
        for name, call in (
            ("positions", lambda adapter: adapter.get_positions(market="futures", trading_mode="live", **common)),
            ("orders", lambda adapter: adapter.get_orders(market="futures", trading_mode="live", status="open", **common)),
            ("trades", lambda adapter: adapter.get_trades(market="spot", trading_mode="live", symbol="BTCUSDT", **common)),
            ("bills", lambda adapter: adapter.get_bills(market="futures", trading_mode="live", bill_type="income", **common)),
        ):
            with self.subTest(resource=name):
                adapter = WeexAccountRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    transport=lambda prepared, timeout: b'{"data":{"garbage":"x"}}',
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    call(adapter)
                self.assertEqual(ctx.exception.code, "invalid_response")

    def test_paginated_bill_object_with_items_remains_valid(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: b'{"data":{"items":[{"income":"1"}],"nextKeyId":"2"}}',
        )
        result = adapter.get_bills(
            market="futures",
            trading_mode="live",
            bill_type="income",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(result["bills"]["items"], [{"income": "1"}])
        self.assertEqual(result["bills"]["nextKeyId"], "2")

    def test_account_list_responses_reject_non_object_items(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        context = authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a")
        cases = (
            (
                "balances",
                b'["garbage"]',
                lambda adapter: adapter.get_balance(
                    market="spot", trading_mode="live", context=context
                ),
            ),
            (
                "positions",
                b'["garbage"]',
                lambda adapter: adapter.get_positions(
                    market="futures", trading_mode="live", context=context
                ),
            ),
            (
                "orders",
                b'["garbage"]',
                lambda adapter: adapter.get_orders(
                    market="futures", trading_mode="live", status="open", context=context
                ),
            ),
            (
                "trades",
                b'["garbage"]',
                lambda adapter: adapter.get_trades(
                    market="spot", trading_mode="live", symbol="BTCUSDT", context=context
                ),
            ),
            (
                "bills",
                b'["garbage"]',
                lambda adapter: adapter.get_bills(
                    market="futures", trading_mode="live", bill_type="income", context=context
                ),
            ),
            (
                "paginated_bills",
                b'{"data":{"items":["garbage"],"nextKeyId":"2"}}',
                lambda adapter: adapter.get_bills(
                    market="futures", trading_mode="live", bill_type="income", context=context
                ),
            ),
        )
        for name, response_body, call in cases:
            with self.subTest(resource=name):
                adapter = WeexAccountRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    transport=lambda prepared, timeout, response_body=response_body: response_body,
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    call(adapter)
                self.assertEqual(ctx.exception.code, "invalid_response")

    def test_account_empty_lists_remain_valid(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: b"[]",
        )
        result = adapter.get_balance(
            market="spot",
            trading_mode="live",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(result["balances"], [])

    def test_account_uses_provider_permissions_when_request_omits_permissions(self):
        from tests.context_helpers import authenticated_context, credential_fingerprint

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.secret_provider import StaticMappingSecretProvider
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        fingerprint = credential_fingerprint(
            key_id="key_provider_only",
            api_key="AK",
            api_secret="SK",
            api_passphrase="PP",
        )
        provider = StaticMappingSecretProvider(
            {
                "credref_provider_only": {
                    "key_id": "key_provider_only",
                    "api_key": "AK",
                    "api_secret": "SK",
                    "api_passphrase": "PP",
                    "valid_until": 3_000_000_000_000,
                }
            }
        )
        adapter = WeexAccountRestAdapter(
            secret_provider=provider,
            transport=lambda prepared, timeout: b'{"balances": []}',
        )
        service = build_default_service(
            registry=build_default_registry(
                enabled_modules={"market", "account"},
            ),
            account_adapter=adapter,
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "account_provider_only",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                    },
                },
            },
            context=authenticated_context(
                tenant_id="tenant_a",
                user_id="user_a",
                session_id="session_a",
                binding_id="credref_provider_only",
                credential_fingerprint=fingerprint,
            ),
        )

        self.assertTrue(response["result"]["ok"])
        self.assertEqual(response["result"]["data"]["market"], "spot")

    def test_request_provider_rejects_caller_plaintext_account_credential(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.secret_provider import UnconfiguredSecretProvider
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        private_calls = []

        def transport(prepared, timeout):
            private_calls.append(prepared)
            return b'{"balances": []}'

        adapter = WeexAccountRestAdapter(
            secret_provider=UnconfiguredSecretProvider(),
            transport=transport,
        )
        response = build_default_service(
            registry=build_default_registry(
                enabled_modules={"market", "account"},
            ),
            account_adapter=adapter,
        ).handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "account-inline-provider",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "credential": {
                            "type": "plaintext",
                            "api_key": "AK_INLINE",
                            "api_secret": "SK_INLINE",
                            "api_passphrase": "PP_INLINE",
                        },
                    },
                },
            },
            context=authenticated_context(),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "invalid_arguments")
        self.assertEqual(private_calls, [])
        serialized = json.dumps(response, sort_keys=True)
        self.assertNotIn("AK_INLINE", serialized)
        self.assertNotIn("SK_INLINE", serialized)
        self.assertNotIn("PP_INLINE", serialized)

    def test_account_tool_fails_closed_when_secret_provider_unconfigured(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        service = build_default_service(
            registry=build_default_registry(
                enabled_modules={"market", "account"},
            )
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "account_1",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                    },
                },
            },
            context=authenticated_context(
                tenant_id="tenant_a",
                user_id="user_a",
                session_id="session_a",
                binding_id="trusted-binding",
            ),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "secret_provider_unconfigured")
        self.assertNotIn("credref_a", str(response))

    def test_weex_account_adapter_builds_signed_spot_balance_request(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        captured = {}

        def fake_transport(prepared, timeout_seconds):
            captured.update(prepared)
            captured["timeout_seconds"] = timeout_seconds
            return json.dumps({"balances": [{"asset": "USDT", "free": "1", "locked": "0"}]}).encode()

        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=fake_transport,
            time_func=lambda: 1234.567,
            timeout_seconds=3.0,
        )
        result = adapter.get_balance(
            market="spot",
            trading_mode="live",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(result["market"], "spot")
        self.assertEqual(result["balances"][0]["asset"], "USDT")
        self.assertEqual(captured["method"], "GET")
        self.assertEqual(captured["url"], "https://api-spot.weex.com/api/v3/account")
        self.assertEqual(captured["headers"]["ACCESS-KEY"], "AK_TEST")
        self.assertEqual(captured["headers"]["ACCESS-PASSPHRASE"], "PP_TEST")
        self.assertEqual(captured["headers"]["ACCESS-TIMESTAMP"], "1234567")
        self.assertIn("ACCESS-SIGN", captured["headers"])
        self.assertEqual(captured["timeout_seconds"], 3.0)

    def test_spot_balance_retains_only_observed_typed_account_fields(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.service import build_default_service

        typed = {
            "accountType": "SPOT",
            "balances": [{"asset": "USDT", "free": "1", "locked": "0"}],
            "canTrade": False,
            "canDeposit": True,
            "canWithdraw": False,
            "makerCommission": 0,
            "takerCommission": 8,
            "commissionRates": {"maker": "0.00000000", "taker": "0.00080000"},
            "permissions": ["SPOT"],
            "symbolCommissions": {"BTCUSDT": {"makerCommission": "0.0001", "takerCommission": "0.0002"}},
            "uid": 9_007_199_254_740_993,
            "updateTime": 1_751_234_567_890,
        }
        upstream = {
            **typed,
            "commissionRates": {**typed["commissionRates"], "unknown": "omit"},
            "symbolCommissions": {
                "BTCUSDT": {**typed["symbolCommissions"]["BTCUSDT"], "unknown": "omit"},
                "ETHUSDT": {"unrecognized": "omit"},
            },
            "brokered": False,
            "requireSelfTradePrevention": True,
            "preventSor": False,
            "unrecognized": "omit",
        }
        service = build_default_service(account_adapter=WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda _prepared, _timeout: json.dumps({"data": upstream}).encode(),
        ))
        response = service.handle_jsonrpc({
            "jsonrpc": "2.0", "id": "typed-spot-account", "method": "tools/call",
            "params": {
                "name": "account_get_balance", "arguments": {"market": "spot", "trading_mode": "live"},
            },
        }, context=authenticated_context())

        self.assertTrue(response["result"]["ok"], response)
        self.assertEqual(response["result"]["structuredContent"]["data"], {
            "market": "spot", "trading_mode": "live", "source": "weex_private_rest", **typed,
        })

    def test_spot_balance_does_not_copy_malformed_optional_account_fields(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        upstream = {
            "balances": [],
            "canTrade": "true",
            "makerCommission": False,
            "permissions": [{"unexpected": "omit"}],
            "updateTime": "1751234567890",
            "commissionRates": {"maker": None, "taker": "0.0002"},
        }
        result = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda _prepared, _timeout: json.dumps(upstream).encode(),
        ).get_balance(market="spot", trading_mode="live", context=authenticated_context())

        self.assertEqual(result, {
            "market": "spot", "trading_mode": "live", "source": "weex_private_rest",
            "balances": [], "commissionRates": {"taker": "0.0002"},
        })

    def test_spot_balance_published_schema_describes_typed_optional_fields(self):
        from weex_mcp.tool_registry import build_default_registry

        tool = next(
            entry for entry in build_default_registry().list_tools() if entry["name"] == "account_get_balance"
        )
        data = tool["outputSchema"]["properties"]["data"]
        fields = data.get("properties", {})

        self.assertEqual(fields.get("canTrade"), {"type": "boolean"})
        self.assertEqual(fields.get("makerCommission"), {"type": "integer"})
        self.assertEqual(fields.get("permissions"), {"type": "array", "items": {"type": "string"}})
        self.assertEqual(fields["commissionRates"]["properties"]["maker"], {"type": "string"})
        self.assertEqual(
            fields["symbolCommissions"]["additionalProperties"]["properties"]["takerCommission"],
            {"type": "string"},
        )
        self.assertNotIn("canTrade", data.get("required", []))
        self.assertNotIn("brokered", fields)

    def test_futures_commission_keeps_absent_manual_rates_absent(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        for partial in ({}, {"makerCommissionRate": "0"}, {"takerCommissionRate": "0.0002"}):
            with self.subTest(partial=partial):
                upstream = {"symbol": "BTCUSDT", **partial}
                adapter = WeexAccountRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    transport=lambda _prepared, _timeout, upstream=upstream: json.dumps(upstream).encode(),
                )
                result = adapter.get_commission_rate(
                    market="futures", trading_mode="live", symbol="BTCUSDT", context=authenticated_context(),
                )

                self.assertEqual(result["commission_rate"], upstream)

    def test_weex_account_adapter_uses_sim_balance_endpoint_for_futures_demo(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter

        captured = {}

        def fake_transport(prepared, timeout_seconds):
            captured.update(prepared)
            return json.dumps({"data": [{"marginCoin": "USDT", "availableBalance": "9"}]}).encode()

        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=fake_transport,
            time_func=lambda: 1234.567,
        )
        result = adapter.get_balance(
            market="futures",
            trading_mode="demo",
                        context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertEqual(result["market"], "futures")
        self.assertEqual(result["trading_mode"], "demo")
        self.assertEqual(captured["url"], "https://api-contract.weex.com/capi/v3/sim/balance")

    def test_weex_account_adapter_rejects_business_error_payload(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        def fake_transport(prepared, timeout_seconds):
            return json.dumps({"code": "401001", "msg": "invalid signature", "data": None}).encode()

        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=fake_transport,
            time_func=lambda: 1234.567,
        )

        with self.assertRaises(WeexRestBusinessError):
            adapter.get_balance(
                market="futures",
                trading_mode="demo",
                                context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
            )

    def test_account_balance_rejects_explicit_success_false_even_with_balances(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: b'{"success":false,"data":{"balances":[{"asset":"USDT"}]}}',
        )
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_balance(
                market="spot",
                trading_mode="live",
                                context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
            )

    def test_account_balance_rejects_nested_business_failure(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        for response in (
            b'{"code":"0","data":{"success":false,"balances":[]}}',
            b'{"code":"0","data":{"code":"401001","msg":"invalid signature","balances":[]}}',
        ):
            with self.subTest(response=response):
                adapter = WeexAccountRestAdapter(
                    secret_provider=FakeSecretProvider(),
                    transport=lambda prepared, timeout, response=response: response,
                )
                with self.assertRaises(WeexRestBusinessError):
                    adapter.get_balance(
                        market="futures",
                        trading_mode="demo",
                                                context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
                    )


if __name__ == "__main__":
    unittest.main()
