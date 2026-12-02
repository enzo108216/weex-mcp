import json
import unittest


def credential_argument():
    return {
        "type": "plaintext",
        "api_key": "AK_WRITE",
        "api_secret": "SK_WRITE",
        "api_passphrase": "PP_WRITE",
    }


class RulesAdapter:
    def get_exchange_info(self, *, market, symbol=None):
        return {
            "market": market,
            "symbols": [
                {
                    "symbol": symbol or "BTCUSDT",
                    "status": "TRADING",
                    "enableTrade": True,
                    "minTradeAmount": "0.001",
                    "maxTradeAmount": "100",
                    "stepSize": "0.001",
                    "tickSize": "0.1",
                    "pricePrecision": 1,
                    "quantityPrecision": 3,
                }
            ],
        }


class OmittedTradeAdapterTests(unittest.TestCase):
    def _resolved(self, provider, context):
        return provider.resolve(
            credential_argument=credential_argument(),
            context=context,
            required_permission="TRADE",
        )

    def _context(self):
        from weex_mcp.tenant_context import TenantContext

        return TenantContext(tenant_id="anonymous", user_id="anonymous", session_id="anonymous")

    def _adapter(self, transport):
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.secret_provider import RequestSecretProvider

        provider = RequestSecretProvider()
        adapter = WeexTradeRestAdapter(
            secret_provider=provider,
            market_adapter=RulesAdapter(),
            transport=transport,
            time_func=lambda: 1,
        )
        return adapter, provider

    def test_preview_mutation_builds_only_static_allowlisted_endpoints(self):
        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            if prepared["url"].endswith("/capi/v3/account/position/allPosition"):
                return json.dumps(
                    [
                        {
                            "positionId": "7",
                            "symbol": "BTCUSDT",
                            "positionSide": "LONG",
                            "marginType": "ISOLATED",
                            "positionAmt": "0.001",
                            "isolatedMargin": "10",
                            "isAutoAppendIsolatedMargin": False,
                        }
                    ]
                ).encode()
            raise AssertionError(f"preview attempted an unexpected private request: {prepared['url']}")

        adapter, provider = self._adapter(transport)
        resolved = self._resolved(provider, self._context())
        common = {
            "credential": resolved,
            "credential_argument": credential_argument(),
            "context": self._context(),
        }
        cases = [
            (
                "batch_order",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "orders": [
                        {
                            "symbol": "BTCUSDT",
                            "side": "BUY",
                            "order_type": "LIMIT",
                            "quantity": "0.1",
                            "price": "100",
                            "time_in_force": "GTC",
                            "client_order_id": "batch-1",
                        }
                    ],
                },
                "/api/v3/order/batch",
                "request_body",
            ),
            (
                "batch_cancel",
                {"market": "futures", "trading_mode": "live", "order_ids": ["1", "2"]},
                "/capi/v3/batchOrders",
                "request_body",
            ),
            (
                "cancel_scope",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_kind": "conditional",
                    "scope": "all",
                    "acknowledge_all_symbols": True,
                },
                "/capi/v3/algoOpenOrders",
                "request_query",
            ),
            (
                "conditional_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "side": "SELL",
                    "position_side": "LONG",
                    "conditional_type": "STOP_MARKET",
                    "quantity": "0.001",
                    "trigger_price": "100",
                    "client_algo_id": "conditional-1",
                },
                "/capi/v3/algoOrder",
                "request_body",
            ),
            (
                "conditional_cancel",
                {"market": "futures", "trading_mode": "live", "order_id": "1"},
                "/capi/v3/algoOrder",
                "request_query",
            ),
            (
                "tp_sl",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "operation": "place",
                    "symbol": "BTCUSDT",
                    "client_algo_id": "tp-1",
                    "plan_type": "TAKE_PROFIT",
                    "trigger_price": "100",
                    "position_side": "LONG",
                    "quantity": "0.001",
                },
                "/capi/v3/placeTpSlOrder",
                "request_body",
            ),
            (
                "close_positions",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "scope": "position",
                    "position_id": "7",
                    "symbol": "BTCUSDT",
                },
                "/capi/v3/closePositions",
                "request_body",
            ),
            (
                "position_margin",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "isolated_position_id": "7",
                    "amount": "1",
                    "adjustment": "increase",
                },
                "/capi/v3/account/positionMargin",
                "request_body",
            ),
            (
                "auto_append_margin",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "position_id": "7",
                    "enabled": True,
                },
                "/capi/v3/account/modifyAutoAppendMargin",
                "request_body",
            ),
        ]

        for action, arguments, endpoint, binding in cases:
            with self.subTest(action=action):
                preview = adapter.preview_mutation(action=action, arguments=arguments, **common)
                self.assertEqual(preview["summary"]["action"], action)
                self.assertEqual(preview["summary"]["endpoint"], endpoint)
                self.assertIn(binding, preview["summary"])

        self.assertEqual(
            [call["url"].split("?", 1)[0] for call in calls],
            [
                "https://api-contract.weex.com/capi/v3/account/position/allPosition",
                "https://api-contract.weex.com/capi/v3/account/position/allPosition",
                "https://api-contract.weex.com/capi/v3/account/position/allPosition",
            ],
        )

    def test_confirm_mutation_uses_bound_method_path_and_normalizes_success(self):
        from weex_mcp.trade_execution import TradeExecution

        calls = []
        responses = {
            "/api/v3/order/batch": {
                "orderList": [{"orderId": "1", "clientOrderId": "a"}]
            },
            "/capi/v3/batchOrders": [
                {"orderId": "1", "clientOrderId": "a", "success": True}
            ],
            "/capi/v3/algoOrder": {"orderId": "1", "success": True},
            "/capi/v3/placeTpSlOrder": [{"orderId": "1", "success": True}],
            "/capi/v3/modifyTpSlOrder": {"success": True},
            "/capi/v3/closePositions": [
                {"positionId": "7", "success": True, "successOrderId": "2"}
            ],
            "/capi/v3/account/positionMargin": {"code": "0", "msg": "success"},
            "/capi/v3/account/modifyAutoAppendMargin": {"code": "0", "msg": "success"},
        }
        position_reads = iter(
            [
                [{"id": "7", "symbol": "BTCUSDT", "marginType": "ISOLATED", "size": "0.1", "isolatedMargin": "10"}],
                [{"id": "7", "symbol": "BTCUSDT", "marginType": "ISOLATED", "size": "0.1", "isolatedMargin": "11"}],
                [{"id": "7", "symbol": "BTCUSDT", "marginType": "ISOLATED", "size": "0.1", "isAutoAppendIsolatedMargin": False}],
                [{"id": "7", "symbol": "BTCUSDT", "marginType": "ISOLATED", "size": "0.1", "isAutoAppendIsolatedMargin": True}],
            ]
        )

        def transport(prepared, timeout):
            calls.append(prepared)
            path = "/" + prepared["url"].split("/", 3)[3].split("?", 1)[0]
            if path == "/capi/v3/account/position/allPosition":
                return json.dumps(next(position_reads)).encode()
            if path == "/capi/v3/batchOrders" and prepared["method"] == "DELETE":
                return json.dumps([{"orderId": "1", "success": True}]).encode()
            if path == "/capi/v3/allOpenOrders":
                return json.dumps([{"orderId": "1", "success": True}]).encode()
            return json.dumps(responses[path]).encode()

        adapter, provider = self._adapter(transport)
        resolved = self._resolved(provider, self._context())
        common = {
            "credential": resolved,
            "credential_argument": credential_argument(),
            "context": self._context(),
        }
        executions = [
            ("batch_order", "spot", "/api/v3/order/batch", "POST", {"symbol": "BTCUSDT", "orderList": [{"newClientOrderId": "a"}]}, {}),
            ("batch_order", "futures", "/capi/v3/batchOrders", "POST", {"batchOrders": [{"newClientOrderId": "a"}]}, {}),
            ("batch_cancel", "futures", "/capi/v3/batchOrders", "DELETE", {"orderIdList": ["1"]}, {}),
            ("cancel_scope", "futures", "/capi/v3/allOpenOrders", "DELETE", {}, {"symbol": "BTCUSDT"}),
            ("conditional_order", "futures", "/capi/v3/algoOrder", "POST", {"clientAlgoId": "a"}, {}),
            ("conditional_cancel", "futures", "/capi/v3/algoOrder", "DELETE", {}, {"orderId": "1"}),
            ("tp_sl", "futures", "/capi/v3/placeTpSlOrder", "POST", {"clientAlgoId": "a"}, {}),
            ("tp_sl", "futures", "/capi/v3/modifyTpSlOrder", "POST", {"orderId": "1"}, {}),
            ("close_positions", "futures", "/capi/v3/closePositions", "POST", {"positionId": "7"}, {}),
            ("position_margin", "futures", "/capi/v3/account/positionMargin", "POST", {"isolatedPositionId": "7", "amount": "1", "type": 1}, {}),
            ("auto_append_margin", "futures", "/capi/v3/account/modifyAutoAppendMargin", "POST", {"positionId": "7", "autoAppendMargin": True}, {}),
        ]

        for action, market, endpoint, _method, body, query in executions:
            summary = {
                "action": action,
                "market": market,
                "trading_mode": "live",
                "endpoint": endpoint,
                "request_body" if body else "request_query": body or query,
            }
            execution = TradeExecution(
                action=action,
                market=market,
                trading_mode="live",
                summary=summary,
                risk={"status": "review_required"},
                risk_signature="risk",
            )
            with self.subTest(action=action, endpoint=endpoint):
                result = adapter.confirm_mutation(execution=execution, **common)
                self.assertTrue(result["success"])

        self.assertEqual(
            [call["method"] for call in calls],
            ["POST", "POST", "DELETE", "DELETE", "POST", "DELETE", "POST", "POST", "POST", "GET", "POST", "GET", "GET", "POST", "GET"],
        )
        self.assertEqual(
            ["/" + call["url"].split("/", 3)[3].split("?", 1)[0] for call in calls],
            [
                "/api/v3/order/batch",
                "/capi/v3/batchOrders",
                "/capi/v3/batchOrders",
                "/capi/v3/allOpenOrders",
                "/capi/v3/algoOrder",
                "/capi/v3/algoOrder",
                "/capi/v3/placeTpSlOrder",
                "/capi/v3/modifyTpSlOrder",
                "/capi/v3/closePositions",
                "/capi/v3/account/position/allPosition",
                "/capi/v3/account/positionMargin",
                "/capi/v3/account/position/allPosition",
                "/capi/v3/account/position/allPosition",
                "/capi/v3/account/modifyAutoAppendMargin",
                "/capi/v3/account/position/allPosition",
            ],
        )
        write_calls = [call for call in calls if call["method"] != "GET"]
        self.assertEqual(
            [json.loads(call["data"].decode()) if call["data"] else None for call in write_calls],
            [
                {"orderList": [{"newClientOrderId": "a"}], "symbol": "BTCUSDT"},
                {"batchOrders": [{"newClientOrderId": "a"}]},
                {"orderIdList": ["1"]},
                None,
                {"clientAlgoId": "a"},
                None,
                {"clientAlgoId": "a"},
                {"orderId": "1"},
                {"positionId": "7"},
                {"amount": "1", "isolatedPositionId": "7", "type": 1},
                {"autoAppendMargin": True, "positionId": "7"},
            ],
        )
        self.assertIn("symbol=BTCUSDT", write_calls[3]["url"])
        self.assertIn("orderId=1", write_calls[5]["url"])

    def test_batch_partial_result_is_explicit_but_malformed_or_empty_create_fails_closed(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        payloads = iter(
            [
                [
                    {"orderId": "1", "clientOrderId": "a", "success": True},
                    {"clientOrderId": "b", "success": False, "errorCode": "E", "errorMessage": "bad"},
                ],
                [],
                [{"success": True}],
            ]
        )
        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(next(payloads)).encode()
        )
        common = {
            "credential": self._resolved(provider, self._context()),
            "credential_argument": credential_argument(),
            "context": self._context(),
        }

        def execution():
            return TradeExecution(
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
                            {"newClientOrderId": "a"},
                            {"newClientOrderId": "b"},
                        ]
                    },
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            )

        partial = adapter.confirm_mutation(execution=execution(), **common)
        self.assertTrue(partial["success"])
        self.assertFalse(partial["all_succeeded"])
        self.assertEqual(partial["succeeded_count"], 1)
        self.assertEqual(partial["failed_count"], 1)
        self.assertEqual(partial["items"][0]["client_order_id"], "a")
        self.assertEqual(partial["items"][1]["client_order_id"], "b")

        with self.assertRaises(TradeMutationError) as empty:
            adapter.confirm_mutation(execution=execution(), **common)
        self.assertEqual(empty.exception.outcome_class, "unknown")
        with self.assertRaises(TradeMutationError) as malformed:
            adapter.confirm_mutation(execution=execution(), **common)
        self.assertEqual(malformed.exception.outcome_class, "unknown")

    def test_batch_results_reject_identifiers_unrelated_to_the_request(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        payloads = iter(
            [
                [{"orderId": "1", "clientOrderId": "other", "success": True}],
                [{"orderId": "2", "success": True}],
            ]
        )
        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(next(payloads)).encode()
        )
        common = {
            "credential": self._resolved(provider, self._context()),
            "credential_argument": credential_argument(),
            "context": self._context(),
        }

        executions = [
            TradeExecution(
                action="batch_order",
                market="futures",
                trading_mode="live",
                summary={
                    "action": "batch_order",
                    "market": "futures",
                    "trading_mode": "live",
                    "endpoint": "/capi/v3/batchOrders",
                    "request_body": {"batchOrders": [{"newClientOrderId": "expected"}]},
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            TradeExecution(
                action="batch_cancel",
                market="futures",
                trading_mode="live",
                summary={
                    "action": "batch_cancel",
                    "market": "futures",
                    "trading_mode": "live",
                    "endpoint": "/capi/v3/batchOrders",
                    "request_body": {"orderIdList": ["1"]},
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
        ]

        for execution in executions:
            with self.subTest(action=execution.action):
                with self.assertRaises(TradeMutationError) as raised:
                    adapter.confirm_mutation(execution=execution, **common)
                self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_batch_cancel_delete_serializes_the_bound_request_body(self):
        from weex_mcp.trade_execution import TradeExecution

        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            return json.dumps(
                [{"orderId": "1", "success": True}]
            ).encode()

        adapter, provider = self._adapter(transport)
        result = adapter.confirm_mutation(
            execution=TradeExecution(
                action="batch_cancel",
                market="futures",
                trading_mode="live",
                summary={
                    "action": "batch_cancel",
                    "market": "futures",
                    "trading_mode": "live",
                    "endpoint": "/capi/v3/batchOrders",
                    "request_body": {"orderIdList": ["1"]},
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            credential=self._resolved(provider, self._context()),
            credential_argument=credential_argument(),
            context=self._context(),
        )

        self.assertTrue(result["success"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["method"], "DELETE")
        self.assertEqual(json.loads(calls[0]["data"]), {"orderIdList": ["1"]})

    def test_spot_batch_cancel_accepts_client_id_only_items_with_exact_coverage(self):
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                {
                    "orderList": [
                        {"origClientOrderId": "client-b", "status": "CANCELED"},
                        {"origClientOrderId": "client-a", "status": "CANCELED"},
                    ]
                }
            ).encode()
        )
        result = adapter.confirm_mutation(
            execution=TradeExecution(
                action="batch_cancel",
                market="spot",
                trading_mode="live",
                summary={
                    "action": "batch_cancel",
                    "market": "spot",
                    "trading_mode": "live",
                    "endpoint": "/api/v3/order/batch",
                    "request_body": {"origClientOrderIds": ["client-a", "client-b"]},
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            credential=self._resolved(provider, self._context()),
            credential_argument=credential_argument(),
            context=self._context(),
        )

        self.assertTrue(result["success"])
        self.assertTrue(result["all_succeeded"])
        self.assertEqual(
            [item["client_order_id"] for item in result["items"]],
            ["client-a", "client-b"],
        )
        self.assertTrue(all("order_id" not in item for item in result["items"]))
        self.assertEqual(result["_outcome"]["class"], "accepted")
        self.assertEqual(
            [item["class"] for item in result["_outcome"]["items"]],
            ["accepted", "accepted"],
        )

    def test_spot_batch_cancel_client_only_success_preserves_partial_outcomes(self):
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                {
                    "orderList": [
                        {"origClientOrderId": "client-a", "status": "CANCELED"},
                        {
                            "origClientOrderId": "client-b",
                            "status": "REJECTED",
                            "errorCode": "E",
                            "errorMsg": "rejected",
                        },
                    ]
                }
            ).encode()
        )
        result = adapter.confirm_mutation(
            execution=TradeExecution(
                action="batch_cancel",
                market="spot",
                trading_mode="live",
                summary={
                    "action": "batch_cancel",
                    "market": "spot",
                    "trading_mode": "live",
                    "endpoint": "/api/v3/order/batch",
                    "request_body": {"origClientOrderIds": ["client-a", "client-b"]},
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            credential=self._resolved(provider, self._context()),
            credential_argument=credential_argument(),
            context=self._context(),
        )

        self.assertFalse(result["all_succeeded"])
        self.assertEqual(result["succeeded_count"], 1)
        self.assertEqual(result["failed_count"], 1)
        self.assertEqual(result["_outcome"]["class"], "partial")
        self.assertEqual(
            [item["class"] for item in result["_outcome"]["items"]],
            ["accepted", "definitive_rejection"],
        )

    def test_spot_batch_cancel_client_items_still_require_exact_request_coverage(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        cases = [
            (
                {"origClientOrderIds": ["client-a"]},
                {"orderList": [{"status": "CANCELED"}]},
            ),
            (
                {"origClientOrderIds": ["client-a"]},
                {
                    "orderList": [
                        {"origClientOrderId": "different-client", "status": "CANCELED"}
                    ]
                },
            ),
            (
                {"origClientOrderIds": ["client-a"]},
                {
                    "orderList": [
                        {"origClientOrderId": "client-a", "status": "NEW"}
                    ]
                },
            ),
            (
                {"origClientOrderIds": ["client-a", "client-b"]},
                {
                    "orderList": [
                        {"origClientOrderId": "client-a", "status": "CANCELED"},
                        {"origClientOrderId": "client-a", "status": "CANCELED"},
                    ]
                },
            ),
            (
                {"origClientOrderIds": ["client-a", "client-b"]},
                {
                    "orderList": [
                        {"origClientOrderId": "client-a", "status": "CANCELED"}
                    ]
                },
            ),
            (
                {"orderIds": ["1"]},
                {
                    "orderList": [
                        {"origClientOrderId": "client-a", "status": "CANCELED"}
                    ]
                },
            ),
        ]

        for request_body, response in cases:
            with self.subTest(request_body=request_body, response=response):
                adapter, provider = self._adapter(
                    lambda prepared, timeout, response=response: json.dumps(response).encode()
                )
                with self.assertRaises(TradeMutationError) as raised:
                    adapter.confirm_mutation(
                        execution=TradeExecution(
                            action="batch_cancel",
                            market="spot",
                            trading_mode="live",
                            summary={
                                "action": "batch_cancel",
                                "market": "spot",
                                "trading_mode": "live",
                                "endpoint": "/api/v3/order/batch",
                                "request_body": request_body,
                            },
                            risk={"status": "review_required"},
                            risk_signature="risk",
                        ),
                        credential=self._resolved(provider, self._context()),
                        credential_argument=credential_argument(),
                        context=self._context(),
                    )

                self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_futures_single_cancel_distinguishes_submission_pending_and_canceled(self):
        from weex_mcp.trade_execution import TradeExecution

        for payload, status in (
            ({"success": True}, "cancel_submitted"),
            ({"success": False, "errorCode": "SUCCESS_ORDER_CANCELING"}, "cancel_pending"),
            ({"success": False, "errorCode": "SUCCESS_ORDER_CANCELED"}, "canceled"),
        ):
            for action, endpoint in (("cancel_order", "/capi/v3/order"), ("conditional_cancel", "/capi/v3/algoOrder")):
                with self.subTest(action=action, status=status):
                    response = json.dumps({"code": 0, "data": {"orderId": "42", **payload}}).encode()
                    adapter, provider = self._adapter(lambda _request, _timeout, data=response: data)
                    execution = TradeExecution(
                        action=action, market="futures", trading_mode="live",
                        summary={"action": action, "endpoint": endpoint, "request_query": {"orderId": "42"}},
                        risk={"status": "review_required"}, risk_signature="risk",
                    )
                    confirm = adapter.confirm_cancel_order if action == "cancel_order" else adapter.confirm_mutation
                    result = confirm(
                        execution=execution, credential=self._resolved(provider, self._context()),
                        credential_argument=credential_argument(), context=self._context(),
                    )
                    self.assertEqual(result["status"], status)
                    self.assertEqual(result["_outcome"]["class"], "accepted")

    def test_batch_cancel_true_rejection_is_failure_but_spot_canceling_is_not(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        for market, endpoint, wire, expects_rejection in (
            ("futures", "/capi/v3/batchOrders", [
                {"orderId": "41", "success": False, "errorCode": "FAILED_ORDER_NOT_FOUND"},
                {"orderId": "42", "success": False, "errorCode": "FAILED_ORDER_FILLED"},
            ], True),
            ("spot", "/api/v3/order/batch", {"orderList": [
                {"orderId": "41", "status": "FAILED", "errorMsg": "SUCCESS_ORDER_CANCELING"},
                {"orderId": "42", "status": "FAILED", "errorMsg": "SUCCESS_ORDER_CANCELED"},
            ]}, False),
        ):
            with self.subTest(market=market):
                response = json.dumps(wire).encode()
                adapter, provider = self._adapter(lambda _request, _timeout, data=response: data)
                execution = TradeExecution(
                    action="batch_cancel", market=market, trading_mode="live",
                    summary={
                        "action": "batch_cancel", "endpoint": endpoint,
                        "request_body": {"orderIdList" if market == "futures" else "orderIds": [41, 42]},
                    },
                    risk={"status": "review_required"}, risk_signature="risk",
                )
                auth = {
                    "credential": self._resolved(provider, self._context()),
                    "credential_argument": credential_argument(), "context": self._context(),
                }
                if expects_rejection:
                    with self.assertRaises(TradeMutationError) as raised:
                        adapter.confirm_mutation(execution=execution, **auth)
                    outcome = raised.exception.outcome(action="batch_cancel")
                    self.assertEqual(outcome["class"], "definitive_rejection")
                    self.assertEqual([item["operation_reference"] for item in outcome["items"]], ["41", "42"])
                else:
                    result = adapter.confirm_mutation(execution=execution, **auth)
                    self.assertEqual([item["status"] for item in result["items"]], ["cancel_pending", "canceled"])
                    self.assertEqual(result["_outcome"]["class"], "accepted")

    def test_spot_scope_cancel_accepts_the_observed_order_id_response(self):
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                [{"orderId": "1", "status": "CANCELED"}]
            ).encode()
        )
        result = adapter.confirm_mutation(
            execution=TradeExecution(
                action="cancel_scope",
                market="spot",
                trading_mode="live",
                summary={
                    "action": "cancel_scope",
                    "market": "spot",
                    "trading_mode": "live",
                    "endpoint": "/api/v3/openOrders",
                    "request_query": {"symbol": "BTCUSDT"},
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            credential=self._resolved(provider, self._context()),
            credential_argument=credential_argument(),
            context=self._context(),
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["items"], [{"ok": True, "order_id": "1", "status": "canceled"}])

    def test_spot_scope_cancel_preserves_rejected_and_unknown_item_states(self):
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                [
                    {"orderId": "1", "status": "CANCELED"},
                    {"orderId": "2", "status": "FAILED_ORDER_FILLED"},
                    {"orderId": "3", "status": "UNKNOWN_ORDER_CANCEL_RESULT"},
                ]
            ).encode()
        )
        result = adapter.confirm_mutation(
            execution=TradeExecution(
                action="cancel_scope",
                market="spot",
                trading_mode="live",
                summary={
                    "action": "cancel_scope",
                    "market": "spot",
                    "trading_mode": "live",
                    "endpoint": "/api/v3/openOrders",
                    "request_query": {"symbol": "BTCUSDT"},
                },
                risk={"status": "review_required"},
                risk_signature="risk",
            ),
            credential=self._resolved(provider, self._context()),
            credential_argument=credential_argument(),
            context=self._context(),
        )

        self.assertEqual(result["items"][0], {"ok": True, "order_id": "1", "status": "canceled"})
        self.assertEqual(
            result["items"][1],
            {
                "ok": False,
                "error": {
                    "code": "FAILED_ORDER_FILLED",
                    "message": "WEEX rejected the mutation item.",
                },
                "order_id": "2",
            },
        )
        self.assertEqual(
            result["items"][2],
            {"ok": None, "order_id": "3", "raw_status": "UNKNOWN"},
        )
        self.assertEqual(result["unknown_count"], 1)
        self.assertEqual(result["_outcome"]["class"], "unknown")

    def test_spot_scope_cancel_does_not_inherit_batch_client_id_relaxation(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                [{"origClientOrderId": "client-a", "status": "CANCELED"}]
            ).encode()
        )

        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=TradeExecution(
                    action="cancel_scope",
                    market="spot",
                    trading_mode="live",
                    summary={
                        "action": "cancel_scope",
                        "market": "spot",
                        "trading_mode": "live",
                        "endpoint": "/api/v3/openOrders",
                        "request_query": {"symbol": "BTCUSDT"},
                    },
                    risk={"status": "review_required"},
                    risk_signature="risk",
                ),
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )

        self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_futures_batch_cancel_accepts_bound_client_only_success(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        response = [
            {"orderId": None, "origClientOrderId": "234", "success": True},
            {"orderId": None, "origClientOrderId": "client-a", "success": True},
        ]
        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(response).encode()
        )
        execution = TradeExecution(
            action="batch_cancel",
            market="futures",
            trading_mode="live",
            summary={
                "action": "batch_cancel",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/batchOrders",
                "request_body": {"origClientOrderIdList": ["client-a", "234"]},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )
        common = {
            "credential": self._resolved(provider, self._context()),
            "credential_argument": credential_argument(),
            "context": self._context(),
        }

        result = adapter.confirm_mutation(execution=execution, **common)
        self.assertEqual(result["_outcome"]["class"], "accepted")
        self.assertEqual(
            result["items"], [
                {"ok": True, "client_order_id": "client-a", "status": "cancel_submitted"},
                {"ok": True, "client_order_id": "234", "status": "cancel_submitted"},
            ],
        )
        for invalid_identity in ("client-a", 234, " 234 "):
            with self.subTest(invalid_identity=invalid_identity):
                response[0]["origClientOrderId"] = invalid_identity
                with self.assertRaises(TradeMutationError) as raised:
                    adapter.confirm_mutation(execution=execution, **common)
                self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_futures_cancel_lists_preserve_an_explicit_unknown_item(self):
        from weex_mcp.trade_execution import TradeExecution

        for arguments, action in (
            ({"order_ids": ["1", "2", "3", "4"]}, "batch_cancel"),
            ({"order_kind": "normal", "scope": "symbol", "symbol": "BTCUSDT"}, "cancel_scope"),
        ):
            with self.subTest(action=action):
                adapter, provider = self._adapter(
                    lambda prepared, timeout: json.dumps([
                        {"orderId": "1", "success": True},
                        {"orderId": "2", "success": False, "errorCode": "UNKNOWN_ORDER_CANCEL_RESULT"},
                        {"orderId": "3", "success": False, "errorCode": "FAILED_ORDER_FILLED"},
                        {"orderId": "4", "success": False, "errorCode": "FAILED_ORDER_UNKNOWN_STATUS"},
                    ]).encode()
                )
                common = {
                    "credential": self._resolved(provider, self._context()),
                    "credential_argument": credential_argument(),
                    "context": self._context(),
                }
                preview = adapter.preview_mutation(
                    action=action,
                    arguments={"market": "futures", "trading_mode": "live", **arguments},
                    **common,
                )
                result = adapter.confirm_mutation(
                    execution=TradeExecution(
                        action=action, market="futures", trading_mode="live",
                        summary=preview["summary"], risk=preview["risk"], risk_signature=preview["risk_signature"],
                    ),
                    **common,
                )
                outcome = result["_outcome"]
                self.assertEqual(outcome["class"], "unknown")
                self.assertEqual(
                    [(item["operation_reference"], item["class"]) for item in outcome["items"]],
                    [("1", "accepted"), ("2", "unknown"), ("3", "definitive_rejection"), ("4", "unknown")],
                )
                self.assertEqual(outcome["items"][1]["error_code"], "UNKNOWN")

    def test_cancel_scope_accepts_a_verified_empty_result_as_noop(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        for market, order_kind in (("spot", "normal"), ("futures", "normal"), ("futures", "conditional")):
            with self.subTest(market=market, order_kind=order_kind):
                replies = iter((b"[]", b'{"data":null}'))
                adapter, provider = self._adapter(lambda prepared, timeout, responses=replies: next(responses))
                common = {
                    "credential": self._resolved(provider, self._context()),
                    "credential_argument": credential_argument(),
                    "context": self._context(),
                }
                preview = adapter.preview_mutation(
                    action="cancel_scope",
                    arguments={
                        "market": market, "trading_mode": "live",
                        "scope": "symbol", "symbol": "BTCUSDT", "order_kind": order_kind,
                    },
                    **common,
                )
                execution = TradeExecution(
                    action="cancel_scope", market=market, trading_mode="live",
                    summary=preview["summary"], risk=preview["risk"], risk_signature=preview["risk_signature"],
                )
                result = adapter.confirm_mutation(execution=execution, **common)
                self.assertEqual(result["_outcome"]["class"], "accepted")
                self.assertEqual(result["status"], "accepted_noop")
                self.assertEqual(result["items"], [])
                with self.assertRaises(TradeMutationError) as malformed:
                    adapter.confirm_mutation(execution=execution, **common)
                self.assertEqual(malformed.exception.outcome_class, "unknown")

    def test_batch_cancel_rejects_aliases_of_the_same_numeric_order(self):
        adapter, provider = self._adapter(lambda prepared, timeout: self.fail("preview sent a request"))
        with self.assertRaisesRegex(ValueError, "must be unique"):
            adapter.preview_mutation(
                action="batch_cancel",
                arguments={"market": "futures", "trading_mode": "live", "order_ids": ["1", "001"]},
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )

    def test_unknown_action_endpoint_and_demo_fail_before_write(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        calls = []
        adapter, provider = self._adapter(
            lambda prepared, timeout: calls.append(prepared) or b"{}"
        )
        common = {
            "credential": self._resolved(provider, self._context()),
            "credential_argument": credential_argument(),
            "context": self._context(),
        }

        with self.assertRaises(ValueError):
            adapter.preview_mutation(
                action="raw_endpoint",
                arguments={"market": "futures", "trading_mode": "live"},
                **common,
            )
        with self.assertRaises(ValueError):
            adapter.preview_mutation(
                action="batch_cancel",
                arguments={"market": "futures", "trading_mode": "demo", "order_ids": ["1"]},
                **common,
            )
        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=TradeExecution(
                    action="batch_cancel",
                    market="futures",
                    trading_mode="live",
                    summary={
                        "action": "batch_cancel",
                        "market": "futures",
                        "trading_mode": "live",
                        "endpoint": "/arbitrary",
                        "request_body": {"orderIdList": ["1"]},
                    },
                    risk={"status": "review_required"},
                    risk_signature="risk",
                ),
                **common,
            )
        self.assertEqual(raised.exception.outcome_class, "not_sent")
        self.assertIs(raised.exception.write_attempted, False)
        self.assertEqual(calls, [])

    def test_conditional_cancel_rejects_a_mismatched_returned_order_id(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps({"success": True, "orderId": "2"}).encode()
        )
        execution = TradeExecution(
            action="conditional_cancel",
            market="futures",
            trading_mode="live",
            summary={
                "action": "conditional_cancel",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/algoOrder",
                "request_query": {"orderId": "1"},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=execution,
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )
        self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_close_position_rejects_a_mismatched_returned_position_id(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                [{"positionId": "8", "success": True, "successOrderId": "9"}]
            ).encode()
        )
        execution = TradeExecution(
            action="close_positions",
            market="futures",
            trading_mode="live",
            summary={
                "action": "close_positions",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/closePositions",
                "request_body": {"positionId": "7"},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=execution,
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )
        self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_position_margin_success_requires_position_readback(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        def transport(prepared, timeout):
            if prepared["method"] == "GET":
                return json.dumps(
                    [{
                        "id": "7",
                        "symbol": "BTCUSDT",
                        "marginType": "ISOLATED",
                        "size": "0.1",
                        "isolatedMargin": "10",
                    }]
                ).encode()
            return json.dumps({"code": "0", "msg": "success"}).encode()

        adapter, provider = self._adapter(transport)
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

        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=execution,
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )
        self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_auto_append_margin_success_requires_configuration_readback(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        def transport(prepared, timeout):
            if prepared["method"] == "GET":
                return json.dumps(
                    [{
                        "id": "7",
                        "symbol": "BTCUSDT",
                        "marginType": "ISOLATED",
                        "size": "0.1",
                        "isAutoAppendIsolatedMargin": False,
                    }]
                ).encode()
            return json.dumps({"code": "0", "msg": "success"}).encode()

        adapter, provider = self._adapter(transport)
        execution = TradeExecution(
            action="auto_append_margin",
            market="futures",
            trading_mode="live",
            summary={
                "action": "auto_append_margin",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/account/modifyAutoAppendMargin",
                "request_body": {"positionId": "7", "autoAppendMargin": True},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=execution,
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )
        self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_position_margin_accepts_staging_200_and_confirms_readback(self):
        from weex_mcp.trade_execution import TradeExecution

        get_count = 0

        def transport(prepared, timeout):
            nonlocal get_count
            if prepared["method"] == "GET":
                get_count += 1
                margin = "10" if get_count == 1 else "11"
                return json.dumps(
                    [{
                        "id": "7",
                        "symbol": "BTCUSDT",
                        "marginType": "ISOLATED",
                        "size": "0.1",
                        "isolatedMargin": margin,
                    }]
                ).encode()
            return json.dumps({"code": "200", "msg": "success"}).encode()

        adapter, provider = self._adapter(transport)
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

        result = adapter.confirm_mutation(
            execution=execution,
            credential=self._resolved(provider, self._context()),
            credential_argument=credential_argument(),
            context=self._context(),
        )

        self.assertTrue(result["success"])
        self.assertEqual(result["verification"]["isolated_margin_after"], "11")

    def test_auto_append_margin_accepts_staging_200_and_confirms_readback(self):
        from weex_mcp.trade_execution import TradeExecution

        get_count = 0

        def transport(prepared, timeout):
            nonlocal get_count
            if prepared["method"] == "GET":
                get_count += 1
                return json.dumps(
                    [{
                        "id": "7",
                        "symbol": "BTCUSDT",
                        "marginType": "ISOLATED",
                        "size": "0.1",
                        "isAutoAppendIsolatedMargin": get_count > 1,
                    }]
                ).encode()
            return json.dumps({"code": "200", "msg": "success"}).encode()

        adapter, provider = self._adapter(transport)
        execution = TradeExecution(
            action="auto_append_margin",
            market="futures",
            trading_mode="live",
            summary={
                "action": "auto_append_margin",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/account/modifyAutoAppendMargin",
                "request_body": {"positionId": "7", "autoAppendMargin": True},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        result = adapter.confirm_mutation(
            execution=execution,
            credential=self._resolved(provider, self._context()),
            credential_argument=credential_argument(),
            context=self._context(),
        )

        self.assertTrue(result["success"])
        self.assertTrue(result["verification"]["auto_append_margin_after"])

    def test_closed_position_cannot_be_adjusted(self):
        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                [{
                    "id": "7",
                    "symbol": "BTCUSDT",
                    "marginType": "ISOLATED",
                    "size": "0",
                    "isolatedMargin": "10",
                }]
            ).encode()
        )

        with self.assertRaises(ValueError):
            adapter.preview_mutation(
                action="position_margin",
                arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "isolated_position_id": "7",
                    "amount": "1",
                    "adjustment": "increase",
                },
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )

    def test_position_without_recognized_size_cannot_be_adjusted(self):
        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                [{
                    "id": "7",
                    "symbol": "BTCUSDT",
                    "marginType": "ISOLATED",
                    "isolatedMargin": "10",
                    "isAutoAppendIsolatedMargin": False,
                }]
            ).encode()
        )

        with self.assertRaises(ValueError):
            adapter.preview_mutation(
                action="auto_append_margin",
                arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "position_id": "7",
                    "enabled": True,
                },
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )

    def test_close_order_bindings_reject_inactive_attached_tp_sl(self):
        from weex_mcp.adapters.trade_rest import build_trade_request_binding

        base = {"market": "futures", "trading_mode": "live"}
        order = {
            "symbol": "BTCUSDT", "side": "SELL", "position_side": "LONG", "quantity": "0.001",
        }
        regular = {**order, "order_type": "MARKET", "client_order_id": "close-1", "tp_trigger_price": "50000"}
        conditional = {
            **order, "client_algo_id": "algo-1", "conditional_type": "STOP_MARKET", "trigger_price": "48000",
            "preset_stop_loss_price": "45000",
        }
        for action, arguments in (
            ("order", base | regular),
            ("batch_order", base | {"orders": [regular]}),
            ("conditional_order", base | conditional),
        ):
            with self.subTest(action=action), self.assertRaisesRegex(ValueError, "opening"):
                build_trade_request_binding(action, arguments)
        opening = build_trade_request_binding("order", base | regular | {"side": "BUY"})
        self.assertEqual(opening["body"]["tpTriggerPrice"], "50000")

    def test_conditional_binding_rejects_unpaired_working_type(self):
        from weex_mcp.adapters.trade_rest import build_trade_request_binding

        opening = {
            "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY",
            "position_side": "LONG", "quantity": "0.001", "client_algo_id": "algo-1",
            "conditional_type": "STOP_MARKET", "trigger_price": "48000",
        }
        for source, paired, wire in (
            ("tp_working_type", "preset_take_profit_price", "TpWorkingType"),
            ("sl_working_type", "preset_stop_loss_price", "SlWorkingType"),
        ):
            with self.subTest(source=source):
                with self.assertRaisesRegex(ValueError, f"{source} requires {paired}"):
                    build_trade_request_binding("conditional_order", opening | {source: "MARK_PRICE"})
                result = build_trade_request_binding(
                    "conditional_order", opening | {source: "MARK_PRICE", paired: "49000"},
                )
                self.assertEqual(result["body"][wire], "MARK_PRICE")

    def test_modify_tp_sl_preview_and_post_bind_the_effective_v3_defaults(self):
        from weex_mcp.service import build_default_service

        calls = []

        def transport(prepared, _timeout):
            calls.append(prepared)
            return b'{"success":true}'

        adapter, _provider = self._adapter(transport)
        service = build_default_service(trade_enabled=True, trade_adapter=adapter)
        common = {
            "market": "futures", "trading_mode": "live", "operation": "modify",
            "order_id": "246", "trigger_price": "320", "credential": credential_argument(),
        }

        def call(tool, arguments):
            return service.handle_jsonrpc({
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            })["result"]["structuredContent"]

        for overrides, execute_price, trigger_type in (
            ({}, "0", "CONTRACT_PRICE"),
            ({"execute_price": "319", "trigger_price_type": "MARK_PRICE"}, "319", "MARK_PRICE"),
        ):
            with self.subTest(overrides=overrides):
                calls.clear()
                arguments = common | overrides
                expected = {
                    "orderId": "246", "triggerPrice": "320",
                    "executePrice": execute_price, "triggerPriceType": trigger_type,
                }
                preview = call("trade_preview_tp_sl", arguments)
                self.assertTrue(preview["ok"], preview.get("error"))
                self.assertEqual(calls, [])
                self.assertEqual(preview["summary"]["request_body"], expected)
                confirmed = call("trade_confirm_tp_sl", arguments | {
                    "preview_id": preview["preview_id"], "confirmation": {"accepted": True},
                })
                self.assertTrue(confirmed["ok"], confirmed.get("error"))
                self.assertEqual([(row["method"], row["body"]) for row in calls], [("POST", expected)])

    def test_tp_sl_explicit_single_rejection_without_an_order_id_is_definitive(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(lambda _request, _timeout: b'[{"success":false,"orderId":0}]')
        execution = TradeExecution(
            action="tp_sl", market="futures", trading_mode="live",
            summary={"action": "tp_sl", "endpoint": "/capi/v3/placeTpSlOrder", "request_body": {"clientAlgoId": "stop-1"}},
            risk={"status": "review_required"}, risk_signature="risk",
        )
        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=execution, credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(), context=self._context(),
            )
        self.assertEqual(raised.exception.outcome_class, "definitive_rejection")
        self.assertEqual(raised.exception.outcome(action="tp_sl").get("client_order_id"), "stop-1")

    def test_tp_sl_place_requires_exactly_one_determinate_result(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(
            lambda prepared, timeout: json.dumps(
                [
                    {"success": True, "orderId": "1"},
                    {"success": True, "orderId": "2"},
                ]
            ).encode()
        )
        execution = TradeExecution(
            action="tp_sl",
            market="futures",
            trading_mode="live",
            summary={
                "action": "tp_sl",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/placeTpSlOrder",
                "request_body": {"clientAlgoId": "tp-1"},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=execution,
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )
        self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_tp_sl_does_not_accept_success_with_default_zero_order_id(self):
        from weex_mcp.adapters.trade_guard import TradeMutationError
        from weex_mcp.trade_execution import TradeExecution

        adapter, provider = self._adapter(lambda _request, _timeout: b'[{"success":true,"orderId":0}]')
        execution = TradeExecution(
            action="tp_sl", market="futures", trading_mode="live",
            summary={"action": "tp_sl", "endpoint": "/capi/v3/placeTpSlOrder", "request_body": {"clientAlgoId": "stop-1"}},
            risk={"status": "review_required"}, risk_signature="risk",
        )
        with self.assertRaises(TradeMutationError) as raised:
            adapter.confirm_mutation(
                execution=execution, credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(), context=self._context(),
            )
        self.assertEqual(raised.exception.outcome_class, "unknown")

    def test_full_position_tp_sl_rejects_positive_execute_price_before_transport(self):
        adapter, provider = self._adapter(
            lambda prepared, timeout: self.fail("transport must not run")
        )

        with self.assertRaises(ValueError):
            adapter.preview_mutation(
                action="tp_sl",
                arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "operation": "place",
                    "symbol": "BTCUSDT",
                    "client_algo_id": "tp-full-1",
                    "plan_type": "TAKE_PROFIT",
                    "trigger_price": "100",
                    "execute_price": "99",
                    "position_side": "LONG",
                    "acknowledge_full_position": True,
                },
                credential=self._resolved(provider, self._context()),
                credential_argument=credential_argument(),
                context=self._context(),
            )

    def test_full_position_tp_sl_accepts_numeric_zero_spellings(self):
        adapter, provider = self._adapter(
            lambda prepared, timeout: self.fail("transport must not run")
        )
        for index, zero in enumerate(("0", "0.0", "+0", "0e0")):
            with self.subTest(zero=zero):
                preview = adapter.preview_mutation(
                    action="tp_sl",
                    arguments={
                        "market": "futures",
                        "trading_mode": "live",
                        "operation": "place",
                        "symbol": "BTCUSDT",
                        "client_algo_id": f"tp-full-{index}",
                        "plan_type": "TAKE_PROFIT",
                        "trigger_price": "100",
                        "execute_price": zero,
                        "quantity": zero,
                        "position_side": "LONG",
                        "acknowledge_full_position": True,
                    },
                    credential=self._resolved(provider, self._context()),
                    credential_argument=credential_argument(),
                    context=self._context(),
                )
                self.assertEqual(preview["summary"]["request_body"]["quantity"], zero)


if __name__ == "__main__":
    unittest.main()
