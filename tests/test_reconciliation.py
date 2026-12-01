from __future__ import annotations

import copy
import hashlib
import json
import unittest
from typing import Any

_ROUTE_FINGERPRINT = "sha256:" + "a" * 64
_CREDENTIAL_FINGERPRINT = "fp_credential"
_ACTIONS = {
    "trade_place_order": "place_order",
    "trade_cancel_order": "cancel_order",
    "trade_update_leverage": "update_leverage",
    "trade_set_margin_mode": "set_margin_mode",
    "trade_place_batch_orders": "place_batch_orders",
    "trade_cancel_batch_orders": "cancel_batch_orders",
    "trade_cancel_open_orders": "cancel_open_orders",
    "trade_place_conditional_order": "place_conditional_order",
    "trade_cancel_conditional_order": "cancel_conditional_order",
    "trade_place_tp_sl": "place_tp_sl",
    "trade_modify_tp_sl": "modify_tp_sl",
    "trade_close_positions": "close_positions",
    "trade_adjust_position_margin": "adjust_position_margin",
    "trade_set_auto_append_margin": "set_auto_append_margin",
}
_POLICIES = {
    "trade_place_order": "STATIC",
    "trade_cancel_order": "EXPECTED_STATE",
    "trade_update_leverage": "EXPECTED_STATE",
    "trade_set_margin_mode": "EXPECTED_STATE",
    "trade_place_batch_orders": "STATIC",
    "trade_cancel_batch_orders": "EXPECTED_STATE",
    "trade_cancel_open_orders": "DYNAMIC_EXECUTION_SET",
    "trade_place_conditional_order": "STATIC",
    "trade_cancel_conditional_order": "EXPECTED_STATE",
    "trade_place_tp_sl": "POSITION_SNAPSHOT",
    "trade_modify_tp_sl": "EXPECTED_STATE",
    "trade_close_positions": "POSITION_SNAPSHOT",
    "trade_adjust_position_margin": "POSITION_SNAPSHOT",
    "trade_set_auto_append_margin": "POSITION_SNAPSHOT",
}


class RecordingAccountAdapter:
    def __init__(self, **responses: Any):
        self.responses = responses
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _response(self, method: str, call: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, call))
        response = self.responses[method]
        if callable(response):
            response = response(call)
        if isinstance(response, BaseException):
            raise response
        return copy.deepcopy(response)

    def get_orders(self, *, market, trading_mode, context, status, **filters):
        call = {
            "market": market,
            "trading_mode": trading_mode,
            "status": status,
            **filters,
        }
        return self._response(
            "get_orders",
            {key: value for key, value in call.items() if value is not None},
        )

    def get_conditional_orders(
        self, *, market, trading_mode, context, status, **filters
    ):
        call = {
            "market": market,
            "trading_mode": trading_mode,
            "status": status,
            **filters,
        }
        return self._response(
            "get_conditional_orders",
            {key: value for key, value in call.items() if value is not None},
        )

    def get_symbol_config(self, *, market, trading_mode, symbol, context):
        return self._response(
            "get_symbol_config",
            {
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
            },
        )

    def get_positions(self, *, market, trading_mode, context, symbol=None):
        return self._response(
            "get_positions",
            {
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
            },
        )

    def get_position(self, *, market, trading_mode, symbol, context):
        return self._response(
            "get_position",
            {
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
            },
        )


class NeverGrantConsumer:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"grant consumer must not be called: {name}")


