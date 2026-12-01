from __future__ import annotations

import importlib.util
import inspect
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DIRECT_TOOL_NAMES = {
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


class McpContractionTests(unittest.TestCase):
    def test_public_registry_has_no_broker_or_legacy_trade_surface(self) -> None:
        from weex_mcp.tool_registry import build_default_registry

        default = build_default_registry()
        names = {tool["name"] for tool in default.list_tools()}
        self.assertEqual(len(names), 38)
        self.assertFalse(any(name.startswith("broker_oauth_") for name in names))
        self.assertEqual({name for name in names if name.startswith("trade_")}, DIRECT_TOOL_NAMES)
        with self.assertRaisesRegex(ValueError, "enabled_modules"):
            build_default_registry(enabled_modules={"broker"})
        with self.assertRaisesRegex(ValueError, "enabled_modules"):
            build_default_registry(enabled_modules={"market", "broker"})

        full = build_default_registry(
            enabled_modules={"market", "account", "partner", "trade"}
        )
        self.assertEqual(len(full.list_tools()), 45)

        registry_builder = inspect.signature(build_default_registry).parameters
        self.assertNotIn("credential_modes", registry_builder)
        self.assertNotIn("allow_delegated_authorization", registry_builder)

    def test_runtime_compositions_publish_only_supported_catalogs(self) -> None:
        from weex_mcp.local import build_local_user_service
        from weex_mcp.secret_provider import UnconfiguredSecretProvider
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        def tool_names(service: object) -> set[str]:
            response = service.handle_jsonrpc(  # type: ignore[attr-defined]
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )
            assert response is not None
            return {tool["name"] for tool in response["result"]["tools"]}

        self.assertEqual(len(tool_names(build_default_service())), 13)
        local_read = build_local_user_service(
            settings=Settings(trade_enabled=False),
            secret_provider=UnconfiguredSecretProvider(),
        )
        self.assertEqual(len(tool_names(local_read)), 31)
        local_full = build_local_user_service(
            settings=Settings(trade_enabled=True),
            secret_provider=UnconfiguredSecretProvider(),
        )
        self.assertEqual(len(tool_names(local_full)), 45)
        self.assertEqual(
            {name for name in tool_names(local_full) if name.startswith("trade_")},
            DIRECT_TOOL_NAMES,
        )

    def test_service_and_settings_have_no_approval_or_broker_composition(self) -> None:
        from weex_mcp.service import McpService, build_default_service
        from weex_mcp.settings import Settings

        builder = inspect.signature(build_default_service).parameters
        self.assertNotIn("broker_oauth_adapter", builder)
        self.assertNotIn("approval_binding", builder)
        self.assertNotIn("execution_authorizer", builder)
        service = build_default_service()
        self.assertFalse(hasattr(service, "broker_oauth_adapter"))
        self.assertFalse(hasattr(service, "approval_codec"))
        self.assertFalse(hasattr(service, "execution_authorizer"))
        settings = Settings()
        self.assertFalse(hasattr(settings, "approval_token_secret"))
        self.assertFalse(hasattr(settings, "approval_token_ttl_seconds"))

        constructor = inspect.signature(McpService).parameters
        self.assertNotIn("broker_oauth_adapter", constructor)
        self.assertNotIn("approval_codec", constructor)
        self.assertNotIn("execution_authorizer", constructor)

        from weex_mcp.tool_registry import ToolDefinition, ToolRegistry

        for name, module in (
            ("broker_oauth_generate_authorization_url", "market"),
            ("removed_broker_fixture", "broker"),
        ):
            with self.subTest(name=name, module=module):
                broker_registry = ToolRegistry(
                    [
                        ToolDefinition(
                            name=name,
                            module=module,
                            permission="NONE",
                            description="contraction negative fixture",
                            input_schema={"type": "object"},
                        )
                    ]
                )
                with self.assertRaisesRegex(ValueError, "Broker OAuth"):
                    build_default_service(registry=broker_registry)
        with self.assertRaises(TypeError):
            build_default_service(broker_oauth_adapter=object())  # type: ignore[call-arg]

        tool_definition = inspect.signature(ToolDefinition).parameters
        self.assertNotIn("allow_sensitive_success", tool_definition)

    def test_legacy_authorization_and_trade_callables_are_absent(self) -> None:
        from weex_mcp import execution_authorization, response, secret_provider
        from weex_mcp.local import build_local_user_service
        from weex_mcp.tools import trade

        for name in (
            "ExecutionAuthorizationError",
            "VerifiedExecutionAuthorization",
            "ExecutionAuthorizer",
            "FailClosedExecutionAuthorizer",
        ):
            with self.subTest(name=name):
                self.assertFalse(hasattr(execution_authorization, name))
        for name in ("PlaintextSecretProvider", "RequestSecretProvider"):
            with self.subTest(name=name):
                self.assertFalse(hasattr(secret_provider, name))
        self.assertFalse(hasattr(response, "sensitive_ok_response"))
        self.assertEqual(
            set(execution_authorization.__all__),
            {
                "ExecutionGrant",
                "FailClosedGrantConsumer",
                "GrantClaim",
                "GrantConsumer",
                "GrantConsumerError",
                "GrantRecovery",
                "GrantTerminalReceipt",
                "IssuedGrant",
                "NOT_SENT_TERMINAL_OUTCOME_DIGEST",
            },
        )
        for name in (
            "preview_order",
            "preview_cancel_order",
            "preview_leverage",
            "preview_margin_mode",
            "preview_mutation",
            "confirm_order",
            "confirm_cancel_order",
            "confirm_leverage",
            "confirm_margin_mode",
            "confirm_mutation",
        ):
            with self.subTest(name=name):
                self.assertFalse(hasattr(trade, name))

        local_builder = inspect.signature(build_local_user_service).parameters
        self.assertNotIn("execution_authorizer", local_builder)

    def test_runtime_adapters_do_not_publish_raw_upstream_payloads(self) -> None:
        for path in (
            "src/weex_mcp/adapters/account.py",
            "src/weex_mcp/adapters/market.py",
            "src/weex_mcp/adapters/trade_rest.py",
        ):
            with self.subTest(path=path):
                source = (ROOT / path).read_text(encoding="utf-8")
                self.assertNotIn('"raw":', source)

    def test_removed_runtime_modules_and_scripts_are_absent(self) -> None:
        for module in (
            "weex_mcp.approval_token",
            "weex_mcp.credential_context",
            "weex_mcp.tenant_context",
        ):
            with self.subTest(module=module):
                self.assertIsNone(importlib.util.find_spec(module))
        for path in (
            "scripts/run_demo_full_smoke.py",
            "scripts/run_readonly_acceptance.py",
            "scripts/run_trade_preview_acceptance.py",
            "scripts/run_trade_write_acceptance.py",
        ):
            with self.subTest(path=path):
                self.assertFalse((ROOT / path).exists())

    def test_internal_broker_adapter_is_retained_without_exports(self) -> None:
        import weex_mcp
        import weex_mcp.adapters
        import weex_mcp.service
        from weex_mcp.adapters import broker_oauth

        self.assertTrue(hasattr(broker_oauth, "WeexBrokerOAuthAdapter"))
        self.assertFalse(hasattr(broker_oauth, "__all__"))
        for namespace in (weex_mcp, weex_mcp.adapters, weex_mcp.service):
            for name in ("BrokerOAuthAdapter", "WeexBrokerOAuthAdapter"):
                with self.subTest(namespace=namespace.__name__, name=name):
                    self.assertFalse(hasattr(namespace, name))

    def test_runtime_configuration_has_no_approval_secret_or_oauth_claims(self) -> None:
        paths = (
            ".env.example",
            "compose.yaml",
            "server.json",
            ".github/workflows/ci.yml",
            "scripts/docker-start.sh",
            "Dockerfile",
            "README.md",
            "DEPLOYMENT.md",
            "KNOWN_ISSUES.md",
            "pyproject.toml",
            "MANIFEST.in",
        )
        forbidden = (
            "WEEX_APPROVAL_TOKEN_SECRET",
            "WEEX_APPROVAL_TOKEN_TTL_SECONDS",
            "broker_oauth_generate_authorization_url",
            "broker_oauth_exchange_code_for_api_key",
            "trade_preview_",
            "trade_confirm_",
            "approval_token",
            "delegated_authorization",
            "expected_environment",
            "allow_sensitive_success",
        )
        for path in paths:
            text = (ROOT / path).read_text(encoding="utf-8")
            for value in forbidden:
                with self.subTest(path=path, value=value):
                    if path in {"README.md", "DEPLOYMENT.md"} and value.startswith("broker_oauth_"):
                        continue  # The explicit Broker library composition is documented separately.
                    self.assertNotIn(value, text)

        from weex_mcp.settings import Settings

        try:
            settings = Settings.from_environment(
                {"WEEX_SERVICE_AUTH_TOKEN": "S" * 32},
                require_cloud=True,
            )
        except Exception as exc:
            self.fail(f"service bearer should be the only cloud secret: {exc}")
        self.assertEqual(settings.service_auth_token, "S" * 32)


if __name__ == "__main__":
    unittest.main()
