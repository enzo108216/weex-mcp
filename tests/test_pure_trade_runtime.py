from __future__ import annotations

import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from jsonschema import Draft202012Validator
from tests.context_helpers import authenticated_context, credential_fingerprint

from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
from weex_mcp.broker import build_broker_service
from weex_mcp.secret_provider import StaticMappingSecretProvider
from weex_mcp.service import build_default_service
from weex_mcp.settings import Settings
from weex_mcp.tool_registry import build_default_registry


def _calls():
    spot = {"market": "spot", "trading_mode": "live"}
    futures = {"market": "futures", "trading_mode": "live"}
    order = {"symbol": "BTCUSDT", "side": "BUY", "order_type": "MARKET", "quantity": "1", "client_order_id": "fixture-1"}
    return (
        ("trade_place_order", spot | order, "POST"),
        ("trade_place_order", futures | order | {"trading_mode": "demo", "position_side": "LONG"}, "POST"),
        ("trade_cancel_order", spot | {"order_id": "123", "client_order_id": "fixture-1"}, "DELETE"),
        ("trade_cancel_order", futures | {"order_id": "123", "client_order_id": "fixture-1"}, "DELETE"),
        ("trade_update_leverage", futures | {"symbol": "BTCUSDT", "cross_leverage": "5"}, "POST"),
        ("trade_update_leverage", futures | {"symbol": "BTCUSDT", "isolated_long_leverage": "5", "isolated_short_leverage": "6"}, "POST"),
        ("trade_set_margin_mode", futures | {"symbol": "BTCUSDT", "margin_mode": "CROSS", "separated_type": "COMBINED"}, "POST"),
        ("trade_place_batch_orders", spot | {"orders": [order]}, "POST"),
        ("trade_cancel_batch_orders", spot | {"order_ids": ["123"]}, "DELETE"),
        ("trade_cancel_open_orders", futures | {"order_kind": "normal", "scope": "all"}, "DELETE"),
        ("trade_place_conditional_order", futures | {"symbol": "BTCUSDT", "side": "SELL", "position_side": "LONG", "conditional_type": "STOP_MARKET", "quantity": "1", "trigger_price": "100", "client_algo_id": "fixture-2"}, "POST"),
        ("trade_cancel_conditional_order", futures | {"order_id": "123"}, "DELETE"),
        ("trade_place_tp_sl", futures | {"symbol": "BTCUSDT", "plan_type": "TAKE_PROFIT", "position_side": "LONG", "quantity_mode": "full_position", "trigger_price": "100", "client_algo_id": "fixture-3"}, "POST"),
        ("trade_modify_tp_sl", futures | {"order_id": "123", "trigger_price": "100"}, "POST"),
        ("trade_close_positions", futures | {"scope": "position", "position_id": "123"}, "POST"),
        ("trade_adjust_position_margin", futures | {"isolated_position_id": "123", "adjustment": "increase", "amount": "1"}, "POST"),
        ("trade_set_auto_append_margin", futures | {"position_id": "123", "enabled": True}, "POST"),
    )


