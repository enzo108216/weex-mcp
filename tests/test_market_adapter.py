import json
import unittest


class FakeMarketAdapter:
    def __init__(self):
        self.calls = []

    def get_symbol_price(self, *, market, symbol, price_type=None):
        self.calls.append((market, symbol, price_type))
        return {
            "market": market,
            "symbol": symbol,
            "price": "123.45",
            "source": "fake_market_adapter",
            "raw": {"symbol": symbol, "price": "123.45"},
        }


class MarketAdapterTests(unittest.TestCase):
    def test_market_adapter_retries_transient_transport_failures_with_bounded_backoff(self):
        from urllib.error import URLError

        from weex_mcp.adapters.market import WeexMarketRestAdapter

        attempts = []
        delays = []

        def flaky_transport(url, timeout_seconds):
            attempts.append(url)
            if len(attempts) < 3:
                raise TimeoutError("temporary market timeout")
            return b'{"symbol":"BTCUSDT","price":"1"}'

        try:
            adapter = WeexMarketRestAdapter(
                transport=flaky_transport,
                max_attempts=3,
                retry_base_delay_seconds=0.01,
                sleep_func=delays.append,
            )
        except TypeError as exc:
            self.fail(str(exc))

        result = adapter.get_symbol_price(market="spot", symbol="BTCUSDT")

        self.assertEqual(result["price"], "1")
        self.assertEqual(len(attempts), 3)
        self.assertEqual(delays, [0.01, 0.02])

        url_attempts = []

        def flaky_url_transport(url, timeout_seconds):
            url_attempts.append(url)
            if len(url_attempts) == 1:
                raise URLError("temporary DNS failure")
            return b'{"symbol":"BTCUSDT","price":"2"}'

        url_result = WeexMarketRestAdapter(
            transport=flaky_url_transport,
            max_attempts=2,
            retry_base_delay_seconds=0,
            sleep_func=delays.append,
        ).get_symbol_price(market="spot", symbol="BTCUSDT")
        self.assertEqual(url_result["price"], "2")
        self.assertEqual(len(url_attempts), 2)

    def test_market_adapter_does_not_retry_json_or_shape_failures(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        malformed_json_attempts = []
        try:
            malformed_json_adapter = WeexMarketRestAdapter(
                transport=lambda url, timeout: malformed_json_attempts.append(url) or b"not-json",
                max_attempts=3,
                sleep_func=lambda delay: self.fail(f"unexpected retry delay {delay}"),
            )
        except TypeError as exc:
            self.fail(str(exc))
        with self.assertRaises(json.JSONDecodeError):
            malformed_json_adapter.get_symbol_price(market="spot", symbol="BTCUSDT")
        self.assertEqual(len(malformed_json_attempts), 1)

        malformed_shape_attempts = []
        try:
            malformed_shape_adapter = WeexMarketRestAdapter(
                transport=lambda url, timeout: malformed_shape_attempts.append(url) or b'{"symbol":"BTCUSDT"}',
                max_attempts=3,
                sleep_func=lambda delay: self.fail(f"unexpected retry delay {delay}"),
            )
        except TypeError as exc:
            self.fail(str(exc))
        with self.assertRaises(WeexRestBusinessError):
            malformed_shape_adapter.get_symbol_price(market="spot", symbol="BTCUSDT")
        self.assertEqual(len(malformed_shape_attempts), 1)

    def test_market_adapter_does_not_retry_http_or_business_failures(self):
        from urllib.error import HTTPError

        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        http_attempts = []

        def http_failure(url, timeout_seconds):
            http_attempts.append(url)
            raise HTTPError(url, 400, "bad request", {}, None)

        try:
            http_adapter = WeexMarketRestAdapter(
                transport=http_failure,
                max_attempts=3,
                sleep_func=lambda delay: self.fail(f"unexpected retry delay {delay}"),
            )
        except TypeError as exc:
            self.fail(str(exc))
        with self.assertRaises(HTTPError):
            http_adapter.get_symbol_price(market="spot", symbol="BTCUSDT")
        self.assertEqual(len(http_attempts), 1)

        business_attempts = []
        try:
            business_adapter = WeexMarketRestAdapter(
                transport=lambda url, timeout: business_attempts.append(url)
                or b'{"code":"400001","msg":"bad symbol"}',
                max_attempts=3,
                sleep_func=lambda delay: self.fail(f"unexpected retry delay {delay}"),
            )
        except TypeError as exc:
            self.fail(str(exc))
        with self.assertRaises(WeexRestBusinessError):
            business_adapter.get_symbol_price(market="spot", symbol="BTCUSDT")
        self.assertEqual(len(business_attempts), 1)

    def test_market_depth_rejects_malformed_price_levels(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        malformed_books = (
            {"bids": ["not-a-level"], "asks": []},
            {"bids": [["1"]], "asks": []},
            {"bids": [["0", "1"]], "asks": []},
            {"bids": [["1", "NaN"]], "asks": []},
            {"bids": [], "asks": [["1", "-1"]]},
        )
        for book in malformed_books:
            with self.subTest(book=book):
                adapter = WeexMarketRestAdapter(transport=lambda url, timeout, book=book: json.dumps(book).encode())
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    adapter.get_depth(market="spot", symbol="BTCUSDT")
                self.assertEqual(ctx.exception.code, "invalid_response")

    def test_depth_normalizes_contract_no_data_to_empty_levels(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        adapter = WeexMarketRestAdapter(
            transport=lambda _url, _timeout: b'{"bids":null,"asks":null,"lastUpdateId":null}'
        )

        result = adapter.get_depth(market="futures", symbol="BTCUSDT")

        self.assertEqual(result["bids"], [])
        self.assertEqual(result["asks"], [])

    def test_depth_rejects_partial_null_levels(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexMarketRestAdapter(
            transport=lambda _url, _timeout: b'{"bids":null,"asks":[]}'
        )

        with self.assertRaises(WeexRestBusinessError) as raised:
            adapter.get_depth(market="futures", symbol="BTCUSDT")

        self.assertEqual(raised.exception.code, "invalid_response")

    def test_market_klines_reject_malformed_rows_and_accept_real_shape(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        malformed_rows = (
            ["not-a-row"],
            [[1, "1", "2"]],
            [[1, "0", "2", "1", "1", "1"]],
            [[1, "1", "Infinity", "1", "1", "1"]],
            [[1, "1", "2", "0.5", "1", "-1"]],
        )
        for rows in malformed_rows:
            with self.subTest(rows=rows):
                adapter = WeexMarketRestAdapter(transport=lambda url, timeout, rows=rows: json.dumps(rows).encode())
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    adapter.get_klines(market="futures", symbol="BTCUSDT", interval="1m")
                self.assertEqual(ctx.exception.code, "invalid_response")

        real_shape = [[1, "1", "2", "0.5", "1.5", "3", 2, "4", 5, "6", "7"]]
        result = WeexMarketRestAdapter(
            transport=lambda url, timeout: json.dumps(real_shape).encode()
        ).get_klines(market="spot", symbol="BTCUSDT", interval="1m")
        self.assertEqual(result["klines"], real_shape)

    def test_market_adapter_rejects_catalog_invalid_depth_and_kline_arguments_before_transport(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requests = []
        adapter = WeexMarketRestAdapter(transport=lambda url, timeout: requests.append(url) or b"[]")
        invalid_calls = (
            lambda: adapter.get_depth(market="spot", symbol="BTCUSDT", limit="10"),
            lambda: adapter.get_klines(market="spot", symbol="BTCUSDT", interval="3h"),
            lambda: adapter.get_klines(market="futures", symbol="BTCUSDT", interval="2h"),
            lambda: adapter.get_klines(market="futures", symbol="BTCUSDT", interval="1m", limit="1001"),
        )
        for call in invalid_calls:
            with self.subTest(call=call):
                with self.assertRaises(ValueError):
                    call()
        self.assertEqual(requests, [])

    def test_kline_urls_only_include_fields_supported_by_each_market_catalog(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requested_urls = []

        def fake_transport(url, timeout_seconds):
            requested_urls.append(url)
            return b"[]"

        adapter = WeexMarketRestAdapter(transport=fake_transport)
        adapter.get_klines(
            market="spot",
            symbol="BTCUSDT",
            interval="1m",
            start_time="100",
            end_time="200",
            limit="10",
        )
        adapter.get_klines(
            market="futures",
            symbol="BTCUSDT",
            interval="1m",
            start_time="100",
            end_time="200",
            limit="10",
        )

        self.assertEqual(
            requested_urls[0],
            "https://api-spot.weex.com/api/v3/market/klines?symbol=BTCUSDT&interval=1m",
        )
        self.assertEqual(
            requested_urls[1],
            "https://api-contract.weex.com/capi/v3/market/klines?symbol=BTCUSDT&interval=1m&limit=10",
        )

    def test_market_tool_uses_injected_adapter_and_normalizes_symbol(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service

        adapter = FakeMarketAdapter()
        service = build_default_service(market_adapter=adapter)
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "market_1",
                "method": "tools/call",
                "params": {
                    "name": "market_get_symbol_price",
                    "arguments": {"market": "spot", "symbol": "btc/usdt"},
                },
            },
            context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertTrue(response["result"]["ok"])
        self.assertEqual(response["result"]["data"]["price"], "123.45")
        self.assertEqual(response["result"]["data"]["source"], "fake_market_adapter")
        self.assertEqual(adapter.calls, [("spot", "BTCUSDT", None)])

    def test_weex_market_rest_adapter_builds_spot_and_futures_urls(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requested_urls = []

        def fake_transport(url, timeout_seconds):
            requested_urls.append((url, timeout_seconds))
            symbol = "ETHUSDT" if "ETHUSDT" in url else "BTCUSDT"
            return json.dumps({"symbol": symbol, "price": "50000.01"}).encode()

        adapter = WeexMarketRestAdapter(transport=fake_transport, timeout_seconds=2.5)

        spot = adapter.get_symbol_price(market="spot", symbol="BTCUSDT")
        futures = adapter.get_symbol_price(market="futures", symbol="ETHUSDT", price_type="MARK")
        index = adapter.get_symbol_price(market="futures", symbol="BTCUSDT", price_type="INDEX")

        self.assertEqual(spot["price"], "50000.01")
        self.assertIn("https://api-spot.weex.com/api/v3/market/ticker/price?symbol=BTCUSDT", requested_urls[0][0])
        self.assertEqual(requested_urls[0][1], 2.5)
        self.assertIn("https://api-contract.weex.com/capi/v3/market/symbolPrice?", requested_urls[1][0])
        self.assertIn("symbol=ETHUSDT", requested_urls[1][0])
        self.assertIn("priceType=3", requested_urls[1][0])
        self.assertNotIn("priceType=MARK", requested_urls[1][0])
        self.assertEqual(futures["source"], "weex_public_rest")
        self.assertIn("priceType=INDEX", requested_urls[2][0])
        self.assertEqual(index["symbol"], "BTCUSDT")

    def test_book_ticker_accepts_empty_no_data_for_requested_symbol(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        result = WeexMarketRestAdapter(
            transport=lambda _url, _timeout: b"[]"
        ).get_book_ticker(market="futures", symbol="BTCUSDT")

        self.assertEqual(result["book_tickers"], [])
        self.assertEqual(result["symbol"], "BTCUSDT")

    def test_spot_zero_no_data_price_is_preserved_only_for_the_pinned_shape(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        unavailable = {"symbol": "BTCUSDT", "price": "0"}
        available = {"symbol": "ETHUSDT", "price": "42.1"}
        for arguments, api_payload, response_key, expected in (
            ({"symbol": "BTCUSDT"}, unavailable, "price", "0"),
            ({"symbols": ["BTCUSDT", "ETHUSDT"]}, [unavailable, available], "prices", [unavailable, available]),
            ({}, [unavailable], "prices", [unavailable]),
        ):
            with self.subTest(arguments=arguments):
                adapter = WeexMarketRestAdapter(transport=lambda _url, _timeout, api_payload=api_payload: json.dumps(api_payload).encode())
                self.assertEqual(adapter.get_symbol_price(market="spot", **arguments)[response_key], expected)

        for market, api_payload in (
            ("futures", unavailable),
            ("spot", {"symbol": "BTCUSDT", "price": 0}),
            ("spot", {"symbol": "BTCUSDT", "price": "0.0"}),
            ("spot", {"symbol": "BTCUSDT", "lastPrice": "0"}),
            ("spot", {"symbol": "ETHUSDT", "price": "0"}),
        ):
            with self.subTest(market=market, api_payload=api_payload):
                adapter = WeexMarketRestAdapter(transport=lambda _url, _timeout, api_payload=api_payload: json.dumps(api_payload).encode())
                with self.assertRaises(WeexRestBusinessError):
                    adapter.get_symbol_price(market=market, symbol="BTCUSDT")

    def test_spot_ticker_retains_zero_price_when_volume_and_trade_count_are_zero(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        absent = {"symbol": "BTCUSDT", "lastPrice": "0.00000000", "volume": "0", "quoteVolume": "0.0", "count": 0}
        present = {"symbol": "ETHUSDT", "lastPrice": "42.1", "volume": "12", "quoteVolume": "14", "count": 2}
        absent_as_text = {**absent, "count": "0"}
        for arguments, payload, expected in (
            ({"symbol": "BTCUSDT"}, absent, [absent]),
            ({"symbols": ["BTCUSDT", "ETHUSDT"]}, [present, absent_as_text], [present, absent_as_text]),
            ({}, [present, absent], [present, absent]),
        ):
            with self.subTest(arguments=arguments):
                adapter = WeexMarketRestAdapter(
                    transport=lambda _url, _timeout, payload=payload: json.dumps(payload).encode(),
                )
                try:
                    result = adapter.get_ticker_24h(market="spot", **arguments)
                except WeexRestBusinessError as exc:
                    self.fail(f"Valid no-trade ticker was rejected: {exc.message}")
                self.assertEqual(result["tickers"], expected)

    def test_ticker_zero_price_does_not_accept_incomplete_or_invalid_no_trade_evidence(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        absent = {"symbol": "BTCUSDT", "lastPrice": "0", "volume": "0", "quoteVolume": "0", "count": "0"}
        for market, payload in (
            ("futures", absent),
            ("spot", {key: value for key, value in absent.items() if key != "quoteVolume"}),
            ("spot", {**absent, "volume": "1"}),
            ("spot", {**absent, "quoteVolume": "NaN"}),
            ("spot", {**absent, "count": False}),
            ("spot", {**absent, "count": "0.0"}),
            ("spot", {**absent, "lastPrice": "-1"}),
            ("spot", {**absent, "lastPrice": False}),
            ("spot", {**absent, "symbol": "ETHUSDT"}),
        ):
            with self.subTest(market=market, payload=payload):
                adapter = WeexMarketRestAdapter(
                    transport=lambda _url, _timeout, payload=payload: json.dumps(payload).encode(),
                )
                with self.assertRaisesRegex(WeexRestBusinessError, "invalid numeric field|requested symbol"):
                    adapter.get_ticker_24h(market=market, symbol="BTCUSDT")

    def test_spot_zero_no_data_book_preserves_all_zero_rows_but_rejects_mixed_rows(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        absent = {"symbol": "BTCUSDT", "bidPrice": "0", "bidQty": "0", "askPrice": "0", "askQty": "0"}
        present = {"symbol": "ETHUSDT", "bidPrice": "1", "bidQty": "2", "askPrice": "3", "askQty": "4"}
        for arguments, api_payload, expected in (
            ({"symbol": "BTCUSDT"}, absent, [absent]),
            ({"symbols": ["BTCUSDT", "ETHUSDT"]}, [present, absent], [present, absent]),
        ):
            with self.subTest(arguments=arguments):
                adapter = WeexMarketRestAdapter(transport=lambda _url, _timeout, api_payload=api_payload: json.dumps(api_payload).encode())
                self.assertEqual(adapter.get_book_ticker(market="spot", **arguments)["book_tickers"], expected)

        for market, api_payload in (
            ("futures", [absent]),
            ("spot", {**absent, "bidPrice": "1"}),
            ("spot", {**absent, "bidQty": False}),
            ("spot", {**absent, "askQty": 0}),
            ("spot", {**absent, "symbol": "ETHUSDT"}),
        ):
            with self.subTest(market=market, api_payload=api_payload):
                adapter = WeexMarketRestAdapter(transport=lambda _url, _timeout, api_payload=api_payload: json.dumps(api_payload).encode())
                with self.assertRaises(WeexRestBusinessError):
                    adapter.get_book_ticker(market=market, symbol="BTCUSDT")

    def test_funding_history_accepts_recent_start_only_and_preserves_wire(self):
        from urllib.parse import parse_qs, urlsplit

        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requested_urls = []

        def transport(url, _timeout):
            requested_urls.append(url)
            return b'[{"symbol":"BTCUSDT","fundingRate":"0","fundingTime":1700000000000}]'

        now_ms = 1_800_000_000_000
        start_ms = now_ms - 24 * 60 * 60 * 1000
        adapter = WeexMarketRestAdapter(
            transport=transport,
            time_func=lambda: now_ms / 1000,
        )
        adapter.get_funding_rate(
            market="futures",
            mode="history",
            symbol="BTCUSDT",
            start_time=str(start_ms),
        )

        start_query = parse_qs(urlsplit(requested_urls[0]).query)
        self.assertEqual(start_query["startTime"], [str(start_ms)])
        self.assertNotIn("endTime", start_query)

    def test_funding_history_rejects_end_only_and_stale_start_before_transport(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        now_ms = 1_800_000_000_000
        requests = []
        adapter = WeexMarketRestAdapter(
            transport=lambda url, _timeout: requests.append(url) or b"[]",
            time_func=lambda: now_ms / 1000,
        )

        for arguments in (
            {"end_time": str(now_ms)},
            {"start_time": str(now_ms - 8 * 24 * 60 * 60 * 1000)},
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    adapter.get_funding_rate(
                        market="futures",
                        mode="history",
                        symbol="BTCUSDT",
                        **arguments,
                    )
        self.assertEqual(requests, [])

    def test_funding_history_rejects_non_millisecond_single_bound_before_transport(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requests = []
        adapter = WeexMarketRestAdapter(
            transport=lambda url, _timeout: requests.append(url)
            or b'[{"symbol":"BTCUSDT","fundingRate":"0","fundingTime":1700000000000}]'
        )

        with self.assertRaises(ValueError):
            adapter.get_funding_rate(
                market="futures",
                mode="history",
                symbol="BTCUSDT",
                end_time="1",
            )
        self.assertEqual(requests, [])

    def test_server_time_and_ping_use_fixed_public_endpoints_and_strict_success_evidence(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        attempts = []

        def fake_transport(url, timeout_seconds):
            attempts.append(url)
            if len(attempts) == 1:
                raise TimeoutError("retry")
            if url.endswith("/api/v3/time"):
                return b'{"serverTime":1700000000000}'
            if url.endswith("/capi/v3/market/time"):
                return b'{"serverTime":"1700000000001"}'
            if url.endswith("/api/v3/ping"):
                return b"{}"
            raise AssertionError(url)

        adapter = WeexMarketRestAdapter(
            transport=fake_transport,
            max_attempts=2,
            retry_base_delay_seconds=0,
            sleep_func=lambda delay: None,
        )
        spot_time = adapter.get_server_time(market="spot")
        futures_time = adapter.get_server_time(market="futures")
        ping = adapter.ping(market="spot")

        self.assertEqual(attempts[:2], ["https://api-spot.weex.com/api/v3/time"] * 2)
        self.assertEqual(attempts[2], "https://api-contract.weex.com/capi/v3/market/time")
        self.assertEqual(attempts[3], "https://api-spot.weex.com/api/v3/ping")
        self.assertEqual(spot_time["server_time"], 1_700_000_000_000)
        self.assertEqual(spot_time["endpoint"], "spot.config.get_server_time")
        self.assertEqual(futures_time["server_time"], 1_700_000_000_001)
        self.assertEqual(futures_time["endpoint"], "market.get_server_time")
        self.assertTrue(ping["reachable"])
        self.assertEqual(ping["endpoint"], "spot.config.ping")
        self.assertNotIn("raw", ping)

        invalid_times = (True, 1.5, -1, 9_223_372_036_854_775_808, "01")
        for server_time in invalid_times:
            with self.subTest(server_time=server_time):
                invalid_adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, server_time=server_time: json.dumps(
                        {"serverTime": server_time}
                    ).encode()
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    invalid_adapter.get_server_time(market="spot")
                self.assertEqual(ctx.exception.code, "invalid_response")

        for body in (b"[]", b'{"ok":true}', b'{"data":{}}'):
            with self.subTest(ping_body=body):
                invalid_adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, body=body: body
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    invalid_adapter.ping(market="spot")
                self.assertEqual(ctx.exception.code, "invalid_response")
        with self.assertRaises(ValueError):
            adapter.ping(market="futures")

    def test_fixed_market_response_retains_documented_typed_metadata(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.service import build_default_service

        rate_limits = [{"rateLimitType": "REQUEST_WEIGHT", "interval": "MINUTE", "intervalNum": 1, "limit": 100}]
        exchange = {"symbols": [{"symbol": "BTCUSDT"}], "rateLimits": rate_limits}
        cases = [
            ("market_get_symbol_price", {"market": "futures", "symbol": "BTCUSDT"},
             {"symbol": "BTCUSDT", "price": "11", "time": 1_700_000_000_001},
             {"time": 1_700_000_000_001}),
            ("market_get_depth", {"market": "spot", "symbol": "BTCUSDT"},
             {"bids": [], "asks": [], "lastUpdateId": 17}, {"lastUpdateId": 17}),
            ("market_get_exchange_info", {"market": "futures"},
             {**exchange, "assets": [{"asset": "USDT", "marginAvailable": True}]},
             {"rateLimits": rate_limits, "assets": [{"asset": "USDT", "marginAvailable": True}]}),
            ("market_get_exchange_info", {"market": "spot"},
             {**exchange, "timezone": "UTC", "serverTime": 1_700_000_000_002},
             {"rateLimits": rate_limits, "timezone": "UTC", "serverTime": 1_700_000_000_002}),
        ]
        for tool, arguments, upstream, expected in cases:
            with self.subTest(tool=tool, market=arguments["market"]):
                adapter = WeexMarketRestAdapter(
                    transport=lambda _url, _timeout, upstream=upstream: json.dumps({**upstream, "unrelated": {"opaque": True}}).encode(),
                )
                service = build_default_service(market_adapter=adapter)
                reply = service.handle_jsonrpc({
                    "jsonrpc": "2.0", "id": "market", "method": "tools/call",
                    "params": {"name": tool, "arguments": arguments},
                })
                data = reply["result"]["structuredContent"]["data"]
                self.assertEqual({field: data.get(field) for field in expected}, expected)
                self.assertNotIn("unrelated", data)
                self.assertNotIn("raw", data)

    def test_spot_exchange_info_maps_typed_filters_and_requires_response_coverage(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        requested_urls = []

        def fake_transport(url, timeout_seconds):
            requested_urls.append(url)
            return json.dumps(
                {
                    "symbols": [
                        {"symbol": "BTCUSDT", "status": "TRADING"},
                        {"symbol": "ETHUSDT", "status": "TRADING"},
                    ]
                }
            ).encode()

        adapter = WeexMarketRestAdapter(transport=fake_transport)
        result = adapter.get_exchange_info(
            market="spot",
            symbols=["btc/usdt", "ETHUSDT"],
            symbol_status="TRADING",
        )

        self.assertEqual(
            requested_urls,
            [
                "https://api-spot.weex.com/api/v3/exchangeInfo?"
                "symbols=%5B%22BTCUSDT%22%2C%22ETHUSDT%22%5D&symbolStatus=TRADING"
            ],
        )
        self.assertIsNone(result["symbol"])
        self.assertEqual(result["symbol_status"], "TRADING")
        self.assertEqual([item["symbol"] for item in result["symbols"]], ["BTCUSDT", "ETHUSDT"])

        invalid_responses = (
            b'{"symbols":[{"symbol":"BTCUSDT","status":"TRADING"}]}',
            b'{"symbols":[{"symbol":"BTCUSDT","status":"TRADING"},{"symbol":"ETHUSDT","status":"HALT"}]}',
        )
        for body in invalid_responses:
            with self.subTest(body=body):
                invalid_adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, body=body: body
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    invalid_adapter.get_exchange_info(
                        market="spot",
                        symbols=["BTCUSDT", "ETHUSDT"],
                        symbol_status="TRADING",
                    )
                self.assertEqual(ctx.exception.code, "invalid_response")

        for call in (
            lambda: adapter.get_exchange_info(market="spot", symbol="BTCUSDT", symbols=["ETHUSDT"]),
            lambda: adapter.get_exchange_info(market="futures", symbols=["BTCUSDT"]),
            lambda: adapter.get_exchange_info(market="futures", symbol_status="TRADING"),
        ):
            with self.subTest(call=call):
                with self.assertRaises(ValueError):
                    call()

    def test_spot_multi_symbol_price_requires_unique_exact_identity_coverage(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        requested_urls = []
        response_body = b'[{"symbol":"ETHUSDT","price":"2"},{"symbol":"BTCUSDT","price":"1"}]'
        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: requested_urls.append(url) or response_body
        )
        result = adapter.get_symbol_price(
            market="spot",
            symbols=["btc/usdt", "ETHUSDT"],
        )

        self.assertEqual(
            requested_urls,
            [
                "https://api-spot.weex.com/api/v3/market/ticker/price?"
                "symbols=%5B%22BTCUSDT%22%2C%22ETHUSDT%22%5D"
            ],
        )
        self.assertEqual(result["market"], "spot")
        self.assertEqual(result["symbols"], ["BTCUSDT", "ETHUSDT"])
        self.assertEqual(
            result["prices"],
            [
                {"symbol": "ETHUSDT", "price": "2"},
                {"symbol": "BTCUSDT", "price": "1"},
            ],
        )
        self.assertNotIn("raw", result)

        invalid_bodies = (
            b"[]",
            b'[{"symbol":"BTCUSDT","price":"1"}]',
            b'[{"symbol":"BTCUSDT","price":"1"},{"symbol":"ETHUSDT","price":"2"},{"symbol":"XRPUSDT","price":"3"}]',
            b'[{"symbol":"BTCUSDT","price":"1"},{"symbol":"BTCUSDT","price":"2"}]',
            b'[{"symbol":"BTCUSDT","price":"1"},"ETHUSDT"]',
        )
        for body in invalid_bodies:
            with self.subTest(body=body):
                invalid_adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, body=body: body
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    invalid_adapter.get_symbol_price(
                        market="spot",
                        symbols=["BTCUSDT", "ETHUSDT"],
                    )
                self.assertEqual(ctx.exception.code, "invalid_response")

        with self.assertRaises(ValueError):
            adapter.get_symbol_price(market="spot", symbol="BTCUSDT", symbols=["ETHUSDT"])
        with self.assertRaises(ValueError):
            adapter.get_symbol_price(market="futures", symbols=["BTCUSDT"])

    def test_spot_all_symbol_price_uses_empty_query_and_requires_unique_valid_prices(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        requested_urls = []
        response_body = b'[{"symbol":"BTCUSDT","price":"1"},{"symbol":"ETHUSDT","price":"2"}]'
        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: requested_urls.append(url) or response_body
        )
        result = adapter.get_symbol_price(market="spot")

        self.assertEqual(
            requested_urls,
            ["https://api-spot.weex.com/api/v3/market/ticker/price"],
        )
        self.assertEqual(
            result["prices"],
            [
                {"symbol": "BTCUSDT", "price": "1"},
                {"symbol": "ETHUSDT", "price": "2"},
            ],
        )
        self.assertNotIn("raw", result)
        self.assertNotIn("symbol", result)
        self.assertNotIn("symbols", result)

        invalid_bodies = (
            b"[]",
            b'[{"symbol":"BTCUSDT","price":"1"},{"symbol":"BTCUSDT","price":"2"}]',
            b'[{"price":"1"}]',
            b'[{"symbol":true,"price":"1"}]',
            b'[{"symbol":123,"price":"1"}]',
            b'[{"symbol":"BTCUSDT","price":"0.0"}]',
            b'[{"symbol":"BTCUSDT","price":"1"},"ETHUSDT"]',
        )
        for body in invalid_bodies:
            with self.subTest(body=body):
                invalid_adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, body=body: body
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    invalid_adapter.get_symbol_price(market="spot")
                self.assertEqual(ctx.exception.code, "invalid_response")

        with self.assertRaises(ValueError):
            adapter.get_symbol_price(market="futures")

    def test_single_symbol_price_legacy_shape_remains_unchanged(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: b'{"symbol":"BTCUSDT","price":"1"}'
        )
        result = adapter.get_symbol_price(market="spot", symbol="BTCUSDT")

        self.assertEqual(result["symbol"], "BTCUSDT")
        self.assertEqual(result["price"], "1")
        self.assertNotIn("prices", result)

    def test_spot_price_rejects_price_type_and_futures_accepts_only_catalog_values(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requested_urls = []
        adapter = WeexMarketRestAdapter(transport=lambda url, timeout: requested_urls.append(url) or b'{"symbol":"BTCUSDT","price":"1"}')
        with self.assertRaises(ValueError):
            adapter.get_symbol_price(market="spot", symbol="BTCUSDT", price_type="MARK")
        for price_type in ("INDEX", "MARK"):
            adapter.get_symbol_price(market="futures", symbol="BTCUSDT", price_type=price_type)
        with self.assertRaises(ValueError):
            adapter.get_symbol_price(market="futures", symbol="BTCUSDT", price_type="LAST")
        self.assertEqual(len(requested_urls), 2)

    def test_symbol_price_rejects_response_for_a_different_symbol(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: b'{"symbol":"ETHUSDT","price":"1"}'
        )
        with self.assertRaises(WeexRestBusinessError) as ctx:
            adapter.get_symbol_price(market="spot", symbol="BTCUSDT")
        self.assertEqual(ctx.exception.code, "invalid_response")

    def test_symbol_price_rejects_missing_response_symbol_identity(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexMarketRestAdapter(
            transport=lambda _url, _timeout: b'{"price":"1"}'
        )

        with self.assertRaises(WeexRestBusinessError) as raised:
            adapter.get_symbol_price(market="futures", symbol="BTCUSDT")

        self.assertEqual(raised.exception.code, "invalid_response")

    def test_exchange_info_rejects_response_for_a_different_requested_symbol(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        for response in (
            b'{"symbols":[{"symbol":"ETHUSDT"}]}',
            b'{"symbol":["ETHUSDT"]}',
        ):
            with self.subTest(response=response):
                adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, response=response: response
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    adapter.get_exchange_info(market="futures", symbol="BTCUSDT")
                self.assertEqual(ctx.exception.code, "invalid_response")

    def test_exchange_info_accepts_matching_requested_symbol(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: b'{"symbols":[{"symbol":"BTCUSDT"},{"symbol":"ETHUSDT"}]}'
        )
        result = adapter.get_exchange_info(market="spot", symbol="btc/usdt")

        self.assertEqual(result["symbol"], "BTCUSDT")

    def test_market_adapter_error_fails_closed_without_leaking_url(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service

        class BrokenAdapter:
            def get_symbol_price(self, *, market, symbol, price_type=None):
                raise RuntimeError("https://api-spot.weex.com/secret?api_key=AK")

        service = build_default_service(market_adapter=BrokenAdapter())
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "market_2",
                "method": "tools/call",
                "params": {
                    "name": "market_get_symbol_price",
                    "arguments": {"market": "spot", "symbol": "BTCUSDT"},
                },
            },
            context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "upstream_error")
        self.assertNotIn("AK", str(response))

    def test_weex_market_rest_adapter_rejects_business_error_payload(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        def fake_transport(url, timeout_seconds):
            return json.dumps({"code": "400001", "msg": "bad symbol", "data": None}).encode()

        adapter = WeexMarketRestAdapter(transport=fake_transport)

        with self.assertRaises(WeexRestBusinessError):
            adapter.get_symbol_price(market="spot", symbol="BTCUSDT")

    def test_market_tool_returns_error_when_price_missing(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.service import build_default_service

        def fake_transport(url, timeout_seconds):
            return json.dumps({"code": "0", "msg": "success", "data": {}}).encode()

        service = build_default_service(market_adapter=WeexMarketRestAdapter(transport=fake_transport))
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "market_3",
                "method": "tools/call",
                "params": {
                    "name": "market_get_symbol_price",
                    "arguments": {"market": "spot", "symbol": "BTCUSDT"},
                },
            },
            context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "upstream_error")

    def test_market_price_rejects_explicit_success_false_even_with_data(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: b'{"success":false,"data":{"price":"1"}}'
        )
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_symbol_price(market="spot", symbol="BTCUSDT")

    def test_market_depth_rejects_explicit_success_false_even_with_order_book(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: b'{"success":false,"data":{"bids":[],"asks":[]}}'
        )
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_depth(market="spot", symbol="BTCUSDT")

    def test_market_rejects_nested_business_failure(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        for response in (
            b'{"code":"0","data":{"success":false,"price":"1"}}',
            b'{"code":"0","data":{"code":"400001","msg":"bad symbol","price":"1"}}',
        ):
            with self.subTest(response=response):
                adapter = WeexMarketRestAdapter(transport=lambda url, timeout, response=response: response)
                with self.assertRaises(WeexRestBusinessError):
                    adapter.get_symbol_price(market="spot", symbol="BTCUSDT")

    def test_market_rejects_empty_and_non_finite_prices(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        for value in ("", "NaN", "Infinity", "-Infinity"):
            with self.subTest(value=value):
                adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, value=value: json.dumps({"price": value}).encode()
                )
                with self.assertRaises(WeexRestBusinessError):
                    adapter.get_symbol_price(market="spot", symbol="BTCUSDT")


if __name__ == "__main__":
    unittest.main()
