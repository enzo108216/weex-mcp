from __future__ import annotations

import io
import json
import threading
import unittest


class StdioServerTests(unittest.TestCase):
    def _run(self, *requests: dict[str, object], service=None) -> list[dict[str, object]]:
        from weex_mcp.stdio_server import run_stdio_server

        stdin = io.StringIO("".join(f"{json.dumps(request)}\n" for request in requests))
        stdout = io.StringIO()
        self.assertEqual(run_stdio_server(stdin=stdin, stdout=stdout, service=service), 0)
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    @staticmethod
    def _legacy_initialize(version="2025-11-25"):
        return {
            "jsonrpc": "2.0", "id": "init", "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}},
        }

    @staticmethod
    def _account_request(request_id, **arguments):
        return {
            "jsonrpc": "2.0", "id": request_id, "method": "tools/call",
            "params": {"name": "account_get_balance", "arguments": {"market": "futures", "trading_mode": "live", **arguments}},
        }

    def test_invalid_credential_permissions_return_an_error_without_stopping_stdio(self):
        malformed = self._account_request("invalid", credential={"type": "credential_ref", "key_id": "fixture", "ref": "fixture", "permissions": None})
        try:
            _, invalid, following = self._run(self._legacy_initialize(), malformed, self._account_request("following"))
        except TypeError as exc:
            self.fail(f"the malformed request interrupted the stream: {exc}")
        self.assertEqual(invalid["id"], "invalid")
        self.assertEqual(invalid["result"]["structuredContent"]["error"]["code"], "invalid_arguments")
        self.assertEqual(following["id"], "following")
        self.assertEqual(following["result"]["structuredContent"]["error"]["code"], "credential_missing")

    def test_stdio_audit_correlates_each_request_in_the_same_session(self):
        from weex_mcp.audit import MemoryAuditSink
        from weex_mcp.service import build_default_service

        sink = MemoryAuditSink()
        _, first, second = self._run(
            self._legacy_initialize(), self._account_request(1), self._account_request(2),
            service=build_default_service(audit_sink=sink),
        )
        self.assertEqual((first["id"], second["id"]), (1, 2))
        self.assertEqual(len(sink.events), 2)
        self.assertEqual([event["session_id"] for event in sink.events], ["stdio", "stdio"])
        self.assertEqual(len({event["request_id"] for event in sink.events}), 2)

    def test_ping_has_negotiated_response_shape_and_keeps_modern_metadata_validation(self):
        ping = {"jsonrpc": "2.0", "id": "heartbeat", "method": "ping"}
        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version=version):
                _, legacy = self._run(self._legacy_initialize(version), ping)
                self.assertEqual(legacy, {"jsonrpc": "2.0", "id": "heartbeat", "result": {}})
        missing, modern = self._run(ping, {**ping, "params": {"_meta": {
            "io.modelcontextprotocol/protocolVersion": "2026-07-28",
            "io.modelcontextprotocol/clientCapabilities": {},
        }}})
        self.assertEqual(missing["error"]["code"], -32602)
        self.assertEqual(modern, {"jsonrpc": "2.0", "id": "heartbeat", "result": {"resultType": "complete"}})

    def test_unsupported_legacy_initialize_negotiates_latest_legacy_and_keeps_notifications_silent(self):
        responses = self._run(
            self._legacy_initialize("2024-11-05"),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": "after-init", "method": "tools/list"},
        )
        self.assertEqual(len(responses), 2)
        self.assertEqual(responses[0].get("result", {}).get("protocolVersion"), "2025-11-25")
        self.assertEqual(responses[1]["id"], "after-init")
        self.assertIn("tools", responses[1]["result"])
        self.assertNotIn("resultType", responses[1]["result"])

    def test_modern_stdio_reports_malformed_no_id_envelopes_but_not_notifications(self):
        responses = self._run(
            {"jsonrpc": "2.0"},
            {"jsonrpc": "1.0", "method": "ping"},
            {"jsonrpc": "2.0", "method": " "},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        self.assertEqual([(row["id"], row["error"]["code"]) for row in responses], [(None, -32600)] * 3)

    def test_stdio_answers_ping_during_a_blocked_tool_with_bounded_serial_dispatch(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.stdio_server import run_stdio_server

        started = threading.Event()
        release = threading.Event()
        heartbeat = threading.Event()
        dispatched = []
        service = build_default_service()
        handle = service.handle_jsonrpc

        def dispatch(request, **kwargs):
            if request.get("method") == "tools/call":
                dispatched.append(request["id"])
                if request["id"] == 1:
                    started.set()
                    release.wait(timeout=5)
            return handle(request, **kwargs)

        service.handle_jsonrpc = dispatch

        class HeartbeatOutput(io.StringIO):
            def write(self, value):
                count = super().write(value)
                if json.loads(value).get("id") == "heartbeat":
                    heartbeat.set()
                return count

        requests = [
            self._legacy_initialize(),
            *(self._account_request(index) for index in range(1, 65)),
            {"jsonrpc": "2.0", "id": "heartbeat", "method": "ping"},
        ]
        stdin = io.StringIO("".join(f"{json.dumps(request)}\n" for request in requests))
        stdout = HeartbeatOutput()
        exit_codes = []
        runner = threading.Thread(target=lambda: exit_codes.append(run_stdio_server(service=service, stdin=stdin, stdout=stdout)))
        runner.start()
        try:
            self.assertTrue(started.wait(2), "first tool did not start")
            self.assertTrue(heartbeat.wait(2), "ping was blocked behind a running tool")
            self.assertEqual(dispatched, [1])
        finally:
            release.set()
            runner.join(5)
        self.assertFalse(runner.is_alive())
        self.assertEqual(exit_codes, [0])
        responses = [json.loads(line) for line in stdout.getvalue().splitlines()]
        self.assertCountEqual([row["id"] for row in responses], ["init", *range(1, 65), "heartbeat"])
        self.assertEqual(next(row["result"] for row in responses if row["id"] == "heartbeat"), {})
        overflow = [row["id"] for row in responses if row.get("error", {}).get("code") == -32000]
        self.assertTrue(overflow, "slow tools must not accumulate an unbounded backlog")
        self.assertCountEqual([*dispatched, *overflow], range(1, 65))
        self.assertEqual(dispatched, sorted(dispatched))

    def test_modern_request_requires_protocol_metadata(self):
        responses = self._run(
            {"jsonrpc": "2.0", "id": "missing-meta", "method": "tools/list", "params": {}}
        )

        self.assertEqual(len(responses), 1)
        self.assertEqual(responses[0]["error"]["code"], -32602)
        self.assertIn("protocol_version_missing", responses[0]["error"]["message"])

    def test_stdio_does_not_dispatch_queued_requests_after_stdout_breaks(self):
        from weex_mcp.service import build_default_service
        from weex_mcp.stdio_server import run_stdio_server

        admitted = threading.Event()
        dispatched = []
        service = build_default_service()
        handle = service.handle_jsonrpc

        def dispatch(request, **kwargs):
            if request.get("method") == "tools/call":
                dispatched.append(request["id"])
                if request["id"] == "first":
                    self.assertTrue(admitted.wait(2))
            return handle(request, **kwargs)

        service.handle_jsonrpc = dispatch

        class QueuedInput(io.StringIO):
            def __iter__(self):
                for request in (StdioServerTests._legacy_initialize(), *requests):
                    yield json.dumps(request) + "\n"
                admitted.set()

        class BrokenOutput(io.StringIO):
            def write(self, value):
                if json.loads(value)["id"] == "first":
                    raise BrokenPipeError("closed test output")
                return super().write(value)

        requests = (self._account_request("first"), self._account_request("second"))
        exit_code = run_stdio_server(service=service, stdin=QueuedInput(), stdout=BrokenOutput())
        self.assertEqual(dispatched, ["first"])
        self.assertEqual(exit_code, 1)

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
        self.assertEqual(len(responses[0]["result"]["tools"]), 26)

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
                self.assertEqual(len(responses[1]["result"]["tools"]), 26)
                self.assertNotIn("resultType", responses[1]["result"])


if __name__ == "__main__":
    unittest.main()
