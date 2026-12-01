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

    def test_futures_depth_normalizes_only_the_empty_upstream_dto(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        for raw in ({"lastUpdateId": 0, "bids": None, "asks": None}, {"lastUpdateId": 0}):
            with self.subTest(raw=raw):
                adapter = WeexMarketRestAdapter(transport=lambda url, timeout, payload=raw: json.dumps(payload).encode())
                result = adapter.get_depth(market="futures", symbol="BTCUSDT")
                self.assertEqual((result["bids"], result["asks"]), ([], []))
                self.assertEqual(result["raw"], raw)

        for market, raw in (
            ("futures", {}),
            ("futures", {"lastUpdateId": 23, "bids": None, "asks": None}),
            ("futures", {"lastUpdateId": 0, "bids": None, "asks": []}),
            ("spot", {"lastUpdateId": 0, "bids": None, "asks": None}),
        ):
            with self.subTest(market=market, raw=raw):
                adapter = WeexMarketRestAdapter(transport=lambda url, timeout, payload=raw: json.dumps(payload).encode())
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    adapter.get_depth(market=market, symbol="BTCUSDT")
                self.assertEqual(ctx.exception.code, "invalid_response")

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

    def test_kline_urls_and_explicit_rejection_of_unsupported_adapter_filters(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requested_urls = []

        def fake_transport(url, timeout_seconds):
            requested_urls.append(url)
            return b"[]"

        adapter = WeexMarketRestAdapter(transport=fake_transport)
        for market, filters in (
            ("spot", {"limit": "10"}),
            ("spot", {"start_time": "1786400000000"}),
            ("futures", {"end_time": "1786400000000"}),
        ):
            with self.subTest(market=market, filters=filters):
                with self.assertRaises(ValueError):
                    adapter.get_klines(market=market, symbol="BTCUSDT", interval="1m", **filters)
        self.assertEqual(requested_urls, [])
        adapter.get_klines(market="spot", symbol="BTCUSDT", interval="1m")
        adapter.get_klines(market="futures", symbol="BTCUSDT", interval="1m", limit="10")

        self.assertEqual(
            requested_urls[0],
            "https://api-spot.weex.com/api/v3/market/klines?symbol=BTCUSDT&interval=1m",
        )
        self.assertEqual(
            requested_urls[1],
            "https://api-contract.weex.com/capi/v3/market/klines?symbol=BTCUSDT&interval=1m&limit=10",
        )

    def test_market_tool_uses_injected_adapter_and_normalizes_symbol(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.tenant_context import TenantContext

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
            context=TenantContext(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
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

        self.assertEqual(spot["price"], "50000.01")
        self.assertIn("https://api-spot.weex.com/api/v3/market/ticker/price?symbol=BTCUSDT", requested_urls[0][0])
        self.assertEqual(requested_urls[0][1], 2.5)
        self.assertIn("https://api-contract.weex.com/capi/v3/market/symbolPrice?", requested_urls[1][0])
        self.assertIn("symbol=ETHUSDT", requested_urls[1][0])
        self.assertIn("priceType=MARK", requested_urls[1][0])
        self.assertEqual(futures["source"], "weex_public_rest")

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
        self.assertEqual(ping["raw"], {})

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
        )

        self.assertEqual(
            requested_urls,
            [
                "https://api-spot.weex.com/api/v3/exchangeInfo?"
                "symbols=%5B%22BTCUSDT%22%2C%22ETHUSDT%22%5D"
            ],
        )
        self.assertIsNone(result["symbol"])
        self.assertNotIn("symbol_status", result)
        self.assertEqual([item["symbol"] for item in result["symbols"]], ["BTCUSDT", "ETHUSDT"])

        invalid_responses = (b'{"symbols":[{"symbol":"BTCUSDT","status":"TRADING"}]}',)
        for body in invalid_responses:
            with self.subTest(body=body):
                invalid_adapter = WeexMarketRestAdapter(
                    transport=lambda url, timeout, body=body: body
                )
                with self.assertRaises(WeexRestBusinessError) as ctx:
                    invalid_adapter.get_exchange_info(
                        market="spot",
                        symbols=["BTCUSDT", "ETHUSDT"],
                    )
                self.assertEqual(ctx.exception.code, "invalid_response")

        for call in (
            lambda: adapter.get_exchange_info(market="spot", symbol="BTCUSDT", symbols=["ETHUSDT"]),
            lambda: adapter.get_exchange_info(market="spot", symbol="BTCUSDT", symbol_status="TRADING"),
            lambda: adapter.get_exchange_info(
                market="spot",
                symbols=["BTCUSDT", "ETHUSDT"],
                symbol_status="TRADING",
            ),
            lambda: adapter.get_exchange_info(market="futures", symbols=["BTCUSDT"]),
            lambda: adapter.get_exchange_info(market="futures", symbol_status="TRADING"),
        ):
            with self.subTest(call=call):
                with self.assertRaises(ValueError):
                    call()

    def test_spot_single_symbol_ticker_accepts_zero_byte_http_200_as_no_data(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexHttpResponse

        requests = []
        adapter = WeexMarketRestAdapter(
            transport=lambda url, timeout: requests.append(url) or WeexHttpResponse(200, b""),
        )

        result = adapter.get_ticker_24h(market="spot", symbol="BTCUSDT")

        self.assertEqual(requests, ["https://api-spot.weex.com/api/v3/market/ticker/24hr?symbol=BTCUSDT"])
        self.assertEqual(result["tickers"], [])
        self.assertIsNone(result["raw"])
        self.assertEqual(result["http_status"], 200)

    def test_zero_byte_and_invalid_market_responses_remain_errors_outside_exact_spot_ticker_case(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexHttpResponse, WeexRestBusinessError

        calls = (
            (WeexHttpResponse(200, b""), "get_ticker_24h", {"market": "spot"}, "invalid_response"),
            (WeexHttpResponse(200, b""), "get_ticker_24h", {"market": "spot", "symbols": ["BTCUSDT"]}, "invalid_response"),
            (WeexHttpResponse(200, b""), "get_ticker_24h", {"market": "futures", "symbol": "BTCUSDT"}, "invalid_response"),
            (WeexHttpResponse(200, b""), "get_book_ticker", {"market": "spot", "symbol": "BTCUSDT"}, "invalid_response"),
            (WeexHttpResponse(200, b" "), "get_ticker_24h", {"market": "spot", "symbol": "BTCUSDT"}, "invalid_response"),
            (WeexHttpResponse(200, b"{}"), "get_ticker_24h", {"market": "spot", "symbol": "BTCUSDT"}, "invalid_response"),
            (WeexHttpResponse(204, b""), "get_ticker_24h", {"market": "spot", "symbol": "BTCUSDT"}, "invalid_response"),
            (WeexHttpResponse(404, b""), "get_ticker_24h", {"market": "spot", "symbol": "BTCUSDT"}, "http_404"),
        )
        for response, method, kwargs, expected_code in calls:
            with self.subTest(response=response, method=method, kwargs=kwargs):
                adapter = WeexMarketRestAdapter(transport=lambda url, timeout, response=response: response)
                with self.assertRaises(WeexRestBusinessError) as caught:
                    getattr(adapter, method)(**kwargs)
                self.assertEqual(caught.exception.code, expected_code)
                self.assertEqual(caught.exception.http_status, response.status)

        unstamped = WeexMarketRestAdapter(transport=lambda url, timeout: b"")
        with self.assertRaises(WeexRestBusinessError) as caught:
            unstamped.get_ticker_24h(market="spot", symbol="BTCUSDT")
        self.assertEqual(caught.exception.code, "invalid_response")
        self.assertIsNone(caught.exception.http_status)

        from weex_mcp.tools.market import get_ticker_24h

        result = get_ticker_24h({"market": "spot", "symbol": "BTCUSDT"}, adapter=unstamped)
        self.assertEqual(result["error"]["code"], "upstream_error")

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
        self.assertEqual(result["raw"], json.loads(response_body))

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
        self.assertEqual(result["raw"], json.loads(response_body))
        self.assertNotIn("symbol", result)
        self.assertNotIn("symbols", result)

        invalid_bodies = (
            b'[{"symbol":"BTCUSDT","price":"1"},{"symbol":"BTCUSDT","price":"2"}]',
            b'[{"price":"1"}]',
            b'[{"symbol":true,"price":"1"}]',
            b'[{"symbol":123,"price":"1"}]',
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

    def test_symbol_price_accepts_downstream_zero_and_empty_no_data(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        payloads = iter(
            [
                b'{"symbol":"BTCUSDT","price":"0"}',
                b'[{"symbol":"BTCUSDT","price":"0"}]',
                b"[]",
                b"{}",
            ]
        )
        adapter = WeexMarketRestAdapter(transport=lambda _url, _timeout: next(payloads))

        single = adapter.get_symbol_price(market="spot", symbol="BTCUSDT")
        selected = adapter.get_symbol_price(market="spot", symbols=["BTCUSDT"])
        all_prices = adapter.get_symbol_price(market="spot")
        futures = adapter.get_symbol_price(market="futures", symbol="BTCUSDT")

        self.assertEqual(single["price"], "0")
        self.assertEqual(selected["prices"], [{"symbol": "BTCUSDT", "price": "0"}])
        self.assertEqual(all_prices["prices"], [])
        self.assertIsNone(futures["price"])
        self.assertEqual(futures["symbol"], "BTCUSDT")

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
        from weex_mcp.service import build_default_service
        from weex_mcp.tenant_context import TenantContext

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
            context=TenantContext(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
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

    def test_spot_market_tool_rejects_missing_price_contract(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.service import build_default_service
        from weex_mcp.tenant_context import TenantContext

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
            context=TenantContext(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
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
