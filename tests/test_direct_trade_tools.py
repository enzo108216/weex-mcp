from __future__ import annotations

import hashlib
import json
import time
import unittest

DIRECT_TOOLS = {
    "trade_place_order",
    "trade_cancel_order",
    "trade_update_leverage",
    "trade_set_margin_mode",
    "trade_place_batch_orders",
    "trade_cancel_batch_orders",
    "trade_cancel_open_orders",
    "trade_place_conditional_order",
    "trade_cancel_conditional_order",
    "trade_place_tp_sl",
    "trade_modify_tp_sl",
    "trade_close_positions",
    "trade_adjust_position_margin",
    "trade_set_auto_append_margin",
}

# T7 migration fixture: these names must remain absent from public discovery/dispatch.
LEGACY_TRADE_TOOLS = {
    "trade_preview_order",
    "trade_confirm_order",
    "trade_preview_cancel_order",
    "trade_confirm_cancel_order",
    "trade_preview_leverage",
    "trade_confirm_leverage",
    "trade_preview_margin_mode",
    "trade_confirm_margin_mode",
    "trade_preview_batch_order",
    "trade_confirm_batch_order",
    "trade_preview_batch_cancel",
    "trade_confirm_batch_cancel",
    "trade_preview_cancel_scope",
    "trade_confirm_cancel_scope",
    "trade_preview_conditional_order",
    "trade_confirm_conditional_order",
    "trade_preview_conditional_cancel",
    "trade_confirm_conditional_cancel",
    "trade_preview_tp_sl",
    "trade_confirm_tp_sl",
    "trade_preview_close_positions",
    "trade_confirm_close_positions",
    "trade_preview_position_margin",
    "trade_confirm_position_margin",
    "trade_preview_auto_append_margin",
    "trade_confirm_auto_append_margin",
}

FORBIDDEN_PUBLIC_ARGUMENTS = {
    "credential",
    "permissions",
    "confirmation",
    "preview_id",
    "approval_token",
    "delegated_authorization",
    "expected_environment",
}

DIRECT_SCHEMA_DIGESTS = {
    "trade_place_order": ("sha256:eba9e7f823fbd0fd59e4cdfea0688c1d8d6d87ed213f38c860faf6f56fcf252c", "sha256:f715ca8109e4f33824d3d83e50a539a828b9e0264801f573d1aceda6b2294724"),
    "trade_cancel_order": ("sha256:9b0a8f8ea994a815a1dabe372cb203a30b4b06c0067365bb3c2b2d72b60a8411", "sha256:b993df7df8a68d09a42b700ea3b78521f8fa02ce635af913e6ae76c6a5eb4e34"),
    "trade_update_leverage": ("sha256:eaee1636d827f04c17a5f8ab53db231e4b14a2a1357a8395f2fe6703a9b3224e", "sha256:230fa5fa4a4bc7df9995fd22a84f4b2069f112697a7b1e0b7fbbc29e352a18f3"),
    "trade_set_margin_mode": ("sha256:3a25d8b52fb77e95ff9a3dbfcd87f641889f616b98d51d64f62ab42ceba2ab41", "sha256:aac8e81a530cff6d7f275c5203ecacee2f4481f6150b2eb765da8f31a1feaf73"),
    "trade_place_batch_orders": ("sha256:78f946918511e30ee41698e363da60ca916d87ec60719eff96dcd39a86a05336", "sha256:e20192ec60035eebda31116e0f791a1ea6fd7a8cefad14d7d919a9459e909b55"),
    "trade_cancel_batch_orders": ("sha256:5c88e8b148a7a984c10e10eacd5a93ada14235d360d224d7505e4cc165032132", "sha256:38dd476bcf159361cfac066ad02603d21098f74b6afeda8858cfbc1ad484807d"),
    "trade_cancel_open_orders": ("sha256:84394cbeb3445837c2633bb4fc17acf0868addafe66f8cbe1fbf403dffbea237", "sha256:dba40078169b6f9a1fe73d2da94c9442010ecfc1ec34ef4afbe619061e21a64a"),
    "trade_place_conditional_order": ("sha256:2776392cbb6fd323fe948c5273024d41786ec73f7ef5a3dbf61a82d259eac144", "sha256:13216af0474601e45aec7550d91c9b871ee636826c329678043dbf4febf50d98"),
    "trade_cancel_conditional_order": ("sha256:c5f9b657579a15e02702d0769e05890670c45945cb7da8453323e74791a701aa", "sha256:759c287b8636e263edb3323e5af5177d3657347d8929b79da8ff05752e5bfbc4"),
    "trade_place_tp_sl": ("sha256:a65be9d2e957a02afc1ef9f5c2877e4d29efa73b0cb44d8bb4dbe0e9e630fc29", "sha256:fc96f309de8a58a1024a92937e5caca44d390b7730062a871cb9adea93368398"),
    "trade_modify_tp_sl": ("sha256:f99cead5a443b56130eba0efa983df01e8b8fdf25c3a56837658780333c0a858", "sha256:496d7161eaa68c7d44901deebe3221ebdadaaf6e1517559be5ed1789206bc40a"),
    "trade_close_positions": ("sha256:f14d168487990f8a998459574f9bacbb432e6ed344e2d22e80eb0b2fbd91acb1", "sha256:a9a89a47518ae54398f2886b6e3a86c3623da82f6801a5de2c0dc3502144ce10"),
    "trade_adjust_position_margin": ("sha256:379f26e0ee38e7c4725d8df5961c248cf43e5baf7d1501a62e83d897fdc5785c", "sha256:357475237c429c7578116bb2fb01e4b60d78d6308ffa92282af2926e1dc41d8b"),
    "trade_set_auto_append_margin": ("sha256:eca85e6f3aa920349bf82875f7ea72b573fd6102c20ab3acddea42ee68cb6782", "sha256:50c4e6e691be10ceec090fa65703ffa3ca1c0af1809a17588cedddbeb7b07e60"),
}