class PureTradeRuntimeTests(unittest.TestCase):
    def test_named_modes_reject_a_trade_registry_from_the_other_workflow(self):
        from weex_mcp.secret_provider import UnconfiguredSecretProvider

        for profile, pure in (("standalone", False), ("embedded", True)):
            with self.subTest(profile=profile), self.assertRaisesRegex(ValueError, "Trade tool contract"):
                build_default_service(
                    settings=Settings(trade_enabled=True),
                    runtime_profile=profile,
                    secret_provider=UnconfiguredSecretProvider(),
                    registry=build_default_registry(
                        enabled_modules={"market", "account", "partner", "trade"}, pure_trade=pure,
                    ),
                )

    def test_named_mode_rejects_a_trade_tool_mislabeled_as_public_market(self):
        from dataclasses import replace

        from weex_mcp.tool_registry import ToolRegistry

        trade = build_default_registry(enabled_modules={"trade"}, pure_trade=True).get_tool("trade_place_order")
        registry = ToolRegistry([replace(trade, module="market")])
        with self.assertRaisesRegex(ValueError, "Trade tool contract"):
            build_default_service(settings=Settings(), runtime_profile="standalone", registry=registry)

    def _service(self, transport):
        credentials = {"api_key": "fixture-key", "api_secret": "fixture-secret", "api_passphrase": "fixture-passphrase"}
        provider = StaticMappingSecretProvider({"credref_a": {**credentials, "valid_until": None}})
        self.context = authenticated_context(
            credential_fingerprint=credential_fingerprint(key_id="credref_a", **credentials),
            upstream_permission_evidence={"spotTrading": "unverified", "futuresTrading": "unverified"},
            valid_until=None,
        )
        self.grants = Mock()
        return build_default_service(
            settings=Settings(trade_enabled=True),
            runtime_profile="standalone",
            registry=build_default_registry(enabled_modules={"market", "account", "trade"}, pure_trade=True),
            secret_provider=provider,
            grant_consumer=self.grants,
            trade_adapter=WeexTradeRestAdapter(secret_provider=provider, transport=transport),
        )

    @staticmethod
    def _call(service, name, arguments, context):
        response = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": name, "method": "tools/call",
             "params": {"name": name, "arguments": arguments}},
            context=context,
        )
        return response["result"]["structuredContent"]

    def test_all_pure_trade_tools_send_one_signed_write_without_read_or_grant(self):
        upstream = {"code": "0", "data": {"orderId": "123"}}
        transport = Mock(return_value=json.dumps(upstream).encode())
        service = self._service(transport)
        for name, arguments, method in _calls():
            with self.subTest(name=name, arguments=arguments):
                transport.reset_mock()
                result = self._call(service, name, arguments, self.context)
                self.assertEqual(result, {"ok": True, "data": upstream})
                definition = service.registry.get_tool(name)
                Draft202012Validator(definition.to_mcp_tool()["outputSchema"]).validate(result)
                transport.assert_called_once()
                request = transport.call_args.args[0]
                self.assertEqual(request["method"], method)
                self.assertTrue(request["headers"]["ACCESS-SIGN"])
                if name == "trade_cancel_order":
                    self.assertEqual(parse_qs(urlsplit(request["url"]).query), {
                        "orderId": ["123"], "origClientOrderId": ["fixture-1"],
                    })
        self.assertEqual(self.grants.mock_calls, [])

    def test_order_requires_receipt_identity_and_keeps_large_ids_exact(self):
        name, arguments, _ = _calls()[0]
        transport = Mock()
        service = self._service(transport)
        for payload in ([], {"code": 0, "data": None}, {"code": 0, "data": {}}):
            with self.subTest(payload=payload):
                transport.reset_mock()
                transport.return_value = json.dumps(payload).encode()
                response = self._call(service, name, arguments, self.context)
                self.assertEqual(response["error"]["code"], "write_outcome_unknown")
                transport.assert_called_once()
        transport.return_value = b'{"code":0,"data":{"orderId":987654321012345678}}'
        response = self._call(service, name, arguments, self.context)
        self.assertEqual(response["data"]["data"]["orderId"], "987654321012345678")

    def test_tp_sl_and_batch_keep_failed_items_without_claiming_full_success(self):
        transport = Mock()
        service = self._service(transport)
        tp_name, tp_arguments, _ = next(call for call in _calls() if call[0] == "trade_place_tp_sl")
        transport.return_value = b'[{"success":false,"errorCode":"-4011"}]'
        response = self._call(service, tp_name, tp_arguments, self.context)
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"]["details"]["upstream_result"][0]["errorCode"], "-4011")
        transport.assert_called_once()
        transport.reset_mock()
        batch_name, batch_arguments, _ = next(call for call in _calls() if call[0] == "trade_place_batch_orders")
        first = batch_arguments["orders"][0]
        batch_arguments = {**batch_arguments, "orders": [first, {**first, "client_order_id": "fixture-2"}]}
        transport.return_value = (
            b'{"code":0,"data":{"orderList":[{"orderId":987654321012345678},'
            b'{"code":"-2010","msg":"rejected fixture-passphrase"}]}}'
        )
        response = self._call(service, batch_name, batch_arguments, self.context)
        self.assertFalse(response["ok"])
        items = response["error"]["details"]["upstream_result"]["data"]["orderList"]
        self.assertEqual(items, [
            {"orderId": "987654321012345678"}, {"code": "-2010", "msg": "rejected [REDACTED]"},
        ])
        transport.assert_called_once()

    def test_unbound_and_timed_out_calls_do_not_dispatch_twice_or_consume_grants(self):
        transport = Mock(side_effect=TimeoutError())
        service = self._service(transport)
        name, arguments, _ = _calls()[0]
        denied = self._call(service, name, arguments, None)
        self.assertEqual(denied["error"]["code"], "unauthorized")
        self.assertNotIn("outcome", denied)
        transport.assert_not_called()
        timed_out = self._call(service, name, arguments, self.context)
        self.assertFalse(timed_out["ok"])
        self.assertIn("unknown", timed_out["error"]["code"])
        self.assertNotIn("fixture-secret", json.dumps(timed_out))
        self.assertNotIn("reconciliation", timed_out)
        transport.assert_called_once()
        self.assertEqual(self.grants.mock_calls, [])

    def test_broker_uses_the_single_write_path_with_verified_context(self):
        upstream = {"orderId": "123"}
        transport = Mock(return_value=json.dumps(upstream).encode())
        configured = self._service(transport)
        broker = build_broker_service(
            settings=configured.settings,
            secret_provider=configured.trade_adapter.secret_provider,
            trade_adapter=configured.trade_adapter,
        )
        name, arguments, _ = _calls()[0]
        self.assertEqual(self._call(broker, name, arguments, None)["error"]["code"], "unauthorized")
        transport.assert_not_called()
        self.assertEqual(self._call(broker, name, arguments, self.context), {"ok": True, "data": upstream})
        transport.assert_called_once()
