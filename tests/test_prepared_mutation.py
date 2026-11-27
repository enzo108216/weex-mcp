from __future__ import annotations

import copy
import unittest


class PreparedMutationTests(unittest.TestCase):
    def _precondition(
        self,
        *,
        policy="STATIC",
        digest="sha256:" + "1" * 64,
        observed_at=1_800_000_000_000,
        expires_at=1_800_000_300_000,
        facts=None,
    ):
        from weex_mcp.trade_execution import Precondition

        return Precondition(
            policy=policy,
            digest=digest,
            observed_at=observed_at,
            expires_at=expires_at,
            facts=facts or {"symbol": "BTCUSDT", "rules_version": "v1"},
        )

    def _build(self, **overrides):
        from weex_mcp.trade_execution import build_prepared_mutation

        values = {
            "tool_name": "trade_place_order",
            "action": "place_order",
            "market": "futures",
            "trading_mode": "live",
            "canonical_arguments": {
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": "1",
                "client_order_id": "client-1",
                "position_side": "LONG",
            },
            "route_fingerprint": "sha256:" + "a" * 64,
            "credential_fingerprint": "fp_credential",
            "precondition": self._precondition(),
            "risk_facts": {
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "position_side": "LONG",
                "order_type": "MARKET",
                "quantity": "1",
            },
            "reconciliation_template": {
                "strategy": "query_exact_identity",
                "read_tool": "account_get_orders",
                "arguments": {"client_order_id": "client-1"},
                "expected": {"client_order_id": "client-1"},
                "identity": {"client_order_id": "client-1"},
                "completeness": "deterministic",
            },
            "binding_valid_until": 1_800_000_400_000,
            "resolved_valid_until": 1_800_000_350_000,
            "prepare_expires_at": 1_800_000_300_000,
        }
        values.update(overrides)
        return build_prepared_mutation(**values)

    def test_domain_separated_digests_and_minimum_expiry(self) -> None:
        prepared = self._build()

        self.assertRegex(prepared.canonical_arguments_digest, r"^sha256:[0-9a-f]{64}$")
        self.assertRegex(prepared.risk_facts_digest, r"^sha256:[0-9a-f]{64}$")
        self.assertRegex(prepared.execution_binding_digest, r"^sha256:[0-9a-f]{64}$")
        self.assertRegex(prepared.prepared_artifact_digest, r"^sha256:[0-9a-f]{64}$")
        self.assertEqual(
            len(
                {
                    prepared.canonical_arguments_digest,
                    prepared.risk_facts_digest,
                    prepared.execution_binding_digest,
                    prepared.prepared_artifact_digest,
                }
            ),
            4,
        )
        self.assertEqual(prepared.expires_at, 1_800_000_300_000)

    def test_informational_changes_only_change_artifact_digest(self) -> None:
        base = self._build()
        changed = self._build(
            precondition=self._precondition(
                observed_at=1_800_000_000_123,
                expires_at=1_800_000_299_000,
                facts={
                    "symbol": "BTCUSDT",
                    "rules_version": "v1",
                    "observed_count": 99,
                },
            ),
            risk_facts={**base.risk_facts, "observed_at": 1_800_000_000_123},
            reconciliation_template={
                **base.reconciliation_template,
                "expected": {"client_order_id": "client-1", "status": "open"},
            },
            prepare_expires_at=1_800_000_299_000,
        )

        self.assertEqual(base.execution_binding_digest, changed.execution_binding_digest)
        self.assertNotEqual(base.prepared_artifact_digest, changed.prepared_artifact_digest)

    def test_execution_binding_changes_for_enforceable_inputs(self) -> None:
        base = self._build()
        variants = (
            self._build(
                canonical_arguments={**base.canonical_arguments, "quantity": "2"}
            ),
            self._build(route_fingerprint="sha256:" + "b" * 64),
            self._build(credential_fingerprint="fp_rotated"),
            self._build(
                precondition=self._precondition(digest="sha256:" + "2" * 64)
            ),
        )

        for variant in variants:
            self.assertNotEqual(
                base.execution_binding_digest,
                variant.execution_binding_digest,
            )

    def test_artifact_tampering_and_non_finite_values_fail_closed(self) -> None:
        from weex_mcp.trade_execution import (
            PreparedMutationError,
            verify_prepared_mutation,
        )

        prepared = self._build()
        tampered = copy.deepcopy(prepared)
        tampered.risk_facts["quantity"] = "999"
        with self.assertRaises(PreparedMutationError):
            verify_prepared_mutation(tampered)
        with self.assertRaises((PreparedMutationError, ValueError)):
            self._build(canonical_arguments={"quantity": float("nan")})

    def test_direct_tool_precondition_policy_table_is_frozen(self) -> None:
        from weex_mcp.trade_execution import DIRECT_PRECONDITION_POLICIES

        self.assertEqual(
            DIRECT_PRECONDITION_POLICIES,
            {
                "trade_place_order": frozenset({"STATIC"}),
                "trade_cancel_order": frozenset({"EXPECTED_STATE"}),
                "trade_update_leverage": frozenset({"EXPECTED_STATE"}),
                "trade_set_margin_mode": frozenset({"EXPECTED_STATE"}),
                "trade_place_batch_orders": frozenset({"STATIC"}),
                "trade_cancel_batch_orders": frozenset({"EXPECTED_STATE"}),
                "trade_cancel_open_orders": frozenset({"DYNAMIC_EXECUTION_SET"}),
                "trade_place_conditional_order": frozenset({"STATIC"}),
                "trade_cancel_conditional_order": frozenset({"EXPECTED_STATE"}),
                "trade_place_tp_sl": frozenset({"POSITION_SNAPSHOT"}),
                "trade_modify_tp_sl": frozenset({"EXPECTED_STATE"}),
                "trade_close_positions": frozenset(
                    {"POSITION_SNAPSHOT", "DYNAMIC_EXECUTION_SET"}
                ),
                "trade_adjust_position_margin": frozenset({"POSITION_SNAPSHOT"}),
                "trade_set_auto_append_margin": frozenset({"POSITION_SNAPSHOT"}),
            },
        )

    def test_direct_arguments_fail_before_adapter_when_contract_is_invalid(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.tools.trade import prepare_mutation
        from weex_mcp.trade_execution import PreparedMutationError

        class NeverAdapter:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                self.calls.append(name)
                raise AssertionError(f"adapter must not be called: {name}")

        order = {
            "market": "futures",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "side": "BUY",
            "position_side": "LONG",
            "order_type": "MARKET",
            "quantity": "1",
            "client_order_id": "client-1",
        }
        invalid_cases = (
            (
                "trade_cancel_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "1",
                    "client_order_id": "client-1",
                },
            ),
            (
                "trade_place_tp_sl",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "client_algo_id": "algo-1",
                    "plan_type": "TAKE_PROFIT",
                    "trigger_price": "100",
                    "position_side": "LONG",
                    "quantity_mode": "full_position",
                    "quantity": "1",
                },
            ),
            (
                "trade_close_positions",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "scope": "all",
                    "symbol": "BTCUSDT",
                },
            ),
            ("trade_place_order", {**order, "credential": {}}),
            (
                "trade_place_batch_orders",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "orders": [
                        {
                            "symbol": "BTCUSDT",
                            "side": "BUY",
                            "position_side": "LONG",
                            "order_type": "MARKET",
                            "quantity": "1",
                            "client_order_id": "client-1",
                            "unexpected": True,
                        }
                    ],
                },
            ),
            (
                "trade_place_order",
                {key: value for key, value in order.items() if key != "position_side"},
            ),
            (
                "trade_place_order",
                {
                    **{
                        key: value
                        for key, value in order.items()
                        if key != "position_side"
                    },
                    "market": "spot",
                    "trading_mode": "demo",
                },
            ),
            (
                "trade_place_order",
                {**order, "market": "spot", "position_side": "LONG"},
            ),
            (
                "trade_place_conditional_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "position_side": "LONG",
                    "conditional_type": "STOP_MARKET",
                    "quantity": "1",
                    "trigger_price": "100",
                    "price": "99",
                    "client_algo_id": "algo-1",
                },
            ),
            (
                "trade_place_order",
                {key: value for key, value in order.items() if key != "client_order_id"},
            ),
        )

        for tool_name, arguments in invalid_cases:
            with self.subTest(tool_name=tool_name, arguments=arguments):
                adapter = NeverAdapter()
                with self.assertRaises(PreparedMutationError):
                    prepare_mutation(
                        tool_name=tool_name,
                        arguments=arguments,
                        context=authenticated_context(),
                        adapter=adapter,
                        now_ms=1_800_000_000_000,
                    )
                self.assertEqual(adapter.calls, [])

    def test_service_prepare_remains_host_private_when_direct_tool_is_registered(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.secret_provider import ResolvedWeexCredential
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        class Adapter:
            def resolve_credential(self, *, context, required_capabilities):
                return ResolvedWeexCredential(
                    key_id="key",
                    api_key="AK",
                    api_secret="SK",
                    api_passphrase="PP",
                    permissions=required_capabilities,
                    fingerprint=context.credential_binding.credential_fingerprint,
                    valid_until=context.credential_binding.valid_until,
                )

            def preview_order(self, *, arguments, credential, context):
                return {
                    "risk_signature": "risk",
                    "summary": {
                        "action": "order",
                        "market": arguments["market"],
                        "trading_mode": arguments["trading_mode"],
                        "endpoint": "/api/v3/order",
                        "request_body": {
                            "symbol": arguments["symbol"],
                            "side": arguments["side"],
                            "type": arguments["order_type"],
                            "quantity": arguments["quantity"],
                            "newClientOrderId": arguments["client_order_id"],
                        },
                    },
                    "risk": {"status": "review_required", "alerts": []},
                }

            def prepare_direct_facts(self, **kwargs):
                arguments = kwargs["arguments"]
                observed_at = kwargs["observed_at"]
                return {
                    "policy": "STATIC",
                    "precondition_facts": {
                        "symbol": arguments["symbol"],
                        "trading_mode": arguments["trading_mode"],
                        "rules_version": "rules-v1",
                    },
                    "risk_facts": {
                        key: arguments[key]
                        for key in (
                            "market",
                            "trading_mode",
                            "symbol",
                            "side",
                            "order_type",
                            "quantity",
                            "position_side",
                            "price",
                        )
                        if key in arguments
                    },
                    "reconciliation_template": {
                        "strategy": "query_exact_identity",
                        "read_tool": "account_get_orders",
                        "arguments": {
                            "market": arguments["market"],
                            "trading_mode": arguments["trading_mode"],
                            "symbol": arguments["symbol"],
                            "client_order_id": arguments["client_order_id"],
                        },
                        "expected": {
                            "symbol": arguments["symbol"],
                            "client_order_id": arguments["client_order_id"],
                        },
                        "identity": {
                            "client_order_id": arguments["client_order_id"]
                        },
                        "completeness": "deterministic",
                    },
                    "precondition_digest_input": {
                        "symbol": arguments["symbol"],
                        "rules_version": "rules-v1",
                    },
                    "observed_at": observed_at,
                }

        service = build_default_service(
            settings=Settings(trade_enabled=True),
            trade_adapter=Adapter(),
        )
        context = authenticated_context(
            credential_fingerprint="fp_credential",
            valid_until=1_800_000_400_000,
        )
        arguments = self._build().canonical_arguments
        prepared = service.prepare_mutation(
            tool_name="trade_place_order",
            arguments=arguments,
            invocation_context=context,
            now_ms=1_800_000_000_000,
        )

        self.assertEqual(prepared.tool_name, "trade_place_order")
        listed = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "list", "method": "tools/list", "params": {}}
        )
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertIn("trade_place_order", names)
        self.assertNotIn("prepare_mutation", names)


