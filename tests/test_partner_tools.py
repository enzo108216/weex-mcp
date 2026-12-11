from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

PARTNER_TOOL_NAMES = {
    "partner_get_affiliate_uids",
    "partner_get_channel_user_trade_and_asset",
    "partner_get_affiliate_commission",
    "partner_query_sub_channel_transactions",
    "partner_verify_referrals",
    "partner_get_referral_assets",
    "partner_get_referral_deal_data",
}
PARTNER_ARGUMENTS = {
    "partner_get_affiliate_uids": {},
    "partner_get_channel_user_trade_and_asset": {},
    "partner_get_affiliate_commission": {"coin": "USDT", "product_type": "SPOT"},
    "partner_query_sub_channel_transactions": {
        "product_type": "FUTURES", "start_time": "2026-01-01", "end_time": "2026-01-02",
    },
    "partner_verify_referrals": {"user_ids": ["1", "2"]},
    "partner_get_referral_assets": {"user_id": "1", "start_time": "2026-01-01", "end_time": "2026-01-31"},
    "partner_get_referral_deal_data": {"start_time": "2026-02-01", "end_time": "2026-02-28", "user_ids": ["1", "2"]},
}


class RecordingPartnerAdapter:
    def __init__(self):
        self.calls = []

    def _result(self, name, kwargs):
        self.calls.append((name, kwargs))
        return {
            "endpoint": name,
            "method": "GET",
            "path": "/fixed",
            "weight": 10,
            "rate_limit": {"used": {}, "remaining": {}},
            "retry": {"automatic": False},
            "environment": "partner_test",
            "capability_mode": "read_only_query",
            "data": {"records": []},
        }

    def get_affiliate_uids(self, **kwargs):
        return self._result("partner.get-affiliate-uids", kwargs)

    def get_channel_user_trade_and_asset(self, **kwargs):
        return self._result("partner.get-channel-user-trade-and-asset", kwargs)

    def get_affiliate_commission(self, **kwargs):
        return self._result("partner.get-affiliate-commission", kwargs)

    def query_sub_channel_transactions(self, **kwargs):
        return self._result("partner.query-sub-channel-transactions", kwargs)

    def verify_referrals(self, **kwargs):
        return self._result("partner.verify-referrals", kwargs)

    def get_referral_assets(self, **kwargs):
        return self._result("partner.get-referral-assets", kwargs)

    def get_referral_deal_data(self, **kwargs):
        return self._result("partner.get-referral-deal-data", kwargs)


