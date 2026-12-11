from __future__ import annotations

import io
import json
import os
import unittest
from unittest.mock import patch


class StdioServerTests(unittest.TestCase):
    def _run(self, *requests: dict[str, object]) -> list[dict[str, object]]:
        from weex_mcp.stdio_server import run_stdio_server

        stdin = io.StringIO("".join(f"{json.dumps(request)}\n" for request in requests))
        stdout = io.StringIO()
        self.assertEqual(run_stdio_server(stdin=stdin, stdout=stdout), 0)
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def test_stdio_reports_invalid_no_id_envelopes_without_acknowledging_notifications(self):
        responses = self._run(
            {"jsonrpc": "2.0"},
            {"jsonrpc": "1.0", "method": "tools/list"},
            {"jsonrpc": "2.0", "method": " "},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        self.assertEqual([(row["id"], row["error"]["code"]) for row in responses], [(None, -32600)] * 3)

    def test_ping_uses_the_negotiated_response_shape_and_requires_modern_metadata(self):
        ping = {"jsonrpc": "2.0", "id": "heartbeat", "method": "ping"}
        missing, modern = self._run(ping, {**ping, "params": {"_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }}})
        self.assertEqual(missing["error"]["code"], -32602)
        self.assertEqual(modern, {"jsonrpc": "2.0", "id": "heartbeat", "result": {"resultType": "complete"}})
        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                _, legacy = self._run(
                    {
                        "jsonrpc": "2.0", "id": "init", "method": "initialize",
                        "params": {
                            "protocolVersion": version, "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                    ping,
                )
                self.assertEqual(legacy, {"jsonrpc": "2.0", "id": "heartbeat", "result": {}})

    def test_modern_request_requires_protocol_metadata(self):
        responses = self._run(
            {"jsonrpc": "2.0", "id": "missing-meta", "method": "tools/list", "params": {}}
        )

        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32602)
        self.assertIn("protocol_version_missing", responses[0]["error"]["message"])

    def test_modern_request_requires_protocol_version_inside_metadata(self):
        responses = self._run(
            {
                "jsonrpc": "2.0",
                "id": "missing-version",
                "method": "tools/list",
                "params": {
                    "_meta": {"io.modelcontextprotocol/clientCapabilities": {}}
                },
            }
        )

        self.assertEqual(responses[0]["error"]["code"], -32602)
        self.assertIn("protocol_version_missing", responses[0]["error"]["message"])

    def test_modern_request_rejects_unsupported_protocol_version(self):
        responses = self._run(
            {
                "jsonrpc": "2.0",
                "id": "unsupported-version",
                "method": "tools/list",
                "params": {
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "1900-01-01",
                        "io.modelcontextprotocol/clientCapabilities": {},
                    }
                },
            }
        )

        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32022)
        self.assertEqual(responses[0]["error"]["data"]["supported"], ["2026-07-28"])
        self.assertEqual(responses[0]["error"]["data"]["requested"], "1900-01-01")

    def test_modern_request_with_required_metadata_succeeds(self):
        responses = self._run(
            {
                "jsonrpc": "2.0",
                "id": "modern-list",
                "method": "tools/list",
                "params": {
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                        "io.modelcontextprotocol/clientCapabilities": {},
                    }
                },
            }
        )

        self.assertEqual(len(responses), 1)
        self.assertEqual(len(responses[0]["result"]["tools"]), 20)

    def test_stdio_ignores_cloud_broker_profile_and_factory(self):
        with patch.dict(os.environ, {
            "WEEX_MCP_PROFILE": "broker_server",
            "WEEX_MCP_BROKER_FLOW_STORE_FACTORY": "unimportable_broker_fixture:make_store",
        }, clear=True):
            responses = self._run(
                {
                    "jsonrpc": "2.0",
                    "id": "stdio-list",
                    "method": "tools/list",
                    "params": {
                        "_meta": {
                            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                            "io.modelcontextprotocol/clientCapabilities": {},
                        }
                    },
                }
            )
        tools = responses[0]["result"]["tools"]
        self.assertEqual(len(tools), 20)
        self.assertEqual(sum(tool["name"].startswith("partner_") for tool in tools), 7)
        self.assertTrue(all(tool["name"].startswith(("market_", "partner_")) for tool in tools))

    def test_stdio_discovery_identifies_standalone_mode(self):
        responses = self._run({
            "jsonrpc": "2.0", "id": "stdio-discover", "method": "server/discover",
            "params": {"_meta": {
                "io.modelcontextprotocol/protocolVersion": "2026-07-28",
                "io.modelcontextprotocol/clientCapabilities": {},
            }},
        })
        manifest = responses[0]["result"]["_meta"]["com.weex/mcp"]["compatibility"]
        self.assertEqual(manifest["runtime_profile"], "standalone")

    def test_stdio_binds_one_account_but_only_exposes_trade_when_enabled(self):
        environment = {
            "WEEX_MCP_STANDALONE_API_KEY": "fixture-stdio-key",
            "WEEX_MCP_STANDALONE_API_SECRET": "fixture-stdio-secret",
            "WEEX_MCP_STANDALONE_API_PASSPHRASE": "fixture-stdio-passphrase",
        }
        metadata = {"io.modelcontextprotocol/protocolVersion": "2026-07-28",
                    "io.modelcontextprotocol/clientCapabilities": {}}
        results = []
        for enabled in ("false", "true"):
            with (
                patch.dict(os.environ, environment | {"WEEX_TRADE_ENABLED": enabled}, clear=True),
                patch("weex_mcp.adapters.account._default_transport", return_value=b'{"balances":[]}') as transport,
            ):
                listed, called = self._run(
                    {"jsonrpc": "2.0", "id": "list", "method": "tools/list", "params": {"_meta": metadata}},
                    {"jsonrpc": "2.0", "id": "read", "method": "tools/call",
                     "params": {"_meta": metadata, "name": "account_get_balance",
                                "arguments": {"market": "spot", "trading_mode": "live"}}},
                )
                names = {row["name"] for row in listed["result"]["tools"]}
                results.append((len(names), "trade_place_order" in names))
                self.assertTrue(called["result"]["structuredContent"]["ok"])
                self.assertNotIn("fixture-stdio", json.dumps(called))
                transport.assert_called_once()
                self.assertEqual(transport.call_args.args[0]["headers"]["ACCESS-KEY"], "fixture-stdio-key")
        self.assertEqual(results, [(31, False), (45, True)])

    def test_stdio_rejects_an_incomplete_startup_credential(self):
        with patch.dict(os.environ, {"WEEX_MCP_STANDALONE_API_KEY": "incomplete-fixture"}, clear=True):
            with self.assertRaisesRegex(ValueError, "WEEX_MCP_STANDALONE_API_SECRET"):
                self._run()

    def test_legacy_initialize_still_negotiates_the_stdio_session(self):
        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                responses = self._run(
                    {
                        "jsonrpc": "2.0",
                        "id": "legacy-init",
                        "method": "initialize",
                        "params": {
                            "protocolVersion": version,
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                    {"jsonrpc": "2.0", "method": "notifications/initialized", "params": {}},
                    {"jsonrpc": "2.0", "id": "legacy-list", "method": "tools/list", "params": {}},
                )

                self.assertEqual(responses[0]["result"]["protocolVersion"], version)
                self.assertEqual(len(responses[1]["result"]["tools"]), 20)
                self.assertNotIn("resultType", responses[1]["result"])


if __name__ == "__main__":
    unittest.main()
