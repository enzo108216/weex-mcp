from __future__ import annotations

import json
import unittest
from unittest.mock import Mock

START = "broker_oauth_generate_authorization_url"
EXCHANGE = "broker_oauth_exchange_code_for_api_key"


def rpc(service, method, **params):
    response = service.handle_jsonrpc({"jsonrpc": "2.0", "id": "broker-fixture", "method": method, "params": params})
    assert response is not None
    return response


class BrokerRuntimeTests(unittest.TestCase):
    def test_broker_embedding_runs_two_distinct_clients_and_limits_sensitive_output(self) -> None:
        from jsonschema import Draft202012Validator

        from weex_mcp.broker import build_broker_oauth_service
        from weex_mcp.settings import Settings

        adapter = Mock()
        verifier = "v" * 43
        security = {
            "state": "s" * 22, "code_verifier": verifier, "code_challenge": "x" * 43,
            "code_challenge_method": "S256",
        }
        adapter.generate_authorization_url.side_effect = lambda *, client_id, redirect_uri, oauth_security: {
            "authorization_url": "https://affiliate.weex.com/fixture/" + client_id,
            "client_id": client_id, "redirect_uri": redirect_uri, "oauth_security": security,
        }
        adapter.exchange_code_for_api_key.side_effect = lambda **args: {
            "api_key": args["client_id"] + "-fixture-key",
            "api_secret": "fixture-secret",
            "api_passphrase": "fixture-passphrase",
            "access_token": "fixture-unexpected-token",
        }
        service = build_broker_oauth_service(settings=Settings(trade_enabled=True), adapter=adapter)
        listed = rpc(service, "tools/list")["result"]
        self.assertEqual({tool["name"] for tool in listed["tools"]}, {START, EXCHANGE})
        self.assertNotEqual(listed.get("cacheScope"), "public")
        discovered = rpc(service, "server/discover")["result"]
        self.assertEqual(discovered["_meta"]["com.weex/mcp"]["compatibility"]["runtime_profile"], "broker_server")
        self.assertNotEqual(discovered.get("cacheScope"), "public")
        tools = {tool["name"]: tool for tool in listed["tools"]}
        self.assertEqual(set(tools[START]["inputSchema"]["required"]), {"client_id", "redirect_uri"})
        self.assertEqual(set(tools[EXCHANGE]["inputSchema"]["required"]), {
            "client_id", "client_secret", "redirect_uri", "code", "code_verifier",
        })

        self.assertTrue(tools[START]["annotations"]["readOnlyHint"])
        self.assertFalse(tools[EXCHANGE]["annotations"]["readOnlyHint"])
        outputs = {name: Draft202012Validator(tool["outputSchema"]) for name, tool in tools.items()}

        for index in (1, 2):
            with self.subTest(client=index):
                request = {"client_id": f"client-{index}", "redirect_uri": f"https://broker{index}.example/callback"}
                url = "https://affiliate.weex.com/fixture/" + request["client_id"]
                start = rpc(service, "tools/call", name=START, arguments=request)["result"]
                start_content = start.pop("structuredContent")
                outputs[START].validate(start_content)
                self.assertEqual(start_content, {"ok": True, "data": {
                    **request, "authorization_url": url, "oauth_security": security,
                }})
                self.assertNotIn(verifier, json.dumps(start))
                self.assertNotIn(url, json.dumps(start))
                adapter.generate_authorization_url.assert_called_with(**request, oauth_security=None)

                exchange = {**request, "client_secret": f"fixture-client-secret-{index}",
                            "code": f"fixture-code-{index}", "code_verifier": verifier}
                final = rpc(service, "tools/call", name=EXCHANGE, arguments=exchange)["result"]
                credential_content = final.pop("structuredContent")
                outputs[EXCHANGE].validate(credential_content)
                self.assertEqual(credential_content, {"ok": True, "data": {"credential": {
                    "type": "plaintext", "api_key": request["client_id"] + "-fixture-key",
                    "api_secret": "fixture-secret", "api_passphrase": "fixture-passphrase",
                }}})
                for secret in ("fixture-secret", "fixture-key", "fixture-passphrase", "fixture-client-secret",
                               "fixture-code", "fixture-unexpected-token", verifier):
                    self.assertNotIn(secret, json.dumps(final))
                adapter.exchange_code_for_api_key.assert_called_with(**exchange)

        invalid = rpc(service, "tools/call", name=EXCHANGE, arguments={**exchange, "unexpected-secret-key": ""})
        self.assertEqual(invalid["result"]["structuredContent"]["error"]["code"], "invalid_arguments")
        outputs[EXCHANGE].validate(invalid["result"]["structuredContent"])
        self.assertNotIn("unexpected-secret-key", json.dumps(invalid))
        self.assertEqual(adapter.exchange_code_for_api_key.call_count, 2)

    def test_default_and_local_catalogs_cannot_call_broker_tools(self) -> None:
        from weex_mcp.local import build_local_user_service
        from weex_mcp.secret_provider import UnconfiguredSecretProvider
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        cases = (
            (build_default_service(), 13),
            (build_local_user_service(settings=Settings(), secret_provider=UnconfiguredSecretProvider()), 31),
            (build_local_user_service(settings=Settings(trade_enabled=True), secret_provider=UnconfiguredSecretProvider()), 45),
        )
        for service, size in cases:
            with self.subTest(profile=service.runtime_profile, size=size):
                tools = rpc(service, "tools/list")["result"]["tools"]
                self.assertEqual(len(tools), size)
                self.assertFalse(any(tool["name"] in {START, EXCHANGE} for tool in tools))
                for name in (START, EXCHANGE):
                    self.assertIn("error", rpc(service, "tools/call", name=name, arguments={}))

    def test_default_builder_does_not_enable_broker_workflow(self) -> None:
        from weex_mcp.service import build_default_service

        with self.assertRaisesRegex(ValueError, "Broker OAuth"):
            build_default_service(runtime_profile="broker_server")

    def test_broker_catalog_always_lists_partner_and_configures_account_and_trade(self) -> None:
        from weex_mcp.broker import build_broker_service
        from weex_mcp.settings import Settings

        for provider, enabled, count in ((None, True, 22), (Mock(), False, 34), (Mock(), True, 48)):
            with self.subTest(credentials_configured=provider is not None, trade_enabled=enabled):
                service = build_broker_service(settings=Settings(trade_enabled=enabled), secret_provider=provider)
                listed = rpc(service, "tools/list")["result"]["tools"]
                names = {tool["name"] for tool in listed}
                self.assertEqual(len(names), count)
                self.assertEqual(sum(name.startswith("partner_") for name in names), 7)
                self.assertTrue({START, EXCHANGE}.issubset(names))
                self.assertEqual("account_get_balance" in names, provider is not None)
                self.assertEqual("account_get_funding_balances" in names, provider is not None)
                self.assertEqual("trade_place_order" in names, provider is not None and enabled)

    def test_standalone_and_broker_reject_the_embedded_trade_workflow(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.broker import build_broker_oauth_service, build_broker_service
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings
        from weex_mcp.standalone import build_standalone_service

        settings = Settings(trade_enabled=True)
        context = authenticated_context()
        write = Mock()
        standalone, _ = build_standalone_service(
            settings=settings,
            environ={
                "WEEX_MCP_STANDALONE_API_KEY": "fixture-key",
                "WEEX_MCP_STANDALONE_API_SECRET": "fixture-secret",
                "WEEX_MCP_STANDALONE_API_PASSPHRASE": "fixture-passphrase",
            },
            local_process=True,
        )
        services = (
            (build_default_service(settings=settings, runtime_profile="standalone"), False),
            (build_broker_oauth_service(settings=settings), False),
            (standalone, True),
            (build_broker_service(settings=settings, secret_provider=Mock()), True),
        )
        calls = {
            "prepare_mutation": {"tool_name": "trade_place_order", "arguments": {}},
            "execute_mutation": {"tool_name": "trade_place_order", "arguments": {}, "write": write},
            "recover_mutation": {"tool_name": "trade_place_order"},
            "reconcile_mutation": {"prepared_mutation": {}},
        }
        for service, direct_trade_enabled in services:
            for name, arguments in calls.items():
                with self.subTest(profile=service.runtime_profile, enabled=direct_trade_enabled, method=name):
                    with self.assertRaisesRegex(ValueError, "Trade workflow requires an embedded host"):
                        getattr(service, name)(invocation_context=context, **arguments)
            with self.subTest(profile=service.runtime_profile, enabled=direct_trade_enabled):
                self.assertIs(service.settings.trade_enabled, direct_trade_enabled)
        write.assert_not_called()
