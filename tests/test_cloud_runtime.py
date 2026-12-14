from __future__ import annotations

import asyncio
import contextlib
import importlib
import io
import json
import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch


async def _call_asgi(
    app, *, method: str, path: str, headers: list[tuple[bytes, bytes]] | None = None, request_body: bytes = b"",
) -> tuple[int, bytes]:
    sent: list[dict[str, object]] = []
    events = [{"type": "http.request", "body": request_body, "more_body": False}]

    async def receive() -> dict[str, object]:
        return events.pop(0)

    async def send(message: dict[str, object]) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "method": method,
            "path": path,
            "query_string": b"",
            "headers": headers or [],
        },
        receive,
        send,
    )
    status = next(message["status"] for message in sent if message["type"] == "http.response.start")
    body = b"".join(message.get("body", b"") for message in sent if message["type"] == "http.response.body")
    return int(status), body


class CloudRuntimeTests(unittest.TestCase):
    def _cloud_env(self) -> dict[str, str]:
        return {
            "WEEX_SERVICE_AUTH_TOKEN": "T" * 48,
            "WEEX_TRADE_ENABLED": "false",
            "WEEX_ALLOWED_ORIGINS": "https://mcp.example.com, https://agent.example.com",
        }

    def test_cloud_environment_requires_service_auth(self):
        with self.assertRaisesRegex(ValueError, "WEEX_SERVICE_AUTH_TOKEN"):
            from weex_mcp.settings import Settings

            Settings.from_environment({}, require_cloud=True)
        settings = Settings.from_environment(
            {"WEEX_SERVICE_AUTH_TOKEN": "S" * 32},
            require_cloud=True,
        )
        self.assertEqual(settings.service_auth_token, "S" * 32)

    def test_cloud_app_is_public_only_without_broker_host(self):
        from weex_mcp.cloud import build_cloud_app

        with patch("weex_mcp.cloud.build_asgi_app", side_effect=lambda *, service: service):
            service = build_cloud_app(self._cloud_env())

        listed = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "broker-list", "method": "tools/list", "params": {}}
        )
        tools = {tool["name"]: tool for tool in listed["result"]["tools"]}
        self.assertEqual(len(tools), 13)
        self.assertTrue(all(name.startswith("market_") for name in tools))
        discovered = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "broker-discover", "method": "server/discover", "params": {}}
        )
        self.assertTrue(discovered["result"]["instructions"].startswith("WEEX MCP tools"))
        self.assertNotIn("Broker OAuth", discovered["result"]["instructions"])
        self.assertNotIn("preview/confirm trading", discovered["result"]["instructions"])

        with patch("weex_mcp.cloud.build_asgi_app", side_effect=lambda *, service: service):
            trade_service = build_cloud_app(self._cloud_env() | {"WEEX_TRADE_ENABLED": "true"})
        trade_listed = trade_service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "broker-trade-list", "method": "tools/list", "params": {}}
        )
        self.assertEqual(len(trade_listed["result"]["tools"]), 13)
        self.assertTrue(
            all(tool["name"].startswith("market_") for tool in trade_listed["result"]["tools"])
        )
        trade_discovered = trade_service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "broker-trade-discover", "method": "server/discover", "params": {}}
        )
        self.assertNotIn("preview/confirm trading", trade_discovered["result"]["instructions"])

    def test_explicit_default_serve_ignores_other_profile_credentials(self):
        from weex_mcp.cloud import build_cloud_app

        environment = self._cloud_env() | {
            "WEEX_MCP_PROFILE": "default",
            "WEEX_MCP_BROKER_FLOW_STORE_FACTORY": "not-a-factory",
            "WEEX_MCP_STANDALONE_API_KEY": "ignored-standalone-fixture",
            "WEEX_TRADE_ENABLED": "true",
        }
        with patch("weex_mcp.cloud.build_asgi_app", side_effect=lambda *, service: service):
            service = build_cloud_app(environment)
        self.assertEqual(service.runtime_profile, "default")
        self.assertEqual(len(service.compatibility_manifest["tools"]), 13)

        del environment["WEEX_SERVICE_AUTH_TOKEN"]
        with self.assertRaisesRegex(ValueError, "WEEX_SERVICE_AUTH_TOKEN"):
            build_cloud_app(environment)

    def test_standalone_http_lists_market_and_partner_without_account_configuration(self):
        from weex_mcp.cloud import build_cloud_app

        environment = self._cloud_env() | {"WEEX_MCP_PROFILE": "standalone", "WEEX_TRADE_ENABLED": "true"}
        app = build_cloud_app(environment)
        headers = [(b"mcp-protocol-version", b"2025-11-25"), (b"authorization", b"Bearer " + b"T" * 48)]

        def request(method, params):
            status, body = asyncio.run(_call_asgi(
                app, method="POST", path="/mcp", headers=headers,
                request_body=json.dumps({"jsonrpc": "2.0", "id": "standalone", "method": method, "params": params}).encode(),
            ))
            self.assertEqual(status, 200)
            return json.loads(body)

        tools = request("tools/list", {})["result"]["tools"]
        self.assertEqual(len(tools), 20)
        self.assertEqual(sum(tool["name"].startswith("market_") for tool in tools), 13)
        self.assertEqual(sum(tool["name"].startswith("partner_") for tool in tools), 7)
        result = request("server/discover", {})["result"]
        self.assertEqual(result["_meta"]["com.weex/mcp"]["compatibility"]["runtime_profile"], "standalone")
        for name in ("account_get_balance", "trade_place_order", "broker_oauth_generate_authorization_url"):
            self.assertEqual(request("tools/call", {"name": name, "arguments": {}})["error"]["code"], -32602)

    def test_standalone_http_binds_startup_credentials_after_bearer_authentication(self):
        from weex_mcp.cloud import build_cloud_app

        environment = self._cloud_env() | {
            "WEEX_MCP_PROFILE": "standalone",
            "WEEX_TRADE_ENABLED": "true",
            "WEEX_MCP_STANDALONE_API_KEY": "fixture-standalone-key",
            "WEEX_MCP_STANDALONE_API_SECRET": "fixture-standalone-secret",
            "WEEX_MCP_STANDALONE_API_PASSPHRASE": "fixture-standalone-passphrase",
        }
        protocol = [(b"mcp-protocol-version", b"2025-11-25")]
        bearer = (b"authorization", b"Bearer " + b"T" * 48)
        body = b'{"jsonrpc":"2.0","id":"account","method":"tools/call","params":{"name":"account_get_balance","arguments":{"market":"spot","trading_mode":"live"}}}'
        listed_body = b'{"jsonrpc":"2.0","id":"list","method":"tools/list","params":{}}'
        with patch("weex_mcp.adapters.account._default_transport", return_value=b'{"balances":[]}') as transport:
            app = build_cloud_app(environment)
            denied, _ = asyncio.run(_call_asgi(app, method="POST", path="/mcp", headers=protocol, request_body=body))
            self.assertEqual(denied, 401)
            transport.assert_not_called()
            headers = [*protocol, bearer, (b"x-tenant-id", b"ignored-client-tenant")]
            status, data = asyncio.run(_call_asgi(app, method="POST", path="/mcp", headers=headers, request_body=listed_body))
            self.assertEqual(status, 200)
            names = {tool["name"] for tool in json.loads(data)["result"]["tools"]}
            self.assertEqual(len(names), 46)
            self.assertIn("account_get_funding_balances", names)
            self.assertIn("trade_place_order", names)
            self.assertNotIn("broker_oauth_generate_authorization_url", names)
            status, data = asyncio.run(_call_asgi(app, method="POST", path="/mcp", headers=headers, request_body=body))
            self.assertEqual(status, 200)
            self.assertTrue(json.loads(data)["result"]["structuredContent"]["ok"])
            transport.assert_called_once()
            self.assertEqual(transport.call_args.args[0]["headers"]["ACCESS-KEY"], "fixture-standalone-key")
            self.assertNotIn(b"fixture-standalone", data)

    def test_standalone_private_asgi_cannot_drop_service_bearer(self):
        from weex_mcp.asgi_app import build_asgi_app
        from weex_mcp.settings import Settings
        from weex_mcp.standalone import build_standalone_service

        service, context = build_standalone_service(
            settings=Settings(service_auth_token="T" * 48),
            environ={
                "WEEX_MCP_STANDALONE_API_KEY": "fixture-key",
                "WEEX_MCP_STANDALONE_API_SECRET": "fixture-secret",
                "WEEX_MCP_STANDALONE_API_PASSPHRASE": "fixture-passphrase",
            },
            local_process=False,
        )
        with self.assertRaisesRegex(ValueError, "WEEX_SERVICE_AUTH_TOKEN"):
            build_asgi_app(service=service, settings=Settings(), context_factory=lambda _: context())

    def test_configured_broker_http_binds_each_request_through_its_host(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.asgi_app import build_asgi_app
        from weex_mcp.broker import build_broker_service
        from weex_mcp.secret_provider import ResolvedWeexCredential
        from weex_mcp.settings import Settings

        a = authenticated_context(tenant_id="tenant-a", binding_id="binding-a", credential_fingerprint="fingerprint-a")
        b = authenticated_context(tenant_id="tenant-b", binding_id="binding-b", credential_fingerprint="fingerprint-b")
        context_factory = Mock(side_effect=(None, a, b))

        def resolve(*, invocation_context, required_capabilities):
            self.assertEqual(required_capabilities, {"account.spot.get_balance", "accountDetails"})
            binding = invocation_context.credential_binding
            return ResolvedWeexCredential(
                key_id=binding.binding_id,
                api_key="fixture-" + invocation_context.principal.tenant_id,
                api_secret="fixture-secret",
                api_passphrase="fixture-passphrase",
                permissions=frozenset(),
                fingerprint=binding.credential_fingerprint,
                valid_until=binding.valid_until,
            )

        provider = Mock()
        provider.resolve.side_effect = resolve
        settings = Settings(service_auth_token="T" * 48, trade_enabled=True)
        headers = [
            (b"mcp-protocol-version", b"2025-11-25"),
            (b"authorization", b"Bearer " + b"T" * 48),
            (b"x-tenant-id", b"tenant-b"),
        ]
        body = b'{"jsonrpc":"2.0","id":"account","method":"tools/call","params":{"name":"account_get_balance","arguments":{"market":"spot","trading_mode":"live"}}}'
        with patch("weex_mcp.adapters.account._default_transport", return_value=b'{"balances":[]}') as transport:
            service = build_broker_service(settings=settings, secret_provider=provider)
            app = build_asgi_app(service=service, context_factory=context_factory)
            status, data = asyncio.run(_call_asgi(app, method="POST", path="/mcp", headers=headers, request_body=body))
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(data)["result"]["structuredContent"]["error"]["code"], "unauthorized")
            provider.resolve.assert_not_called()
            transport.assert_not_called()
            for _ in (a, b):
                status, data = asyncio.run(_call_asgi(app, method="POST", path="/mcp", headers=headers, request_body=body))
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(data)["result"]["structuredContent"]["ok"])
                self.assertNotIn(b"fixture-", data)
            self.assertEqual([call.args[0]["headers"]["ACCESS-KEY"] for call in transport.call_args_list],
                             ["fixture-tenant-a", "fixture-tenant-b"])

    def test_serve_broker_needs_only_profile_and_ignores_old_oauth_environment(self):
        from weex_mcp.__main__ import main

        request = b'{"jsonrpc":"2.0","id":"broker-list","method":"tools/list","params":{}}'
        protocol = [(b"mcp-protocol-version", b"2025-11-25")]
        retired_settings = {
            "WEEX_MCP_BROKER_FLOW_STORE_FACTORY": "unimportable_fixture:make_store",
            "WEEX_MCP_BROKER_CLIENT_ID": " ",
            "WEEX_MCP_BROKER_CLIENT_SECRET": " ",
            "WEEX_MCP_BROKER_REDIRECT_URI": "relative/old-callback",
        }
        cases = (({}, ""), (retired_settings, ""), ({"WEEX_TRADE_ENABLED": "true"}, "T" * 32))
        for environment_overrides, token in cases:
            with self.subTest(settings=tuple(environment_overrides), service_token_configured=bool(token)):
                environment = {"WEEX_MCP_PROFILE": "broker_server"} | environment_overrides
                if token:
                    environment["WEEX_SERVICE_AUTH_TOKEN"] = token

                def start_server(target, *, factory, token=token, **_kwargs):
                    self.assertTrue(factory)
                    module, attribute = target.split(":")
                    app = getattr(importlib.import_module(module), attribute)()
                    headers = list(protocol)
                    if token:
                        denied, _ = asyncio.run(
                            _call_asgi(app, method="POST", path="/mcp", headers=headers, request_body=request)
                        )
                        self.assertEqual(denied, 401)
                        headers.append((b"authorization", f"Bearer {token}".encode()))
                    status, body = asyncio.run(
                        _call_asgi(app, method="POST", path="/mcp", headers=headers, request_body=request)
                    )
                    self.assertEqual(status, 200)
                    tools = json.loads(body)["result"]["tools"]
                    names = {tool["name"] for tool in tools}
                    self.assertEqual(len(names), 22)
                    self.assertEqual(sum(name.startswith("partner_") for name in names), 7)
                    self.assertEqual(
                        {name for name in names if not name.startswith(("market_", "partner_"))},
                        {"broker_oauth_generate_authorization_url", "broker_oauth_exchange_code_for_api_key"},
                    )

                run = Mock(side_effect=start_server)
                with (
                    patch.dict(os.environ, environment, clear=True),
                    patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(main(["serve"]), 0)
                run.assert_called_once()

    def test_serve_rejects_invalid_profile_or_configured_bearer_before_starting(self):
        from weex_mcp.__main__ import main

        cases = (
            (self._cloud_env() | {"WEEX_MCP_PROFILE": "unknown-profile"}, "WEEX_MCP_PROFILE"),
            (self._cloud_env() | {"WEEX_MCP_PROFILE": "local_user"}, "WEEX_MCP_PROFILE"),
            (self._cloud_env() | {"WEEX_MCP_PROFILE": "embedded"}, "WEEX_MCP_PROFILE"),
            (
                self._cloud_env() | {
                    "WEEX_MCP_PROFILE": "standalone",
                    "WEEX_MCP_STANDALONE_API_KEY": "partial-key-fixture",
                },
                "WEEX_MCP_STANDALONE_API_SECRET",
            ),
            (
                {"WEEX_MCP_PROFILE": "broker_server", "WEEX_SERVICE_AUTH_TOKEN": "short-token-fixture"},
                "WEEX_SERVICE_AUTH_TOKEN",
            ),
        )
        for environment, expected in cases:
            with self.subTest(expected=expected, configuration=tuple(environment)):
                stderr = io.StringIO()
                run = Mock()
                with (
                    patch.dict(os.environ, environment, clear=True),
                    patch.dict(sys.modules, {"uvicorn": SimpleNamespace(run=run)}),
                    contextlib.redirect_stderr(stderr),
                ):
                    self.assertEqual(main(["serve"]), 2)
                run.assert_not_called()
                self.assertIn(expected, stderr.getvalue())
                self.assertNotIn("short-token-fixture", stderr.getvalue())
                self.assertNotIn("partial-key-fixture", stderr.getvalue())
                self.assertNotIn("Traceback", stderr.getvalue())

    def test_cloud_broker_rejects_credential_ref_before_account_adapter(self):
        from weex_mcp.cloud import build_cloud_app

        class AccountAdapter:
            calls = 0

            def get_balance(self, **_kwargs):
                self.calls += 1
                return {"balances": []}

        adapter = AccountAdapter()
        with (
            patch("weex_mcp.service.WeexAccountRestAdapter", return_value=adapter),
            patch("weex_mcp.cloud.build_asgi_app", side_effect=lambda *, service: service),
        ):
            service = build_cloud_app(self._cloud_env())

        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "broker-ref",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "credential": {
                            "type": "credential_ref",
                            "key_id": "key",
                            "ref": "ref",
                        },
                    },
                },
            }
        )

        self.assertNotIn("result", response)
        self.assertEqual(response["error"]["code"], -32602)
        self.assertEqual(adapter.calls, 0)

    def test_cloud_public_only_service_has_no_approval_runtime(self):
        from weex_mcp.cloud import build_cloud_app

        environment = self._cloud_env() | {
            "WEEX_SPOT_BASE_URL": "https://stg-spot.weex.tech/",
            "WEEX_FUTURES_BASE_URL": "https://stg-futures.weex.tech/",
        }
        with patch("weex_mcp.cloud.build_asgi_app", side_effect=lambda *, service: service):
            service = build_cloud_app(environment)
        self.assertFalse(hasattr(service, "approval_codec"))
        self.assertEqual(
            len(service.handle_jsonrpc(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
            )["result"]["tools"]),
            13,
        )

    def test_cloud_environment_parses_and_redacts_sensitive_settings(self):
        from weex_mcp.settings import Settings

        environment = self._cloud_env() | {
            "WEEX_MAX_REQUEST_BYTES": "2097152",
            "WEEX_MARKET_TIMEOUT_SECONDS": "3.5",
            "WEEX_ACCOUNT_TIMEOUT_SECONDS": "7",
            "WEEX_AUDIT_LOG_FILE": "/var/log/weex-mcp/audit.log",
        }
        settings = Settings.from_environment(environment, require_cloud=True)

        self.assertTrue(settings.trade_enabled is False)
        self.assertEqual(settings.max_request_bytes, 2_097_152)
        self.assertEqual(settings.market_timeout_seconds, 3.5)
        self.assertEqual(settings.account_timeout_seconds, 7.0)
        self.assertEqual(settings.allowed_origins, ("https://mcp.example.com", "https://agent.example.com"))
        self.assertEqual(settings.audit_log_file, "/var/log/weex-mcp/audit.log")
        self.assertNotIn("T" * 48, repr(settings))

    def test_service_bearer_requires_at_least_32_ascii_characters(self):
        from weex_mcp.settings import Settings

        with self.assertRaisesRegex(ValueError, "at least 32"):
            Settings.from_environment(
                self._cloud_env() | {"WEEX_SERVICE_AUTH_TOKEN": "short-service-token"},
                require_cloud=True,
            )
        with self.assertRaisesRegex(ValueError, "at least 32"):
            Settings(service_auth_token="x" * 31)

        self.assertEqual(Settings(service_auth_token="x" * 32).service_auth_token, "x" * 32)

    def test_environment_parses_https_upstreams_and_market_retry_settings(self):
        from weex_mcp.settings import Settings

        settings = Settings.from_environment(
            self._cloud_env()
            | {
                "WEEX_SPOT_BASE_URL": "https://stg-spotpro-openapi.weex.tech/",
                "WEEX_FUTURES_BASE_URL": "https://stg-api-contract.weex.tech",
                "WEEX_MARKET_MAX_ATTEMPTS": "4",
                "WEEX_MARKET_RETRY_BASE_DELAY_SECONDS": "0.25",
            },
            require_cloud=True,
        )

        self.assertEqual(getattr(settings, "spot_base_url", None), "https://stg-spotpro-openapi.weex.tech")
        self.assertEqual(getattr(settings, "futures_base_url", None), "https://stg-api-contract.weex.tech")
        self.assertEqual(getattr(settings, "market_max_attempts", None), 4)
        self.assertEqual(getattr(settings, "market_retry_base_delay_seconds", None), 0.25)

    def test_environment_rejects_unsafe_weex_upstream_urls(self):
        from weex_mcp.settings import Settings

        invalid_urls = (
            "http://stg-api-contract.weex.tech",
            "https://user:pass@stg-api-contract.weex.tech",
            "https://stg-api-contract.weex.tech/private/path",
            "https://stg-api-contract.weex.tech?target=other",
            "https://stg-api-contract.weex.tech#fragment",
        )
        for value in invalid_urls:
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "WEEX_FUTURES_BASE_URL"):
                    Settings.from_environment(
                        self._cloud_env() | {"WEEX_FUTURES_BASE_URL": value},
                        require_cloud=True,
                    )

    def test_default_service_wires_deployment_upstreams_to_all_rest_adapters(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        try:
            settings = Settings(
                trade_enabled=True,
                spot_base_url="https://stg-spotpro-openapi.weex.tech",
                futures_base_url="https://stg-api-contract.weex.tech",
            )
        except TypeError as exc:
            self.fail(str(exc))
        service = build_default_service(settings=settings)

        for adapter in (service.market_adapter, service.account_adapter, service.trade_adapter):
            with self.subTest(adapter=adapter.__class__.__name__):
                self.assertEqual(adapter.spot_base_url, settings.spot_base_url)
                self.assertEqual(adapter.futures_base_url, settings.futures_base_url)
        self.assertEqual(service.market_adapter.max_attempts, settings.market_max_attempts)

    def test_settings_reject_empty_query_and_fragment_delimiters(self):
        from weex_mcp.settings import Settings, SettingsError

        for delimiter in ("?", "#"):
            for field, value in (
                ("spot_base_url", "https://api-spot.weex.com" + delimiter),
                ("futures_base_url", "https://api-contract.weex.com/" + delimiter),
                ("allowed_origins", ("https://mcp.example.com" + delimiter,)),
            ):
                with self.subTest(field=field, delimiter=delimiter), self.assertRaises(SettingsError):
                    Settings(**{field: value})

    def test_environment_rejects_invalid_values_before_server_start(self):
        from weex_mcp.settings import Settings

        invalid_values = {
            "WEEX_TRADE_ENABLED": "sometimes",
            "WEEX_MAX_REQUEST_BYTES": "-1",
            "WEEX_MARKET_TIMEOUT_SECONDS": "nan",
            "WEEX_ALLOWED_ORIGINS": "*",
            "WEEX_MARKET_MAX_ATTEMPTS": "0",
            "WEEX_MARKET_RETRY_BASE_DELAY_SECONDS": "-1",
        }
        for name, value in invalid_values.items():
            with self.subTest(name=name):
                environment = self._cloud_env() | {name: value}
                with self.assertRaisesRegex(ValueError, name):
                    Settings.from_environment(environment, require_cloud=True)

    def test_direct_settings_reject_non_integer_market_attempt_counts(self):
        from weex_mcp.settings import Settings

        for value in (True, 1.5, "3"):
            with self.subTest(value=value):
                with self.assertRaisesRegex(ValueError, "market_max_attempts"):
                    Settings(market_max_attempts=value)

    def test_direct_settings_reject_invalid_public_configuration(self):
        from weex_mcp.settings import Settings, SettingsError

        invalid_values = (
            ("trade_enabled", "false"),
            ("server_name", "   "),
            ("server_version", ""),
            ("protocol_version", ""),
            ("max_request_bytes", True),
            ("max_request_bytes", 0),
            ("max_request_bytes", "1024"),
            ("market_timeout_seconds", True),
            ("market_timeout_seconds", 0),
            ("market_timeout_seconds", "5"),
            ("market_retry_base_delay_seconds", True),
            ("market_retry_base_delay_seconds", -1),
            ("market_retry_base_delay_seconds", "0.1"),
            ("account_timeout_seconds", True),
            ("account_timeout_seconds", 0),
            ("account_timeout_seconds", "5"),
            ("partner_timeout_seconds", True),
            ("partner_timeout_seconds", 0),
            ("partner_timeout_seconds", "30"),
            ("service_auth_token", 123),
            ("allowed_origins", ["https://mcp.example.com"]),
            ("allowed_origins", ("*",)),
        )
        for name, value in invalid_values:
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(SettingsError, name):
                    Settings(**{name: value})

    def test_direct_settings_normalizes_public_configuration(self):
        from weex_mcp.settings import Settings

        settings = Settings(
            server_name="  embedded-weex-mcp  ",
            server_version="  1.2.3  ",
            protocol_version="  2099-01-01  ",
            allowed_origins=("https://mcp.example.com/", "https://mcp.example.com"),
        )

        self.assertEqual(settings.server_name, "embedded-weex-mcp")
        self.assertEqual(settings.server_version, "1.2.3")
        self.assertEqual(settings.protocol_version, "2099-01-01")
        self.assertEqual(settings.allowed_origins, ("https://mcp.example.com",))

    def test_default_service_rejects_non_boolean_trade_override(self):
        from weex_mcp.service import build_default_service

        with self.assertRaisesRegex(ValueError, "trade_enabled"):
            build_default_service(trade_enabled="false")

    def test_service_bearer_rejects_non_ascii_values_for_reliable_http_comparison(self):
        from weex_mcp.settings import Settings

        with self.assertRaisesRegex(ValueError, "ASCII"):
            Settings.from_environment(
                self._cloud_env() | {"WEEX_SERVICE_AUTH_TOKEN": ("x" * 31) + "é"},
                require_cloud=True,
            )
        with self.assertRaisesRegex(ValueError, "ASCII"):
            Settings(service_auth_token=("x" * 31) + "é")

    def test_local_environment_still_allows_embedded_defaults(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        settings = Settings.from_environment({}, require_cloud=False)
        service = build_default_service(settings=settings)

        self.assertEqual(settings.service_auth_token, "")
        self.assertFalse(service.settings.trade_enabled)

    def test_cloud_app_exposes_readyz_without_exposing_secrets(self):
        from weex_mcp.cloud import build_cloud_app

        app = build_cloud_app(self._cloud_env())
        status, body = asyncio.run(_call_asgi(app, method="GET", path="/readyz"))
        payload = json.loads(body)

        self.assertEqual(status, 200)
        self.assertTrue(payload["ready"])
        self.assertNotIn("S" * 48, body.decode())
        self.assertNotIn("T" * 48, body.decode())

    def test_serve_cli_keeps_local_flags_and_dispatches_cloud_server(self):
        from weex_mcp.__main__ import main

        with patch.dict(os.environ, self._cloud_env(), clear=True), patch("weex_mcp.cloud.run_cloud_server") as run_server:
            result = main(["serve", "--host", "0.0.0.0", "--port", "9090", "--workers", "2"])

        self.assertEqual(result, 0)
        run_server.assert_called_once_with(host="0.0.0.0", port=9090, workers=2)

    def test_serve_cli_and_docker_healthcheck_share_the_environment_port(self):
        from pathlib import Path

        from weex_mcp.__main__ import main

        environment = self._cloud_env() | {"WEEX_MCP_PORT": "9191"}
        with patch.dict(os.environ, environment, clear=True), patch("weex_mcp.cloud.run_cloud_server") as run_server:
            result = main(["serve"])

        self.assertEqual(result, 0)
        run_server.assert_called_once_with(host="127.0.0.1", port=9191, workers=1)
        dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
        self.assertIn("WEEX_MCP_PORT=8080", dockerfile)
        self.assertIn("os.environ", dockerfile)
        self.assertNotIn("127.0.0.1:8080/readyz", dockerfile)
        self.assertIn('["weex-mcp", "serve", "--host", "0.0.0.0"', dockerfile)

    def test_compose_wires_file_audit_log_to_host_volume(self):
        from pathlib import Path

        project = Path(__file__).resolve().parents[1]
        compose = (project / "compose.yaml").read_text()
        startup = (project / "scripts" / "docker-start.sh").read_text()

        self.assertIn("WEEX_AUDIT_LOG_FILE", compose)
        self.assertIn("/var/log/weex-mcp/weex_mcp_audit.log", compose)
        self.assertIn("./logs:/var/log/weex-mcp", compose)
        self.assertIn("WEEX_MCP_CONTAINER_UID", compose)
        self.assertIn("mkdir -p \"$PROJECT_ROOT/logs\"", startup)
        self.assertIn("WEEX_AUDIT_LOG_FILE=/var/log/weex-mcp/weex_mcp_audit.log", startup)
        self.assertIn('WEEX_MCP_CONTAINER_UID="$CONTAINER_UID"', startup)
        self.assertIn('WEEX_MCP_CONTAINER_GID="$CONTAINER_GID"', startup)

    def test_serve_cli_allows_an_explicit_environment_bind_host(self):
        from weex_mcp.__main__ import main

        environment = self._cloud_env() | {"WEEX_MCP_BIND_HOST": "192.168.1.20"}
        with patch.dict(os.environ, environment, clear=True), patch("weex_mcp.cloud.run_cloud_server") as run_server:
            result = main(["serve"])

        self.assertEqual(result, 0)
        run_server.assert_called_once_with(host="192.168.1.20", port=8080, workers=1)

    def test_serve_cli_reports_invalid_cloud_configuration_without_traceback(self):
        from weex_mcp.__main__ import main

        stderr = io.StringIO()
        with patch.dict(os.environ, {}, clear=True), contextlib.redirect_stderr(stderr):
            result = main(["serve"])

        self.assertEqual(result, 2)
        self.assertIn("WEEX_SERVICE_AUTH_TOKEN", stderr.getvalue())
        self.assertNotIn("Traceback", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