class PartnerToolTests(unittest.TestCase):
    def _context(self):
        from tests.context_helpers import authenticated_context

        return authenticated_context(tenant_id="tenant", user_id="user", session_id="session")

    def test_direct_modes_list_partner_without_credentials_but_cannot_call_it_unbound(self):
        from weex_mcp.broker import build_broker_service
        from weex_mcp.settings import Settings
        from weex_mcp.standalone import build_standalone_service

        standalone, _ = build_standalone_service(settings=Settings(), environ={}, local_process=True)
        with patch("weex_mcp.adapters.partner._default_transport") as transport:
            for service in (standalone, build_broker_service(settings=Settings())):
                with self.subTest(mode=service.runtime_profile):
                    listed = service.handle_jsonrpc({"jsonrpc": "2.0", "id": "list", "method": "tools/list"})
                    tools = {tool["name"] for tool in listed["result"]["tools"] if tool["name"].startswith("partner_")}
                    self.assertEqual(tools, PARTNER_TOOL_NAMES)
                    request = {"jsonrpc": "2.0", "id": "call", "method": "tools/call", "params": {
                        "name": "partner_get_affiliate_uids", "arguments": {},
                    }}
                    response = service.handle_jsonrpc(request)["result"]["structuredContent"]
                    self.assertEqual(response["error"]["code"], "unauthorized")
            transport.assert_not_called()

    def test_direct_modes_sign_each_partner_query_without_a_local_capability_probe(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.broker import build_broker_service
        from weex_mcp.secret_provider import ResolvedWeexCredential
        from weex_mcp.settings import Settings
        from weex_mcp.standalone import build_standalone_service

        broker_context = authenticated_context(
            tenant_id="verified-broker-tenant", host_policy_capabilities=frozenset(),
            upstream_permission_evidence={"accountDetails": "denied"},
        )
        provider = Mock()
        provider.resolve.return_value = ResolvedWeexCredential(
            key_id="broker-fixture", api_key="broker-key", api_secret="broker-secret", api_passphrase="broker-phrase",
            permissions=frozenset(), fingerprint=broker_context.credential_binding.credential_fingerprint,
            valid_until=broker_context.credential_binding.valid_until,
        )
        variables = {f"WEEX_MCP_STANDALONE_API_{k}": f"standalone-{k.lower()}" for k in ("KEY", "SECRET", "PASSPHRASE")}
        with patch("weex_mcp.adapters.partner._default_transport", return_value=(
            200, {}, b'{"code":"00000","data":{"records":[]}}',
        )) as transport:
            standalone, standalone_context = build_standalone_service(
                settings=Settings(), environ=variables, local_process=True,
            )
            broker = build_broker_service(settings=Settings(), secret_provider=provider)
            for service, context, key in ((standalone, standalone_context(), "standalone-key"),
                                          (broker, broker_context, "broker-key")):
                for name, arguments in PARTNER_ARGUMENTS.items():
                    with self.subTest(mode=service.runtime_profile, tool=name):
                        request = {"jsonrpc": "2.0", "id": name, "method": "tools/call", "params": {
                            "name": name, "arguments": arguments,
                        }}
                        transport.reset_mock()
                        response = service.handle_jsonrpc(request, context=context)["result"]["structuredContent"]
                        self.assertTrue(response["ok"], response)
                        transport.assert_called_once()
                        prepared = transport.call_args.args[0]
                        self.assertEqual(prepared["headers"]["ACCESS-KEY"], key)
                        self.assertTrue(prepared["headers"]["ACCESS-SIGN"])
                        expected_method = "POST" if name == "partner_query_sub_channel_transactions" else "GET"
                        self.assertEqual(prepared["method"], expected_method)
            self.assertEqual(provider.resolve.call_count, len(PARTNER_TOOL_NAMES))
            for resolved in provider.resolve.call_args_list:
                self.assertEqual(resolved.kwargs, {
                    "invocation_context": broker_context, "required_capabilities": frozenset(),
                })
            transport.reset_mock()
            other = authenticated_context(tenant_id="other-broker-tenant", credential_fingerprint="other-binding")
            request = {"jsonrpc": "2.0", "id": "unmatched-binding", "method": "tools/call", "params": {
                "name": "partner_get_affiliate_uids", "arguments": {},
            }}
            rejected = broker.handle_jsonrpc(request, context=other)["result"]["structuredContent"]
            self.assertEqual(rejected["error"]["code"], "credential_invalid")
            transport.assert_not_called()

    def test_partner_origin_policy_blocks_partner_without_breaking_standalone_account(self):
        from weex_mcp.settings import Settings
        from weex_mcp.standalone import build_standalone_service

        variables = {f"WEEX_MCP_STANDALONE_API_{k}": f"standalone-{k.lower()}" for k in ("KEY", "SECRET", "PASSPHRASE")}
        with (
            patch("weex_mcp.adapters.partner._default_transport") as partner,
            patch("weex_mcp.adapters.account._default_transport", return_value=b'{"balances":[]}') as account,
        ):
            service, context = build_standalone_service(
                settings=Settings(spot_base_url="https://custom-spot.weex.com"), environ=variables, local_process=True,
            )
            for name, arguments in (
                ("partner_get_affiliate_uids", {}),
                ("account_get_balance", {"market": "spot", "trading_mode": "live"}),
            ):
                response = service.handle_jsonrpc({"jsonrpc": "2.0", "id": name, "method": "tools/call", "params": {
                    "name": name, "arguments": arguments,
                }}, context=context())["result"]["structuredContent"]
                if name.startswith("partner_"):
                    self.assertEqual(response["error"]["code"], "adapter_not_configured")
                else:
                    self.assertTrue(response["ok"])
            partner.assert_not_called()
            account.assert_called_once()

    def test_seven_partner_tools_dispatch_with_standard_envelope_and_private_audit(self):
        from weex_mcp.audit import MemoryAuditSink
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        adapter = RecordingPartnerAdapter()
        sink = MemoryAuditSink()
        registry = build_default_registry(
            enabled_modules={"partner"},
        )
        service = build_default_service(
            registry=registry,
            partner_adapter=adapter,
            audit_sink=sink,
        )
        calls = {
            "partner_get_affiliate_uids": {},
            "partner_get_channel_user_trade_and_asset": {},
            "partner_get_affiliate_commission": {
                "coin": "USDT",
                "product_type": "SPOT",
            },
            "partner_query_sub_channel_transactions": {
                "product_type": "FUTURES",
                "start_time": "2026-01-01",
                "end_time": "2026-01-02",
            },
            "partner_verify_referrals": {
                "user_ids": ["1", "2"],
            },
            "partner_get_referral_assets": {
                "user_id": "1",
                "start_time": "2026-01-01",
                "end_time": "2026-01-31",
            },
            "partner_get_referral_deal_data": {
                "start_time": "2026-02-01",
                "end_time": "2026-02-28",
                "user_ids": ["1", "2"],
            },
        }
        for index, (name, arguments) in enumerate(calls.items()):
            with self.subTest(name=name):
                response = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": f"partner-{index}",
                        "method": "tools/call",
                        "params": {"name": name, "arguments": arguments},
                    },
                    context=self._context(),
                )
                payload = response["result"]["structuredContent"]
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["data"]["environment"], "partner_test")
                self.assertNotIn("audit", payload)
                self.assertFalse(response["result"]["isError"])

        self.assertEqual(len(adapter.calls), 7)
        self.assertTrue(
            all("expected_environment" not in kwargs for _name, kwargs in adapter.calls)
        )
        self.assertEqual(len(sink.events), 7)
        self.assertTrue(all(event["module"] == "partner" for event in sink.events))
        self.assertTrue(all(event["permission"] == "USER_DATA" for event in sink.events))
        self.assertTrue(all(event["tenant_id"] == "tenant" for event in sink.events))
        self.assertTrue(
            all(event["credential_binding_id"] == "credref_a" for event in sink.events)
        )
        serialized = json.dumps(sink.events, sort_keys=True)
        self.assertNotIn("partner-ref", serialized)

    def test_partner_tool_projects_stable_adapter_error_without_secrets(self):
        from weex_mcp.adapters.partner import PartnerAdapterError
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        class ErrorAdapter(RecordingPartnerAdapter):
            def verify_referrals(self, **kwargs):
                raise PartnerAdapterError(
                    "partner_permission_error",
                    category="permission",
                    http_status=403,
                    upstream_code="-1050",
                )

        service = build_default_service(
            registry=build_default_registry(
                enabled_modules={"partner"}
            ),
            partner_adapter=ErrorAdapter(),
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "partner-error",
                "method": "tools/call",
                "params": {
                    "name": "partner_verify_referrals",
                    "arguments": {"user_ids": ["1"]},
                },
            },
            context=self._context(),
        )
        payload = response["result"]["structuredContent"]
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "partner_permission_error")
        self.assertEqual(payload["error"]["details"]["category"], "permission")
        self.assertNotIn("partner-ref", json.dumps(response, sort_keys=True))

    def test_injected_partner_error_is_allowlisted_before_projection(self):
        from weex_mcp.adapters.partner import PartnerAdapterError
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        class UnsafeErrorAdapter(RecordingPartnerAdapter):
            def verify_referrals(self, **kwargs):
                raise PartnerAdapterError(
                    "AK_PARTNER",
                    category="SK_PARTNER",
                    http_status="403",
                    upstream_code="PP_PARTNER",
                    reason="SECRET_REASON",
                    rate_limit={"used": {"SECRET_BUCKET": "SECRET_VALUE"}},
                )

        service = build_default_service(
            registry=build_default_registry(
                enabled_modules={"partner"}
            ),
            partner_adapter=UnsafeErrorAdapter(),
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "unsafe-partner-error",
                "method": "tools/call",
                "params": {
                    "name": "partner_verify_referrals",
                    "arguments": {"user_ids": ["1"]},
                },
            },
            context=self._context(),
        )
        payload = response["result"]["structuredContent"]
        self.assertEqual(payload["error"]["code"], "partner_adapter_error")
        serialized = json.dumps(payload, sort_keys=True)
        for secret in (
            "AK_PARTNER",
            "SK_PARTNER",
            "PP_PARTNER",
            "SECRET_REASON",
            "SECRET_BUCKET",
            "SECRET_VALUE",
        ):
            self.assertNotIn(secret, serialized)

        class UnhashableErrorAdapter(RecordingPartnerAdapter):
            def verify_referrals(self, **kwargs):
                raise PartnerAdapterError(
                    {"AK_PARTNER": []},
                    category=["SK_PARTNER"],
                    http_status={"status": 403},
                    upstream_code={"PP_PARTNER": []},
                    reason=["SECRET_REASON"],
                    rate_limit={"used": {("SECRET_BUCKET",): ["SECRET_VALUE"]}},
                )

        unhashable_service = build_default_service(
            registry=build_default_registry(
                enabled_modules={"partner"}
            ),
            partner_adapter=UnhashableErrorAdapter(),
        )
        unhashable_response = unhashable_service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "unhashable-partner-error",
                "method": "tools/call",
                "params": {
                    "name": "partner_verify_referrals",
                    "arguments": {"user_ids": ["1"]},
                },
            },
            context=self._context(),
        )
        unhashable_payload = unhashable_response["result"]["structuredContent"]
        self.assertEqual(unhashable_payload["error"]["code"], "partner_adapter_error")
        self.assertNotIn("SECRET", json.dumps(unhashable_payload, sort_keys=True))

    def test_partner_value_error_projection_never_returns_raw_provider_or_adapter_text(self):
        from weex_mcp.adapters.partner import WeexPartnerRestAdapter
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        class UnsafeValueErrorAdapter(RecordingPartnerAdapter):
            def verify_referrals(self, **kwargs):
                raise ValueError("AK_INLINE partner-ref https://private.weex.tech")

        class UnsafeProvider:
            def resolve(self, **kwargs):
                raise ValueError("SK_INLINE secret-ref https://provider.weex.tech")

        adapters = (
            UnsafeValueErrorAdapter(),
            WeexPartnerRestAdapter(secret_provider=UnsafeProvider()),
        )
        for index, adapter in enumerate(adapters):
            with self.subTest(index=index):
                service = build_default_service(
                    registry=build_default_registry(
                        enabled_modules={"partner"}
                    ),
                    partner_adapter=adapter,
                )
                response = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": f"unsafe-value-error-{index}",
                        "method": "tools/call",
                        "params": {
                            "name": "partner_verify_referrals",
                            "arguments": {"user_ids": ["1"]},
                        },
                    },
                    context=self._context(),
                )
                payload = response["result"]["structuredContent"]
                self.assertEqual(payload["error"]["code"], "invalid_arguments")
                self.assertEqual(payload["error"]["message"], "Partner query arguments are invalid.")
                serialized = json.dumps(payload, sort_keys=True)
                for secret in (
                    "AK_INLINE",
                    "partner-ref",
                    "private.weex.tech",
                    "SK_INLINE",
                    "secret-ref",
                    "provider.weex.tech",
                ):
                    self.assertNotIn(secret, serialized)

    def test_unknown_secret_provider_code_uses_stable_generic_projection(self):
        from weex_mcp.adapters.partner import WeexPartnerRestAdapter
        from weex_mcp.secret_provider import SecretProviderError
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        for index, unsafe_code in enumerate(("AK_UNKNOWN_CODE", {"partner-ref": []})):
            with self.subTest(index=index):
                class UnknownCodeProvider:
                    def __init__(self, code):
                        self.code = code

                    def resolve(self, **kwargs):
                        raise SecretProviderError(
                            self.code,
                            "SK_INLINE secret-ref https://provider.weex.tech",
                        )

                service = build_default_service(
                    registry=build_default_registry(
                        enabled_modules={"partner"}
                    ),
                    partner_adapter=WeexPartnerRestAdapter(
                        secret_provider=UnknownCodeProvider(unsafe_code)
                    ),
                )
                response = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": f"unknown-provider-code-{index}",
                        "method": "tools/call",
                        "params": {
                            "name": "partner_verify_referrals",
                            "arguments": {"user_ids": ["1"]},
                        },
                    },
                    context=self._context(),
                )
                payload = response["result"]["structuredContent"]
                self.assertEqual(payload["error"]["code"], "credential_resolution_failed")
                self.assertEqual(
                    payload["error"]["message"],
                    "Credential provider failed to resolve credentials.",
                )
                serialized = json.dumps(payload, sort_keys=True)
                for secret in (
                    "AK_UNKNOWN_CODE",
                    "partner-ref",
                    "SK_INLINE",
                    "secret-ref",
                    "provider.weex.tech",
                ):
                    self.assertNotIn(secret, serialized)

    def test_generic_adapter_exception_does_not_project_dynamic_class_name(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        dynamic_error = type(
            "AK_INLINE_partner_ref_private_weex_tech",
            (RuntimeError,),
            {},
        )

        class DynamicErrorAdapter(RecordingPartnerAdapter):
            def verify_referrals(self, **kwargs):
                raise dynamic_error("SK_INLINE secret-ref https://private.weex.tech")

        service = build_default_service(
            registry=build_default_registry(
                enabled_modules={"partner"}
            ),
            partner_adapter=DynamicErrorAdapter(),
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "dynamic-adapter-error",
                "method": "tools/call",
                "params": {
                    "name": "partner_verify_referrals",
                    "arguments": {"user_ids": ["1"]},
                },
            },
            context=self._context(),
        )
        payload = response["result"]["structuredContent"]
        self.assertEqual(payload["error"]["code"], "partner_adapter_error")
        self.assertNotIn("details", payload["error"])
        serialized = json.dumps(payload, sort_keys=True)
        for secret in (
            "AK_INLINE",
            "partner_ref",
            "private_weex_tech",
            "SK_INLINE",
            "secret-ref",
            "private.weex.tech",
        ):
            self.assertNotIn(secret, serialized)

    def test_non_partner_registries_hide_partner_and_direct_call_never_reaches_adapter(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.tool_registry import build_default_registry

        for registry in (
            build_default_registry(),
            build_default_registry(enabled_modules={"market"}),
        ):
            with self.subTest(tool_count=len(registry.list_tools())):
                adapter = RecordingPartnerAdapter()
                service = build_default_service(registry=registry, partner_adapter=adapter)
                listed = service.handle_jsonrpc(
                    {"jsonrpc": "2.0", "id": "list", "method": "tools/list", "params": {}}
                )
                names = {tool["name"] for tool in listed["result"]["tools"]}
                self.assertTrue(PARTNER_TOOL_NAMES.isdisjoint(names))
                called = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": "hidden-partner",
                        "method": "tools/call",
                        "params": {
                            "name": "partner_verify_referrals",
                            "arguments": {"user_ids": ["1"]},
                        },
                    },
                    context=self._context(),
                )
                self.assertEqual(called["error"]["code"], -32602)
                self.assertEqual(adapter.calls, [])

    def test_default_partner_adapter_is_constructed_only_for_a_partner_registry(self):
        from weex_mcp.secret_provider import UnconfiguredSecretProvider
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.tool_registry import build_default_registry

        provider = UnconfiguredSecretProvider()
        configured_adapter = RecordingPartnerAdapter()
        with patch(
            "weex_mcp.service.WeexPartnerRestAdapter",
            return_value=configured_adapter,
        ) as constructor:
            default_service = build_default_service(secret_provider=provider)
            constructor.assert_not_called()
            self.assertIsNone(default_service.partner_adapter)

            partner_service = build_default_service(
                settings=Settings(spot_base_url="https://partner-fixture.weex.tech"),
                registry=build_default_registry(
                    enabled_modules={"partner"},
                ),
                secret_provider=provider,
            )
        constructor.assert_called_once_with(
            secret_provider=provider,
            base_url="https://partner-fixture.weex.tech",
            timeout_seconds=30.0,
            locale="en-US",
            enforce_partner_capabilities=True,
        )
        self.assertIs(partner_service.partner_adapter, configured_adapter)


if __name__ == "__main__":
    unittest.main()