class RealAdapterPrepareTests(unittest.TestCase):
    def _service(self, responses, *, rule_calls=None, requests=None):
        import json

        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.secret_provider import ResolvedWeexCredential
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        class Provider:
            def resolve(self, *, invocation_context, required_capabilities):
                return ResolvedWeexCredential(
                    key_id="key",
                    api_key="AK",
                    api_secret="SK",
                    api_passphrase="PP",
                    permissions=required_capabilities,
                    fingerprint=invocation_context.credential_binding.credential_fingerprint,
                    valid_until=invocation_context.credential_binding.valid_until,
                )

        class Rules:
            def get_exchange_info(self, *, market, symbol=None):
                if rule_calls is not None:
                    rule_calls.append(symbol)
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
                            "minLeverage": "1",
                            "maxLeverage": "100",
                        }
                    ],
                }

        encoded = [json.dumps(response).encode() for response in responses]

        def transport(_prepared, _timeout):
            if requests is not None:
                requests.append(_prepared)
            if not encoded:
                raise AssertionError("unexpected private transport")
            return encoded.pop(0)

        adapter = WeexTradeRestAdapter(
            secret_provider=Provider(),
            market_adapter=Rules(),
            transport=transport,
            time_func=lambda: 1_800_000_000,
        )
        return build_default_service(
            settings=Settings(trade_enabled=True),
            trade_adapter=adapter,
        )

    def _context(self):
        from tests.context_helpers import authenticated_context

        return authenticated_context(
            credential_fingerprint="fp_prepare",
            valid_until=1_800_000_500_000,
        )

    def test_real_adapter_prepares_static_and_expected_state_tools(self) -> None:
        place_service = self._service([])
        placed = place_service.prepare_mutation(
            tool_name="trade_place_order",
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "position_side": "LONG",
                "order_type": "MARKET",
                "quantity": "1",
                "client_order_id": "client-1",
            },
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )
        self.assertEqual(placed.precondition.policy, "STATIC")
        self.assertEqual(
            set(placed.precondition.facts),
            {"symbol", "trading_mode", "rules_version"},
        )

        cancel_service = self._service(
            [
                {"canTrade": True},
                {"status": "NEW", "orderId": "1"},
            ]
        )
        cancelled = cancel_service.prepare_mutation(
            tool_name="trade_cancel_order",
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "order_id": "1",
            },
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )
        self.assertEqual(cancelled.precondition.policy, "EXPECTED_STATE")
        self.assertEqual(cancelled.precondition.facts["current_status"], "NEW")

    def test_demo_order_uses_live_catalog_symbol_for_all_rule_facts(self) -> None:
        rule_calls = []
        service = self._service([], rule_calls=rule_calls)

        prepared = service.prepare_mutation(
            tool_name="trade_place_order",
            arguments={
                "market": "futures",
                "trading_mode": "demo",
                "symbol": "BTCSUSDT",
                "side": "BUY",
                "position_side": "LONG",
                "order_type": "MARKET",
                "quantity": "1",
                "client_order_id": "client-demo",
            },
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )

        self.assertEqual(prepared.precondition.facts["symbol"], "BTCSUSDT")
        self.assertEqual(rule_calls, ["BTCUSDT", "BTCUSDT"])

    def test_dynamic_scope_observed_count_does_not_change_execution_binding(self) -> None:
        first_service = self._service(
            [
                [
                    {
                        "positionId": "1",
                        "symbol": "BTCUSDT",
                        "positionSide": "LONG",
                        "positionAmt": "1",
                    }
                ],
                {"canTrade": True},
                [
                    {
                        "positionId": "1",
                        "symbol": "BTCUSDT",
                        "positionSide": "LONG",
                        "positionAmt": "1",
                    }
                ],
            ]
        )
        second_service = self._service(
            [
                [
                    {
                        "positionId": "1",
                        "symbol": "BTCUSDT",
                        "positionSide": "LONG",
                        "positionAmt": "1",
                    },
                    {
                        "positionId": "2",
                        "symbol": "ETHUSDT",
                        "positionSide": "SHORT",
                        "positionAmt": "2",
                    },
                ],
                {"canTrade": True},
                [
                    {
                        "positionId": "1",
                        "symbol": "BTCUSDT",
                        "positionSide": "LONG",
                        "positionAmt": "1",
                    },
                    {
                        "positionId": "2",
                        "symbol": "ETHUSDT",
                        "positionSide": "SHORT",
                        "positionAmt": "2",
                    },
                ],
            ]
        )
        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "scope": "all",
        }
        first = first_service.prepare_mutation(
            tool_name="trade_close_positions",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )
        second = second_service.prepare_mutation(
            tool_name="trade_close_positions",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )

        self.assertEqual(first.precondition.policy, "DYNAMIC_EXECUTION_SET")
        self.assertNotEqual(
            first.precondition.facts["observed_count"],
            second.precondition.facts["observed_count"],
        )
        self.assertEqual(first.execution_binding_digest, second.execution_binding_digest)
        self.assertNotEqual(first.prepared_artifact_digest, second.prepared_artifact_digest)

    def test_dynamic_cancel_count_does_not_change_execution_binding(self) -> None:
        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "order_kind": "normal",
            "scope": "symbol",
            "symbol": "BTCUSDT",
        }
        first = self._service([{"canTrade": True}, []]).prepare_mutation(
            tool_name="trade_cancel_open_orders",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )
        second = self._service(
            [{"canTrade": True}, [{"orderId": "1", "status": "NEW"}]]
        ).prepare_mutation(
            tool_name="trade_cancel_open_orders",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )

        self.assertNotEqual(
            first.precondition.facts["observed_count"],
            second.precondition.facts["observed_count"],
        )
        self.assertEqual(first.execution_binding_digest, second.execution_binding_digest)
        self.assertNotEqual(first.prepared_artifact_digest, second.prepared_artifact_digest)

    def test_dynamic_cancel_counts_all_open_order_pages(self) -> None:
        first_page = [
            {"orderId": str(index + 1), "status": "NEW"}
            for index in range(100)
        ]
        service = self._service(
            [
                {"canTrade": True},
                first_page,
                [{"orderId": "101", "status": "NEW"}],
            ]
        )

        prepared = service.prepare_mutation(
            tool_name="trade_cancel_open_orders",
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "order_kind": "normal",
                "scope": "symbol",
                "symbol": "BTCUSDT",
            },
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )

        self.assertEqual(prepared.precondition.facts["observed_count"], 101)
        self.assertEqual(prepared.risk_facts["observed_count"], 101)

    def test_direct_dynamic_close_allows_empty_set_but_legacy_preview_does_not(self) -> None:
        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "scope": "all",
        }
        direct_service = self._service([[], {"canTrade": True}, []])

        prepared = direct_service.prepare_mutation(
            tool_name="trade_close_positions",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )

        self.assertEqual(prepared.precondition.policy, "DYNAMIC_EXECUTION_SET")
        self.assertEqual(prepared.precondition.facts["observed_count"], 0)

        legacy_service = self._service([[]])
        legacy_adapter = legacy_service.trade_adapter
        legacy_context = self._context()
        legacy_credential = legacy_adapter.resolve_credential(
            context=legacy_context,
            required_capabilities=frozenset(
                {"trade.futures.close_positions", "account.futures.get_positions"}
            ),
        )
        with self.assertRaises(ValueError):
            legacy_adapter.preview_mutation(
                action="close_positions",
                arguments={**arguments, "acknowledge_all_positions": True},
                credential=legacy_credential,
                context=legacy_context,
            )

    def test_observed_time_does_not_change_expected_state_execution_binding(self) -> None:
        first_service = self._service(
            [
                {"canTrade": True},
                {"status": "NEW", "orderId": "1"},
            ]
        )
        second_service = self._service(
            [
                {"canTrade": True},
                {"status": "NEW", "orderId": "1"},
            ]
        )
        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "order_id": "1",
        }

        first = first_service.prepare_mutation(
            tool_name="trade_cancel_order",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )
        second = second_service.prepare_mutation(
            tool_name="trade_cancel_order",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_001,
        )

        self.assertNotEqual(
            first.precondition.facts["observed_at"],
            second.precondition.facts["observed_at"],
        )
        self.assertEqual(first.precondition.digest, second.precondition.digest)
        self.assertEqual(first.execution_binding_digest, second.execution_binding_digest)
        self.assertNotEqual(first.prepared_artifact_digest, second.prepared_artifact_digest)

    def test_position_snapshot_time_does_not_change_execution_binding(self) -> None:
        positions = [
            {
                "positionId": "7",
                "symbol": "BTCUSDT",
                "positionSide": "LONG",
                "positionAmt": "1",
            }
        ]
        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "client_algo_id": "algo-1",
            "plan_type": "TAKE_PROFIT",
            "trigger_price": "100",
            "position_side": "LONG",
            "quantity_mode": "exact",
            "quantity": "1",
        }
        first = self._service([{"canTrade": True}, positions]).prepare_mutation(
            tool_name="trade_place_tp_sl",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )
        second = self._service([{"canTrade": True}, positions]).prepare_mutation(
            tool_name="trade_place_tp_sl",
            arguments=arguments,
            invocation_context=self._context(),
            now_ms=1_800_000_000_001,
        )

        self.assertNotEqual(
            first.precondition.facts["position_snapshot"]["observed_at"],
            second.precondition.facts["position_snapshot"]["observed_at"],
        )
        self.assertEqual(first.execution_binding_digest, second.execution_binding_digest)
        self.assertNotEqual(first.prepared_artifact_digest, second.prepared_artifact_digest)

    def test_terminal_or_mismatched_order_state_cannot_prepare(self) -> None:
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "order_id": "1",
        }
        invalid_states = (
            {"status": "FILLED", "orderId": "1"},
            {"status": "CANCELED", "orderId": "1"},
            {"status": "NEW", "orderId": "2"},
            {"status": "NEW"},
        )

        for state in invalid_states:
            with self.subTest(state=state):
                service = self._service([{"canTrade": True}, state])
                with self.assertRaises(WeexRestBusinessError):
                    service.prepare_mutation(
                        tool_name="trade_cancel_order",
                        arguments=arguments,
                        invocation_context=self._context(),
                        now_ms=1_800_000_000_000,
                    )

    def test_prepare_reads_account_state_from_read_only_routes(self) -> None:
        from urllib.parse import urlsplit

        cases = (
            (
                "trade_cancel_open_orders",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_kind": "normal",
                    "scope": "symbol",
                    "symbol": "BTCUSDT",
                },
                [{"canTrade": True}, []],
                "/capi/v3/openOrders",
            ),
            (
                "trade_cancel_open_orders",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_kind": "conditional",
                    "scope": "symbol",
                    "symbol": "BTCUSDT",
                },
                [{"canTrade": True}, []],
                "/capi/v3/openAlgoOrders",
            ),
            (
                "trade_cancel_conditional_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "2",
                },
                [
                    {"canTrade": True},
                    [{"algoId": "2", "algoStatus": "UNTRIGGERED"}],
                ],
                "/capi/v3/openAlgoOrders",
            ),
            (
                "trade_cancel_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "client_order_id": "client-1",
                },
                [
                    {"canTrade": True},
                    [{"clientOrderId": "client-1", "status": "NEW"}],
                ],
                "/capi/v3/openOrders",
            ),
        )

        for tool_name, arguments, responses, expected_path in cases:
            with self.subTest(tool_name=tool_name, arguments=arguments):
                requests = []
                self._service(responses, requests=requests).prepare_mutation(
                    tool_name=tool_name,
                    arguments=arguments,
                    invocation_context=self._context(),
                    now_ms=1_800_000_000_000,
                )
                self.assertEqual(
                    urlsplit(requests[-1]["url"]).path,
                    expected_path,
                )

    def test_conditional_state_requires_one_mutable_matching_order(self) -> None:
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "order_id": "2",
        }
        invalid_states = (
            [
                {"algoId": "2", "algoStatus": "UNTRIGGERED"},
                {"algoId": "2", "algoStatus": "UNTRIGGERED"},
            ],
            [{"algoId": "2", "algoStatus": "FILLED"}],
            [{"algoId": "3", "algoStatus": "UNTRIGGERED"}],
        )

        for state in invalid_states:
            with self.subTest(state=state):
                service = self._service([{"canTrade": True}, state])
                with self.assertRaises(WeexRestBusinessError):
                    service.prepare_mutation(
                        tool_name="trade_cancel_conditional_order",
                        arguments=arguments,
                        invocation_context=self._context(),
                        now_ms=1_800_000_000_000,
                    )

    def test_exact_identity_prepare_scans_all_open_order_pages(self) -> None:
        from urllib.parse import parse_qs, urlsplit

        normal_first_page = [
            {"clientOrderId": f"other-{index}", "status": "NEW"}
            for index in range(100)
        ]
        conditional_first_page = [
            {"algoId": str(index + 100), "algoStatus": "UNTRIGGERED"}
            for index in range(100)
        ]
        cases = (
            (
                "trade_cancel_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "client_order_id": "client-101",
                },
                [
                    {"canTrade": True},
                    normal_first_page,
                    [{"clientOrderId": "client-101", "status": "NEW"}],
                ],
                ("0", "1"),
            ),
            (
                "trade_cancel_conditional_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "999",
                },
                [
                    {"canTrade": True},
                    conditional_first_page,
                    [{"algoId": "999", "algoStatus": "UNTRIGGERED"}],
                ],
                ("1", "2"),
            ),
        )

        for tool_name, arguments, responses, expected_pages in cases:
            with self.subTest(tool_name=tool_name):
                requests = []
                prepared = self._service(
                    responses,
                    requests=requests,
                ).prepare_mutation(
                    tool_name=tool_name,
                    arguments=arguments,
                    invocation_context=self._context(),
                    now_ms=1_800_000_000_000,
                )
                self.assertIn(
                    prepared.precondition.facts["current_status"],
                    {"NEW", "UNTRIGGERED"},
                )
                self.assertEqual(
                    tuple(
                        parse_qs(urlsplit(request["url"]).query)["page"][0]
                        for request in requests[-2:]
                    ),
                    expected_pages,
                )

    def test_real_adapter_prepares_leverage_with_current_state(self) -> None:
        config = [
            {
                "symbol": "BTCUSDT",
                "marginType": "CROSSED",
                "crossLeverage": "3",
                "isolatedLongLeverage": "4",
                "isolatedShortLeverage": "5",
            }
        ]
        service = self._service([config, {"canTrade": True}, config])
        prepared = service.prepare_mutation(
            tool_name="trade_update_leverage",
            arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "margin_mode": "CROSS",
                "leverage": "6",
            },
            invocation_context=self._context(),
            now_ms=1_800_000_000_000,
        )

        self.assertEqual(prepared.precondition.policy, "EXPECTED_STATE")
        self.assertEqual(prepared.precondition.facts["current_margin_mode"], "CROSS")
        self.assertEqual(
            prepared.precondition.facts["current_leverage"]["cross_leverage"],
            "3",
        )

    def test_equivalent_upstream_decimals_have_stable_execution_binding(self) -> None:
        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "symbol": "BTCUSDT",
            "margin_mode": "CROSS",
            "leverage": "2",
        }
        prepared = []
        for representation in ("1", "1.00", "1E+0"):
            config = [
                {
                    "symbol": "BTCUSDT",
                    "marginType": "CROSSED",
                    "crossLeverage": representation,
                    "isolatedLongLeverage": representation,
                    "isolatedShortLeverage": representation,
                }
            ]
            service = self._service([config, {"canTrade": True}, config])
            prepared.append(
                service.prepare_mutation(
                    tool_name="trade_update_leverage",
                    arguments=arguments,
                    invocation_context=self._context(),
                    now_ms=1_800_000_000_000,
                )
            )

        self.assertEqual(
            {item.execution_binding_digest for item in prepared},
            {prepared[0].execution_binding_digest},
        )
        for item in prepared:
            self.assertEqual(
                set(item.precondition.facts["current_leverage"].values()),
                {"1"},
            )

    def test_equivalent_position_decimals_have_stable_execution_binding(self) -> None:
        arguments = {
            "market": "futures",
            "trading_mode": "live",
            "isolated_position_id": "7",
            "amount": "1",
            "adjustment": "increase",
        }
        prepared = []
        for representation in ("10", "10.00", "1E+1"):
            positions = [
                {
                    "positionId": "7",
                    "symbol": "BTCUSDT",
                    "positionSide": "LONG",
                    "positionAmt": representation,
                    "marginType": "ISOLATED",
                    "isolatedMargin": representation,
                }
            ]
            service = self._service([positions, {"canTrade": True}, positions])
            prepared.append(
                service.prepare_mutation(
                    tool_name="trade_adjust_position_margin",
                    arguments=arguments,
                    invocation_context=self._context(),
                    now_ms=1_800_000_000_000,
                )
            )

        self.assertEqual(
            {item.execution_binding_digest for item in prepared},
            {prepared[0].execution_binding_digest},
        )
        for item in prepared:
            self.assertEqual(
                item.precondition.facts["position_snapshot"]["size"],
                "10",
            )
            self.assertEqual(item.precondition.facts["current_margin"], "10")

    def test_all_direct_actions_prepare_contract_facts_with_real_adapter(self) -> None:
        can_trade = {"canTrade": True}
        config = [
            {
                "symbol": "BTCUSDT",
                "marginType": "ISOLATED",
                "crossLeverage": "3",
                "isolatedLongLeverage": "4",
                "isolatedShortLeverage": "5",
            }
        ]
        order = {"status": "NEW", "orderId": "1"}
        conditional = [
            {"algoId": "2", "algoStatus": "UNTRIGGERED", "symbol": "BTCUSDT"}
        ]
        positions = [
            {
                "positionId": "7",
                "symbol": "BTCUSDT",
                "positionSide": "LONG",
                "positionAmt": "1.00",
                "marginType": "ISOLATED",
                "isolatedMargin": "10.00",
                "isAutoAppendIsolatedMargin": False,
            }
        ]
        cases = (
            (
                "trade_place_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "position_side": "LONG",
                    "order_type": "MARKET",
                    "quantity": "1",
                    "client_order_id": "client-1",
                },
                [],
                "STATIC",
                {"symbol", "trading_mode", "rules_version"},
                {
                    "market",
                    "trading_mode",
                    "symbol",
                    "side",
                    "position_side",
                    "order_type",
                    "quantity",
                },
                ("query_exact_identity", "deterministic"),
            ),
            (
                "trade_cancel_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "1",
                },
                [can_trade, order],
                "EXPECTED_STATE",
                {"request_identity", "current_status", "observed_at"},
                {"request_identity"},
                ("query_exact_identity", "state_based"),
            ),
            (
                "trade_update_leverage",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "cross_leverage": "6",
                },
                [can_trade, config],
                "EXPECTED_STATE",
                {
                    "symbol",
                    "current_margin_mode",
                    "current_leverage",
                    "observed_at",
                },
                {"symbol", "target"},
                ("query_state", "partial"),
            ),
            (
                "trade_set_margin_mode",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "margin_mode": "CROSS",
                },
                [can_trade, config],
                "EXPECTED_STATE",
                {"symbol", "current_margin_mode", "observed_at"},
                {"symbol", "target"},
                ("query_state", "partial"),
            ),
            (
                "trade_place_batch_orders",
                {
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
                        }
                    ],
                },
                [],
                "STATIC",
                {"trading_mode", "rules_version"},
                {"market", "trading_mode", "items"},
                ("per_item", "partial"),
            ),
            (
                "trade_cancel_batch_orders",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_ids": ["1"],
                },
                [can_trade, order],
                "EXPECTED_STATE",
                {"items", "observed_at"},
                {"market", "items"},
                ("per_item", "partial"),
            ),
            (
                "trade_cancel_open_orders",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_kind": "normal",
                    "scope": "symbol",
                    "symbol": "BTCUSDT",
                },
                [can_trade, []],
                "DYNAMIC_EXECUTION_SET",
                {"observed_count", "observed_at", "selector_digest"},
                {
                    "scope",
                    "order_kind",
                    "observed_count",
                    "observed_at",
                    "dynamic_scope",
                    "symbol",
                },
                ("manual_review", "unprovable"),
            ),
            (
                "trade_place_conditional_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "position_side": "LONG",
                    "conditional_type": "STOP_MARKET",
                    "quantity": "1",
                    "trigger_price": "100",
                    "client_algo_id": "algo-1",
                },
                [],
                "STATIC",
                {"symbol", "rules_version"},
                {"symbol", "side", "position_side", "quantity", "trigger_price"},
                ("query_exact_identity", "deterministic"),
            ),
            (
                "trade_cancel_conditional_order",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "2",
                },
                [can_trade, conditional],
                "EXPECTED_STATE",
                {"request_identity", "current_status", "observed_at"},
                {"request_identity"},
                ("query_exact_identity", "state_based"),
            ),
            (
                "trade_place_tp_sl",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                    "client_algo_id": "algo-3",
                    "plan_type": "TAKE_PROFIT",
                    "trigger_price": "100",
                    "position_side": "LONG",
                    "quantity_mode": "exact",
                    "quantity": "1",
                },
                [can_trade, positions],
                "POSITION_SNAPSHOT",
                {"position_snapshot", "rules_version"},
                {
                    "symbol",
                    "position_side",
                    "trigger_price",
                    "plan_type",
                    "quantity_mode",
                    "quantity",
                },
                ("per_item", "partial"),
            ),
            (
                "trade_modify_tp_sl",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "2",
                    "trigger_price": "101",
                },
                [can_trade, conditional],
                "EXPECTED_STATE",
                {"request_identity", "current_status", "observed_at"},
                {"request_identity", "trigger_price"},
                ("query_state", "state_based"),
            ),
            (
                "trade_close_positions",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "scope": "position",
                    "position_id": "7",
                },
                [positions, can_trade, positions],
                "POSITION_SNAPSHOT",
                {"observed_at", "selector_digest", "position_snapshot"},
                {"scope", "observed_at", "request_identity"},
                ("query_state", "partial"),
            ),
            (
                "trade_adjust_position_margin",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "isolated_position_id": "7",
                    "amount": "1",
                    "adjustment": "increase",
                },
                [positions, can_trade, positions],
                "POSITION_SNAPSHOT",
                {"position_snapshot", "current_margin", "observed_at"},
                {"request_identity", "adjustment", "amount"},
                ("manual_review", "unprovable"),
            ),
            (
                "trade_set_auto_append_margin",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "position_id": "7",
                    "enabled": True,
                },
                [positions, can_trade, positions],
                "POSITION_SNAPSHOT",
                {"position_snapshot", "current_enabled", "observed_at"},
                {"request_identity", "target"},
                ("query_state", "partial"),
            ),
        )

        for (
            tool_name,
            arguments,
            responses,
            expected_policy,
            expected_facts,
            expected_risk,
            expected_reconciliation,
        ) in cases:
            with self.subTest(tool_name=tool_name):
                prepared = self._service(responses).prepare_mutation(
                    tool_name=tool_name,
                    arguments=arguments,
                    invocation_context=self._context(),
                    now_ms=1_800_000_000_000,
                )
                self.assertEqual(prepared.precondition.policy, expected_policy)
                self.assertEqual(set(prepared.precondition.facts), expected_facts)
                self.assertEqual(set(prepared.risk_facts), expected_risk)
                self.assertEqual(
                    (
                        prepared.reconciliation_template["strategy"],
                        prepared.reconciliation_template["completeness"],
                    ),
                    expected_reconciliation,
                )
                if tool_name in {
                    "trade_cancel_order",
                    "trade_cancel_conditional_order",
                }:
                    self.assertEqual(
                        prepared.reconciliation_template["expected"]["status"],
                        "CANCELED",
                    )
                elif tool_name == "trade_cancel_batch_orders":
                    self.assertEqual(
                        prepared.reconciliation_template["items"][0][
                            "reconciliation"
                        ]["expected"]["status"],
                        "CANCELED",
                    )

    def _captured_direct_prepared_mutations(self):
        from unittest.mock import patch

        from weex_mcp.service import McpService

        captured = {}
        original = McpService.prepare_mutation

        def capture(service, *args, **kwargs):
            prepared = original(service, *args, **kwargs)
            captured[prepared.tool_name] = prepared
            return prepared

        with patch.object(McpService, "prepare_mutation", capture):
            self.test_all_direct_actions_prepare_contract_facts_with_real_adapter()
        self.assertEqual(len(captured), 14)
        return captured

    def test_prepare_detail_validator_rejects_invalid_nested_schema_values(self) -> None:
        from weex_mcp.tools.trade import _validate_direct_prepare_details
        from weex_mcp.trade_execution import PreparedMutationError

        prepared_by_tool = self._captured_direct_prepared_mutations()

        def set_path(value, path, replacement):
            target = value
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = replacement

        mutations = (
            ("observed_at_bool", "trade_cancel_order", "facts", ("observed_at",), True),
            ("selector_digest", "trade_cancel_open_orders", "facts", ("selector_digest",), "sha256:bad"),
            ("request_identity", "trade_cancel_order", "facts", ("request_identity", "order_id"), "01"),
            ("snapshot_id", "trade_set_auto_append_margin", "facts", ("position_snapshot", "position_id"), "01"),
            ("snapshot_symbol", "trade_set_auto_append_margin", "facts", ("position_snapshot", "symbol"), ""),
            ("snapshot_side", "trade_set_auto_append_margin", "facts", ("position_snapshot", "position_side"), "BUY"),
            ("snapshot_size", "trade_set_auto_append_margin", "facts", ("position_snapshot", "size"), "-1"),
            ("snapshot_margin", "trade_set_auto_append_margin", "facts", ("position_snapshot", "margin"), "-1"),
            ("snapshot_enabled", "trade_set_auto_append_margin", "facts", ("position_snapshot", "enabled"), "true"),
            ("batch_items_empty", "trade_place_batch_orders", "risk", ("items",), []),
            ("batch_item_extra", "trade_place_batch_orders", "risk", ("items", 0, "unexpected"), "value"),
            ("batch_status", "trade_cancel_batch_orders", "facts", ("items", 0, "status"), ""),
            ("leverage_target", "trade_update_leverage", "risk", ("target", "cross_leverage"), "0"),
            ("margin_target", "trade_set_margin_mode", "risk", ("target", "margin_mode"), "INVALID"),
            ("boolean_target", "trade_set_auto_append_margin", "risk", ("target", "enabled"), "true"),
            ("dynamic_count", "trade_cancel_open_orders", "risk", ("observed_count",), True),
            ("dynamic_scope", "trade_cancel_open_orders", "risk", ("dynamic_scope",), False),
            ("positive_risk", "trade_place_conditional_order", "risk", ("trigger_price",), "0"),
        )

        for name, tool_name, section, path, replacement in mutations:
            with self.subTest(name=name):
                prepared = prepared_by_tool[tool_name]
                facts = copy.deepcopy(prepared.precondition.facts)
                risk_facts = copy.deepcopy(prepared.risk_facts)
                set_path(facts if section == "facts" else risk_facts, path, replacement)
                with self.assertRaises(PreparedMutationError):
                    _validate_direct_prepare_details(
                        tool_name=tool_name,
                        arguments=prepared.canonical_arguments,
                        policy=prepared.precondition.policy,
                        facts=facts,
                        risk_facts=risk_facts,
                    )

    def test_prepare_detail_validator_binds_all_tools_to_canonical_arguments(self) -> None:
        from weex_mcp.tools.trade import _validate_direct_prepare_details
        from weex_mcp.trade_execution import PreparedMutationError

        prepared_by_tool = self._captured_direct_prepared_mutations()

        def set_path(value, path, replacement):
            target = value
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = replacement

        mutations = (
            ("trade_place_order", "risk", ("quantity",), "2"),
            ("trade_cancel_order", "risk", ("request_identity", "order_id"), "2"),
            ("trade_update_leverage", "risk", ("target", "cross_leverage"), "7"),
            ("trade_set_margin_mode", "risk", ("target", "margin_mode"), "ISOLATED"),
            ("trade_place_batch_orders", "risk", ("items", 0, "quantity"), "2"),
            ("trade_cancel_batch_orders", "risk", ("items", 0, "request_identity", "order_id"), "2"),
            ("trade_cancel_open_orders", "risk", ("observed_count",), 1),
            ("trade_place_conditional_order", "risk", ("trigger_price",), "101"),
            ("trade_cancel_conditional_order", "risk", ("request_identity", "order_id"), "3"),
            ("trade_place_tp_sl", "risk", ("trigger_price",), "101"),
            ("trade_modify_tp_sl", "risk", ("trigger_price",), "102"),
            ("trade_close_positions", "risk", ("request_identity", "position_id"), "8"),
            ("trade_adjust_position_margin", "risk", ("amount",), "2"),
            ("trade_set_auto_append_margin", "risk", ("target", "enabled"), False),
        )

        for tool_name, section, path, replacement in mutations:
            with self.subTest(tool_name=tool_name):
                prepared = prepared_by_tool[tool_name]
                facts = copy.deepcopy(prepared.precondition.facts)
                risk_facts = copy.deepcopy(prepared.risk_facts)
                set_path(facts if section == "facts" else risk_facts, path, replacement)
                with self.assertRaises(PreparedMutationError):
                    _validate_direct_prepare_details(
                        tool_name=tool_name,
                        arguments=prepared.canonical_arguments,
                        policy=prepared.precondition.policy,
                        facts=facts,
                        risk_facts=risk_facts,
                    )

    def test_prepare_detail_validator_binds_close_scope_to_policy(self) -> None:
        from weex_mcp.tools.trade import _validate_direct_prepare_details
        from weex_mcp.trade_execution import (
            PreparedMutationError,
            canonical_object_digest,
        )

        prepared = self._captured_direct_prepared_mutations()[
            "trade_close_positions"
        ]
        observed_at = prepared.precondition.facts["observed_at"]
        facts = {
            "observed_at": observed_at,
            "observed_count": 0,
            "selector_digest": canonical_object_digest(
                {"market": "futures", "scope": "position"}
            ),
        }
        risk_facts = {
            "scope": "position",
            "observed_at": observed_at,
            "observed_count": 0,
            "dynamic_scope": True,
        }

        with self.assertRaises(PreparedMutationError):
            _validate_direct_prepare_details(
                tool_name=prepared.tool_name,
                arguments=prepared.canonical_arguments,
                policy="DYNAMIC_EXECUTION_SET",
                facts=facts,
                risk_facts=risk_facts,
            )


if __name__ == "__main__":
    unittest.main()
