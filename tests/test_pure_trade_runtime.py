from __future__ import annotations

import io
import json
import unittest
from ssl import SSLError
from unittest.mock import Mock
from urllib.error import HTTPError, URLError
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


_SUCCESS_RECEIPTS = (
    {"orderId": "123", "clientOrderId": "fixture-1"},
    {"orderId": "123", "success": True},
    {"orderId": "123", "status": "CANCELING"},
    {"orderId": "123", "success": True},
    {"symbol": "BTCUSDT", "crossLeverage": "5"},
    {"symbol": "BTCUSDT", "isolatedLongLeverage": "5", "isolatedShortLeverage": "6"},
    {"code": "200", "msg": "success"},
    {"orderList": [{"orderId": "123", "clientOrderId": "fixture-1"}]},
    {"orderList": [{"orderId": "123", "status": "CANCELING"}]},
    [],
    {"orderId": "123", "clientOrderId": "fixture-2", "success": True},
    {"orderId": "123", "success": True},
    [{"orderId": "123", "success": True}],
    {"success": True},
    [{"positionId": "123", "successOrderId": "321", "success": True}],
    {"code": "200", "msg": "success"},
    {"code": "200", "msg": "success"},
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
        transport = Mock()
        service = self._service(transport)
        for (name, arguments, method), upstream in zip(_calls(), _SUCCESS_RECEIPTS, strict=True):
            with self.subTest(name=name, arguments=arguments):
                transport.reset_mock()
                transport.return_value = json.dumps(upstream).encode()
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

    def test_incomplete_or_mismatched_receipts_are_unknown_without_another_request(self):
        transport = Mock()
        service = self._service(transport)
        for index, receipt in (
            (0, {"orderId": 123, "clientOrderId": "other-order"}),
            (1, {"orderId": 123, "success": 1}),
            (2, {"orderId": 456, "origClientOrderId": "fixture-1", "status": "CANCELED"}),
            (3, {"orderId": 123}),
            (4, {"symbol": "BTCUSDT", "crossLeverage": "6"}),
            (6, {"code": "200", "data": {"separatedType": "SEPARATED"}}),
            (7, {"orderList": [{"orderId": 123, "clientOrderId": "another-order"}]}),
            (8, {"orderList": [{"orderId": 456, "status": "CANCELED"}]}),
            (9, {"code": "0", "data": {}}),
            (10, {"orderId": 123, "success": True, "clientOrderId": "another-plan"}),
            (11, {"orderId": 456, "success": True}),
            (12, [{"success": True}]),
            (13, {"code": "0", "data": {}}),
            (14, [{"positionId": 456, "successOrderId": 321, "success": True}]),
            (15, {"msg": "unrecognized receipt"}),
            (16, {"code": "200", "data": {"positionId": 456}}),
        ):
            name, arguments, _ = _calls()[index]
            with self.subTest(name=name, receipt=receipt):
                transport.reset_mock()
                transport.return_value = json.dumps(receipt).encode()
                response = self._call(service, name, arguments, self.context)
                self.assertFalse(response["ok"])
                self.assertEqual(response["error"]["code"], "write_outcome_unknown")
                transport.assert_called_once()
        self.assertEqual(self.grants.mock_calls, [])

    def test_spot_batch_cancel_does_not_discard_accepted_rows_or_hide_rejection(self):
        name, arguments, _ = _calls()[8]
        arguments = {**arguments, "order_ids": ["123", "456"]}
        receipts = {"orderList": [
            {"orderId": 123, "status": "CANCELING"},
            {"orderId": 456, "status": "EXPIRED", "errorMsg": "order not found"},
        ]}
        transport = Mock(return_value=json.dumps(receipts).encode())
        service = self._service(transport)
        response = self._call(service, name, arguments, self.context)
        self.assertEqual(response["error"]["code"], "upstream_error")
        self.assertEqual(response["error"]["details"]["upstream_result"], receipts)
        transport.assert_called_once()

        for cancel_result, expected_error in (
            ("SUCCESS_ORDER_CANCELING", None),
            ("FAILED_ORDER_UNKNOWN_STATUS", "write_outcome_unknown"),
        ):
            with self.subTest(cancel_result=cancel_result):
                receipts["orderList"][1] = {"orderId": 456, "status": "FAILED", "errorMsg": cancel_result}
                transport.reset_mock()
                transport.return_value = json.dumps(receipts).encode()
                result = self._call(service, name, arguments, self.context)
                if expected_error is None:
                    self.assertEqual(result, {"ok": True, "data": receipts})
                else:
                    self.assertEqual(result["error"]["code"], expected_error)
                    self.assertEqual(result["error"]["details"]["upstream_result"], receipts)
                transport.assert_called_once()

    def test_spot_scope_cancel_preserves_upstream_cancel_statuses(self):
        arguments = {"market": "spot", "trading_mode": "live", "order_kind": "normal",
                     "scope": "symbol", "symbol": "BTCUSDT"}
        transport = Mock()
        service = self._service(transport)
        for status, expected_error in (
            ("SUCCESS_ORDER_CANCELING", None),
            ("FAILED_ORDER_NOT_FOUND", "upstream_error"),
            ("UNKNOWN", "write_outcome_unknown"),
        ):
            with self.subTest(status=status):
                receipts = [{"orderId": 123, "status": status}]
                transport.reset_mock()
                transport.return_value = json.dumps(receipts).encode()
                response = self._call(service, "trade_cancel_open_orders", arguments, self.context)
                if expected_error is None:
                    self.assertEqual(response, {"ok": True, "data": receipts})
                else:
                    self.assertEqual(response["error"]["code"], expected_error)
                    self.assertEqual(response["error"]["details"]["upstream_result"], receipts)
                transport.assert_called_once()

    def test_futures_cancel_uses_exchange_status_for_each_wire_receipt(self):
        futures = {"market": "futures", "trading_mode": "live"}
        paths = (
            ("trade_cancel_order", {"order_id": "123", "client_order_id": "not-the-wire-id"}, "/capi/v3/order"),
            ("trade_cancel_conditional_order", {"order_id": "123"}, "/capi/v3/algoOrder"),
            ("trade_cancel_batch_orders", {"order_ids": ["123"]}, "/capi/v3/batchOrders"),
            ("trade_cancel_open_orders", {"scope": "symbol", "symbol": "BTCUSDT", "order_kind": "normal"}, "/capi/v3/allOpenOrders"),
        )
        transport = Mock()
        standalone = self._service(transport)
        broker = build_broker_service(
            settings=standalone.settings,
            secret_provider=standalone.trade_adapter.secret_provider,
            trade_adapter=standalone.trade_adapter,
        )
        for service in (standalone, broker):
            for tool, params, path in paths:
                for upstream_code, error_code in (
                    ("SUCCESS_ORDER_CANCELING", None),
                    ("SUCCESS_ORDER_CANCELED", None),
                    ("FAILED_ORDER_NOT_FOUND", "upstream_error"),
                    ("FAILED_ORDER_FILLED", "upstream_error"),
                    ("FAILED_ORDER_UNKNOWN_STATUS", "write_outcome_unknown"),
                ):
                    with self.subTest(mode=service.runtime_profile, tool=tool, upstream_code=upstream_code):
                        row = {"orderId": "123", "success": False,
                               "errorCode": upstream_code, "errorMessage": upstream_code}
                        receipt = [row] if tool in {"trade_cancel_batch_orders", "trade_cancel_open_orders"} else row
                        transport.reset_mock()
                        transport.return_value = json.dumps(receipt).encode()
                        response = self._call(service, tool, futures | params, self.context)
                        transport.assert_called_once()
                        request = transport.call_args.args[0]
                        self.assertEqual((request["method"], urlsplit(request["url"]).path), ("DELETE", path))
                        if error_code is None:
                            self.assertEqual(response, {"ok": True, "data": receipt})
                        else:
                            self.assertEqual(response["error"]["code"], error_code)
                            self.assertEqual(response["error"].get("details", {}).get("upstream_result"), receipt)
        self.assertEqual(self.grants.mock_calls, [])

    def test_futures_cancel_never_uses_the_wrong_order_or_a_conflicting_receipt(self):
        transport = Mock()
        service = self._service(transport)
        futures = {"market": "futures", "trading_mode": "live"}
        pending = {"orderId": "123", "success": False, "errorCode": "SUCCESS_ORDER_CANCELING"}
        for name, arguments, payload, status in (
            ("trade_cancel_order", {"order_id": "123", "client_order_id": "matches"},
             {**pending, "orderId": "456", "origClientOrderId": "matches"}, None),
            ("trade_cancel_order", {"order_id": "123"}, {"code": "-1000", "data": pending}, None),
            ("trade_cancel_order", {"order_id": "123"}, pending, 400),
            ("trade_cancel_order", {"order_id": "123"}, {**pending, "success": True}, None),
            ("trade_cancel_order", {"order_id": "123"},
             {**pending, "errorMessage": "FAILED_ORDER_UNKNOWN_STATUS"}, None),
            ("trade_cancel_order", {"order_id": "123"},
             {**pending, "errorCode": "FAILED_ORDER_NOT_FOUND", "errorMessage": "UNKNOWN"}, None),
            ("trade_cancel_order", {"order_id": "123"}, {"success": False}, None),
            ("trade_cancel_order", {"order_id": "123"},
             {"code": "0", "data": {"success": False, "errorMessage": "FAILED_ORDER_UNKNOWN_STATUS"}}, None),
            ("trade_cancel_batch_orders", {"order_ids": ["123", "456"]}, [
                pending, {"orderId": "456", "success": False, "errorCode": "UNKNOWN_ORDER_CANCEL_RESULT"},
            ], None),
        ):
            with self.subTest(name=name, status=status, payload=payload):
                transport.reset_mock(side_effect=True)
                body = json.dumps(payload).encode()
                if status is None:
                    transport.return_value = body
                else:
                    transport.side_effect = HTTPError(
                        "https://api-contract.weex.com/capi/v3/order", status, "failed", None, io.BytesIO(body),
                    )
                response = self._call(service, name, futures | arguments, self.context)
                transport.assert_called_once()
                self.assertEqual(transport.call_args.args[0]["method"], "DELETE")
                self.assertFalse(response["ok"])
                self.assertEqual(response["error"]["code"], "write_outcome_unknown")
                self.assertEqual(response["error"].get("details", {}).get("upstream_result"), payload)

    def test_futures_cancel_without_identity_or_a_usable_business_code_is_unknown(self):
        transport = Mock()
        standalone = self._service(transport)
        broker = build_broker_service(
            settings=standalone.settings,
            secret_provider=standalone.trade_adapter.secret_provider,
            trade_adapter=standalone.trade_adapter,
        )
        arguments = {"market": "futures", "trading_mode": "live", "order_id": "123"}
        for service in (standalone, broker):
            for code in (None, "", "  ", False, True):
                with self.subTest(mode=service.runtime_profile, code=code):
                    receipt = {"success": False, "code": code}
                    transport.reset_mock()
                    transport.return_value = json.dumps(receipt).encode()
                    result = self._call(service, "trade_cancel_order", arguments, self.context)
                    transport.assert_called_once()
                    self.assertEqual(transport.call_args.args[0]["method"], "DELETE")
                    self.assertFalse(result["ok"])
                    self.assertEqual(result["error"]["code"], "write_outcome_unknown")
                    self.assertEqual(result["error"]["details"]["upstream_result"], receipt)
        self.assertEqual(self.grants.mock_calls, [])

    def test_futures_cancel_preserves_a_valid_wrapper_and_a_clear_http_denial(self):
        wrapped = {"code": "0", "data": {"origClientOrderId": "cid-123", "success": False,
                                         "errorCode": "SUCCESS_ORDER_CANCELING"}}
        transport = Mock(return_value=json.dumps(wrapped).encode())
        service = self._service(transport)
        arguments = {"market": "futures", "trading_mode": "live", "client_order_id": "cid-123"}
        self.assertEqual(
            self._call(service, "trade_cancel_order", arguments, self.context), {"ok": True, "data": wrapped},
        )
        transport.assert_called_once()

        transport.reset_mock()
        transport.side_effect = HTTPError(
            "https://api-contract.weex.com/capi/v3/order", 403, "failed", None,
            io.BytesIO(b'{"code":-1056,"msg":"Fixture IP deny"}'),
        )
        response = self._call(service, "trade_cancel_order", arguments, self.context)
        transport.assert_called_once()
        self.assertEqual(response["error"]["code"], "upstream_error")
        self.assertEqual(response["error"]["details"], {"http_status": 403, "upstream_code": "-1056"})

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
            b'{"code":0,"data":{"orderList":[{"orderId":987654321012345678,"clientOrderId":"fixture-1"},'
            b'{"clientOrderId":"fixture-2","code":"-2010","msg":"rejected fixture-passphrase"}]}}'
        )
        response = self._call(service, batch_name, batch_arguments, self.context)
        self.assertFalse(response["ok"])
        items = response["error"]["details"]["upstream_result"]["data"]["orderList"]
        self.assertEqual(items, [
            {"orderId": "987654321012345678", "clientOrderId": "fixture-1"},
            {"clientOrderId": "fixture-2", "code": "-2010", "msg": "rejected [REDACTED]"},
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

    def test_pure_conditional_unknown_has_bounded_diagnostics_without_extra_requests(self):
        name, arguments, _ = _calls()[10]
        transport = Mock()
        standalone = self._service(transport)
        broker = build_broker_service(
            settings=standalone.settings,
            secret_provider=standalone.trade_adapter.secret_provider,
            trade_adapter=standalone.trade_adapter,
        )
        cases = (
            (lambda: TimeoutError("fixture-secret"), {"diagnostic_stage": "transport", "reason": "timeout"}),
            (lambda: URLError(SSLError("fixture-secret")), {"diagnostic_stage": "transport", "reason": "tls_error"}),
            (lambda: URLError("fixture-secret"), {"diagnostic_stage": "transport", "reason": "connection_error"}),
            (lambda: RuntimeError("fixture-secret"), {"diagnostic_stage": "transport", "reason": "transport_error"}),
            (lambda: b'not-json fixture-secret', {"diagnostic_stage": "response_decode", "reason": "invalid_json"}),
            (lambda: b'\xfffixture-secret', {"diagnostic_stage": "response_decode", "reason": "invalid_encoding"}),
            (
                lambda: b'{"success":true,"clientOrderId":"fixture-2","msg":"fixture-secret"}',
                {"diagnostic_stage": "receipt_validation", "reason": "invalid_receipt"},
            ),
            (
                lambda: HTTPError(
                    "https://api-contract.weex.com/capi/v3/algoOrder", 503, "fixture-secret", None,
                    io.BytesIO(b'{"code":-1054,"msg":"fixture-secret"}'),
                ),
                {"diagnostic_stage": "http_response", "http_status": 503, "upstream_code": "-1054"},
            ),
        )
        for service in (standalone, broker):
            for fixture, expected in cases:
                with self.subTest(profile=service.runtime_profile, expected=expected):
                    reply = fixture()
                    transport.reset_mock(side_effect=True)
                    if isinstance(reply, Exception):
                        transport.side_effect = reply
                    else:
                        transport.return_value = reply
                    response = self._call(service, name, arguments, self.context)
                    self.assertFalse(response["ok"])
                    self.assertEqual(response["error"]["code"], "write_outcome_unknown")
                    self.assertEqual(response["error"].get("details"), expected)
                    self.assertNotIn("fixture-secret", json.dumps(response))
                    self.assertNotIn("reconciliation", response)
                    transport.assert_called_once()
                    self.assertEqual(transport.call_args.args[0]["method"], "POST")
                    Draft202012Validator(service.registry.get_tool(name).to_mcp_tool()["outputSchema"]).validate(response)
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