class ReconciliationTests(unittest.TestCase):
    def _prepared(
        self,
        *,
        tool_name: str,
        canonical_arguments: dict[str, Any],
        reconciliation_template: dict[str, Any],
        market: str | None = None,
        trading_mode: str | None = None,
        precondition_facts: dict[str, Any] | None = None,
        risk_facts: dict[str, Any] | None = None,
    ):
        from weex_mcp.trade_execution import (
            Precondition,
            build_prepared_mutation,
            canonical_object_digest,
        )

        active_market = market or str(canonical_arguments["market"])
        active_mode = trading_mode or str(canonical_arguments["trading_mode"])
        normalized_symbol = str(canonical_arguments.get("symbol") or "BTCUSDT").upper()
        position_id = str(
            canonical_arguments.get("position_id")
            or canonical_arguments.get("isolated_position_id")
            or "7"
        )
        snapshot = {
            "position_id": position_id,
            "symbol": normalized_symbol,
            "position_side": str(
                canonical_arguments.get("position_side") or "LONG"
            ),
            "size": "1",
            "observed_at": 10,
            "margin": "10",
            "margin_mode": "ISOLATED",
            "enabled": False,
        }

        if tool_name == "trade_place_order":
            active_precondition_facts = {
                "symbol": normalized_symbol,
                "trading_mode": active_mode,
                "rules_version": "rules-v1",
            }
            active_risk_facts = {
                field: canonical_arguments[field]
                for field in (
                    "market",
                    "trading_mode",
                    "symbol",
                    "side",
                    "position_side",
                    "order_type",
                    "quantity",
                    "price",
                )
                if field in canonical_arguments
            }
        elif tool_name == "trade_cancel_order":
            identity = {
                field: canonical_arguments[field]
                for field in ("order_id", "client_order_id")
                if field in canonical_arguments
            }
            active_precondition_facts = {
                "request_identity": identity,
                "current_status": "NEW",
                "observed_at": 10,
            }
            active_risk_facts = {"request_identity": identity}
        elif tool_name == "trade_update_leverage":
            target = {
                field: canonical_arguments[field]
                for field in (
                    "margin_mode",
                    "position_side",
                    "leverage",
                    "cross_leverage",
                    "isolated_long_leverage",
                    "isolated_short_leverage",
                )
                if field in canonical_arguments
            }
            active_precondition_facts = {
                "symbol": normalized_symbol,
                "current_margin_mode": "ISOLATED",
                "current_leverage": {"cross_leverage": "5"},
                "observed_at": 10,
            }
            active_risk_facts = {"symbol": normalized_symbol, "target": target}
        elif tool_name == "trade_set_margin_mode":
            target = {
                field: canonical_arguments[field]
                for field in ("margin_mode", "separated_type")
                if field in canonical_arguments
            }
            active_precondition_facts = {
                "symbol": normalized_symbol,
                "current_margin_mode": "ISOLATED",
                "observed_at": 10,
            }
            active_risk_facts = {"symbol": normalized_symbol, "target": target}
        elif tool_name == "trade_place_batch_orders":
            items = [
                {
                    "request_identity": {
                        "client_order_id": order["client_order_id"]
                    },
                    **{
                        field: order[field]
                        for field in (
                            "symbol",
                            "side",
                            "position_side",
                            "order_type",
                            "quantity",
                            "price",
                        )
                        if field in order
                    },
                }
                for order in canonical_arguments["orders"]
            ]
            active_precondition_facts = {
                "trading_mode": active_mode,
                "rules_version": "rules-v1",
            }
            active_risk_facts = {
                "market": active_market,
                "trading_mode": active_mode,
                "items": items,
            }
        elif tool_name == "trade_cancel_batch_orders":
            key = "order_ids" if "order_ids" in canonical_arguments else "client_order_ids"
            identity_key = "order_id" if key == "order_ids" else "client_order_id"
            items = [
                {"request_identity": {identity_key: value}, "status": "NEW"}
                for value in canonical_arguments[key]
            ]
            active_precondition_facts = {"items": items, "observed_at": 10}
            active_risk_facts = {"market": active_market, "items": items}
        elif tool_name == "trade_cancel_open_orders":
            selector = {
                "market": active_market,
                "scope": canonical_arguments["scope"],
                "order_kind": canonical_arguments["order_kind"],
                **(
                    {"symbol": normalized_symbol}
                    if "symbol" in canonical_arguments
                    else {}
                ),
            }
            active_precondition_facts = {
                "observed_count": 0,
                "observed_at": 10,
                "selector_digest": canonical_object_digest(selector),
            }
            active_risk_facts = {
                "scope": canonical_arguments["scope"],
                "order_kind": canonical_arguments["order_kind"],
                "observed_count": 0,
                "observed_at": 10,
                "dynamic_scope": True,
                **(
                    {"symbol": normalized_symbol}
                    if "symbol" in canonical_arguments
                    else {}
                ),
            }
        elif tool_name == "trade_place_conditional_order":
            active_precondition_facts = {
                "symbol": normalized_symbol,
                "rules_version": "rules-v1",
            }
            active_risk_facts = {
                field: canonical_arguments[field]
                for field in (
                    "symbol",
                    "side",
                    "position_side",
                    "quantity",
                    "trigger_price",
                    "price",
                )
                if field in canonical_arguments
            }
        elif tool_name in {
            "trade_cancel_conditional_order",
            "trade_modify_tp_sl",
        }:
            identity = {"order_id": canonical_arguments["order_id"]}
            active_precondition_facts = {
                "request_identity": identity,
                "current_status": "UNTRIGGERED",
                "observed_at": 10,
            }
            active_risk_facts = {"request_identity": identity}
            if tool_name == "trade_modify_tp_sl":
                active_risk_facts["trigger_price"] = canonical_arguments[
                    "trigger_price"
                ]
        elif tool_name == "trade_place_tp_sl":
            active_precondition_facts = {
                "position_snapshot": snapshot,
                "rules_version": "rules-v1",
            }
            active_risk_facts = {
                field: canonical_arguments[field]
                for field in (
                    "symbol",
                    "position_side",
                    "trigger_price",
                    "plan_type",
                    "quantity_mode",
                    "quantity",
                )
                if field in canonical_arguments
            }
        elif tool_name == "trade_close_positions":
            selector = {
                "market": "futures",
                "scope": canonical_arguments["scope"],
                **(
                    {"symbol": normalized_symbol}
                    if "symbol" in canonical_arguments
                    else {}
                ),
            }
            active_precondition_facts = {
                "observed_at": 10,
                "selector_digest": canonical_object_digest(selector),
                "position_snapshot": snapshot,
            }
            active_risk_facts = {
                "scope": "position",
                "observed_at": 10,
                "request_identity": {"position_id": position_id},
            }
        elif tool_name == "trade_adjust_position_margin":
            active_precondition_facts = {
                "position_snapshot": snapshot,
                "current_margin": "10",
                "observed_at": 10,
            }
            active_risk_facts = {
                "request_identity": {"position_id": position_id},
                "adjustment": canonical_arguments["adjustment"],
                "amount": canonical_arguments["amount"],
            }
        elif tool_name == "trade_set_auto_append_margin":
            active_precondition_facts = {
                "position_snapshot": snapshot,
                "current_enabled": False,
                "observed_at": 10,
            }
            active_risk_facts = {
                "request_identity": {"position_id": position_id},
                "target": {"enabled": canonical_arguments["enabled"]},
            }
        else:
            raise AssertionError(f"unsupported test tool: {tool_name}")

        if precondition_facts:
            snapshot_override = precondition_facts.get("position_snapshot")
            if isinstance(snapshot_override, dict) and isinstance(
                active_precondition_facts.get("position_snapshot"), dict
            ):
                active_precondition_facts["position_snapshot"] = {
                    **active_precondition_facts["position_snapshot"],
                    **snapshot_override,
                }
                precondition_facts = {
                    key: value
                    for key, value in precondition_facts.items()
                    if key != "position_snapshot"
                }
            active_precondition_facts.update(precondition_facts)
        if risk_facts:
            active_risk_facts.update(risk_facts)
        return build_prepared_mutation(
            tool_name=tool_name,
            action=_ACTIONS[tool_name],
            market=active_market,
            trading_mode=active_mode,
            canonical_arguments=canonical_arguments,
            route_fingerprint=_ROUTE_FINGERPRINT,
            credential_fingerprint=_CREDENTIAL_FINGERPRINT,
            precondition=Precondition(
                policy=_POLICIES[tool_name],
                digest="sha256:" + "1" * 64,
                observed_at=10,
                expires_at=20,
                facts=active_precondition_facts,
            ),
            risk_facts=active_risk_facts,
            reconciliation_template=reconciliation_template,
            binding_valid_until=30,
            resolved_valid_until=30,
            prepare_expires_at=20,
        )

    def _place_order(
        self,
        *,
        market: str = "spot",
        trading_mode: str = "live",
        symbol: str = "BTCUSDT",
        order_terms: dict[str, str] | None = None,
    ):
        arguments = {
            "market": market,
            "trading_mode": trading_mode,
            "symbol": symbol,
            "side": "BUY",
            "order_type": "MARKET",
            "quantity": "1",
            "client_order_id": "client-1",
            **(order_terms or {}),
        }
        if market == "futures":
            arguments["position_side"] = "LONG"
        return self._prepared(
            tool_name="trade_place_order",
            canonical_arguments=arguments,
            reconciliation_template={
                "strategy": "query_exact_identity",
                "read_tool": "account_get_orders",
                "arguments": {
                    "market": market,
                    "trading_mode": trading_mode,
                    "symbol": symbol,
                    "client_order_id": "client-1",
                },
                "expected": {
                    "symbol": symbol,
                    "client_order_id": "client-1",
                },
                "identity": {"client_order_id": "client-1"},
                "completeness": "deterministic",
            },
        )

    def _service(self, adapter: RecordingAccountAdapter):
        from weex_mcp.service import build_default_service

        return build_default_service(
            account_adapter=adapter,
            grant_consumer=NeverGrantConsumer(),
        )

    def test_service_exposes_host_private_reconciliation_method(self) -> None:
        from weex_mcp.service import McpService

        self.assertTrue(hasattr(McpService, "reconcile_mutation"))

    def test_spot_client_id_reuse_does_not_prove_placement(self) -> None:
        from tests.context_helpers import authenticated_context

        prepared = self._place_order()
        candidate = {
            "symbol": "BTCUSDT",
            "clientOrderId": "client-1",
            "orderId": "7",
            "status": "FILLED",
            "side": "BUY",
            "type": "MARKET",
            "origQty": "1.000",
            "executedQty": "0.5",
            "time": prepared.precondition.observed_at + 1,
        }
        cases = (
            ("stale creation", {"time": prepared.precondition.observed_at - 1}, False),
            ("update is not creation", {"time": None, "updateTime": 50}, False),
            ("future creation", {"time": 101}, False),
            ("wrong side", {"side": "SELL"}, False),
            ("wrong type", {"type": "LIMIT"}, False),
            ("wrong original quantity", {"origQty": "2", "executedQty": "1"}, False),
            ("missing original quantity", {"origQty": None, "executedQty": "1"}, False),
            ("invalid exchange identity", {"orderId": "0"}, False),
            ("plausible but unbound placement", {}, True),
        )
        for label, changes, matched in cases:
            with self.subTest(case=label):
                adapter = RecordingAccountAdapter(get_orders={"orders": {**candidate, **changes}})
                result = self._service(adapter).reconcile_mutation(
                    prepared_mutation=prepared,
                    invocation_context=authenticated_context(),
                    now_ms=100,
                )
                self.assertEqual(result.status, "UNRESOLVED")
                self.assertIsNone(result.result)
                self.assertIs(result.evidence["matched"], matched)
                self.assertEqual(
                    result.evidence["error_code"],
                    "identity_ambiguous" if matched else "state_mismatch",
                )

    def test_expired_spot_place_order_preserves_unattributed_read_evidence(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.trade_execution import canonical_payload_bytes

        adapter = RecordingAccountAdapter(
            get_orders={
                "market": "spot",
                "trading_mode": "live",
                "orders": {
                    "symbol": "BTCUSDT",
                    "clientOrderId": "client-1",
                    "orderId": "7",
                    "status": "NEW",
                    "side": "BUY",
                    "type": "MARKET",
                    "origQty": "1",
                    "time": 11,
                    "raw": {"secret": "must-not-escape"},
                },
            }
        )
        prepared = self._place_order()
        service = self._service(adapter)

        result = service.reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "UNRESOLVED")
        self.assertIsNone(result.result)
        self.assertEqual(result.observed_at, 100)
        self.assertEqual(
            adapter.calls,
            [
                (
                    "get_orders",
                    {
                        "market": "spot",
                        "trading_mode": "live",
                        "status": "single",
                        "client_order_id": "client-1",
                    },
                )
            ],
        )
        self.assertTrue(result.evidence["matched"])
        self.assertEqual(result.evidence["error_code"], "identity_ambiguous")
        serialized = json.dumps(result.to_dict(), sort_keys=True)
        self.assertNotIn("raw", serialized)
        self.assertNotIn("must-not-escape", serialized)
        digest_payload = {
            "tool_name": result.tool_name,
            "prepared_artifact_digest": result.prepared_artifact_digest,
            "status": result.status,
            "result": result.result,
            "observed_at": result.observed_at,
            "evidence": result.evidence,
        }
        expected_digest = hashlib.sha256(
            b"weex-mcp/reconciliation-evidence/v1\0"
            + canonical_payload_bytes(digest_payload)
        ).hexdigest()
        self.assertEqual(result.evidence_digest, f"sha256:{expected_digest}")

    def test_rejected_statuses_do_not_match_a_plausible_order_placement(self) -> None:
        from tests.context_helpers import authenticated_context

        prepared = self._place_order()
        for observed_status in (
            "REJECTED", "FAIL", "FAILED", "UNKNOWN_ORDER_STATUS", None, "CANCELED"
        ):
            with self.subTest(observed_status=observed_status):
                adapter = RecordingAccountAdapter(
                    get_orders={
                        "orders": {
                            "symbol": "BTCUSDT",
                            "clientOrderId": "client-1",
                            "orderId": "7",
                            "side": "BUY",
                            "type": "MARKET",
                            "origQty": "1",
                            "time": 11,
                            **({"status": observed_status} if observed_status else {}),
                        }
                    }
                )
                result = self._service(adapter).reconcile_mutation(
                    prepared_mutation=prepared,
                    invocation_context=authenticated_context(),
                    now_ms=100,
                )
                self.assertEqual(result.status, "UNRESOLVED")
                self.assertIs(result.evidence["matched"], observed_status == "CANCELED")
                self.assertEqual(
                    result.evidence["error_code"],
                    "identity_ambiguous" if observed_status == "CANCELED" else "state_mismatch",
                )

    def test_service_reconciliation_api_is_keyword_only_with_optional_clock(self) -> None:
        import inspect
        from unittest.mock import patch

        from tests.context_helpers import authenticated_context

        adapter = RecordingAccountAdapter(
            get_orders={
                "orders": {
                    "symbol": "BTCUSDT",
                    "clientOrderId": "client-1",
                    "status": "NEW",
                }
            }
        )
        service = self._service(adapter)
        signature = inspect.signature(service.reconcile_mutation)

        self.assertTrue(
            all(
                parameter.kind is inspect.Parameter.KEYWORD_ONLY
                for parameter in signature.parameters.values()
            )
        )
        self.assertIsNone(signature.parameters["now_ms"].default)
        with patch("weex_mcp.service.time.time", return_value=0.123):
            result = service.reconcile_mutation(
                prepared_mutation=self._place_order(),
                invocation_context=authenticated_context(),
            )
        self.assertEqual(result.observed_at, 123)

    def test_strict_mapping_round_trip_preserves_prepared_artifact_binding(self) -> None:
        from tests.context_helpers import authenticated_context

        adapter = RecordingAccountAdapter(
            get_orders={
                "orders": {
                    "symbol": "BTCUSDT",
                    "clientOrderId": "client-1",
                    "status": "NEW",
                }
            }
        )

        prepared = self._place_order()
        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared.to_dict(),
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.prepared_artifact_digest, prepared.prepared_artifact_digest)
        self.assertEqual(len(adapter.calls), 1)

    def test_tamper_extra_mapping_fields_and_binding_mismatches_fail_before_read(self) -> None:
        from dataclasses import replace

        from tests.context_helpers import authenticated_context

        adapter = RecordingAccountAdapter(get_orders={"orders": []})
        service = self._service(adapter)
        prepared = self._place_order()
        tampered = copy.deepcopy(prepared)
        tampered.reconciliation_template["read_tool"] = "account_get_positions"
        extra = prepared.to_dict()
        extra["intent_id"] = "caller-controlled"
        contexts = (
            authenticated_context(credential_fingerprint="fp_other"),
            authenticated_context(allowed_markets=frozenset({"futures"})),
        )
        route_context = authenticated_context()
        assert route_context.account_binding is not None
        route_context = replace(
            route_context,
            account_binding=replace(
                route_context.account_binding,
                route_fingerprint="sha256:" + "b" * 64,
            ),
        )

        with self.assertRaises(ValueError):
            service.reconcile_mutation(
                prepared_mutation=tampered,
                invocation_context=authenticated_context(),
                now_ms=100,
            )
        with self.assertRaises(ValueError):
            service.reconcile_mutation(
                prepared_mutation=extra,
                invocation_context=authenticated_context(),
                now_ms=100,
            )
        for context in contexts:
            with self.assertRaises(ValueError):
                service.reconcile_mutation(
                    prepared_mutation=prepared,
                    invocation_context=context,
                    now_ms=100,
                )
        with self.assertRaises(ValueError):
            service.reconcile_mutation(
                prepared_mutation=prepared,
                invocation_context=route_context,
                now_ms=100,
            )
        self.assertEqual(adapter.calls, [])

    def test_self_consistent_contract_invalid_artifacts_fail_before_read(self) -> None:
        from dataclasses import replace

        from tests.context_helpers import authenticated_context

        from weex_mcp.trade_execution import (
            _PREPARED_ARTIFACT_DOMAIN,
            Precondition,
            _domain_digest,
            _execution_binding_digest,
            build_prepared_mutation,
        )

        base = self._place_order()

        def rebuild(
            *,
            canonical_arguments=None,
            precondition_facts=None,
            risk_facts=None,
        ):
            precondition = Precondition(
                policy=base.precondition.policy,
                digest=base.precondition.digest,
                observed_at=base.precondition.observed_at,
                expires_at=base.precondition.expires_at,
                facts=(
                    base.precondition.facts
                    if precondition_facts is None
                    else precondition_facts
                ),
            )
            return build_prepared_mutation(
                tool_name=base.tool_name,
                action=base.action,
                market=base.market,
                trading_mode=base.trading_mode,
                canonical_arguments=(
                    base.canonical_arguments
                    if canonical_arguments is None
                    else canonical_arguments
                ),
                route_fingerprint=base.route_fingerprint,
                credential_fingerprint=base.credential_fingerprint,
                precondition=precondition,
                risk_facts=base.risk_facts if risk_facts is None else risk_facts,
                reconciliation_template=base.reconciliation_template,
                binding_valid_until=30,
                resolved_valid_until=30,
                prepare_expires_at=20,
            )

        invalid_contract = replace(base, contract_version="2")
        invalid_contract = replace(
            invalid_contract,
            execution_binding_digest=_execution_binding_digest(
                contract_version=invalid_contract.contract_version,
                tool_name=invalid_contract.tool_name,
                action=invalid_contract.action,
                market=invalid_contract.market,
                trading_mode=invalid_contract.trading_mode,
                canonical_arguments_digest=invalid_contract.canonical_arguments_digest,
                route_fingerprint=invalid_contract.route_fingerprint,
                credential_fingerprint=invalid_contract.credential_fingerprint,
                precondition=invalid_contract.precondition,
            ),
            prepared_artifact_digest="",
        )
        invalid_contract = replace(
            invalid_contract,
            prepared_artifact_digest=_domain_digest(
                _PREPARED_ARTIFACT_DOMAIN,
                invalid_contract.to_dict(include_artifact_digest=False),
            ),
        )
        invalid_canonical = rebuild(
            canonical_arguments={
                **base.canonical_arguments,
                "unexpected": "caller-controlled",
            }
        )
        invalid_facts = rebuild(
            precondition_facts={
                key: value
                for key, value in base.precondition.facts.items()
                if key != "rules_version"
            }
        )
        invalid_risk = rebuild(
            risk_facts={
                key: value
                for key, value in base.risk_facts.items()
                if key != "quantity"
            }
        )
        invalid_fact_value = rebuild(
            precondition_facts={
                **base.precondition.facts,
                "rules_version": "",
            }
        )
        invalid_risk_value = rebuild(
            risk_facts={**base.risk_facts, "quantity": "0"}
        )
        adapter = RecordingAccountAdapter(get_orders={"orders": []})
        service = self._service(adapter)

        cases = (
            (invalid_contract, "contract version"),
            (invalid_canonical, "direct mutation arguments"),
            (invalid_facts, "precondition facts"),
            (invalid_risk, "risk facts"),
            (invalid_fact_value, "rules_version"),
            (invalid_risk_value, "quantity"),
        )
        for prepared, message in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    service.reconcile_mutation(
                        prepared_mutation=prepared,
                        invocation_context=authenticated_context(),
                        now_ms=100,
                    )
        self.assertEqual(adapter.calls, [])

    def test_futures_client_identity_searches_open_and_history_and_fails_closed(self) -> None:
        from tests.context_helpers import authenticated_context

        prepared = self._place_order(market="futures")

        def response(call: dict[str, Any]) -> dict[str, Any]:
            if call["status"] == "open":
                return {
                    "orders": [
                        {
                            "symbol": "BTCUSDT",
                            "clientOrderId": "client-1",
                            "status": "NEW",
                        }
                    ]
                }
            return {
                "orders": [
                    {
                        "symbol": "BTCUSDT",
                        "clientOrderId": "client-1",
                        "status": "FILLED",
                    }
                ]
            }

        adapter = RecordingAccountAdapter(get_orders=response)
        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "UNRESOLVED")
        self.assertEqual(result.evidence["error_code"], "identity_ambiguous")
        self.assertEqual(
            [call[1]["status"] for call in adapter.calls],
            ["open", "history"],
        )
        self.assertEqual(adapter.calls[0][1]["page"], "0")
        self.assertEqual(adapter.calls[0][1]["limit"], "100")
        self.assertEqual(adapter.calls[1][1]["page"], "0")
        self.assertEqual(adapter.calls[1][1]["limit"], "100")

    def test_futures_limit_evidence_checks_order_terms(self) -> None:
        from tests.context_helpers import authenticated_context

        prepared = self._place_order(
            market="futures",
            order_terms={
                "order_type": "LIMIT",
                "price": "100",
                "time_in_force": "GTC",
                "tp_trigger_price": "110",
                "tp_working_type": "MARK_PRICE",
            },
        )
        candidate = {
            "symbol": "BTCUSDT",
            "clientOrderId": "client-1",
            "orderId": "7",
            "status": "NEW",
            "side": "BUY",
            "positionSide": "LONG",
            "type": "LIMIT",
            "origQty": "1",
            "price": "100.00",
            "timeInForce": "GTC",
            "tpTriggerPrice": "110.00",
            "TpWorkingType": "MARK_PRICE",
            "time": 11,
        }
        cases = (
            ("wrong position side", {"positionSide": "SHORT"}, False),
            ("wrong limit price", {"price": "102"}, False),
            ("wrong time in force", {"timeInForce": "IOC"}, False),
            ("wrong take-profit trigger", {"tpTriggerPrice": "109"}, False),
            ("missing take-profit trigger source", {"TpWorkingType": None}, False),
            ("matching terms without attribution", {}, True),
        )
        for label, changes, matched in cases:
            with self.subTest(case=label):
                adapter = RecordingAccountAdapter(
                    get_orders=lambda call, row={**candidate, **changes}: {
                        "orders": [row] if call["status"] == "open" else [],
                    },
                )
                result = self._service(adapter).reconcile_mutation(
                    prepared_mutation=prepared,
                    invocation_context=authenticated_context(),
                    now_ms=100,
                )
                self.assertEqual(result.status, "UNRESOLVED")
                self.assertIs(result.evidence["matched"], matched)
                self.assertEqual(
                    result.evidence["error_code"],
                    "identity_ambiguous" if matched else "state_mismatch",
                )

    def test_futures_history_cap_leaves_a_matching_order_unresolved(self) -> None:
        from tests.context_helpers import authenticated_context

        adapter = RecordingAccountAdapter(
            get_orders=lambda call: {
                "orders": [
                    {
                        "symbol": "BTCUSDT", "clientOrderId": client_id, "status": "FILLED",
                        "orderId": "7", "side": "BUY", "positionSide": "LONG",
                        "type": "MARKET", "origQty": "1", "time": 11,
                    }
                    for client_id in ["client-1", *(f"other-{index}" for index in range(99))]
                ] if call["status"] == "history" else []
            }
        )
        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=self._place_order(market="futures"),
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "UNRESOLVED")
        self.assertTrue(result.evidence["matched"])
        self.assertFalse(result.evidence["search_complete"])
        self.assertEqual(result.evidence["error_code"], "search_incomplete")

    def test_demo_history_matches_the_account_display_symbol(self) -> None:
        from tests.context_helpers import authenticated_context

        adapter = RecordingAccountAdapter(get_orders={
            "orders": [{
                "symbol": "BTCUSDT", "clientOrderId": "client-1", "status": "NEW",
                "orderId": "7", "side": "BUY", "positionSide": "LONG",
                "type": "MARKET", "origQty": "1", "time": 11,
            }]
        })
        prepared = self._place_order(market="futures", trading_mode="demo", symbol="BTCSUSDT")
        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "UNRESOLVED")
        self.assertTrue(result.evidence["matched"])
        self.assertEqual(result.evidence["error_code"], "identity_ambiguous")
        self.assertEqual(result.evidence["observation"]["symbol"], "BTCUSDT")

    def test_official_demo_does_not_match_a_distinct_token_with_a_trailing_s(self) -> None:
        from tests.context_helpers import authenticated_context

        adapter = RecordingAccountAdapter(get_orders={
            "orders": [{
                "symbol": "ENUSDT", "clientOrderId": "client-1", "status": "NEW",
                "orderId": "7", "side": "BUY", "positionSide": "LONG",
                "type": "MARKET", "origQty": "1", "time": 11,
            }]
        })
        adapter.futures_base_url = "https://api-sim.weex.com"
        prepared = self._place_order(market="futures", trading_mode="demo", symbol="ENSUSDT")
        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "UNRESOLVED")
        self.assertFalse(result.evidence["matched"])
        self.assertEqual(result.evidence["error_code"], "state_mismatch")
        self.assertEqual(result.evidence["observation"]["symbol"], "ENUSDT")

    def test_official_demo_full_standard_history_page_is_incomplete(self) -> None:
        from tests.context_helpers import authenticated_context

        adapter = RecordingAccountAdapter(get_orders={
            "orders": [{
                "symbol": "ENSUSDT", "clientOrderId": client_id, "status": "NEW",
                "orderId": str(index + 1), "side": "BUY", "positionSide": "LONG",
                "type": "MARKET", "origQty": "1", "time": 11,
            } for index, client_id in enumerate(["client-1", *(f"other-{i}" for i in range(99))])]
        })
        adapter.futures_base_url = "https://api-sim.weex.com"
        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=self._place_order(market="futures", trading_mode="demo", symbol="ENSUSDT"),
            invocation_context=authenticated_context(),
            now_ms=100,
        )
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(str(adapter.calls[0][1]["limit"]), "100")
        self.assertEqual(result.status, "UNRESOLVED")
        self.assertFalse(result.evidence["search_complete"])
        self.assertEqual(result.evidence["error_code"], "search_incomplete")

    def test_absence_pagination_uncertainty_and_read_error_are_unresolved(self) -> None:
        from tests.context_helpers import authenticated_context

        prepared = self._place_order(market="futures")
        cases = (
            (lambda _call: {"orders": []}, "identity_not_found"),
            (
                lambda call: {
                    "orders": [
                        {
                            "symbol": "ETHUSDT",
                            "clientOrderId": f"other-{index}",
                            "status": "NEW",
                        }
                        for index in range(
                            100 if call["status"] == "open" else 0
                        )
                    ]
                },
                "search_incomplete",
            ),
            (RuntimeError("credential text must not escape"), "read_failed"),
        )

        for response, error_code in cases:
            with self.subTest(error_code=error_code):
                adapter = RecordingAccountAdapter(get_orders=response)
                result = self._service(adapter).reconcile_mutation(
                    prepared_mutation=prepared,
                    invocation_context=authenticated_context(),
                    now_ms=100,
                )
                self.assertEqual(result.status, "UNRESOLVED")
                self.assertIsNone(result.result)
                self.assertEqual(result.evidence["error_code"], error_code)
                self.assertNotIn(
                    "credential text",
                    json.dumps(result.to_dict(), sort_keys=True),
                )

    def test_cancel_state_only_resolves_when_unique_observation_matches(self) -> None:
        from tests.context_helpers import authenticated_context

        prepared = self._prepared(
            tool_name="trade_cancel_order",
            canonical_arguments={
                "market": "spot",
                "trading_mode": "live",
                "order_id": "7",
            },
            reconciliation_template={
                "strategy": "query_exact_identity",
                "read_tool": "account_get_orders",
                "arguments": {
                    "market": "spot",
                    "trading_mode": "live",
                    "order_id": "7",
                },
                "expected": {"order_id": "7", "status": "CANCELED"},
                "identity": {"order_id": "7"},
                "completeness": "state_based",
            },
        )
        statuses = iter(("CANCELLED", "NEW"))
        adapter = RecordingAccountAdapter(
            get_orders=lambda _call: {
                "orders": {"orderId": "7", "status": next(statuses)}
            }
        )
        service = self._service(adapter)

        accepted = service.reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )
        mismatch = service.reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=101,
        )

        self.assertEqual(accepted.status, "RESOLVED_ACCEPTED")
        self.assertEqual(mismatch.status, "UNRESOLVED")
        self.assertEqual(mismatch.evidence["error_code"], "state_mismatch")

    def test_reused_algo_id_does_not_prove_conditional_placement(self) -> None:
        from tests.context_helpers import authenticated_context

        identity = {"client_algo_id": "algo-1"}
        prepared = self._prepared(
            tool_name="trade_place_conditional_order",
            canonical_arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "position_side": "LONG",
                "conditional_type": "STOP_MARKET",
                "quantity": "1",
                "trigger_price": "100",
                **identity,
            },
            reconciliation_template={
                "strategy": "query_exact_identity",
                "read_tool": "account_get_conditional_orders",
                "arguments": {
                    "market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", **identity,
                },
                "expected": {"symbol": "BTCUSDT", **identity},
                "identity": identity,
                "completeness": "deterministic",
            },
        )
        observation = {
            "symbol": "BTCUSDT",
            "algoId": "9",
            "clientAlgoId": "algo-1",
            "algoStatus": "UNTRIGGERED",
            "side": "BUY",
            "positionSide": "LONG",
            "orderType": "MARKET",
            "quantity": "1",
            "triggerPrice": "100.0",
            "createTime": 11,
        }
        adapter = RecordingAccountAdapter(
            get_conditional_orders=lambda call: {
                "conditional_orders": [observation] if call["status"] == "open" else [],
                "has_more": False,
            },
        )
        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )
        self.assertEqual(result.status, "UNRESOLVED")
        self.assertIsNone(result.result)
        self.assertFalse(result.evidence["matched"])
        self.assertTrue(result.evidence["search_complete"])
        self.assertEqual(result.evidence["error_code"], "identity_ambiguous")
        self.assertEqual(result.evidence["observation"]["order_id"], "9")

    def test_conditional_modify_uses_valid_internal_selectors(self) -> None:
        from tests.context_helpers import authenticated_context

        prepared = self._prepared(
            tool_name="trade_modify_tp_sl",
            canonical_arguments={
                "market": "futures",
                "trading_mode": "live",
                "order_id": "9",
                "trigger_price": "101",
                "execute_price": "100.5",
                "trigger_price_type": "MARK_PRICE",
            },
            reconciliation_template={
                "strategy": "query_state",
                "read_tool": "account_get_conditional_orders",
                "arguments": {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "9",
                },
                "expected": {"order_id": "9", "trigger_price": "101"},
                "identity": {"order_id": "9"},
                "completeness": "state_based",
            },
        )
        observation = {
            "algoId": "9",
            "triggerPrice": "101.0",
            "algoStatus": "UNTRIGGERED",
            "price": "100.500",
            "workingType": "MARK_PRICE",
        }
        adapter = RecordingAccountAdapter(
            get_conditional_orders=lambda call: {
                "conditional_orders": [observation] if call["status"] == "open" else [],
                **(
                    {"has_more": False}
                    if call["status"] == "history"
                    else {}
                ),
            }
        )

        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "RESOLVED_ACCEPTED")
        self.assertEqual(
            adapter.calls,
            [
                (
                    "get_conditional_orders",
                    {
                        "market": "futures",
                        "trading_mode": "live",
                        "status": "open",
                        "page": "1",
                        "limit": "100",
                    },
                ),
                (
                    "get_conditional_orders",
                    {
                        "market": "futures",
                        "trading_mode": "live",
                        "status": "history",
                        "limit": "1000",
                    },
                ),
            ],
        )
        for field, value in (("price", "99"), ("workingType", "CONTRACT_PRICE")):
            with self.subTest(field=field):
                previous = observation[field]
                observation[field] = value
                mismatch = self._service(adapter).reconcile_mutation(
                    prepared_mutation=prepared,
                    invocation_context=authenticated_context(),
                    now_ms=101,
                )
                self.assertEqual(mismatch.status, "UNRESOLVED")
                self.assertEqual(mismatch.evidence["error_code"], "state_mismatch")
                observation[field] = previous

    def test_zero_trigger_and_leverage_observations_are_invalid_response(self) -> None:
        from tests.context_helpers import authenticated_context

        modify = self._prepared(
            tool_name="trade_modify_tp_sl",
            canonical_arguments={
                "market": "futures",
                "trading_mode": "live",
                "order_id": "9",
                "trigger_price": "101",
            },
            reconciliation_template={
                "strategy": "query_state",
                "read_tool": "account_get_conditional_orders",
                "arguments": {
                    "market": "futures",
                    "trading_mode": "live",
                    "order_id": "9",
                },
                "expected": {"order_id": "9", "trigger_price": "101"},
                "identity": {"order_id": "9"},
                "completeness": "state_based",
            },
        )
        target = {"margin_mode": "CROSS", "leverage": "10"}
        leverage = self._prepared(
            tool_name="trade_update_leverage",
            canonical_arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                **target,
            },
            reconciliation_template={
                "strategy": "query_state",
                "read_tool": "account_get_symbol_config",
                "arguments": {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                },
                "expected": {"target": target},
                "identity": {"symbol": "BTCUSDT"},
                "completeness": "partial",
            },
            risk_facts={"symbol": "BTCUSDT", "target": target},
        )
        adapter = RecordingAccountAdapter(
            get_conditional_orders=lambda call: {
                "conditional_orders": (
                    [{"algoId": "9", "triggerPrice": "0"}]
                    if call["status"] == "open"
                    else []
                ),
                **(
                    {"has_more": False}
                    if call["status"] == "history"
                    else {}
                ),
            },
            get_symbol_config={
                "symbol_configs": [
                    {
                        "symbol": "BTCUSDT",
                        "marginType": "CROSS",
                        "crossLeverage": "0",
                    }
                ]
            },
        )
        service = self._service(adapter)

        for prepared in (modify, leverage):
            result = service.reconcile_mutation(
                prepared_mutation=prepared,
                invocation_context=authenticated_context(),
                now_ms=100,
            )
            self.assertEqual(result.status, "UNRESOLVED")
            self.assertFalse(result.evidence["matched"])
            self.assertIsNone(result.evidence["observation"])
            self.assertEqual(result.evidence["error_code"], "invalid_response")

    def test_partial_state_match_remains_unresolved(self) -> None:
        from tests.context_helpers import authenticated_context

        target = {"margin_mode": "CROSS", "leverage": "10"}
        prepared = self._prepared(
            tool_name="trade_update_leverage",
            canonical_arguments={
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                **target,
            },
            reconciliation_template={
                "strategy": "query_state",
                "read_tool": "account_get_symbol_config",
                "arguments": {
                    "market": "futures",
                    "trading_mode": "live",
                    "symbol": "BTCUSDT",
                },
                "expected": {"target": target},
                "identity": {"symbol": "BTCUSDT"},
                "completeness": "partial",
            },
            risk_facts={"symbol": "BTCUSDT", "target": target},
        )
        adapter = RecordingAccountAdapter(
            get_symbol_config={
                "symbol_configs": [
                    {
                        "symbol": "BTCUSDT",
                        "marginType": "CROSSED",
                        "crossLeverage": "10.0",
                    }
                ]
            }
        )

        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "UNRESOLVED")
        self.assertTrue(result.evidence["matched"])
        self.assertIsNone(result.evidence["error_code"])

    def test_partial_position_queries_translate_internal_only_fields(self) -> None:
        from tests.context_helpers import authenticated_context

        close = self._prepared(
            tool_name="trade_close_positions",
            canonical_arguments={
                "market": "futures",
                "trading_mode": "live",
                "scope": "position",
                "position_id": "7",
            },
            reconciliation_template={
                "strategy": "query_state",
                "read_tool": "account_get_positions",
                "arguments": {
                    "market": "futures",
                    "trading_mode": "live",
                    "scope": "position",
                    "position_id": "7",
                },
                "expected": {"position_id": "7", "status": "closed"},
                "identity": {"position_id": "7"},
                "completeness": "partial",
            },
        )
        auto_append = self._prepared(
            tool_name="trade_set_auto_append_margin",
            canonical_arguments={
                "market": "futures",
                "trading_mode": "live",
                "position_id": "7",
                "enabled": True,
            },
            reconciliation_template={
                "strategy": "query_state",
                "read_tool": "account_get_position",
                "arguments": {
                    "market": "futures",
                    "trading_mode": "live",
                    "position_id": "7",
                },
                "expected": {"position_id": "7", "enabled": True},
                "identity": {"position_id": "7"},
                "completeness": "partial",
            },
            precondition_facts={
                "position_snapshot": {
                    "position_id": "7",
                    "symbol": "BTCUSDT",
                }
            },
        )
        adapter = RecordingAccountAdapter(
            get_positions={
                "positions": [
                    {"positionId": "7", "symbol": "BTCUSDT", "size": "0"}
                ]
            },
            get_position={
                "positions": [
                    {
                        "positionId": "7",
                        "symbol": "BTCUSDT",
                        "isAutoAppendIsolatedMargin": True,
                    }
                ]
            },
        )
        service = self._service(adapter)

        close_result = service.reconcile_mutation(
            prepared_mutation=close,
            invocation_context=authenticated_context(),
            now_ms=100,
        )
        auto_result = service.reconcile_mutation(
            prepared_mutation=auto_append,
            invocation_context=authenticated_context(),
            now_ms=101,
        )

        self.assertEqual(close_result.status, "UNRESOLVED")
        self.assertTrue(close_result.evidence["matched"])
        self.assertEqual(auto_result.status, "UNRESOLVED")
        self.assertTrue(auto_result.evidence["matched"])
        self.assertEqual(
            adapter.calls,
            [
                (
                    "get_positions",
                    {
                        "market": "futures",
                        "trading_mode": "live",
                        "symbol": None,
                    },
                ),
                (
                    "get_position",
                    {
                        "market": "futures",
                        "trading_mode": "live",
                        "symbol": "BTCUSDT",
                    },
                ),
            ],
        )

    def test_per_item_placement_checks_each_leg_and_keeps_group_unresolved(self) -> None:
        from tests.context_helpers import authenticated_context

        orders = [
            {
                "symbol": "BTCUSDT",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": str(index),
                "client_order_id": client_id,
            }
            for index, client_id in enumerate(("batch-1", "batch-2"), start=1)
        ]
        items = [
            {
                "index": index,
                "identity": {"client_order_id": order["client_order_id"]},
                "reconciliation": {
                    "strategy": "query_exact_identity",
                    "read_tool": "account_get_orders",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "symbol": "BTCUSDT",
                        "client_order_id": order["client_order_id"],
                    },
                    "expected": {
                        "symbol": "BTCUSDT",
                        "client_order_id": order["client_order_id"],
                    },
                    "identity": {
                        "client_order_id": order["client_order_id"]
                    },
                    "completeness": "deterministic",
                },
            }
            for index, order in enumerate(orders)
        ]
        prepared = self._prepared(
            tool_name="trade_place_batch_orders",
            canonical_arguments={
                "market": "spot",
                "trading_mode": "live",
                "orders": orders,
            },
            reconciliation_template={
                "strategy": "per_item",
                "completeness": "partial",
                "items": items,
            },
        )
        adapter = RecordingAccountAdapter(
            get_orders=lambda call: {
                "orders": {
                    "symbol": "BTCUSDT",
                    "clientOrderId": call["client_order_id"],
                    "status": "NEW",
                    "orderId": "7" if call["client_order_id"] == "batch-1" else "8",
                    "side": "BUY",
                    "type": "MARKET",
                    "origQty": "1.00",
                    "time": 11,
                }
            }
        )

        result = self._service(adapter).reconcile_mutation(
            prepared_mutation=prepared,
            invocation_context=authenticated_context(),
            now_ms=100,
        )

        self.assertEqual(result.status, "UNRESOLVED")
        self.assertEqual(result.evidence["kind"], "per_item")
        self.assertEqual(
            [(item["query"]["matched"], item["query"]["error_code"]) for item in result.evidence["items"]],
            [(True, "identity_ambiguous"), (False, "state_mismatch")],
        )

    def test_manual_dynamic_and_margin_delta_never_read(self) -> None:
        from tests.context_helpers import authenticated_context

        cases = (
            self._prepared(
                tool_name="trade_cancel_open_orders",
                canonical_arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "scope": "all",
                    "order_kind": "normal",
                },
                reconciliation_template={
                    "strategy": "manual_review",
                    "reason": "dynamic_execution_set",
                    "selector": {
                        "market": "futures",
                        "scope": "all",
                        "order_kind": "normal",
                    },
                    "identity": {"scope": "all", "order_kind": "normal"},
                    "completeness": "unprovable",
                },
            ),
            self._prepared(
                tool_name="trade_adjust_position_margin",
                canonical_arguments={
                    "market": "futures",
                    "trading_mode": "live",
                    "isolated_position_id": "7",
                    "adjustment": "increase",
                    "amount": "10",
                },
                reconciliation_template={
                    "strategy": "manual_review",
                    "reason": "concurrent_delta_causality",
                    "selector": {
                        "market": "futures",
                        "position_id": "7",
                        "adjustment": "increase",
                        "amount": "10",
                    },
                    "identity": {"position_id": "7"},
                    "completeness": "unprovable",
                },
            ),
        )
        adapter = RecordingAccountAdapter()
        service = self._service(adapter)

        for prepared in cases:
            result = service.reconcile_mutation(
                prepared_mutation=prepared,
                invocation_context=authenticated_context(),
                now_ms=100,
            )
            self.assertEqual(result.status, "MANUAL_REVIEW_REQUIRED")
            self.assertIsNone(result.result)
            self.assertEqual(result.evidence["kind"], "manual")
        self.assertEqual(adapter.calls, [])

    def test_reconciliation_does_not_change_public_tool_listing(self) -> None:
        adapter = RecordingAccountAdapter(get_orders={"orders": []})
        service = self._service(adapter)

        before = service.registry.list_tools()
        after = service.registry.list_tools()

        self.assertEqual(before, after)
        self.assertNotIn(
            "reconcile_mutation",
            {tool["name"] for tool in after},
        )


if __name__ == "__main__":
    unittest.main()
