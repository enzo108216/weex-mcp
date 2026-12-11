from __future__ import annotations

import io
import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError


class _SecretProvider:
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


class T5ReadCompatibilityTests(unittest.TestCase):
    def test_named_modes_return_unsafe_exchange_ids_losslessly_without_changing_legacy(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.broker import build_broker_service
        from weex_mcp.local import build_embedded_service, build_local_user_service
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.tool_registry import build_default_registry

        large, safe = 987654321012345678, 2**53 - 1
        upstream = {
            "orderId": large, "clientOrderId": "fixture", "status": "CANCELED",
            "extra": [{"positionId": large, "order_id": safe, "amount": large, "nextKeyId": large, "id": large}],
        }
        provider = _SecretProvider()

        def transport(prepared, _timeout):
            url = prepared["url"].split("?", 1)[0]
            if url.endswith("Position"):
                return json.dumps([{
                    "symbol": "BTCUSDT", "id": large, "separatedOpenOrderId": large, "other": {"id": large},
                }]).encode()
            if url.endswith("/openAlgoOrders"):
                return json.dumps([{"algoId": large, "actualOrderId": large, "id": large}]).encode()
            return json.dumps(upstream).encode()

        adapter = WeexAccountRestAdapter(
            secret_provider=provider, transport=transport,
        )
        common = {"settings": Settings(), "secret_provider": provider, "account_adapter": adapter}
        standalone = build_default_service(
            **common, runtime_profile="standalone",
            registry=build_default_registry(enabled_modules={"market", "account"}, pure_trade=True),
        )
        request = {"jsonrpc": "2.0", "id": "large-id", "method": "tools/call", "params": {
            "name": "account_get_orders", "arguments": {
                "market": "spot", "trading_mode": "live", "status": "single", "order_id": str(large),
            },
        }}
        services = (standalone, build_embedded_service(**common), build_broker_service(**common),
                    build_local_user_service(**common))
        for service in services:
            with self.subTest(profile=service.runtime_profile):
                result = service.handle_jsonrpc(request, context=authenticated_context())["result"]
                structured = result["structuredContent"]
                self.assertTrue(structured["ok"])
                legacy = service.runtime_profile == "local_user"
                exact_order = large if legacy else str(large)
                order = structured["data"]["orders"]
                self.assertEqual(order["orderId"], exact_order)
                self.assertEqual(order["extra"][0], {
                    "positionId": exact_order, "order_id": safe, "amount": large, "nextKeyId": large, "id": large,
                })
                self.assertEqual(json.loads(result["content"][0]["text"]), structured)
                for tool, extra in (
                    ("account_get_position", {"symbol": "BTCUSDT"}),
                    ("account_get_positions", {}),
                    ("account_get_conditional_orders", {"status": "open"}),
                ):
                    substitute = {**request, "params": {"name": tool, "arguments": {
                        "market": "futures", "trading_mode": "live", **extra,
                    }}}
                    called = service.handle_jsonrpc(substitute, context=authenticated_context())["result"]
                    data = called["structuredContent"]["data"]
                    if tool == "account_get_conditional_orders":
                        self.assertEqual(data["conditional_orders"], [{
                            "algoId": exact_order, "actualOrderId": exact_order, "id": large,
                        }])
                    else:
                        self.assertEqual(data["positions"], [{
                            "symbol": "BTCUSDT", "id": exact_order, "separatedOpenOrderId": exact_order,
                            "other": {"id": large},
                        }])

    def test_spot_single_order_with_two_ids_reaches_upstream_in_all_three_modes(self):
        from urllib.parse import parse_qs, urlsplit

        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.broker import build_broker_service
        from weex_mcp.local import build_embedded_service, build_local_user_service
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.tool_registry import build_default_registry

        provider = _SecretProvider()
        requests = []

        def transport(prepared, _timeout):
            requests.append(prepared)
            return b'{"orderId":123,"clientOrderId":"stg-order-1","status":"CANCELED","executedQty":"0"}'

        adapter = WeexAccountRestAdapter(secret_provider=provider, transport=transport)
        common = {"settings": Settings(), "secret_provider": provider, "account_adapter": adapter}
        standalone = build_default_service(
            **common, runtime_profile="standalone",
            registry=build_default_registry(enabled_modules={"market", "account"}, pure_trade=True),
        )
        services = (standalone, build_embedded_service(**common), build_broker_service(**common))
        arguments = {
            "market": "spot", "trading_mode": "live", "status": "single",
            "order_id": "123", "client_order_id": "stg-order-1",
        }
        request = {"jsonrpc": "2.0", "id": "test-dual-id", "method": "tools/call", "params": {
            "name": "account_get_orders", "arguments": arguments,
        }}
        for service in services:
            with self.subTest(mode=service.runtime_profile):
                result = service.handle_jsonrpc(request, context=authenticated_context())["result"]["structuredContent"]
                self.assertTrue(result["ok"], result)
                self.assertEqual(result["data"]["orders"]["status"], "CANCELED")
        self.assertEqual(len(requests), len(services))
        for sent in requests:
            url = urlsplit(sent["url"])
            self.assertEqual((sent["method"], url.path), ("GET", "/api/v3/order"))
            self.assertEqual(parse_qs(url.query), {"orderId": ["123"]})
        skill = build_local_user_service(**common)
        rejected = skill.handle_jsonrpc(request, context=authenticated_context())["result"]["structuredContent"]
        self.assertEqual(rejected["error"]["code"], "invalid_arguments")
        self.assertEqual(len(requests), len(services))

    def test_settings_wire_request_locale_to_market_and_account_adapters(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        settings = Settings(request_locale="zh-CN")
        service = build_default_service(settings=settings)

        self.assertEqual(settings.request_locale, "zh-CN")
        self.assertEqual(service.market_adapter.locale, "zh-CN")
        self.assertEqual(service.account_adapter.locale, "zh-CN")

        self.assertEqual(
            Settings.from_environment({"WEEX_LOCALE": ""}).request_locale,
            "en-US",
        )

    def test_default_transports_send_locale_and_return_http_status_without_redirects(self):
        from weex_mcp.adapters import account, market

        class Response:
            status = 206

            def read(self):
                return b'{"data":[]}'

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return None

        response = Response()
        with patch.object(market._NO_REDIRECT_OPENER, "open", return_value=response) as market_open:
            market_result = market._default_transport(
                "https://api-spot.weex.com/api/v3/coins",
                2.5,
                locale="zh-CN",
            )
        market_request = market_open.call_args.args[0]
        self.assertEqual(market_request.get_header("Locale"), "zh-CN")
        self.assertEqual(market_result.status, 206)
        self.assertEqual(market_result.body, b'{"data":[]}')

        prepared = {
            "url": "https://api-spot.weex.com/api/v3/account",
            "method": "GET",
            "data": None,
            "headers": {"locale": "zh-CN", "ACCESS-KEY": "secret"},
        }
        with patch.object(account._NO_REDIRECT_OPENER, "open", return_value=response) as account_open:
            account_result = account._default_transport(prepared, 3.0)
        account_request = account_open.call_args.args[0]
        self.assertEqual(account_request.get_header("Locale"), "zh-CN")
        self.assertEqual(account_result.status, 206)

    def test_default_transport_converts_http_redirect_to_safe_status_result(self):
        from weex_mcp.adapters import account

        http_error = HTTPError(
            "https://api-spot.weex.com/api/v3/account",
            302,
            "Found",
            {},
            io.BytesIO(b'{"code":"redirected","msg":"blocked"}'),
        )
        prepared = {
            "url": "https://api-spot.weex.com/api/v3/account",
            "method": "GET",
            "data": None,
            "headers": {"locale": "en-US", "ACCESS-KEY": "secret"},
        }
        with patch.object(account._NO_REDIRECT_OPENER, "open", side_effect=http_error):
            result = account._default_transport(prepared, 3.0)

        self.assertEqual(result.status, 302)
        self.assertEqual(json.loads(result.body), {"code": "redirected", "msg": "blocked"})

    def test_account_result_and_error_preserve_safe_transport_metadata(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexHttpResponse, WeexRestBusinessError

        context = authenticated_context(tenant_id="tenant", user_id="user", session_id="session")
        success = WeexAccountRestAdapter(
            secret_provider=_SecretProvider(),
            transport=lambda _prepared, _timeout: WeexHttpResponse(
                status=200,
                body=b'[{"asset":"USDT","balance":"1"}]',
            ),
        ).get_balance(
            market="futures",
            trading_mode="live",
                        context=context,
        )
        self.assertEqual(success["http_status"], 200)
        self.assertNotIn("raw", success)

        adapter = WeexAccountRestAdapter(
            secret_provider=_SecretProvider(),
            transport=lambda _prepared, _timeout: WeexHttpResponse(
                status=429,
                body=b'{"code":"-1000","msg":"rate limited"}',
            ),
        )
        with self.assertRaises(WeexRestBusinessError) as raised:
            adapter.get_balance(
                market="futures",
                trading_mode="live",
                                context=context,
            )
        self.assertEqual(
            raised.exception.safe_details(),
            {
                "upstream_code": "-1000",
                "http_status": 429,
                "upstream_payload": {"code": "-1000", "msg": "rate limited"},
            },
        )

        from weex_mcp.tools.account import get_balance

        credential = {
            "type": "credential_ref",
            "ref": "caller-ignored",
            "key_id": "caller-ignored",
        }
        tool_result = get_balance(
            {
                "market": "futures",
                "trading_mode": "live",
                "credential": credential,
            },
            authenticated_context(tenant_id="tenant", user_id="user", session_id="session"),
            adapter=adapter,
        )
        self.assertFalse(tool_result["ok"])
        self.assertEqual(tool_result["error"]["details"]["http_status"], 429)
        self.assertEqual(tool_result["error"]["details"]["upstream_payload"]["code"], "-1000")

    def test_success_status_with_non_json_body_is_a_typed_invalid_response(self):
        from weex_mcp.adapters.rest_errors import (
            WeexHttpResponse,
            WeexRestBusinessError,
            decode_json_transport,
        )

        with self.assertRaises(WeexRestBusinessError) as raised:
            decode_json_transport(WeexHttpResponse(status=200, body=b"not-json"))

        self.assertEqual(raised.exception.code, "invalid_response")
        self.assertEqual(
            raised.exception.safe_details(),
            {
                "upstream_code": "invalid_response",
                "http_status": 200,
                "upstream_payload": {"raw": "not-json"},
            },
        )

    def test_spot_ticker_and_book_tools_support_multi_symbol_without_fanout(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter

        requested_urls: list[str] = []
        payloads = {
            "24hr": [
                {"symbol": "BTCUSDT", "lastPrice": "1"},
                {"symbol": "ETHUSDT", "lastPrice": "2"},
            ],
            "bookTicker": [
                {"symbol": "BTCUSDT", "bidPrice": "1", "bidQty": "1", "askPrice": "2", "askQty": "1"},
                {"symbol": "ETHUSDT", "bidPrice": "3", "bidQty": "1", "askPrice": "4", "askQty": "1"},
            ],
        }

        def transport(url: str, _timeout: float) -> bytes:
            requested_urls.append(url)
            key = "bookTicker" if "bookTicker" in url else "24hr"
            return json.dumps(payloads[key]).encode()

        adapter = WeexMarketRestAdapter(transport=transport, max_attempts=1)
        symbols = ["BTCUSDT", "ETHUSDT"]
        ticker = adapter.get_ticker_24h(market="spot", symbols=symbols)
        book = adapter.get_book_ticker(market="spot", symbols=symbols)

        self.assertEqual(len(requested_urls), 2)
        self.assertTrue(all("symbols=%5B%22BTCUSDT%22%2C%22ETHUSDT%22%5D" in url for url in requested_urls))
        self.assertEqual(ticker["symbols"], symbols)
        self.assertEqual(book["symbols"], symbols)
        with self.assertRaises(ValueError):
            adapter.get_ticker_24h(market="futures", symbols=symbols)

    def test_spot_multi_symbol_is_exposed_by_tool_schema_and_dispatch(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        class Adapter:
            def __init__(self):
                self.calls: list[dict[str, object]] = []

            def get_ticker_24h(self, **kwargs):
                self.calls.append(kwargs)
                return {"raw": []}

            def get_book_ticker(self, **kwargs):
                self.calls.append(kwargs)
                return {"raw": []}

        adapter = Adapter()
        service = build_default_service(settings=Settings(), market_adapter=adapter)
        tools = {
            item["name"]: item
            for item in service.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": "list", "method": "tools/list", "params": {}}
            )["result"]["tools"]
        }
        for name in ("market_get_ticker_24h", "market_get_book_ticker"):
            schema = tools[name]["inputSchema"]
            self.assertIn("symbols", schema["properties"])
            response = service.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": name,
                    "method": "tools/call",
                    "params": {
                        "name": name,
                        "arguments": {"market": "spot", "symbols": ["BTCUSDT", "ETHUSDT"]},
                    },
                }
            )
            self.assertTrue(response["result"]["structuredContent"]["ok"])

        self.assertEqual(
            adapter.calls,
            [
                {"market": "spot", "symbol": None, "symbols": ["BTCUSDT", "ETHUSDT"]},
                {"market": "spot", "symbol": None, "symbols": ["BTCUSDT", "ETHUSDT"]},
            ],
        )


if __name__ == "__main__":
    unittest.main()
