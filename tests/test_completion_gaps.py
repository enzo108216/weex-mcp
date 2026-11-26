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


class FakeMarketRulesAdapter:
    def get_exchange_info(self, *, market, symbol=None):
        return {
            "market": market,
            "symbols": [
                {
                    "symbol": symbol or "BTCUSDT",
                    "status": "TRADING",
                    "enableTrade": True,
                    "stepSize": "0.001",
                    "tickSize": "0.1",
                    "minTradeAmount": "0.001",
                }
            ],
        }


class CompletionGapTests(unittest.TestCase):
    def _context(self):
        from tests.context_helpers import authenticated_context

        return authenticated_context(
            tenant_id="tenant_a", user_id="user_a", session_id="session_a", request_id="request_a"
        )

    def test_market_adapters_reject_malformed_success_payloads(self):
        from weex_mcp.adapters.market import WeexMarketRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexMarketRestAdapter(transport=lambda url, timeout: b'{"code":"0","data":{}}')
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_depth(market="spot", symbol="BTCUSDT")
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_klines(market="spot", symbol="BTCUSDT", interval="1m")
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_exchange_info(market="spot")

    def test_account_adapters_reject_malformed_success_payloads(self):
        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        adapter = WeexAccountRestAdapter(
            secret_provider=FakeSecretProvider(),
            transport=lambda prepared, timeout: b'{"code":"0","data":{}}',
        )
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_balance(market="spot", trading_mode="live", context=self._context())
        with self.assertRaises(WeexRestBusinessError):
            adapter.get_positions(market="futures", trading_mode="live", context=self._context())

    def test_audit_sink_records_safe_account_and_trade_events(self):
        from weex_mcp.adapters.trade_guard import FailClosedTradeAdapter
        from weex_mcp.audit import MemoryAuditSink
        from weex_mcp.service import build_default_service

        class AccountAdapter:
            def get_balance(self, **kwargs):
                return {"balances": []}

        sink = MemoryAuditSink()
        service = build_default_service(
            trade_enabled=True,
            account_adapter=AccountAdapter(),
            trade_adapter=FailClosedTradeAdapter(),
            audit_sink=sink,
        )
        service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "audit_account",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                    },
                },
            },
            context=self._context(),
        )

        self.assertEqual(len(sink.events), 1)
        self.assertEqual(sink.events[0]["tool_name"], "account_get_balance")
        self.assertTrue(sink.events[0]["success"])
        self.assertNotIn("TOP_SECRET_REF", json.dumps(sink.events))

        service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "audit_trade",
                "method": "tools/call",
                "params": {
                    "name": "trade_place_order",
                    "arguments": {
                        "market": "futures",
                        "trading_mode": "live",
                        "symbol": "BTCUSDT",
                        "side": "BUY",
                        "position_side": "LONG",
                        "order_type": "MARKET",
                        "quantity": "1",
                        "client_order_id": "audit-preview-1",
                    },
                },
            },
            context=self._context(),
        )
        self.assertEqual(len(sink.events), 2)
        self.assertEqual(sink.events[1]["tool_name"], "trade_place_order")
        self.assertFalse(sink.events[1]["success"])

    def test_default_service_uses_configured_file_audit_sink(self):
        import json
        import tempfile
        from pathlib import Path

        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        class AccountAdapter:
            def get_balance(self, **kwargs):
                return {"balances": []}

        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "weex_mcp_audit.log"
            service = build_default_service(
                settings=Settings(audit_log_file=str(audit_path)),
                account_adapter=AccountAdapter(),
            )
            response = service.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": "file-audit-account",
                    "method": "tools/call",
                    "params": {
                        "name": "account_get_balance",
                        "arguments": {
                            "market": "spot",
                            "trading_mode": "live",
                        },
                    },
                },
                context=authenticated_context(tenant_id="tenant", user_id="user", session_id="session"),
            )
            lines = audit_path.read_text(encoding="utf-8").splitlines()

        self.assertTrue(response["result"]["ok"])
        self.assertEqual(len(lines), 1)
        event = json.loads(lines[0])
        self.assertEqual(event["tool_name"], "account_get_balance")
        self.assertTrue(event["success"])
        serialized = json.dumps(event, sort_keys=True)
        for forbidden in ("AK_FILE_SERVICE", "SK_FILE_SERVICE", "PP_FILE_SERVICE"):
            self.assertNotIn(forbidden, serialized)

    def test_non_object_params_return_invalid_params(self):
        from weex_mcp.service import build_default_service

        for params in (["unexpected"], "unexpected"):
            response = build_default_service().handle_jsonrpc(
                {"jsonrpc": "2.0", "id": "bad_params", "method": "tools/list", "params": params},
                context=self._context(),
            )
            self.assertEqual(response["error"]["code"], -32602)

    def test_initialized_and_unknown_notifications_return_no_response(self):
        from weex_mcp.service import build_default_service

        service = build_default_service()
        self.assertIsNone(
            service.handle_jsonrpc({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}})
        )
        self.assertIsNone(service.handle_jsonrpc({"jsonrpc": "2.0", "method": "unknown/notification", "params": {}}))

    def test_http_notification_returns_empty_202(self):
        from weex_mcp.http_app import handle_mcp_post

        response = handle_mcp_post(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}}).encode(),
            context=self._context(),
        )
        self.assertEqual(response.status, 202)
        self.assertEqual(response.body, "")
