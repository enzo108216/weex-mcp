from __future__ import annotations

import unittest


class DirectOutputContractTests(unittest.TestCase):
    def test_missing_adapter_success_evidence_is_unknown(self) -> None:
        from weex_mcp.tools.trade import _validated_direct_adapter_outcome
        from weex_mcp.trade_execution import TradeExecution

        execution = TradeExecution(
            action="order",
            market="spot",
            trading_mode="live",
            summary={"action": "order", "request_body": {}},
            risk={"status": "review_required"},
            risk_signature="risk",
        )
        for result in ({}, {"success": False}, {"_outcome": {"class": "accepted"}}):
            with self.subTest(result=result):
                outcome = _validated_direct_adapter_outcome(
                    action="order",
                    execution=execution,
                    result=result,
                )
                self.assertEqual(outcome["class"], "unknown")
        accepted = _validated_direct_adapter_outcome(
            action="order",
            execution=execution,
            result={"success": True},
        )
        self.assertEqual(accepted["class"], "accepted")

    def test_static_manifest_is_stable_while_runtime_readiness_changes(self) -> None:
        from weex_mcp import __version__
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        class ConfiguredAdapter:
            pass

        class ConfiguredConsumer:
            pass

        settings = Settings(trade_enabled=True)
        unavailable = build_default_service(
            settings=settings,
            trade_adapter=ConfiguredAdapter(),
        )
        available = build_default_service(
            settings=settings,
            trade_adapter=ConfiguredAdapter(),
            grant_consumer=ConfiguredConsumer(),
        )

        def discover(service):
            response = service.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": "discover",
                    "method": "server/discover",
                    "params": {},
                }
            )
            return response["result"]["_meta"]["com.weex/mcp"]

        first = discover(unavailable)
        second = discover(available)
        self.assertEqual(first["boundaryStaticManifest"], second["boundaryStaticManifest"])
        manifest = first["boundaryStaticManifest"]
        self.assertEqual(manifest["status"], "CANDIDATE_NEEDS_RELEASE_OWNER")
        self.assertEqual(
            manifest["versions"],
            {
                "package": "0.3.20",
                "tool_contract": "2",
                "manifest": "2",
                "output": "1",
                "prepare": "1",
                "request_description": "2",
                "transport_meta": "1",
                "grant": "2",
            },
        )
        self.assertEqual(manifest["package_version"], __version__)
        self.assertEqual(manifest["versions"]["package"], __version__)
        self.assertEqual(
            manifest["boundary_contract_digest"],
            "sha256:50ab356f9111213320c8f0dd140c2a494bc0611d88c39dff390bdec8d61e8c58",
        )
        self.assertEqual(manifest["grant_consumer_version"], 2)
        self.assertRegex(manifest["manifest_digest"], r"^sha256:[0-9a-f]{64}$")
        self.assertNotIn("runtimeAvailability", manifest)
        self.assertFalse(first["runtimeAvailability"]["mutation_ready"])
        self.assertTrue(second["runtimeAvailability"]["mutation_ready"])

    def test_transport_meta_is_top_level_and_not_business_content(self) -> None:
        from jsonschema import Draft202012Validator
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.trade_guard import FailClosedTradeAdapter
        from weex_mcp.service import build_default_service

        service = build_default_service(
            trade_enabled=True,
            trade_adapter=FailClosedTradeAdapter(),
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "transport-meta",
                "method": "tools/call",
                "params": {
                    "name": "trade_place_order",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "symbol": "BTCUSDT",
                        "side": "BUY",
                        "order_type": "MARKET",
                        "quantity": "1",
                        "client_order_id": "meta-1",
                    },
                },
            },
            context=authenticated_context(
                request_id="trusted-request-id",
                execution_grant=None,
            ),
        )
        result = response["result"]
        meta = result["_meta"]["com.weex/transport"]
        Draft202012Validator(
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["version", "request_id", "attempt_count"],
                "properties": {
                    "version": {"const": 1},
                    "request_id": {"type": "string", "minLength": 1},
                    "attempt_count": {"type": "integer", "minimum": 1},
                    "http_status": {"type": "integer", "minimum": 100, "maximum": 599},
                    "upstream_request_id": {"type": "string", "minLength": 1},
                    "rate_limit": {"type": "object"},
                },
            }
        ).validate(meta)
        self.assertEqual(meta["request_id"], "trusted-request-id")
        self.assertNotIn("_meta", result["structuredContent"])
        self.assertNotIn("com.weex/transport", result["content"][0]["text"])

    def test_read_output_removes_raw_and_moves_transport_fields_to_meta(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service

        class AccountAdapter:
            def get_balance(self, **_kwargs):
                return {
                    "market": "spot",
                    "balances": [{"asset": "USDT", "balance": "1"}],
                    "http_status": 206,
                    "rate_limit": {
                        "used": {"1M": 7},
                        "remaining": {"1M": 93},
                    },
                    "raw": {"secretly_wide": "payload"},
                }

        response = build_default_service(
            account_adapter=AccountAdapter(),
        ).handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "read-meta",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {"market": "spot", "trading_mode": "live"},
                },
            },
            context=authenticated_context(request_id="read-request"),
        )
        result = response["result"]
        data = result["structuredContent"]["data"]
        self.assertNotIn("raw", data)
        self.assertNotIn("http_status", data)
        self.assertNotIn("rate_limit", data)
        meta = result["_meta"]["com.weex/transport"]
        self.assertEqual(meta["http_status"], 206)
        self.assertEqual(meta["rate_limit"]["used"]["1M"], 7)

    def test_six_outcome_classes_match_the_published_schema(self) -> None:
        from jsonschema import Draft202012Validator

        from weex_mcp.response import direct_tool_response
        from weex_mcp.tool_registry import build_default_registry

        arguments = {
            "market": "spot",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "side": "BUY",
            "order_type": "MARKET",
            "quantity": "1",
            "client_order_id": "client-1",
        }
        reconciliation = {
            "strategy": "query_exact_identity",
            "read_tool": "account_get_orders",
            "arguments": {
                "market": "spot",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "client_order_id": "client-1",
            },
            "expected": {
                "symbol": "BTCUSDT",
                "client_order_id": "client-1",
            },
            "identity": {"client_order_id": "client-1"},
            "completeness": "deterministic",
        }
        outcomes = {
            "invocation_rejected": (False, "unchanged"),
            "not_sent": (False, "not_sent_terminal"),
            "definitive_rejection": (True, "definitive_rejection"),
            "accepted": (True, "accepted"),
            "unknown": (True, "review_required"),
            "partial": (True, "review_required"),
        }
        schema = build_default_registry().get_tool("trade_place_order").output_schema
        validator = Draft202012Validator(schema)

        for outcome_class, (write_attempted, disposition) in outcomes.items():
            with self.subTest(outcome_class=outcome_class):
                payload = direct_tool_response(
                    tool_name="trade_place_order",
                    arguments=arguments,
                    outcome={
                        "class": outcome_class,
                        "write_attempted": write_attempted,
                        "grant_disposition": disposition,
                    },
                    reconciliation_template=reconciliation,
                    adapter_result=None,
                    adapter_outcome=None,
                )
                validator.validate(payload)

    def test_partial_batch_projection_keeps_per_item_outcomes_and_counts(self) -> None:
        from jsonschema import Draft202012Validator

        from weex_mcp.response import direct_tool_response
        from weex_mcp.tool_registry import build_default_registry

        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "orders": [
                {
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "position_side": "LONG",
                    "order_type": "MARKET",
                    "quantity": "1",
                    "client_order_id": "batch-1",
                },
                {
                    "symbol": "ETHUSDT",
                    "side": "SELL",
                    "position_side": "SHORT",
                    "order_type": "MARKET",
                    "quantity": "1",
                    "client_order_id": "batch-2",
                },
            ],
        }
        reconciliation = {
            "strategy": "per_item",
            "completeness": "partial",
            "items": [
                {
                    "index": index,
                    "identity": {"client_order_id": client_order_id},
                    "reconciliation": {
                        "strategy": "query_exact_identity",
                        "read_tool": "account_get_orders",
                        "arguments": {
                            "market": "futures",
                            "trading_mode": "live",
                            "symbol": symbol,
                            "client_order_id": client_order_id,
                        },
                        "expected": {
                            "symbol": symbol,
                            "client_order_id": client_order_id,
                        },
                        "identity": {"client_order_id": client_order_id},
                        "completeness": "deterministic",
                    },
                }
                for index, (symbol, client_order_id) in enumerate(
                    (("BTCUSDT", "batch-1"), ("ETHUSDT", "batch-2"))
                )
            ],
        }
        payload = direct_tool_response(
            tool_name="trade_place_batch_orders",
            arguments=arguments,
            outcome={
                "class": "partial",
                "write_attempted": True,
                "grant_disposition": "review_required",
            },
            reconciliation_template=reconciliation,
            adapter_result=None,
            adapter_outcome={
                "class": "partial",
                "write_attempted": True,
                "action": "batch_order",
                "items": [
                    {
                        "class": "accepted",
                        "write_attempted": True,
                        "action": "batch_order",
                        "client_order_id": "batch-1",
                    },
                    {
                        "class": "definitive_rejection",
                        "write_attempted": True,
                        "action": "batch_order",
                        "client_order_id": "batch-2",
                    },
                ],
            },
        )

        schema = build_default_registry().get_tool(
            "trade_place_batch_orders"
        ).output_schema
        Draft202012Validator(schema).validate(payload)
        self.assertEqual(
            payload["result"]["counts"],
            {"accepted": 1, "rejected": 1, "unknown": 0},
        )

    def test_partial_scope_projection_keeps_per_item_review_evidence(self) -> None:
        from jsonschema import Draft202012Validator

        from weex_mcp.response import direct_tool_response
        from weex_mcp.tool_registry import build_default_registry

        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "order_kind": "normal",
            "scope": "symbol",
            "symbol": "BTCUSDT",
        }
        reconciliation = {
            "strategy": "manual_review",
            "reason": "dynamic_execution_set",
            "selector": {
                "market": "futures",
                "scope": "symbol",
                "order_kind": "normal",
                "symbol": "BTCUSDT",
            },
            "identity": {
                "scope": "symbol",
                "order_kind": "normal",
            },
            "completeness": "unprovable",
        }
        payload = direct_tool_response(
            tool_name="trade_cancel_open_orders",
            arguments=arguments,
            outcome={
                "class": "partial",
                "write_attempted": True,
                "grant_disposition": "review_required",
            },
            reconciliation_template=reconciliation,
            adapter_result=None,
            adapter_outcome={
                "class": "partial",
                "write_attempted": True,
                "action": "cancel_scope",
                "items": [
                    {
                        "class": "accepted",
                        "write_attempted": True,
                        "action": "cancel_scope",
                        "operation_reference": "1",
                    },
                    {
                        "class": "unknown",
                        "write_attempted": True,
                        "action": "cancel_scope",
                        "operation_reference": "2",
                    },
                ],
            },
        )

        schema = build_default_registry().get_tool(
            "trade_cancel_open_orders"
        ).output_schema
        Draft202012Validator(schema).validate(payload)
        self.assertEqual(len(payload["result"]["items"]), 2)
        self.assertIn("reconciliation", payload["result"]["items"][1])

    def test_close_item_keeps_position_and_upstream_order_id_distinct(self) -> None:
        from jsonschema import Draft202012Validator

        from weex_mcp.response import direct_tool_response
        from weex_mcp.tool_registry import build_default_registry

        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "scope": "symbol",
            "symbol": "BTCUSDT",
        }
        reconciliation = {
            "strategy": "manual_review",
            "reason": "dynamic_execution_set",
            "selector": {
                "market": "futures",
                "scope": "symbol",
                "symbol": "BTCUSDT",
            },
            "identity": {"scope": "symbol", "symbol": "BTCUSDT"},
            "completeness": "unprovable",
        }
        payload = direct_tool_response(
            tool_name="trade_close_positions",
            arguments=arguments,
            outcome={
                "class": "partial",
                "write_attempted": True,
                "grant_disposition": "review_required",
            },
            reconciliation_template=reconciliation,
            adapter_result={"items": [{"position_id": "7", "order_id": "42"}]},
            adapter_outcome={
                "class": "partial",
                "write_attempted": True,
                "action": "close_positions",
                "items": [
                    {
                        "class": "unknown",
                        "write_attempted": True,
                        "action": "close_positions",
                        "operation_reference": "42",
                    }
                ],
            },
        )

        schema = build_default_registry().get_tool(
            "trade_close_positions"
        ).output_schema
        Draft202012Validator(schema).validate(payload)
        item = payload["result"]["items"][0]
        self.assertEqual(item["request_identity"]["position_id"], "7")
        self.assertEqual(item["upstream_order_id"], "42")
        self.assertEqual(
            item["reconciliation"]["identity"]["position_id"],
            "7",
        )

        without_upstream = direct_tool_response(
            tool_name="trade_close_positions",
            arguments=arguments,
            outcome={
                "class": "partial",
                "write_attempted": True,
                "grant_disposition": "review_required",
            },
            reconciliation_template=reconciliation,
            adapter_result={"items": [{"position_id": "7"}]},
            adapter_outcome={
                "class": "partial",
                "write_attempted": True,
                "action": "close_positions",
                "items": [
                    {
                        "class": "unknown",
                        "write_attempted": True,
                        "action": "close_positions",
                        "operation_reference": "7",
                    }
                ],
            },
        )
        Draft202012Validator(schema).validate(without_upstream)
        item = without_upstream["result"]["items"][0]
        self.assertEqual(item["request_identity"]["position_id"], "7")
        self.assertNotIn("upstream_order_id", item)

    def test_direct_empty_scope_is_accepted_noop_without_changing_legacy_outcome(self) -> None:
        from jsonschema import Draft202012Validator
        from tests.context_helpers import authenticated_context, credential_fingerprint

        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.response import direct_tool_response
        from weex_mcp.secret_provider import StaticMappingSecretProvider
        from weex_mcp.tool_registry import build_default_registry
        from weex_mcp.trade_execution import TradeExecution

        provider = StaticMappingSecretProvider(
            {
                "profile": {
                    "key_id": "key",
                    "api_key": "AK",
                    "api_secret": "SK",
                    "api_passphrase": "PP",
                    "valid_until": 4_000_000_000_000,
                }
            }
        )
        context = authenticated_context(
            binding_id="profile",
            credential_fingerprint=credential_fingerprint(
                key_id="key",
                api_key="AK",
                api_secret="SK",
                api_passphrase="PP",
            ),
        )
        credential = provider.resolve(
            invocation_context=context,
            required_capabilities=frozenset({"trade.futures.cancel_open_orders"}),
        )
        adapter = WeexTradeRestAdapter(
            secret_provider=provider,
            transport=lambda _prepared, _timeout: b"[]",
        )
        execution = TradeExecution(
            action="cancel_scope",
            market="futures",
            trading_mode="live",
            summary={
                "action": "cancel_scope",
                "market": "futures",
                "trading_mode": "live",
                "endpoint": "/capi/v3/allOpenOrders",
                "request_query": {},
            },
            risk={"status": "review_required"},
            risk_signature="risk",
        )

        legacy = adapter.confirm_mutation(
            execution=execution,
            credential=credential,
            context=context,
        )
        direct = adapter._confirm_direct_mutation(
            execution=execution,
            credential=credential,
            context=context,
        )
        self.assertEqual(legacy["_outcome"]["class"], "unknown")
        self.assertEqual(direct["_outcome"]["class"], "accepted")

        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "order_kind": "normal",
            "scope": "all",
        }
        reconciliation = {
            "strategy": "manual_review",
            "reason": "dynamic_execution_set",
            "selector": {
                "market": "futures",
                "scope": "all",
                "order_kind": "normal",
            },
            "identity": {"scope": "all", "order_kind": "normal"},
            "completeness": "unprovable",
        }
        payload = direct_tool_response(
            tool_name="trade_cancel_open_orders",
            arguments=arguments,
            outcome={
                "class": "accepted",
                "write_attempted": True,
                "grant_disposition": "accepted",
            },
            reconciliation_template=reconciliation,
            adapter_result=direct,
            adapter_outcome=direct["_outcome"],
        )
        schema = build_default_registry().get_tool(
            "trade_cancel_open_orders"
        ).output_schema
        Draft202012Validator(schema).validate(payload)
        self.assertEqual(payload["result"]["status"], "accepted_noop")
        self.assertTrue(payload["result"]["noop"])
        self.assertEqual(payload["result"]["affected_count"], 0)


if __name__ == "__main__":
    unittest.main()
