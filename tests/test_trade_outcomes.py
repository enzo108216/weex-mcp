from __future__ import annotations

import json
import unittest
from io import BytesIO
from urllib.error import HTTPError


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

    def test_batch_identity_mapping_supports_reordering_and_rejects_missing_or_duplicate_identity(self):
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
        for _case in ("missing", "duplicate"):
            with self.subTest(case=_case):
                error = self._capture_mutation_error(lambda: adapter.confirm_mutation(**common))
                self.assertEqual(error.outcome_class, "unknown")
                self.assertNotIn("items", error.details)


if __name__ == "__main__":
    unittest.main()
