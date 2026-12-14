from __future__ import annotations

import json
import unittest
from unittest.mock import Mock, patch

from tests.context_helpers import authenticated_context

from weex_mcp.adapters.rest_errors import WeexHttpResponse
from weex_mcp.broker import build_broker_oauth_service, build_broker_service
from weex_mcp.local import build_embedded_service
from weex_mcp.secret_provider import ResolvedWeexCredential, UnconfiguredSecretProvider
from weex_mcp.service import McpService, build_default_service
from weex_mcp.settings import Settings
from weex_mcp.standalone import build_standalone_service
from weex_mcp.tool_registry import ToolRegistry
from weex_mcp.tools.wallet import wallet_transfer_self_tool

_FUNDING = "account_get_funding_balances"
_WALLET = "wallet_transfer_self"
_BROKER = {
    "broker_management_register_user",
    "broker_management_get_user_status",
    "broker_management_update_user_status",
    "broker_management_transfer",
    "broker_management_get_transfer_history",
    "broker_management_create_api_key",
    "broker_management_update_api_key_permissions",
    "broker_management_delete_api_key",
}
_NEW = {_FUNDING, _WALLET, *_BROKER}
_STANDALONE_ENV = {
    "WEEX_MCP_STANDALONE_API_KEY": "example-key",
    "WEEX_MCP_STANDALONE_API_SECRET": "example-secret",
    "WEEX_MCP_STANDALONE_API_PASSPHRASE": "example-passphrase",
}


def _tools(service: McpService) -> set[str]:
    result = service.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]
    return {entry["name"] for entry in result["tools"]}


class FundingWalletBrokerRuntimeTests(unittest.TestCase):
    def test_bound_direct_modes_add_funding_and_keep_write_tools_off_by_default(self) -> None:
        settings = Settings()
        standalone, _ = build_standalone_service(
            settings=settings, environ=_STANDALONE_ENV, local_process=True,
        )
        broker = build_broker_service(settings=settings, secret_provider=UnconfiguredSecretProvider())
        self.assertEqual(_tools(standalone) & _NEW, {_FUNDING})
        self.assertEqual(_tools(broker) & _NEW, {_FUNDING})

    def test_write_flags_only_enable_their_bound_runtime_tools(self) -> None:
        settings = Settings.from_environment({
            "WEEX_WALLET_ENABLED": "true",
            "WEEX_BROKER_MANAGEMENT_ENABLED": "true",
        })
        provider = UnconfiguredSecretProvider()
        standalone, _ = build_standalone_service(
            settings=settings, environ=_STANDALONE_ENV, local_process=True,
        )
        broker = build_broker_service(settings=settings, secret_provider=provider)
        self.assertEqual(_tools(standalone) & _NEW, {_FUNDING, _WALLET})
        self.assertEqual(_tools(broker) & _NEW, {_FUNDING, *_BROKER})
        for service in (standalone, broker):
            discovery = service.handle_jsonrpc({"jsonrpc": "2.0", "id": 2, "method": "server/discover"})["result"]
            availability = discovery["_meta"]["com.weex/mcp"]["runtimeAvailability"]
            self.assertTrue(availability["mutation_ready"])

        public_standalone, _ = build_standalone_service(
            settings=settings, environ={}, local_process=True,
        )
        for service in (
            public_standalone,
            build_broker_service(settings=settings),
            build_broker_oauth_service(settings=settings),
            build_default_service(settings=settings),
            build_embedded_service(settings=settings, secret_provider=provider),
        ):
            with self.subTest(profile=service.runtime_profile):
                self.assertFalse(_tools(service) & _NEW)

    def test_embedded_manifest_does_not_gain_the_new_tools(self) -> None:
        for trade, digest in (
            (False, "sha256:572a3b76f483edcf22dc9b04e89b2d9684023e5295bc5b7a5c7c79bacf898d45"),
            (True, "sha256:5d4a0a397774e62aa2aef2430bdc00461de07f27a6ee9cb09b388dc4ac86cc11"),
        ):
            service = build_embedded_service(
                settings=Settings(trade_enabled=trade),
                secret_provider=UnconfiguredSecretProvider(),
            )
            self.assertEqual(service.compatibility_manifest["manifest_digest"], digest)

    def test_manual_registry_does_not_bypass_wallet_opt_in_or_profile(self) -> None:
        standalone, _ = build_standalone_service(
            settings=Settings(), environ=_STANDALONE_ENV, local_process=True,
        )
        definitions = [standalone.registry.get_tool(name) for name in _tools(standalone)]
        registry = ToolRegistry([*(tool for tool in definitions if tool is not None), wallet_transfer_self_tool()])
        for profile, enabled in (("standalone", False), ("default", True), ("embedded", True)):
            with self.subTest(profile=profile, enabled=enabled), self.assertRaisesRegex(ValueError, "Wallet"):
                build_default_service(
                    settings=Settings(wallet_enabled=enabled), runtime_profile=profile, registry=registry,
                    secret_provider=UnconfiguredSecretProvider(),
                )

    def test_bound_broker_key_is_delivered_only_in_structured_content(self) -> None:
        context = authenticated_context()
        provider = Mock()
        provider.resolve.return_value = ResolvedWeexCredential(
            key_id="fixture-host-key", api_key="fixture-signing-key", api_secret="fixture-signing-secret",
            api_passphrase="fixture-signing-passphrase", permissions=frozenset(),
            fingerprint="fp_credential", valid_until=4_000_000_000_000,
        )
        key, secret, passphrase = "fixture-return-key", "fixture-return-secret", "fixture-input-passphrase"
        response = {"subUserId": 101, "apiKey": key, "secret": secret}
        transport = Mock(return_value=WeexHttpResponse(200, json.dumps(response).encode()))
        with patch("weex_mcp.adapters.broker_management._default_transport", transport):
            service = build_broker_service(settings=Settings(broker_management_enabled=True), secret_provider=provider)
            request = {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {
                    "name": "broker_management_create_api_key",
                    "arguments": {"sub_user_id": "101", "passphrase": passphrase},
                },
            }
            anonymous = service.handle_jsonrpc(request)["result"]
            self.assertEqual(anonymous["error"]["code"], "unauthorized")
            provider.resolve.assert_not_called()
            transport.assert_not_called()
            wrong_binding = authenticated_context(credential_fingerprint="fp_wrong")
            refused = service.handle_jsonrpc(request, context=wrong_binding)["result"]
            self.assertFalse(refused["ok"])
            transport.assert_not_called()

            with self.assertLogs("weex_mcp.audit", level="INFO") as event:
                accepted = service.handle_jsonrpc(request, context=context)["result"]

        transport.assert_called_once()
        private = accepted["structuredContent"]["data"]
        self.assertEqual((private["apiKey"], private["secret"], private["passphrase"]), (key, secret, passphrase))
        ordinary = json.dumps({k: v for k, v in accepted.items() if k != "structuredContent"})
        for value in (key, secret, passphrase, "fixture-signing-secret"):
            self.assertNotIn(value, ordinary)
            self.assertNotIn(value, "\n".join(event.output))