DIRECT_ARGUMENTS = {
    "trade_place_order": {"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY", "position_side": "LONG", "order_type": "MARKET", "quantity": "1", "client_order_id": "client-1"},
    "trade_cancel_order": {"market": "futures", "trading_mode": "live", "order_id": "1"},
    "trade_update_leverage": {"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "cross_leverage": "3"},
    "trade_set_margin_mode": {"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "margin_mode": "CROSS"},
    "trade_place_batch_orders": {"market": "futures", "trading_mode": "live", "orders": [{"symbol": "BTCUSDT", "side": "BUY", "position_side": "LONG", "order_type": "MARKET", "quantity": "1", "client_order_id": "batch-1"}]},
    "trade_cancel_batch_orders": {"market": "futures", "trading_mode": "live", "order_ids": ["1"]},
    "trade_cancel_open_orders": {"market": "futures", "trading_mode": "live", "order_kind": "normal", "scope": "symbol", "symbol": "BTCUSDT"},
    "trade_place_conditional_order": {"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "side": "BUY", "position_side": "LONG", "conditional_type": "STOP_MARKET", "quantity": "1", "trigger_price": "100", "client_algo_id": "algo-1"},
    "trade_cancel_conditional_order": {"market": "futures", "trading_mode": "live", "order_id": "2"},
    "trade_place_tp_sl": {"market": "futures", "trading_mode": "live", "symbol": "BTCUSDT", "client_algo_id": "algo-2", "plan_type": "TAKE_PROFIT", "trigger_price": "100", "position_side": "LONG", "quantity_mode": "exact", "quantity": "1"},
    "trade_modify_tp_sl": {"market": "futures", "trading_mode": "live", "order_id": "2", "trigger_price": "101"},
    "trade_close_positions": {"market": "futures", "trading_mode": "live", "scope": "position", "position_id": "7"},
    "trade_adjust_position_margin": {"market": "futures", "trading_mode": "live", "isolated_position_id": "7", "amount": "1", "adjustment": "increase"},
    "trade_set_auto_append_margin": {"market": "futures", "trading_mode": "live", "position_id": "7", "enabled": True},
}


def _schema_field_names(value):
    names = set()
    if isinstance(value, dict):
        properties = value.get("properties")
        if isinstance(properties, dict):
            names.update(properties)
        required = value.get("required")
        if isinstance(required, list):
            names.update(item for item in required if isinstance(item, str))
        for nested in value.values():
            names.update(_schema_field_names(nested))
    elif isinstance(value, list):
        for nested in value:
            names.update(_schema_field_names(nested))
    return names


def _schema_digest(value):
    def strip_descriptions(item):
        if isinstance(item, list):
            return [strip_descriptions(value) for value in item]
        if isinstance(item, dict):
            return {
                key: strip_descriptions(value)
                for key, value in item.items()
                if key != "description"
            }
        return item

    encoded = json.dumps(
        strip_descriptions(value),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return f"sha256:{hashlib.sha256(encoded).hexdigest()}"


class DirectTradeCatalogTests(unittest.TestCase):
    def _registry(self):
        from weex_mcp.tool_registry import build_default_registry

        return build_default_registry(
            enabled_modules={"market", "account", "partner", "trade"},
        )

    def test_catalog_replaces_legacy_trade_aliases_with_14_direct_tools(self) -> None:
        registry = self._registry()
        names = {tool["name"] for tool in registry.list_tools()}

        self.assertEqual(names & DIRECT_TOOLS, DIRECT_TOOLS)
        self.assertFalse(names & LEGACY_TRADE_TOOLS)
        self.assertEqual(len(names), 45)

    def test_private_tool_schemas_have_no_public_credentials_or_control_refs(self) -> None:
        registry = self._registry()

        for tool in registry.list_tools():
            metadata = tool.get("_meta", {}).get("com.weex/mcp", {})
            if metadata.get("module") not in {"account", "partner", "trade"}:
                continue
            with self.subTest(tool=tool["name"]):
                names = _schema_field_names(tool["inputSchema"])
                self.assertFalse(names & FORBIDDEN_PUBLIC_ARGUMENTS)
                self.assertFalse(
                    {name for name in names if name.startswith("acknowledge")}
                )

    def test_direct_tools_publish_exact_write_annotations_and_typed_outputs(self) -> None:
        registry = self._registry()

        for name in sorted(DIRECT_TOOLS):
            with self.subTest(tool=name):
                tool = registry.get_tool(name)
                self.assertIsNotNone(tool)
                listed = tool.to_mcp_tool()
                self.assertEqual(
                    listed["annotations"],
                    {
                        "readOnlyHint": False,
                        "destructiveHint": True,
                        "idempotentHint": False,
                        "openWorldHint": True,
                    },
                )
                self.assertEqual(
                    listed["outputSchema"]["properties"]["action"]["const"],
                    name.removeprefix("trade_"),
                )
                self.assertEqual(len(listed["outputSchema"]["oneOf"]), 6)
                self.assertIn(
                    "Requires host-provided execution authorization.",
                    listed["description"],
                )

    def test_direct_schemas_match_the_tracked_contract_projection(self) -> None:
        registry = self._registry()

        for name, expected in DIRECT_SCHEMA_DIGESTS.items():
            with self.subTest(tool=name):
                tool = registry.get_tool(name)
                self.assertIsNotNone(tool)
                self.assertEqual(
                    (
                        _schema_digest(tool.input_schema),
                        _schema_digest(tool.output_schema),
                    ),
                    expected,
                )

    def test_all_direct_tools_without_host_grant_reject_before_prepare_or_write(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        class NoCalls:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                self.calls.append(name)
                raise AssertionError(f"unexpected call: {name}")

        adapter = NoCalls()
        consumer = NoCalls()
        service = build_default_service(
            settings=Settings(trade_enabled=True),
            registry=self._registry(),
            trade_adapter=adapter,
            grant_consumer=consumer,
        )
        context = authenticated_context(execution_grant=None)

        for name, arguments in DIRECT_ARGUMENTS.items():
            with self.subTest(tool=name):
                response = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": name,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                    context=context,
                )
                result = response["result"]
                self.assertFalse(result["ok"])
                self.assertEqual(result["outcome"]["class"], "invocation_rejected")
                self.assertFalse(result["outcome"]["write_attempted"])
                self.assertEqual(result["outcome"]["grant_disposition"], "unchanged")

        self.assertEqual(adapter.calls, [])
        self.assertEqual(consumer.calls, [])

    def test_legacy_trade_aliases_are_rejected_by_public_dispatch(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        service = build_default_service(
            settings=Settings(trade_enabled=True),
            registry=self._registry(),
        )
        for name in sorted(LEGACY_TRADE_TOOLS):
            with self.subTest(tool=name):
                response = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": name,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": {}},
                    },
                    context=authenticated_context(),
                )
                self.assertNotIn("result", response)
                self.assertEqual(response["error"]["code"], -32602)

    def test_public_schema_and_static_binding_failures_leave_grant_unclaimed(self) -> None:
        from unittest.mock import patch

        from tests.context_helpers import authenticated_context
        from tests.test_execution_grant import ExecutionGrantModelTests

        from weex_mcp.execution_authorization import ExecutionGrant, IssuedGrant
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.trade_execution import build_prepared_mutation

        base_prepared = ExecutionGrantModelTests()._prepared()
        prepared = build_prepared_mutation(
            tool_name=base_prepared.tool_name,
            action=base_prepared.action,
            market=base_prepared.market,
            trading_mode=base_prepared.trading_mode,
            canonical_arguments=base_prepared.canonical_arguments,
            route_fingerprint=base_prepared.route_fingerprint,
            credential_fingerprint=base_prepared.credential_fingerprint,
            precondition=base_prepared.precondition,
            risk_facts=base_prepared.risk_facts,
            reconciliation_template={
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
            },
            binding_valid_until=1_800_000_400_000,
            resolved_valid_until=1_800_000_350_000,
            prepare_expires_at=1_800_000_300_000,
        )
        context_without_grant = authenticated_context(
            credential_fingerprint="fp_credential",
        )
        grant = ExecutionGrant(
            grant_id="grant-public-binding",
            state="ISSUED",
            principal_id=context_without_grant.principal.principal_id,
            account_binding_id=context_without_grant.account_binding.account_binding_id,
            credential_fingerprint="fp_credential",
            tool_name="trade_place_order",
            prepared_artifact_digest=prepared.prepared_artifact_digest,
            execution_binding_digest=prepared.execution_binding_digest,
            issued_at=1_800_000_000_000,
            expires_at=prepared.expires_at,
        )

        class Consumer:
            def __init__(self):
                self.load_calls = 0
                self.claim_calls = 0

            def load(self, **_kwargs):
                self.load_calls += 1
                return IssuedGrant(grant, prepared, 1_800_000_000_100)

            def claim(self, **_kwargs):
                self.claim_calls += 1
                raise AssertionError("static mismatch must not claim")

            def __getattr__(self, name):
                raise AssertionError(f"unexpected grant call: {name}")

        class Adapter:
            def __init__(self):
                self.calls = []

            def __getattr__(self, name):
                self.calls.append(name)
                raise AssertionError(f"unexpected adapter call: {name}")

        consumer = Consumer()
        adapter = Adapter()
        service = build_default_service(
            settings=Settings(trade_enabled=True),
            registry=self._registry(),
            trade_adapter=adapter,
            grant_consumer=consumer,
        )
        clock = patch("weex_mcp.service.time.time", return_value=1_800_000_000.2)
        clock.start()
        self.addCleanup(clock.stop)
        context = authenticated_context(
            credential_fingerprint="fp_credential",
            execution_grant=grant,
        )

        invalid_public = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "invalid-public",
                "method": "tools/call",
                "params": {
                    "name": "trade_place_order",
                    "arguments": {
                        **prepared.canonical_arguments,
                        "credential": {"type": "credential_ref"},
                    },
                },
            },
            context=context,
        )["result"]
        self.assertEqual(invalid_public["outcome"]["class"], "invocation_rejected")
        self.assertEqual(consumer.load_calls, 0)

        mismatched = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "static-mismatch",
                "method": "tools/call",
                "params": {
                    "name": "trade_place_order",
                    "arguments": {
                        **prepared.canonical_arguments,
                        "quantity": "2",
                    },
                },
            },
            context=context,
        )["result"]
        self.assertEqual(mismatched["outcome"]["class"], "invocation_rejected")
        self.assertEqual(mismatched["outcome"]["grant_disposition"], "unchanged")
        self.assertEqual(consumer.load_calls, 1)
        self.assertEqual(consumer.claim_calls, 0)
        self.assertEqual(adapter.calls, [])

    def test_terminal_claim_receipt_returns_typed_not_sent_without_adapter_call(self) -> None:
        from unittest.mock import patch

        from jsonschema import Draft202012Validator
        from tests.context_helpers import authenticated_context
        from tests.test_execution_grant import ExecutionGrantModelTests

        from weex_mcp.execution_authorization import (
            NOT_SENT_TERMINAL_OUTCOME_DIGEST,
            ExecutionGrant,
            GrantTerminalReceipt,
            IssuedGrant,
        )
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        prepared = ExecutionGrantModelTests()._prepared()
        base_context = authenticated_context(credential_fingerprint="fp_credential")
        grant = ExecutionGrant(
            grant_id="grant-expired",
            state="ISSUED",
            principal_id=base_context.principal.principal_id,
            account_binding_id=base_context.account_binding.account_binding_id,
            credential_fingerprint="fp_credential",
            tool_name="trade_place_order",
            prepared_artifact_digest=prepared.prepared_artifact_digest,
            execution_binding_digest=prepared.execution_binding_digest,
            issued_at=1_800_000_000_000,
            expires_at=prepared.expires_at,
        )

        class Consumer:
            def load(self, **_kwargs):
                return IssuedGrant(grant, prepared, 1_800_000_000_100)

            def claim(self, **kwargs):
                return GrantTerminalReceipt(
                    grant_id=kwargs["grant_id"],
                    state="NOT_SENT_TERMINAL",
                    terminal_state="NOT_SENT_TERMINAL",
                    resolved_at=kwargs["now"],
                    reason="grant_expired",
                    outcome_digest=NOT_SENT_TERMINAL_OUTCOME_DIGEST,
                )

            def finalize(self, **_kwargs):
                raise AssertionError("terminal receipt must not finalize")

            def recover(self, **_kwargs):
                raise AssertionError("terminal receipt must not recover")

        class Adapter:
            def __getattr__(self, name):
                raise AssertionError(f"terminal receipt must not call adapter: {name}")

        service = build_default_service(
            settings=Settings(trade_enabled=True),
            registry=self._registry(),
            trade_adapter=Adapter(),
            grant_consumer=Consumer(),
        )
        clock = patch("weex_mcp.service.time.time", return_value=1_800_000_000.2)
        clock.start()
        self.addCleanup(clock.stop)
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "expired-receipt",
                "method": "tools/call",
                "params": {
                    "name": "trade_place_order",
                    "arguments": prepared.canonical_arguments,
                },
            },
            context=authenticated_context(
                credential_fingerprint="fp_credential",
                execution_grant=grant,
            ),
        )
        payload = response["result"]["structuredContent"]

        self.assertFalse(payload["ok"])
        self.assertEqual(payload["outcome"]["class"], "not_sent")
        self.assertEqual(payload["outcome"]["grant_disposition"], "not_sent_terminal")
        Draft202012Validator(
            service.registry.get_tool("trade_place_order").output_schema
        ).validate(payload)

    def test_public_finalize_failure_after_final_prepare_error_returns_unknown(self) -> None:
        from unittest.mock import patch

        from jsonschema import Draft202012Validator
        from tests.context_helpers import authenticated_context
        from tests.test_execution_grant import ExecutionGrantModelTests

        from weex_mcp.execution_authorization import (
            ExecutionGrant,
            GrantClaim,
            GrantConsumerError,
            GrantRecovery,
            IssuedGrant,
        )
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.trade_execution import build_prepared_mutation

        base_prepared = ExecutionGrantModelTests()._prepared()
        prepared = build_prepared_mutation(
            tool_name=base_prepared.tool_name,
            action=base_prepared.action,
            market=base_prepared.market,
            trading_mode=base_prepared.trading_mode,
            canonical_arguments=base_prepared.canonical_arguments,
            route_fingerprint=base_prepared.route_fingerprint,
            credential_fingerprint=base_prepared.credential_fingerprint,
            precondition=base_prepared.precondition,
            risk_facts=base_prepared.risk_facts,
            reconciliation_template={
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
            },
            binding_valid_until=1_800_000_400_000,
            resolved_valid_until=1_800_000_350_000,
            prepare_expires_at=1_800_000_300_000,
        )
        base_context = authenticated_context(credential_fingerprint="fp_credential")
        grant = ExecutionGrant(
            grant_id="grant-finalize-failure",
            state="ISSUED",
            principal_id=base_context.principal.principal_id,
            account_binding_id=base_context.account_binding.account_binding_id,
            credential_fingerprint="fp_credential",
            tool_name="trade_place_order",
            prepared_artifact_digest=prepared.prepared_artifact_digest,
            execution_binding_digest=prepared.execution_binding_digest,
            issued_at=1_800_000_000_000,
            expires_at=prepared.expires_at,
        )

        class Consumer:
            recover_calls = 0

            def load(self, **_kwargs):
                return IssuedGrant(grant, prepared, 1_800_000_000_100)

            def claim(self, **kwargs):
                return GrantClaim(
                    kwargs["grant_id"],
                    "claim-1",
                    "CLAIMED",
                    kwargs["now"],
                )

            def finalize(self, **_kwargs):
                raise GrantConsumerError("finalize_failed", "failed")

            def recover(self, **kwargs):
                self.recover_calls += 1
                return GrantRecovery(
                    kwargs["grant_id"],
                    "REVIEW_REQUIRED",
                    kwargs["now"],
                    "unfinalized_claim",
                )

        class Adapter:
            confirm_calls = 0

            def resolve_credential(self, **_kwargs):
                raise ValueError("final prepare failed")

            def __getattr__(self, name):
                if name.startswith("confirm_"):
                    self.confirm_calls += 1
                raise AssertionError(f"unexpected adapter call: {name}")

        consumer = Consumer()
        adapter = Adapter()
        service = build_default_service(
            settings=Settings(trade_enabled=True),
            registry=self._registry(),
            trade_adapter=adapter,
            grant_consumer=consumer,
        )
        clock = patch("weex_mcp.service.time.time", return_value=1_800_000_000.2)
        clock.start()
        self.addCleanup(clock.stop)
        context = authenticated_context(
            credential_fingerprint="fp_credential",
            execution_grant=grant,
        )

        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "finalize-failure",
                "method": "tools/call",
                "params": {
                    "name": "trade_place_order",
                    "arguments": prepared.canonical_arguments,
                },
            },
            context=context,
        )
        payload = response["result"]["structuredContent"]
        self.assertEqual(payload["outcome"]["class"], "unknown")
        self.assertEqual(payload["outcome"]["grant_disposition"], "review_required")
        self.assertEqual(consumer.recover_calls, 1)
        self.assertEqual(adapter.confirm_calls, 0)
        Draft202012Validator(
            service.registry.get_tool("trade_place_order").output_schema
        ).validate(payload)

    def test_all_direct_tools_use_one_claim_one_write_and_finalize(self) -> None:
        from jsonschema import Draft202012Validator
        from tests.context_helpers import authenticated_context

        from weex_mcp.execution_authorization import (
            ExecutionGrant,
            GrantClaim,
            GrantRecovery,
            IssuedGrant,
        )
        from weex_mcp.secret_provider import ResolvedWeexCredential
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.tools.trade import (
            _PRECONDITION_FACT_FIELDS,
            _RISK_FACT_FIELDS,
        )
        from weex_mcp.trade_execution import (
            DIRECT_PRECONDITION_POLICIES,
            canonical_object_digest,
        )

        class Adapter:
            def __init__(self):
                self.write_calls = 0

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

            def __getattr__(self, name):
                if name.startswith("preview_") or name == "_preview_direct_close_positions":
                    def preview(**kwargs):
                        action = kwargs.get("action") or {
                            "preview_order": "order",
                            "preview_cancel_order": "cancel_order",
                            "preview_leverage": "update_leverage",
                            "preview_margin_mode": "change_margin_mode",
                            "_preview_direct_close_positions": "close_positions",
                        }[name]
                        binding_field = (
                            "request_query"
                            if action in {"cancel_order", "cancel_scope", "conditional_cancel"}
                            else "request_body"
                        )
                        return {
                            "risk_signature": "risk",
                            "summary": {
                                "action": action,
                                "market": kwargs["arguments"]["market"],
                                "trading_mode": kwargs["arguments"]["trading_mode"],
                                "endpoint": "/test",
                                binding_field: {"binding": "stable"},
                            },
                            "risk": {"status": "review_required"},
                        }

                    return preview
                if name.startswith("confirm_"):
                    def confirm(**kwargs):
                        self.write_calls += 1
                        action = kwargs["execution"].action
                        outcome = {
                            "class": "accepted",
                            "write_attempted": True,
                            "action": action,
                        }
                        if action == "batch_order":
                            outcome["items"] = [
                                {
                                    "class": "accepted",
                                    "write_attempted": True,
                                    "action": action,
                                    "client_order_id": "batch-1",
                                }
                            ]
                        elif action == "batch_cancel":
                            outcome["items"] = [
                                {
                                    "class": "accepted",
                                    "write_attempted": True,
                                    "action": action,
                                    "operation_reference": "1",
                                }
                            ]
                        return {
                            "_outcome": outcome,
                        }

                    return confirm
                raise AttributeError(name)

            def prepare_direct_facts(self, **kwargs):
                tool_name = kwargs["tool_name"]
                arguments = kwargs["arguments"]
                observed_at = kwargs["observed_at"]
                policies = DIRECT_PRECONDITION_POLICIES[tool_name]
                policy = (
                    "POSITION_SNAPSHOT"
                    if tool_name == "trade_close_positions"
                    else next(iter(policies))
                )
                pre_required, _pre_optional = _PRECONDITION_FACT_FIELDS[tool_name]
                risk_required, _risk_optional = _RISK_FACT_FIELDS[tool_name]
                values = {
                    "symbol": "BTCUSDT",
                    "trading_mode": "live",
                    "rules_version": "rules-v1",
                    "request_identity": {"order_id": arguments.get("order_id", "1")},
                    "current_status": "NEW",
                    "observed_at": observed_at,
                    "current_margin_mode": "CROSS",
                    "current_leverage": {"cross_leverage": "3"},
                    "items": [{"request_identity": {"order_id": "1"}, "status": "NEW"}],
                    "observed_count": 0,
                    "position_snapshot": {
                        "position_id": "7",
                        "symbol": "BTCUSDT",
                        "position_side": "LONG",
                        "size": "1",
                        "observed_at": observed_at,
                    },
                    "current_margin": "10",
                    "current_enabled": False,
                    "market": kwargs["arguments"]["market"],
                    "side": "BUY",
                    "position_side": "LONG",
                    "order_type": "MARKET",
                    "quantity": "1",
                    "scope": kwargs["arguments"].get("scope", "position"),
                    "order_kind": kwargs["arguments"].get("order_kind", "normal"),
                    "dynamic_scope": True,
                    "trigger_price": kwargs["arguments"].get("trigger_price", "100"),
                    "plan_type": kwargs["arguments"].get("plan_type", "TAKE_PROFIT"),
                    "quantity_mode": kwargs["arguments"].get("quantity_mode", "exact"),
                    "adjustment": kwargs["arguments"].get("adjustment", "increase"),
                    "amount": kwargs["arguments"].get("amount", "1"),
                }
                if tool_name == "trade_update_leverage":
                    values["target"] = {"cross_leverage": arguments["cross_leverage"]}
                elif tool_name == "trade_set_margin_mode":
                    values["target"] = {"margin_mode": arguments["margin_mode"]}
                elif tool_name == "trade_place_batch_orders":
                    values["items"] = [
                        {
                            "request_identity": {"client_order_id": order["client_order_id"]},
                            **{key: value for key, value in order.items() if key != "client_order_id"},
                        }
                        for order in arguments["orders"]
                    ]
                elif tool_name == "trade_cancel_open_orders":
                    values["selector_digest"] = canonical_object_digest(
                        {key: arguments[key] for key in ("market", "scope", "order_kind", "symbol")}
                    )
                elif tool_name == "trade_close_positions":
                    values["selector_digest"] = canonical_object_digest(
                        {"market": arguments["market"], "scope": arguments["scope"]}
                    )
                elif tool_name == "trade_adjust_position_margin":
                    values["request_identity"] = {"position_id": arguments["isolated_position_id"]}
                elif tool_name == "trade_set_auto_append_margin":
                    values["request_identity"] = {"position_id": arguments["position_id"]}
                    values["position_snapshot"]["enabled"] = values["current_enabled"]
                    values["target"] = {"enabled": arguments["enabled"]}
                facts = {field: values[field] for field in pre_required}
                if tool_name == "trade_close_positions":
                    facts["position_snapshot"] = values["position_snapshot"]
                risk = {field: values[field] for field in risk_required}
                if tool_name == "trade_place_order":
                    risk["position_side"] = "LONG"
                if tool_name == "trade_place_tp_sl":
                    risk["quantity"] = "1"
                if tool_name == "trade_cancel_open_orders":
                    risk["symbol"] = arguments["symbol"]
                if tool_name == "trade_close_positions":
                    risk["request_identity"] = {"position_id": arguments["position_id"]}
                return {
                    "policy": policy,
                    "precondition_facts": facts,
                    "risk_facts": risk,
                    "reconciliation_template": {"strategy": "manual_review"},
                    "precondition_digest_input": {"stable": tool_name},
                }

        class Consumer:
            def __init__(self):
                self.issued = None
                self.claim_calls = 0
                self.finalize_calls = 0

            def load(self, **_kwargs):
                return self.issued

            def claim(self, **kwargs):
                self.claim_calls += 1
                return GrantClaim(
                    kwargs["grant_id"],
                    "claim-1",
                    "CLAIMED",
                    kwargs["now"],
                )

            def finalize(self, **_kwargs):
                self.finalize_calls += 1

            def recover(self, **kwargs):
                return GrantRecovery(
                    kwargs["grant_id"],
                    "REVIEW_REQUIRED",
                    kwargs["now"],
                    "unfinalized_claim",
                )

        for name, arguments in DIRECT_ARGUMENTS.items():
            with self.subTest(tool=name):
                adapter = Adapter()
                consumer = Consumer()
                service = build_default_service(
                    settings=Settings(trade_enabled=True),
                    registry=self._registry(),
                    trade_adapter=adapter,
                    grant_consumer=consumer,
                )
                base_context = authenticated_context(execution_grant=None)
                now_ms = int(time.time() * 1000)
                prepared = service.prepare_mutation(
                    tool_name=name,
                    arguments=arguments,
                    invocation_context=base_context,
                    now_ms=now_ms,
                )
                grant = ExecutionGrant(
                    grant_id=f"grant-{name}",
                    state="ISSUED",
                    principal_id=base_context.principal.principal_id,
                    account_binding_id=base_context.account_binding.account_binding_id,
                    credential_fingerprint=(
                        base_context.credential_binding.credential_fingerprint
                    ),
                    tool_name=name,
                    prepared_artifact_digest=prepared.prepared_artifact_digest,
                    execution_binding_digest=prepared.execution_binding_digest,
                    issued_at=now_ms,
                    expires_at=prepared.expires_at,
                )
                consumer.issued = IssuedGrant(grant, prepared, now_ms)
                context = authenticated_context(execution_grant=grant)

                response = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": name,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                    context=context,
                )

                result = response["result"]
                self.assertTrue(result["ok"])
                self.assertEqual(result["outcome"]["class"], "accepted")
                Draft202012Validator(
                    service.registry.get_tool(name).output_schema
                ).validate(result["structuredContent"])
                self.assertEqual(consumer.claim_calls, 1)
                self.assertEqual(adapter.write_calls, 1)
                self.assertEqual(consumer.finalize_calls, 1)


if __name__ == "__main__":
    unittest.main()
