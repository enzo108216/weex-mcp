from __future__ import annotations

import importlib
import importlib.util
import unittest
from unittest.mock import Mock, patch


class LocalRuntimeTests(unittest.TestCase):
    def _local_module(self):
        spec = importlib.util.find_spec("weex_mcp.local")
        self.assertIsNotNone(spec, "weex_mcp.local composition module is missing")
        return importlib.import_module("weex_mcp.local")

    def test_local_module_exposes_pure_request_description_api(self):
        local = self._local_module()

        self.assertTrue(callable(local.describe_request))
        self.assertIn("describe_request", local.__all__)

    def test_embedded_profile_uses_the_host_catalog_without_changing_skill_contract(self):
        from weex_mcp.secret_provider import UnconfiguredSecretProvider
        from weex_mcp.settings import Settings

        local = self._local_module()
        builder = getattr(local, "build_embedded_service", None)
        self.assertTrue(callable(builder), "The embedded host entry point is missing.")
        for trade_enabled in (False, True):
            with self.subTest(trade_enabled=trade_enabled):
                embedded = builder(
                    settings=Settings(trade_enabled=trade_enabled, spot_base_url="https://custom-spot.weex.com"),
                    secret_provider=UnconfiguredSecretProvider(),
                )
                skill = self._build_service(trade_enabled=trade_enabled)
                discover = {"jsonrpc": "2.0", "id": "discover", "method": "server/discover", "params": {}}
                embedded_manifest = embedded.handle_jsonrpc(discover)["result"]["_meta"]["com.weex/mcp"]["compatibility"]
                skill_manifest = skill.handle_jsonrpc(discover)["result"]["_meta"]["com.weex/mcp"]["compatibility"]
                self.assertEqual(embedded_manifest["runtime_profile"], "embedded")
                self.assertEqual(skill_manifest["runtime_profile"], "local_user")
                funding_name = "account_get_funding_balances"
                self.assertEqual(set(embedded_manifest["tools"]), {*skill_manifest["tools"], funding_name})
                embedded_tools = {t["name"]: t for t in embedded.registry.list_tools()}
                skill_tools = {t["name"]: t for t in skill.registry.list_tools()}
                self.assertTrue(embedded_tools.pop(funding_name)["annotations"]["readOnlyHint"])
                embedded_cancel = embedded_tools.pop("trade_cancel_order")
                skill_cancel = skill_tools.pop("trade_cancel_order")
                embedded_orders = embedded_tools.pop("account_get_orders")
                skill_orders = skill_tools.pop("account_get_orders")
                self.assertEqual(embedded_tools, skill_tools)
                self.assertIn("anyOf", embedded_cancel["inputSchema"])
                self.assertIn("oneOf", skill_cancel["inputSchema"])
                self.assertNotEqual(embedded_orders["inputSchema"], skill_orders["inputSchema"])
                denied = embedded.handle_jsonrpc({
                    "jsonrpc": "2.0", "id": "denied", "method": "tools/call",
                    "params": {"name": "broker_oauth_generate_authorization_url", "arguments": {}},
                })
                self.assertEqual(denied["error"]["code"], -32602)

    def _build_service(self, *, trade_enabled: bool, account_adapter=None, partner_adapter=None):
        from weex_mcp.secret_provider import UnconfiguredSecretProvider
        from weex_mcp.settings import Settings

        local = self._local_module()
        return local.build_local_user_service(
            settings=Settings(trade_enabled=trade_enabled),
            secret_provider=UnconfiguredSecretProvider(),
            account_adapter=account_adapter,
            partner_adapter=partner_adapter,
        )

    def test_local_service_projects_catalog_credentials_and_discovery(self):
        service = self._build_service(trade_enabled=False)

        listed = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "local-list", "method": "tools/list", "params": {}}
        )
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        self.assertEqual(len(tools), 31)
        self.assertFalse(any(name.startswith("trade_") for name in tools))
        self.assertFalse(any(tool["_meta"]["com.weex/mcp"]["module"] == "broker" for tool in tools.values()))
        self.assertEqual(
            sum(tool["_meta"]["com.weex/mcp"]["module"] == "partner" for tool in tools.values()),
            7,
        )

        self.assertNotIn(
            "credential",
            tools["account_get_balance"]["inputSchema"]["properties"],
        )

        discovered = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "local-discover", "method": "server/discover", "params": {}}
        )
        self.assertNotIn("Broker OAuth", discovered["result"]["instructions"])
        self.assertNotIn("preview/confirm trading", discovered["result"]["instructions"])
        self.assertIn("read-only Partner queries", discovered["result"]["instructions"])

        disabled_trade = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "local-disabled-trade",
                "method": "tools/call",
                "params": {"name": "trade_place_order", "arguments": {}},
            }
        )
        self.assertEqual(
            disabled_trade["result"]["structuredContent"]["error"]["code"],
            "unauthorized",
        )

        for name in (
            "broker_oauth_generate_authorization_url",
            "broker_oauth_exchange_code_for_api_key",
        ):
            with self.subTest(name=name):
                called = service.handle_jsonrpc(
                    {
                        "jsonrpc": "2.0",
                        "id": name,
                        "method": "tools/call",
                        "params": {"name": name, "arguments": {}},
                    }
                )
                self.assertNotIn("result", called)
                self.assertEqual(called["error"]["code"], -32602)

    def test_local_plaintext_credential_is_rejected_before_account_adapter(self):
        from tests.context_helpers import authenticated_context

        class AccountAdapter:
            calls = 0

            def get_balance(self, **_kwargs):
                self.calls += 1
                return {"balances": []}

        adapter = AccountAdapter()
        service = self._build_service(trade_enabled=False, account_adapter=adapter)
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "local-plaintext",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "credential": {
                            "type": "plaintext",
                            "api_key": "AK",
                            "api_secret": "SK",
                            "api_passphrase": "PP",
                        },
                    },
                },
            },
            context=authenticated_context(),
        )

        self.assertEqual(response["result"]["structuredContent"]["error"]["code"], "invalid_arguments")
        self.assertEqual(adapter.calls, 0)

    def test_local_trade_enabled_catalog_contains_all_non_broker_tools(self):
        service = self._build_service(trade_enabled=True)

        listed = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "local-trade-list", "method": "tools/list", "params": {}}
        )
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertEqual(len(names), 45)
        self.assertEqual(sum(name.startswith("trade_") for name in names), 14)
        self.assertFalse(any(name.startswith("broker_oauth_") for name in names))
        self.assertEqual(sum(name.startswith("partner_") for name in names), 7)

        discovered = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "local-trade-discover", "method": "server/discover", "params": {}}
        )
        self.assertIn("grant-authorized direct trading", discovered["result"]["instructions"])
        self.assertIn("read-only Partner queries", discovered["result"]["instructions"])
        self.assertNotIn("Broker OAuth", discovered["result"]["instructions"])

    def test_spot_origins_without_partner_still_keep_local_user_operational(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.partner import PartnerAdapterError
        from weex_mcp.secret_provider import ResolvedWeexCredential
        from weex_mcp.settings import Settings

        context = authenticated_context()

        def call(service, name, arguments, *, invocation_context=None):
            response = service.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": name,
                    "method": "tools/call",
                    "params": {"name": name, "arguments": arguments},
                },
                context=invocation_context,
            )
            return response["result"]["structuredContent"]

        for spot_origin, trade_enabled, tool_count in (
            ("https://api-spot.weex.com:443", False, 31),
            ("https://custom-spot.weex.com", False, 31),
            ("https://custom-spot.weex.com", True, 45),
            ("https://api-spot.weex.com:444", False, 31),
            ("https://example.weex.tech:443", False, 31),
        ):
            with self.subTest(spot_origin=spot_origin, trade_enabled=trade_enabled):
                secret_provider = Mock()
                secret_provider.resolve.return_value = ResolvedWeexCredential(
                    key_id="test-id",
                    api_key="test-key",
                    api_secret="test-secret",
                    api_passphrase="test-passphrase",
                    permissions=frozenset({"accountDetails"}),
                    fingerprint="fp_credential",
                    valid_until=context.credential_binding.valid_until,
                )
                with (
                    patch("weex_mcp.adapters.market._default_transport", return_value=b'{"serverTime":42}') as market,
                    patch(
                        "weex_mcp.adapters.account._default_transport", return_value=b'{"balances":[]}',
                    ) as account,
                    patch("weex_mcp.adapters.partner._default_transport") as partner,
                ):
                    try:
                        service = self._local_module().build_local_user_service(
                            settings=Settings(spot_base_url=spot_origin, trade_enabled=trade_enabled),
                            secret_provider=secret_provider,
                        )
                    except PartnerAdapterError as exc:
                        self.fail(f"Partner origin policy prevented Local User assembly: {exc.code}")

                    listed = service.handle_jsonrpc(
                        {"jsonrpc": "2.0", "id": "local-list", "method": "tools/list", "params": {}}
                    )
                    self.assertEqual(len(listed["result"]["tools"]), tool_count)
                    self.assertTrue(call(service, "market_get_server_time", {"market": "spot"})["ok"])
                    self.assertEqual(market.call_args.args[0], f"{spot_origin}/api/v3/time")

                    unavailable = call(service, "partner_verify_referrals", {"user_ids": ["1"]}, invocation_context=context)
                    self.assertEqual(unavailable["error"]["code"], "adapter_not_configured")
                    secret_provider.resolve.assert_not_called()
                    partner.assert_not_called()

                    balance = call(
                        service, "account_get_balance", {"market": "spot", "trading_mode": "live"},
                        invocation_context=context,
                    )
                    self.assertTrue(balance["ok"], balance.get("error"))
                    prepared_request = account.call_args.args[0]
                    self.assertEqual(prepared_request["url"], f"{spot_origin}/api/v3/account")
                    self.assertTrue(prepared_request["headers"]["ACCESS-SIGN"])

    def test_local_partner_schema_is_ref_only_and_dispatches_injected_adapter(self):
        from tests.context_helpers import authenticated_context

        class PartnerAdapter:
            calls = 0

            def verify_referrals(self, **kwargs):
                self.calls += 1
                self.context = kwargs["context"]
                return {
                    "endpoint": "partner.verify-referrals",
                    "method": "GET",
                    "path": "/api/v3/agency/verifyReferrals",
                    "weight": 10,
                    "rate_limit": {"used": {}, "remaining": {}},
                    "retry": {"automatic": False},
                    "environment": "partner_production",
                    "capability_mode": "read_only_query",
                    "data": [],
                }

        adapter = PartnerAdapter()
        service = self._build_service(trade_enabled=False, partner_adapter=adapter)
        listed = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "partner-list", "method": "tools/list", "params": {}}
        )
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        self.assertNotIn(
            "credential",
            tools["partner_verify_referrals"]["inputSchema"]["properties"],
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "partner-call",
                "method": "tools/call",
                "params": {
                    "name": "partner_verify_referrals",
                    "arguments": {
                        "user_ids": ["1"],
                    },
                },
            },
            context=authenticated_context(),
        )
        self.assertTrue(response["result"]["structuredContent"]["ok"])
        self.assertEqual(adapter.calls, 1)
        self.assertEqual(adapter.context.credential_binding.binding_id, "credref_a")

        plaintext = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "partner-plaintext",
                "method": "tools/call",
                "params": {
                    "name": "partner_verify_referrals",
                    "arguments": {
                        "credential": {
                            "type": "plaintext",
                            "api_key": "AK",
                            "api_secret": "SK",
                            "api_passphrase": "PP",
                        },
                        "user_ids": ["1"],
                    },
                },
            },
            context=authenticated_context(),
        )
        self.assertEqual(plaintext["result"]["structuredContent"]["error"]["code"], "invalid_arguments")
        self.assertEqual(adapter.calls, 1)

if __name__ == "__main__":
    unittest.main()
