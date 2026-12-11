from __future__ import annotations

import json
import time
import unittest
from contextlib import nullcontext
from dataclasses import replace
from functools import partial
from io import BytesIO
from unittest import mock
from urllib.error import HTTPError, URLError


class TradeRestOutcomeTests(unittest.TestCase):
    def test_invalid_outcome_attempt_and_empty_partial_items_collapse_to_unknown(self):
        from weex_mcp.adapters.trade_guard import mutation_outcome

        invalid_attempt = mutation_outcome(
            outcome_class="unknown",
            write_attempted=False,
            action="order",
        )
        self.assertEqual(
            invalid_attempt,
            {"class": "unknown", "write_attempted": True, "action": "order"},
        )

        empty_partial = mutation_outcome(
            outcome_class="partial",
            write_attempted=True,
            action="batch_order",
            items=[],
        )
        self.assertEqual(
            empty_partial,
            {"class": "unknown", "write_attempted": True, "action": "batch_order"},
        )

    def test_item_identity_uniqueness_aggregate_consistency_and_error_code_safety(self):
        from weex_mcp.adapters.trade_guard import mutation_outcome

        accepted_item = {
            "class": "accepted",
            "write_attempted": True,
            "action": "batch_order",
            "client_order_id": "a",
        }
        rejected_item = {
            "class": "definitive_rejection",
            "write_attempted": True,
            "action": "batch_order",
            "client_order_id": "b",
            "error_code": "contains secret spaces",
        }
        for invalid in (
            mutation_outcome(
                outcome_class="accepted",
                write_attempted=True,
                action="batch_order",
                items=[
                    {
                        "class": "accepted",
                        "write_attempted": True,
                        "action": "batch_order",
                    }
                ],
            ),
            mutation_outcome(
                outcome_class="accepted",
                write_attempted=True,
                action="batch_order",
                items=[accepted_item, dict(accepted_item)],
            ),
            mutation_outcome(
                outcome_class="accepted",
                write_attempted=True,
                action="batch_order",
                items=[accepted_item, rejected_item],
            ),
            mutation_outcome(
                outcome_class="not-a-class",
                write_attempted=True,
                action="batch_order",
                items=[accepted_item],
            ),
        ):
            self.assertEqual(
                invalid,
                {"class": "unknown", "write_attempted": True, "action": "batch_order"},
            )

        partial = mutation_outcome(
            outcome_class="partial",
            write_attempted=True,
            action="batch_order",
            items=[accepted_item, rejected_item],
        )
        self.assertEqual(partial["class"], "partial")
        self.assertEqual(partial["items"][1]["error_code"], "upstream_error")

    def _capture_mutation_error(self, call):
        from weex_mcp.adapters.trade_guard import TradeMutationError

        try:
            call()
        except Exception as exc:
            self.assertIsInstance(exc, TradeMutationError, f"expected typed mutation error, got {type(exc).__name__}")
            return exc
        self.fail("expected a typed mutation error")

    def _components(self, transport):
        from tests.context_helpers import authenticated_context, credential_fingerprint

        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.secret_provider import StaticMappingSecretProvider

        provider = StaticMappingSecretProvider(
            {
                "profile": {
                    "key_id": "key",
                    "api_key": "AK",
                    "api_secret": "SK",
                    "api_passphrase": "PP",
                    "valid_until": 3_000_000_000_000,
                }
            }
        )
        fingerprint = credential_fingerprint(
            key_id="key",
            api_key="AK",
            api_secret="SK",
            api_passphrase="PP",
        )
        context = authenticated_context(
            tenant_id="tenant",
            user_id="user",
            session_id="session",
            binding_id="profile",
            credential_fingerprint=fingerprint,
        )
        resolved = provider.resolve(
            invocation_context=context,
            required_capabilities=frozenset({"trade.futures.place_order", "futuresTrading"}),
        )
        adapter = WeexTradeRestAdapter(secret_provider=provider, transport=transport)
        return adapter, resolved, context

    def _order_execution(self):
        from weex_mcp.trade_execution import TradeExecution

        return TradeExecution(
            action="order",
            market="futures",
            trading_mode="live",
            summary={
                "action": "order",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/order",
                "request_body": {
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "positionSide": "LONG",
                    "type": "MARKET",
                    "quantity": "0.001",
                    "newClientOrderId": "rest-order-1",
                },
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

    def _confirm_order(self, transport):
        adapter, resolved, context = self._components(transport)
        return adapter.confirm_order(
            execution=self._order_execution(),
            credential=resolved,
            context=context,
        )

    def test_order_expiring_after_signing_is_not_sent(self):
        from unittest.mock import Mock

        for remaining_ms in (0, 1000):
            with self.subTest(remaining_ms=remaining_ms):
                transport = Mock(return_value=b'{"success":true,"orderId":"100","clientOrderId":"rest-order-1"}')
                adapter, resolved, context = self._components(transport)
                deadline = 3_000_000_000
                adapter.time_func = Mock(side_effect=(deadline - 2, deadline - remaining_ms / 1000))
                confirm = partial(
                    adapter.confirm_order, execution=self._order_execution(), credential=resolved, context=context
                )

                if remaining_ms:
                    confirm()
                    transport.assert_called_once()
                else:
                    error = self._capture_mutation_error(confirm)
                    self.assertEqual(error.code, "credential_invalid")
                    self.assertEqual(error.outcome_class, "not_sent")
                    self.assertFalse(error.write_attempted)
                    transport.assert_not_called()

    def test_order_mutation_classifies_rejection_and_uncertain_transport_failures(self):
        def http_error(status, body=b"{}"):
            return HTTPError(
                "https://api-contract.weex.com/capi/v3/order",
                status,
                "error",
                hdrs=None,
                fp=BytesIO(body),
            )

        cases = (
            (lambda _prepared, _timeout: b'{"code":"-1001","msg":"rejected"}', "definitive_rejection"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(TimeoutError("timeout")), "unknown"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(408)), "unknown"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(500)), "unknown"),
            (
                lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(400, b'{"code":"-1002"}')),
                "definitive_rejection",
            ),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(409, b"")), "unknown"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(425, b"not-json")), "unknown"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(429, b"{}")), "unknown"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(409, b'{"code":"-1050"}')), "unknown"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(425, b'{"code":"-1050"}')), "unknown"),
            (lambda _prepared, _timeout: (_ for _ in ()).throw(http_error(429, b'{"code":"-1050"}')), "unknown"),
            (lambda _prepared, _timeout: b"not-json", "unknown"),
            (
                lambda _prepared, _timeout: b'{"success":true,"clientOrderId":"rest-order-1"}',
                "unknown",
            ),
        )
        for transport, expected_class in cases:
            with self.subTest(expected_class=expected_class, transport=transport):
                raised = self._capture_mutation_error(lambda transport=transport: self._confirm_order(transport))
                self.assertEqual(raised.outcome_class, expected_class)
                self.assertIs(raised.write_attempted, True)
                self.assertNotIn("AK", json.dumps(raised.details, sort_keys=True))

    def test_actual_adapter_pre_transport_validation_is_typed_not_sent(self):
        from weex_mcp.trade_execution import TradeExecution

        adapter, resolved, context = self._components(
            lambda _prepared, _timeout: self.fail("pre-transport validation invoked mutation transport")
        )
        invalid_execution = TradeExecution(
            action="order",
            market="futures",
            trading_mode="live",
            summary={
                "action": "order",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/not-an-order-endpoint",
                "request_body": {
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "positionSide": "LONG",
                    "type": "MARKET",
                    "quantity": "0.001",
                    "newClientOrderId": "rest-order-1",
                },
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        error = self._capture_mutation_error(
            lambda: adapter.confirm_order(
                execution=invalid_execution,
                credential=resolved,
                context=context,
            )
        )
        self.assertEqual(error.outcome_class, "not_sent")
        self.assertIs(error.write_attempted, False)

    def test_accepted_order_and_non_order_mutation_return_safe_internal_outcomes(self):
        order = self._confirm_order(
            lambda _prepared, _timeout: b'{"success":true,"orderId":"42","clientOrderId":"rest-order-1"}'
        )
        self.assertEqual(order["_outcome"]["class"], "accepted")
        self.assertEqual(order["_outcome"]["client_order_id"], "rest-order-1")
        self.assertEqual(order["_outcome"]["operation_reference"], "42")
        self.assertNotIn("raw", order["_outcome"])

        adapter, resolved, context = self._components(
            lambda _prepared, _timeout: json.dumps(
                {
                    "symbol": "BTCUSDT",
                    "marginType": "CROSSED",
                    "crossLeverage": "5",
                    "success": True,
                }
            ).encode()
        )
        from weex_mcp.trade_execution import TradeExecution

        leverage = adapter.confirm_leverage(
            execution=TradeExecution(
                action="update_leverage",
                market="futures",
                trading_mode="live",
                summary={
                    "action": "update_leverage",
                    "market": "futures",
                    "trading_mode": "live",
                    "endpoint": "/capi/v3/account/leverage",
                    "request_body": {
                        "symbol": "BTCUSDT",
                        "marginType": "CROSSED",
                        "crossLeverage": "5",
                    },
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            credential=resolved,
            context=context,
        )
        self.assertEqual(leverage["_outcome"]["class"], "accepted")
        self.assertNotIn("client_order_id", leverage["_outcome"])
        self.assertNotIn("operation_reference", leverage["_outcome"])

    def test_typed_placement_projects_proven_upstream_order_id(self):
        from weex_mcp.response import direct_tool_response
        from weex_mcp.trade_execution import TradeExecution

        cases = (
            (
                "trade_place_order",
                {"symbol": "BTCUSDT", "market": "futures", "client_order_id": "rest-order-1"},
                self._confirm_order(
                    lambda _prepared, _timeout: b'{"success":true,"orderId":"42","clientOrderId":"rest-order-1"}'
                ),
                "42",
            ),
        )
        for tool_name, action, endpoint, api_payload, extra_arguments, order_id in (
            (
                "trade_place_conditional_order", "conditional_order", "/capi/v3/algoOrder",
                {"success": True, "orderId": "43", "clientOrderId": "algo-1"}, {}, "43",
            ),
            (
                "trade_place_tp_sl", "tp_sl", "/capi/v3/placeTpSlOrder",
                [{"success": True, "orderId": 44}],
                {"plan_type": "STOP_LOSS", "quantity_mode": "exact", "quantity": "1"}, "44",
            ),
        ):
            adapter, credential, context = self._components(
                lambda _prepared, _timeout, api_payload=api_payload: json.dumps(api_payload).encode()
            )
            result = adapter.confirm_mutation(
                execution=TradeExecution(
                    action=action,
                    market="futures",
                    trading_mode="live",
                    summary={"action": action, "endpoint": endpoint, "request_body": {"clientAlgoId": "algo-1"}},
                    risk={"status": "review_required"},
                    risk_signature="risk",
                ),
                credential=credential,
                context=context,
            )
            cases += ((tool_name, {"symbol": "BTCUSDT", "client_algo_id": "algo-1", **extra_arguments}, result, order_id),)

        for tool_name, arguments, result, order_id in cases:
            with self.subTest(tool_name=tool_name):
                payload = direct_tool_response(
                    tool_name=tool_name,
                    arguments=arguments,
                    outcome={"class": "accepted", "write_attempted": True, "grant_disposition": "accepted"},
                    reconciliation_template=None,
                    adapter_result=result,
                    adapter_outcome=result["_outcome"],
                )
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["result"].get("upstream_order_id"), order_id)
                if tool_name == "trade_place_tp_sl":
                    self.assertEqual(payload["result"]["items"][0].get("upstream_order_id"), order_id)

    def test_typed_placement_does_not_project_unbound_or_invalid_upstream_order_id(self):
        from weex_mcp.response import direct_tool_response

        for client_id, order_id in (("unrelated", "42"), ("order-1", "not-an-id")):
            with self.subTest(client_id=client_id, order_id=order_id):
                payload = direct_tool_response(
                    tool_name="trade_place_order",
                    arguments={"symbol": "BTCUSDT", "market": "futures", "client_order_id": "order-1"},
                    outcome={"class": "accepted", "write_attempted": True, "grant_disposition": "accepted"},
                    reconciliation_template=None,
                    adapter_result={"exchange_order_id": order_id, "client_order_id": client_id},
                    adapter_outcome={
                        "class": "accepted", "write_attempted": True, "action": "order",
                        "client_order_id": client_id, "operation_reference": order_id,
                    },
                )
                self.assertTrue(payload["ok"])
                self.assertNotIn("upstream_order_id", payload["result"])

    def _typed_rest_mutation(self, *, tool, arguments, action, market, path, request, response, query=False):
        from weex_mcp.response import direct_tool_response
        from weex_mcp.trade_execution import TradeExecution

        adapter, credential, context = self._components(lambda _prepared, _timeout: json.dumps(response).encode())
        confirm = {
            "order": adapter.confirm_order,
            "cancel_order": adapter.confirm_cancel_order,
        }.get(action, adapter.confirm_mutation)
        result = confirm(
            execution=TradeExecution(
                action=action,
                market=market,
                trading_mode="live",
                summary={"action": action, "endpoint": path, "request_query" if query else "request_body": request},
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            credential=credential,
            context=context,
        )
        outcome_class = result["_outcome"]["class"]
        return direct_tool_response(
            tool_name=tool,
            arguments=arguments,
            outcome={
                "class": outcome_class,
                "write_attempted": True,
                "grant_disposition": "review_required" if outcome_class == "partial" else outcome_class,
            },
            reconciliation_template={"strategy": "per_item"},
            adapter_result=result,
            adapter_outcome=result["_outcome"],
        )

    def test_observed_spot_placement_metadata_follows_the_correct_leg(self):
        timestamp = 1_750_000_000_000
        payload = self._typed_rest_mutation(
            tool="trade_place_order",
            arguments={"market": "spot", "symbol": "BTCUSDT", "client_order_id": "one"},
            action="order", market="spot", path="/api/v3/order",
            request={"symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "1", "newClientOrderId": "one"},
            response={"symbol": "BTCUSDT", "orderId": 41, "clientOrderId": "one", "transactTime": timestamp},
        )
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["result"].get("compatibility"), {"transact_time": timestamp})

        payload = self._typed_rest_mutation(
            tool="trade_place_batch_orders",
            arguments={"market": "spot", "orders": [{"symbol": "BTCUSDT", "client_order_id": key} for key in ("a", "b")]},
            action="batch_order", market="spot", path="/api/v3/order/batch",
            request={"symbol": "BTCUSDT", "orderList": [{"newClientOrderId": key} for key in ("a", "b")]},
            response={"orderList": [
                {"symbol": "BTCUSDT", "clientOrderId": "b", "errorCode": "E", "transactTime": timestamp + 1},
                {"symbol": "BTCUSDT", "clientOrderId": "a", "orderId": 42, "transactTime": timestamp},
            ]},
        )
        self.assertEqual(payload["outcome"]["class"], "partial")
        accepted, rejected = payload["result"]["items"]
        for item, key, expected in ((accepted, "a", timestamp), (rejected, "b", timestamp + 1)):
            with self.subTest(client_id=key):
                self.assertEqual(item["request_identity"], {"client_order_id": key, "symbol": "BTCUSDT"})
                self.assertEqual(item.get("compatibility"), {"transact_time": expected})

    def test_observed_cancel_id_and_state_only_follow_witnessed_response(self):
        for arguments, request, response, expected in (
            ({"market": "spot", "order_id": "17"}, {"orderId": "17"}, {"orderId": 17, "status": "CANCELED"}, {"upstream_order_id": "17", "final_order_status": "CANCELED"}),
            ({"market": "spot", "client_order_id": "client-17"}, {"origClientOrderId": "client-17"}, {"origClientOrderId": "client-17", "status": "CANCELED"}, {"final_order_status": "CANCELED"}),
            ({"market": "spot", "client_order_id": "client-17"}, {"origClientOrderId": "client-17"}, {"orderId": 17, "status": "CANCELED"}, {}),
        ):
            with self.subTest(request=request):
                payload = self._typed_rest_mutation(
                    tool="trade_cancel_order", arguments=arguments, action="cancel_order", market="spot",
                    path="/api/v3/order", request=request, response=response, query=True,
                )
                self.assertTrue(payload["ok"])
                self.assertEqual({key: value for key, value in payload["result"].items() if key in {"upstream_order_id", "final_order_status"}}, expected)

        payload = self._typed_rest_mutation(
            tool="trade_cancel_batch_orders", arguments={"market": "spot", "order_ids": ["17"]},
            action="batch_cancel", market="spot", path="/api/v3/order/batch", request={"orderIds": [17]},
            response={"orderList": [{"orderId": 17, "status": "CANCELED"}]},
        )
        item = payload["result"]["items"][0]
        self.assertEqual((item.get("upstream_order_id"), item.get("final_order_status")), ("17", "CANCELED"))

        payload = self._typed_rest_mutation(
            tool="trade_cancel_open_orders",
            arguments={"market": "spot", "symbol": "BTCUSDT", "scope": "symbol", "order_kind": "normal"},
            action="cancel_scope", market="spot", path="/api/v3/openOrders", request={"symbol": "BTCUSDT"},
            response=[{"orderId": 17, "status": "CANCELED"}], query=True,
        )
        item = payload["result"]["items"][0]
        self.assertEqual((item.get("upstream_order_id"), item.get("final_order_status")), ("17", "CANCELED"))

        payload = self._typed_rest_mutation(
            tool="trade_cancel_conditional_order", arguments={"market": "futures", "order_id": "17"},
            action="conditional_cancel", market="futures", path="/capi/v3/algoOrder", request={"orderId": "17"},
            response={"success": True, "orderId": "17"}, query=True,
        )
        self.assertEqual(payload["result"].get("upstream_order_id"), "17")
        self.assertNotIn("final_order_status", payload["result"])

    def test_embedded_dual_id_cancel_timeout_reconciles_only_the_exchange_order_id(self):
        from urllib.parse import parse_qs, urlsplit

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.execution_authorization import ExecutionGrant, GrantClaim, IssuedGrant
        from weex_mcp.local import build_embedded_service
        from weex_mcp.settings import Settings

        requests = []
        write_attempted = False
        readbacks = iter((
            {"orderId": 18, "clientOrderId": "secondary-client", "status": "CANCELED"},
            {"orderId": 17, "clientOrderId": "actual-client", "status": "CANCELED"},
        ))

        def transport(request, _timeout):
            nonlocal write_attempted
            method = request["method"]
            url = urlsplit(request["url"])
            requests.append((method, url.path, parse_qs(url.query)))
            if method == "GET" and url.path == "/api/v3/account":
                return b'{"canTrade":true}'
            if method == "GET" and url.path == "/api/v3/order":
                row = next(readbacks) if write_attempted else {"orderId": 17, "status": "NEW"}
                return json.dumps(row).encode()
            if method == "DELETE" and url.path == "/api/v3/order":
                write_attempted = True
                raise TimeoutError("cancel receipt was not received")
            self.fail(f"Unexpected mock transport request: {method} {url.path}")

        adapter, _credential, context = self._components(transport)
        consumer = mock.Mock(spec=["claim", "finalize", "load", "recover"])
        consumer.claim.side_effect = lambda **kwargs: GrantClaim(
            kwargs["grant_id"], "cancel-claim", "CLAIMED", kwargs["now"],
        )
        consumer.finalize.return_value = None
        service = build_embedded_service(
            settings=Settings(trade_enabled=True),
            secret_provider=adapter.secret_provider,
            account_adapter=WeexAccountRestAdapter(secret_provider=adapter.secret_provider, transport=transport),
            trade_adapter=adapter,
            grant_consumer=consumer,
        )
        tool = "trade_cancel_order"
        arguments = {
            "market": "spot", "trading_mode": "live",
            "order_id": "17", "client_order_id": "secondary-client",
        }
        now = int(time.time() * 1000)
        prepared = service.prepare_mutation(tool_name=tool, arguments=arguments, invocation_context=context, now_ms=now)
        frozen = prepared.to_dict()
        grant = ExecutionGrant(
            grant_id="grant-cancel",
            state="ISSUED",
            principal_id=context.principal.principal_id,
            account_binding_id=context.account_binding.account_binding_id,
            credential_fingerprint=context.credential_binding.credential_fingerprint,
            tool_name=tool,
            prepared_artifact_digest=prepared.prepared_artifact_digest,
            execution_binding_digest=prepared.execution_binding_digest,
            issued_at=now,
            expires_at=prepared.expires_at,
        )
        consumer.load.return_value = IssuedGrant(grant, prepared, now)
        response = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "cancel", "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
            context=replace(context, execution_grant=grant),
        )["result"]["structuredContent"]
        self.assertEqual(response["outcome"], {
            "class": "unknown", "write_attempted": True, "grant_disposition": "review_required",
        })
        self.assertEqual(response["reconciliation"], frozen["reconciliation_template"])
        self.assertEqual([request for request in requests if request[0] == "DELETE"], [
            ("DELETE", "/api/v3/order", {"orderId": ["17"], "origClientOrderId": ["secondary-client"]}),
        ])
        consumer.finalize.assert_called_once()
        self.assertEqual(consumer.finalize.call_args.kwargs["terminal_state"], "REVIEW_REQUIRED")
        requests.clear()
        consumer.reset_mock()

        mismatch = service.reconcile_mutation(prepared_mutation=frozen, invocation_context=context, now_ms=now + 1)
        self.assertEqual(mismatch.status, "UNRESOLVED")
        accepted = service.reconcile_mutation(prepared_mutation=frozen, invocation_context=context, now_ms=now + 2)
        self.assertEqual(accepted.status, "RESOLVED_ACCEPTED")
        self.assertEqual(accepted.evidence["identity"], {"order_id": "17"})
        self.assertEqual(requests, [("GET", "/api/v3/order", {"orderId": ["17"]})] * 2)
        self.assertEqual(consumer.mock_calls, [])
        self.assertEqual(prepared.to_dict(), frozen)

    def _dispatch_embedded_batch_cancel(
        self, *, market="spot", preflight=None, write_response=None, finalization_fails=False,
    ):
        from urllib.parse import urlsplit

        from jsonschema import Draft202012Validator

        from weex_mcp.execution_authorization import ExecutionGrant, GrantClaim, IssuedGrant
        from weex_mcp.local import build_embedded_service
        from weex_mcp.settings import Settings

        dispatched = False
        writes = []
        defaults = (
            {"/api/v3/account": {"canTrade": True}, "/api/v3/order": {"orderId": 17, "status": "NEW"}}
            if market == "spot"
            else {
                "/capi/v3/account/accountConfig": {"canTrade": True},
                "/capi/v3/openOrders": [{"clientOrderId": "cancel-me", "orderId": 17, "status": "NEW"}],
            }
        )

        def transport(request, _timeout):
            method = request["method"]
            path = urlsplit(request["url"]).path
            if method == "GET" and path in defaults:
                result = (preflight or {}).get(path, defaults[path]) if dispatched else defaults[path]
            elif method == "DELETE" and path == "/api/v3/order/batch":
                writes.append(json.loads(request["data"]))
                result = write_response if write_response is not None else {
                    "orderList": [{"orderId": 17, "status": "CANCELED"}],
                }
            else:
                self.fail(f"Unexpected mock transport request: {method} {path}")
            if isinstance(result, Exception):
                raise result
            return json.dumps(result).encode()

        adapter, _credential, context = self._components(transport)
        consumer = mock.Mock(spec=["claim", "finalize", "load", "recover"])
        consumer.claim.side_effect = lambda **kwargs: GrantClaim(
            kwargs["grant_id"], "cancel-claim", "CLAIMED", kwargs["now"],
        )
        consumer.finalize.return_value = None
        consumer.finalize.side_effect = RuntimeError("storage unavailable") if finalization_fails else None
        service = build_embedded_service(
            settings=Settings(trade_enabled=True),
            secret_provider=adapter.secret_provider,
            trade_adapter=adapter,
            grant_consumer=consumer,
        )
        tool = "trade_cancel_batch_orders"
        identities = {"order_ids": ["17"]} if market == "spot" else {"client_order_ids": ["cancel-me"]}
        arguments = {"market": market, "trading_mode": "live", **identities}
        now = int(time.time() * 1000)
        prepared = service.prepare_mutation(tool_name=tool, arguments=arguments, invocation_context=context, now_ms=now)
        grant = ExecutionGrant(
            grant_id="grant-cancel",
            state="ISSUED",
            principal_id=context.principal.principal_id,
            account_binding_id=context.account_binding.account_binding_id,
            credential_fingerprint=context.credential_binding.credential_fingerprint,
            tool_name=tool,
            prepared_artifact_digest=prepared.prepared_artifact_digest,
            execution_binding_digest=prepared.execution_binding_digest,
            issued_at=now,
            expires_at=prepared.expires_at,
        )
        consumer.load.return_value = IssuedGrant(grant, prepared, now)
        dispatched = True
        response = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "cancel", "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
            context=replace(context, execution_grant=grant),
        )
        payload = response["result"]["structuredContent"]
        Draft202012Validator(service.registry.get_tool(tool).output_schema).validate(payload)
        return payload, writes, consumer

    def test_embedded_batch_cancel_preserves_preflight_read_errors_without_a_mutation(self):
        from weex_mcp.execution_authorization import NOT_SENT_TERMINAL_OUTCOME_DIGEST

        private_detail = "DO_NOT_EXPOSE_READ_PAYLOAD"
        for path, failure, expected_code in (
            ("/api/v3/account", {"code": -1056, "msg": private_detail}, "-1056"),
            ("/api/v3/order", {"code": -1003, "msg": private_detail}, "-1003"),
            ("/api/v3/order", TimeoutError(private_detail), "read_timeout"),
            ("/api/v3/order", URLError(private_detail), "read_transport_error"),
            ("/api/v3/account", HTTPError("https://fixture", 503, private_detail, None, None), "http_503"),
        ):
            with self.subTest(path=path, expected_code=expected_code):
                payload, writes, consumer = self._dispatch_embedded_batch_cancel(preflight={path: failure})
                self.assertEqual(payload["outcome"], {
                    "class": "not_sent", "write_attempted": False, "grant_disposition": "not_sent_terminal",
                })
                self.assertEqual(payload["error"]["code"], expected_code)
                self.assertNotIn(private_detail, json.dumps(payload))
                self.assertEqual(writes, [])
                consumer.finalize.assert_called_once()
                settlement = consumer.finalize.call_args.kwargs
                self.assertEqual(settlement["terminal_state"], "NOT_SENT_TERMINAL")
                self.assertEqual(settlement["outcome_digest"], NOT_SENT_TERMINAL_OUTCOME_DIGEST)

    def test_embedded_batch_cancel_keeps_real_state_changes_and_unproven_writes_distinct(self):
        payload, writes, _ = self._dispatch_embedded_batch_cancel(preflight={
            "/api/v3/order": {"orderId": 17, "status": "PARTIALLY_FILLED"},
        })
        self.assertEqual(payload["error"]["code"], "stale_precondition")
        self.assertFalse(payload["outcome"]["write_attempted"])
        self.assertEqual(writes, [])

        payload, writes, _ = self._dispatch_embedded_batch_cancel(write_response=TimeoutError("write after dispatch"))
        self.assertEqual(payload["error"]["code"], "write_outcome_unknown")
        self.assertTrue(payload["outcome"]["write_attempted"])
        self.assertEqual(writes, [{"orderIds": [17]}])

        payload, writes, consumer = self._dispatch_embedded_batch_cancel(
            preflight={"/api/v3/order": TimeoutError("read timeout")}, finalization_fails=True,
        )
        self.assertEqual(payload["error"]["code"], "write_outcome_unknown")
        self.assertEqual(writes, [])
        consumer.recover.assert_called_once()

        payload, writes, _ = self._dispatch_embedded_batch_cancel()
        self.assertTrue(payload["ok"])
        self.assertEqual(writes, [{"orderIds": [17]}])


    def test_embedded_batch_cancel_treats_missing_futures_open_order_as_stale(self):
        payload, writes, _ = self._dispatch_embedded_batch_cancel(
            market="futures", preflight={"/capi/v3/openOrders": []},
        )
        self.assertEqual(payload["error"]["code"], "stale_precondition")
        self.assertFalse(payload["outcome"]["write_attempted"])
        self.assertEqual(writes, [])

    def test_embedded_batch_cancel_treats_missing_order_status_as_a_read_error(self):
        payload, writes, _ = self._dispatch_embedded_batch_cancel(
            preflight={"/api/v3/order": {"orderId": 17}},
        )
        self.assertEqual(payload["error"]["code"], "invalid_response")
        self.assertEqual(payload["error"]["category"], "schema")
        self.assertFalse(payload["outcome"]["write_attempted"])
        self.assertEqual(writes, [])

    def test_position_pre_read_is_not_sent_but_post_read_failure_is_unknown(self):
        from weex_mcp.trade_execution import TradeExecution

        execution = TradeExecution(
            action="position_margin",
            market="futures",
            trading_mode="live",
            summary={
                "action": "position_margin",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/account/positionMargin",
                "request_body": {"isolatedPositionId": "7", "amount": "1", "type": 1},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        adapter, resolved, context = self._components(lambda _prepared, _timeout: b'{"invalid":"positions"}')
        pre_read = self._capture_mutation_error(
            lambda: adapter.confirm_mutation(
                execution=execution,
                credential=resolved,
                context=context,
            )
        )
        self.assertEqual(pre_read.outcome_class, "not_sent")
        self.assertIs(pre_read.write_attempted, False)

        responses = iter(
            (
                b'[{"id":"7","marginType":"ISOLATED","size":"1","isolatedMargin":"10"}]',
                b'{"code":"0","msg":"success"}',
                b'{"invalid":"positions"}',
            )
        )
        adapter, resolved, context = self._components(lambda _prepared, _timeout: next(responses))
        post_read = self._capture_mutation_error(
            lambda: adapter.confirm_mutation(
                execution=execution,
                credential=resolved,
                context=context,
            )
        )
        self.assertEqual(post_read.outcome_class, "unknown")
        self.assertIs(post_read.write_attempted, True)

        responses = iter(
            (
                b'[{"id":"7","marginType":"ISOLATED","size":"1","isolatedMargin":"10"}]',
                b'{"code":"0","msg":"success"}',
                b'{"code":"-1050","msg":"post-read auth/rate failure"}',
            )
        )
        adapter, resolved, context = self._components(lambda _prepared, _timeout: next(responses))
        post_read_business = self._capture_mutation_error(
            lambda: adapter.confirm_mutation(
                execution=execution,
                credential=resolved,
                context=context,
            )
        )
        self.assertEqual(post_read_business.outcome_class, "unknown")
        self.assertIs(post_read_business.write_attempted, True)

    def test_post_mutation_normalization_never_infers_rejection_from_untyped_business_error(self):
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError
        from weex_mcp.adapters.trade_rest import _post_mutation_error

        error = _post_mutation_error(
            WeexRestBusinessError(code="-1050", message="post-normalization business error"),
            unknown_message="unknown",
            details={"operation_reference": "position-1"},
        )
        self.assertEqual(error.outcome_class, "unknown")
        self.assertIs(error.write_attempted, True)

    def test_batch_adapter_outcomes_are_per_leg_and_unreliable_mapping_is_unknown(self):
        from weex_mcp.trade_execution import TradeExecution

        execution = TradeExecution(
            action="batch_order",
            market="futures",
            trading_mode="live",
            summary={
                "action": "batch_order",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/batchOrders",
                "request_body": {
                    "batchOrders": [
                        {"newClientOrderId": "batch-a"},
                        {"newClientOrderId": "batch-b"},
                    ]
                },
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )
        responses = iter(
            (
                json.dumps(
                    [
                        {"orderId": "1", "clientOrderId": "batch-a", "success": True},
                        {"clientOrderId": "batch-b", "success": False, "errorCode": "E"},
                    ]
                ).encode(),
                json.dumps(
                    [
                        {"clientOrderId": "batch-a", "success": False, "errorCode": "E1"},
                        {"clientOrderId": "batch-b", "success": False, "errorCode": "E2"},
                    ]
                ).encode(),
                json.dumps([{"orderId": "1", "clientOrderId": "unrelated", "success": True}]).encode(),
            )
        )
        adapter, resolved, context = self._components(lambda _prepared, _timeout: next(responses))
        common = {
            "execution": execution,
            "credential": resolved,
            "context": context,
        }

        partial = adapter.confirm_mutation(**common)
        self.assertEqual(partial["_outcome"]["class"], "partial")
        self.assertEqual(
            [item["class"] for item in partial["_outcome"]["items"]],
            ["accepted", "definitive_rejection"],
        )
        rejected = adapter.confirm_mutation(**common)
        self.assertEqual(rejected["_outcome"]["class"], "definitive_rejection")

        unreliable = self._capture_mutation_error(lambda: adapter.confirm_mutation(**common))
        self.assertEqual(unreliable.outcome_class, "unknown")
        self.assertNotIn("items", unreliable.details)

    def test_batch_placement_keeps_verified_siblings_of_an_unknown_item(self):
        from weex_mcp.response import direct_tool_response
        from weex_mcp.trade_execution import TradeExecution

        for market, endpoint, field in (
            ("spot", "/api/v3/order/batch", "orderList"),
            ("futures", "/capi/v3/batchOrders", "batchOrders"),
        ):
            for incomplete in (
                None,
                {"clientOrderId": "batch-c"},
                {"clientOrderId": "batch-c", "success": False, "errorCode": "0"},
                {"clientOrderId": "batch-c", "success": False, "errorCode": {"malformed": "evidence"}},
                {"clientOrderId": "batch-c", "success": False, "errorMessage": " "},
                {"clientOrderId": "batch-c", "success": 0, "errorCode": "rejected"},
                {"clientOrderId": "batch-c", "orderId": "6789", "success": False, "errorCode": "rejected"},
            ):
                with self.subTest(market=market, incomplete=incomplete):
                    rows = [
                        {"clientOrderId": "batch-b", "success": False, "errorCode": "rejected"},
                        {"clientOrderId": "batch-a", "success": True, "orderId": "12345"},
                    ]
                    if incomplete is not None:
                        rows.append(incomplete)
                    raw = {"orderList": rows} if market == "spot" else rows
                    wire = json.dumps(raw).encode()
                    adapter, resolved, context = self._components(lambda _prepared, _timeout, payload=wire: payload)
                    clients = ("batch-a", "batch-b", "batch-c")
                    body = {field: [{"newClientOrderId": client_id} for client_id in clients]}
                    if market == "spot":
                        body["symbol"] = "BTCUSDT"
                    execution = TradeExecution(
                        action="batch_order", market=market, trading_mode="live",
                        summary={
                            "action": "batch_order", "market": market, "trading_mode": "live",
                            "endpoint": endpoint, "request_body": body,
                        },
                        risk={"status": "review_required"}, risk_signature="risk",
                    )
                    result = adapter.confirm_mutation(execution=execution, credential=resolved, context=context)
                    outcome = result["_outcome"]
                    self.assertEqual(outcome["class"], "partial")
                    payload = direct_tool_response(
                        tool_name="trade_place_batch_orders",
                        arguments={"market": market, "orders": [{"client_order_id": c} for c in clients]},
                        outcome={"class": outcome["class"], "write_attempted": True, "grant_disposition": "review_required"},
                        reconciliation_template={"strategy": "per_item"},
                        adapter_result=result, adapter_outcome=outcome,
                    )
                    self.assertEqual(payload["result"]["counts"], {"accepted": 1, "rejected": 1, "unknown": 1})
                    accepted, rejected, unknown = payload["result"]["items"]
                    self.assertEqual(accepted["upstream_order_id"], "12345")
                    self.assertEqual(rejected["error"]["code"], "upstream_rejection")
                    self.assertEqual(unknown["error"]["code"], "write_outcome_unknown")
                    self.assertEqual(unknown["reconciliation"]["identity"], {"client_order_id": "batch-c"})
                    self.assertNotIn("upstream_order_id", unknown)

    def _dispatch_spot_batch(
        self, body, *, http_status=200, clients=("batch-a", "batch-b"), proof_hook=None, recover_calls=None,
        spot_base_url="https://api-spot.weex.com", built_in_transport=False,
    ):
        from jsonschema import Draft202012Validator
        from tests.test_trade_rest_complete import FakeMarketRulesAdapter

        from weex_mcp.adapters.trade_rest import _NO_REDIRECT_OPENER
        from weex_mcp.execution_authorization import ExecutionGrant, GrantClaim, IssuedGrant
        from weex_mcp.local import build_local_user_service
        from weex_mcp.settings import Settings

        writes = []

        def respond(method, url):
            writes.append((method, url))
            wire = json.dumps(body).encode() if not isinstance(body, bytes) else body
            if http_status >= 400:
                raise HTTPError(url, http_status, "error", hdrs=None, fp=BytesIO(wire))
            return wire

        def transport(request, _timeout):
            return respond(request["method"], request["url"])

        def open_request(request, *, timeout):
            return BytesIO(respond(request.get_method(), request.full_url))

        class Consumer:
            def __init__(self):
                self.terminal_states = []

            def load(self, **_kwargs):
                return self.issued

            def claim(self, **kwargs):
                return GrantClaim(kwargs["grant_id"], "claim-batch", "CLAIMED", kwargs["now"])

            def finalize(self, **kwargs):
                self.terminal_states.append(kwargs["terminal_state"])

            def recover(self, **kwargs):
                if recover_calls is not None:
                    recover_calls.append(kwargs)

        adapter, _credential, context = self._components(None if built_in_transport else transport)
        adapter.spot_base_url = spot_base_url
        rules = FakeMarketRulesAdapter()
        adapter.market_adapter = rules
        consumer = Consumer()
        if proof_hook is not None:
            consumer.finalize_proven_rejection = proof_hook
        service = build_local_user_service(
            settings=Settings(trade_enabled=True, spot_base_url=spot_base_url),
            secret_provider=adapter.secret_provider,
            market_adapter=rules,
            trade_adapter=adapter,
            grant_consumer=consumer,
        )
        tool = "trade_place_batch_orders"
        arguments = {
            "market": "spot",
            "trading_mode": "live",
            "orders": [
                {"symbol": "BTCUSDT", "side": "BUY", "order_type": "MARKET", "quantity": "0.01", "client_order_id": client}
                for client in clients
            ],
        }
        opener_patch = mock.patch.object(_NO_REDIRECT_OPENER, "open", side_effect=open_request) if built_in_transport else nullcontext()
        with opener_patch:
            now = int(time.time() * 1000)
            prepared = service.prepare_mutation(tool_name=tool, arguments=arguments, invocation_context=context, now_ms=now)
            grant = ExecutionGrant(
                grant_id="grant-batch",
                state="ISSUED",
                principal_id=context.principal.principal_id,
                account_binding_id=context.account_binding.account_binding_id,
                credential_fingerprint=context.credential_binding.credential_fingerprint,
                tool_name=tool,
                prepared_artifact_digest=prepared.prepared_artifact_digest,
                execution_binding_digest=prepared.execution_binding_digest,
                issued_at=now,
                expires_at=prepared.expires_at,
            )
            consumer.issued = IssuedGrant(grant, prepared, now)
            response = service.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": "batch", "method": "tools/call", "params": {"name": tool, "arguments": arguments}},
                context=replace(context, execution_grant=grant),
            )
        payload = response["result"]["structuredContent"]
        Draft202012Validator(service.registry.get_tool(tool).output_schema).validate(payload)
        self.assertEqual(writes, [("POST", f"{spot_base_url}/api/v3/order/batch")])
        return payload, consumer.terminal_states

    def test_proven_whole_batch_denial_is_finalized_by_the_optional_host_hook_only(self):
        from weex_mcp.trade_execution import canonical_object_digest

        for status, codes in ((401, (-1044, -1046, -1049)), (403, (-1052, -1056, -1060))):
            for code in codes:
                with self.subTest(status=status, code=code):
                    proofs = []
                    body = {"code": code, "msg": "Authorization rejected.", "data": None}
                    payload, legacy_states = self._dispatch_spot_batch(
                        body, http_status=status, proof_hook=lambda proofs=proofs, **kwargs: proofs.append(kwargs),
                        built_in_transport=True,
                    )
                    self.assertEqual(payload["outcome"]["class"], "definitive_rejection")
                    self.assertEqual(legacy_states, [])
                    self.assertEqual(len(proofs), 1)
                    self.assertEqual(proofs[0], {
                        "grant_id": "grant-batch",
                        "principal_id": "user",
                        "account_binding_id": "account_a",
                        "tool_name": "trade_place_batch_orders",
                        "claim_id": "claim-batch",
                        "terminal_state": "DEFINITIVE_REJECTION",
                        "outcome_digest": canonical_object_digest(payload["outcome"]),
                        "rejection_proof": {
                            "version": "1",
                            "kind": "upstream_prewrite_denial",
                            "upstream_code": str(code),
                        },
                    })
                    self.assertNotIn("rejection_proof", json.dumps(payload))
                    legacy_payload, legacy_states = self._dispatch_spot_batch(body, http_status=status, built_in_transport=True)
                    self.assertEqual(legacy_payload, payload)
                    self.assertEqual(legacy_states, ["DEFINITIVE_REJECTION"])

    def test_injected_transport_cannot_mint_a_rejection_proof_for_an_official_origin(self):
        proofs = []
        payload, legacy_states = self._dispatch_spot_batch(
            {"code": -1052, "msg": "Insufficient permissions."}, http_status=403,
            proof_hook=lambda **kwargs: proofs.append(kwargs),
        )

        self.assertEqual(payload["outcome"]["class"], "definitive_rejection")
        self.assertEqual(proofs, [])
        self.assertEqual(legacy_states, ["DEFINITIVE_REJECTION"])

    def test_weak_contradictory_and_itemized_rejections_cannot_trigger_the_proof_hook(self):
        for status, body in (
            (200, {"code": -1044, "msg": "Invalid key."}),
            (403, {"code": -1044, "msg": "Wrong HTTP status."}),
            (401, {"code": -1047, "msg": "Possibly a downstream failure."}),
            (403, {"code": -1051, "msg": "Possibly a downstream failure."}),
            (403, {"code": -1054, "msg": "System error."}),
            (401, {"code": "-1044", "msg": "Unexpected code type."}),
            (401, {"code": -1044, "msg": " "}),
            (401, {"code": -1044, "msg": "Unexpected fields.", "success": False}),
            (401, b'{"code":-1044,"code":-1044,"msg":"Duplicate field."}'),
            (401, {"code": -1044, "msg": "Contradictory denial.", "data": {"orderId": 42}}),
            (401, {"data": {"code": -1044, "msg": "Only nested code."}}),
            (503, {"code": -1044, "msg": "Unknown gateway result."}),
            (200, {"orderList": [
                {"clientOrderId": "batch-a", "orderId": 123},
                {"clientOrderId": "batch-b", "errorCode": -1052, "errorMsg": "Denied."},
            ]}),
            (200, {"orderList": [
                {"clientOrderId": "batch-a", "errorCode": -1052},
                {"clientOrderId": "batch-b", "errorCode": -1052},
            ]}),
            (200, {"orderList": [
                {"clientOrderId": "batch-a", "errorCode": -1052},
                {"clientOrderId": "batch-a", "errorCode": -1052},
            ]}),
        ):
            with self.subTest(status=status, body=body):
                proofs = []
                _payload, legacy_states = self._dispatch_spot_batch(
                    body, http_status=status, proof_hook=lambda proofs=proofs, **kwargs: proofs.append(kwargs),
                    built_in_transport=True,
                )
                self.assertEqual(proofs, [])
                self.assertEqual(len(legacy_states), 1)

    def test_only_the_official_spot_origin_can_produce_a_whole_rejection_proof(self):
        for origin, expected_proofs in (
            ("https://api-spot.weex.com:443", 1),
            ("https://stg-spotpro-openapi.weex.tech", 0),
            ("https://api-spot.weex.com:8443", 0),
        ):
            with self.subTest(origin=origin):
                proofs = []
                payload, _legacy_states = self._dispatch_spot_batch(
                    {"code": -1052, "msg": "Insufficient permissions."}, http_status=403,
                    proof_hook=lambda proofs=proofs, **kwargs: proofs.append(kwargs), spot_base_url=origin,
                    built_in_transport=True,
                )
                self.assertEqual(payload["outcome"]["class"], "definitive_rejection")
                self.assertEqual(len(proofs), expected_proofs)

    def test_official_placement_denial_is_bound_to_the_actual_write_route(self):
        from weex_mcp.adapters.trade_guard import _ProvenPrewriteRejection
        from weex_mcp.adapters.trade_rest import _NO_REDIRECT_OPENER
        from weex_mcp.trade_execution import TradeExecution

        spot_order = {
            "symbol": "BTCUSDT", "side": "BUY", "type": "MARKET", "quantity": "1", "newClientOrderId": "market-order",
        }
        futures_order = spot_order | {"positionSide": "LONG"}
        for market, action, path, body, expected in (
            ("spot", "order", "/api/v3/order", spot_order, True),
            ("spot", "batch_order", "/api/v3/order/batch", {"symbol": "BTCUSDT", "orderList": [spot_order]}, True),
            ("futures", "order", "/capi/v3/order", futures_order, True),
            ("futures", "batch_order", "/capi/v3/batchOrders", {"batchOrders": [futures_order]}, True),
            ("futures", "conditional_order", "/capi/v3/algoOrder", {"clientAlgoId": "plan"}, True),
            ("futures", "tp_sl", "/capi/v3/placeTpSlOrder", {"clientAlgoId": "plan"}, True),
            ("futures", "tp_sl", "/capi/v3/modifyTpSlOrder", {"orderId": "1"}, False),
        ):
            for same_url in (True, False):
                with self.subTest(action=action, path=path, same_url=same_url):
                    writes = []

                    def open_request(request, *, timeout, same_url=same_url, writes=writes):
                        writes.append(request.get_method())
                        raise HTTPError(
                            request.full_url if same_url else "https://other.invalid/changed-route",
                            403, "error", hdrs=None, fp=BytesIO(b'{"code":-1052,"msg":"Insufficient permissions."}'),
                        )

                    adapter, credential, context = self._components(None)
                    execution = TradeExecution(
                        action=action, market=market, trading_mode="live",
                        summary={"action": action, "endpoint": path, "request_body": body},
                        risk={"status": "review_required"}, risk_signature="risk",
                    )
                    confirm = adapter.confirm_order if action == "order" else adapter.confirm_mutation
                    with mock.patch.object(_NO_REDIRECT_OPENER, "open", side_effect=open_request):
                        error = self._capture_mutation_error(
                            partial(confirm, execution=execution, credential=credential, context=context),
                        )
                    self.assertEqual(writes, ["POST"])
                    self.assertEqual(error.outcome_class, "definitive_rejection")
                    self.assertEqual(isinstance(error, _ProvenPrewriteRejection), expected and same_url)

    def test_proof_hook_failure_recovers_as_unknown_without_legacy_finalize(self):
        recoveries = []
        attempts = []

        def reject_proof(**kwargs):
            attempts.append(kwargs)
            raise RuntimeError("proof persistence failed")

        payload, legacy_states = self._dispatch_spot_batch(
            {"code": -1052, "msg": "Insufficient permissions."}, http_status=403,
            proof_hook=reject_proof, recover_calls=recoveries,
            built_in_transport=True,
        )
        self.assertEqual(len(attempts), 1)
        self.assertEqual(len(recoveries), 1)
        self.assertEqual(legacy_states, [])
        self.assertEqual(payload["outcome"]["class"], "unknown")

    def test_batch_dispatch_projects_confirmed_whole_rejection_to_every_leg(self):
        for http_status, code in ((200, "-1140"), (400, -1140)):
            with self.subTest(http_status=http_status):
                payload, states = self._dispatch_spot_batch(
                    {"code": code, "msg": "Parameter validation failed."}, http_status=http_status,
                )
                self.assertEqual(payload["outcome"]["class"], "definitive_rejection")
                self.assertEqual(states, ["DEFINITIVE_REJECTION"])
                self.assertEqual(payload["result"]["counts"], {"accepted": 0, "rejected": 2, "unknown": 0})
                for item, client in zip(payload["result"]["items"], ("batch-a", "batch-b"), strict=True):
                    self.assertEqual(item["request_identity"], {"client_order_id": client})
                    self.assertEqual(item["outcome"]["class"], "definitive_rejection")
                    self.assertNotIn("reconciliation", item)
                    self.assertNotIn("compatibility", item)

    def test_batch_dispatch_holds_unconfirmed_whole_rejection(self):
        for http_status, body in (
            (400, {"code": None, "msg": "Malformed code"}),
            (200, {"success": True, "code": "-1140"}),
            (200, {"code": "-1000"}),
            (400, {"code": "-1054"}),
            (400, {"code": "-1140", "orderList": [{"clientOrderId": "batch-a", "orderId": 123}]}),
            (400, {"code": "-1140", "data": {"orderList": [{"clientOrderId": "batch-a", "orderId": 123}]}}),
            (400, b"not-json"),
            (408, {"code": "-1140"}),
            (500, {"code": "-1140"}),
        ):
            with self.subTest(http_status=http_status, body=body):
                payload, states = self._dispatch_spot_batch(body, http_status=http_status)
                self.assertEqual(payload["outcome"]["class"], "unknown")
                self.assertEqual(states, ["REVIEW_REQUIRED"])
                self.assertEqual(payload["reconciliation"]["strategy"], "per_item")
                self.assertNotIn("result", payload)

    def test_batch_dispatch_returns_only_verified_safe_item_rejection_diagnostics(self):
        payload, states = self._dispatch_spot_batch(
            {"orderList": [
                {"clientOrderId": "batch-a", "orderId": 123},
                {"clientOrderId": "batch-b", "errorCode": "INSUFFICIENT_BALANCE", "errorMsg": "insufficient balance"},
                {"clientOrderId": "batch-c", "errorCode": "-2010", "errorMsg": "api_secret=SK; unexpected diagnostic"},
                {"clientOrderId": "batch-d", "errorCode": "SK", "errorMsg": "PP"},
            ]},
            clients=("batch-a", "batch-b", "batch-c", "batch-d", "batch-e"),
        )
        self.assertEqual(states, ["REVIEW_REQUIRED"])
        accepted, insufficient_balance, safe_code, secret, unknown = payload["result"]["items"]
        self.assertNotIn("compatibility", accepted)
        self.assertEqual(insufficient_balance.get("compatibility"), {
            "upstream_error_code": "INSUFFICIENT_BALANCE",
            "upstream_error_message": "insufficient balance",
        })
        self.assertEqual(safe_code.get("compatibility"), {"upstream_error_code": "-2010"})
        self.assertNotIn("compatibility", secret)
        self.assertNotIn("compatibility", unknown)
        response_text = json.dumps(payload)
        for unsafe in ("SK", "PP", "api_secret", "unexpected diagnostic"):
            self.assertNotIn(unsafe, response_text)

    def test_batch_identity_mapping_supports_reordering_and_rejects_missing_or_duplicate_identity(self):
        from weex_mcp.response import direct_tool_response
        from weex_mcp.trade_execution import TradeExecution

        execution = TradeExecution(
            action="batch_order",
            market="futures",
            trading_mode="live",
            summary={
                "action": "batch_order",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/batchOrders",
                "request_body": {
                    "batchOrders": [
                        {"newClientOrderId": "batch-a"},
                        {"newClientOrderId": "batch-b"},
                    ]
                },
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )
        responses = iter(
            (
                json.dumps(
                    [
                        {"orderId": "2", "clientOrderId": "batch-b", "success": True},
                        {"clientOrderId": "batch-a", "success": False, "errorCode": "E"},
                    ]
                ).encode(),
                json.dumps(
                    [
                        {"orderId": "1", "success": True},
                        {"orderId": "2", "clientOrderId": "batch-b", "success": True},
                    ]
                ).encode(),
                json.dumps(
                    [
                        {"orderId": "1", "clientOrderId": "batch-a", "success": True},
                        {"orderId": "2", "clientOrderId": "batch-a", "success": True},
                    ]
                ).encode(),
            )
        )
        adapter, resolved, context = self._components(lambda _prepared, _timeout: next(responses))
        common = {
            "execution": execution,
            "credential": resolved,
            "context": context,
        }

        try:
            reordered = adapter.confirm_mutation(**common)
        except Exception as exc:
            self.fail(f"reordered batch response was not mapped by identity: {exc}")
        self.assertEqual(
            [item["client_order_id"] for item in reordered["_outcome"]["items"]],
            ["batch-a", "batch-b"],
        )
        self.assertEqual(
            [item["class"] for item in reordered["_outcome"]["items"]],
            ["definitive_rejection", "accepted"],
        )
        payload = direct_tool_response(
            tool_name="trade_place_batch_orders",
            arguments={"orders": [{"client_order_id": "batch-a"}, {"client_order_id": "batch-b"}]},
            outcome={"class": "partial", "write_attempted": True, "grant_disposition": "review_required"},
            reconciliation_template={"strategy": "per_item"},
            adapter_result=reordered,
            adapter_outcome=reordered["_outcome"],
        )
        rejected, accepted = payload["result"]["items"]
        self.assertEqual(rejected["request_identity"], {"client_order_id": "batch-a"})
        self.assertNotIn("upstream_order_id", rejected)
        self.assertEqual(accepted["request_identity"], {"client_order_id": "batch-b"})
        self.assertEqual(accepted.get("upstream_order_id"), "2")
        self.assertEqual(payload["outcome"]["class"], "partial")
        for _case in ("missing", "duplicate"):
            with self.subTest(case=_case):
                error = self._capture_mutation_error(lambda: adapter.confirm_mutation(**common))
                self.assertEqual(error.outcome_class, "unknown")
                self.assertNotIn("items", error.details)


if __name__ == "__main__":
    unittest.main()
