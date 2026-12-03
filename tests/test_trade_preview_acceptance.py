import importlib.util
import os
import subprocess
import sys
import unittest
from email.message import Message
from io import BytesIO
from pathlib import Path
from unittest import mock
from urllib import request
from urllib.response import addinfourl

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_trade_preview_acceptance.py"
SPEC = importlib.util.spec_from_file_location("run_trade_preview_acceptance", SCRIPT_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
with mock.patch.object(sys, "path", [str(SCRIPT_PATH.parent), *sys.path]):
    SPEC.loader.exec_module(MODULE)

READONLY_SPEC = importlib.util.spec_from_file_location(
    "run_readonly_acceptance", SCRIPT_PATH.with_name("run_readonly_acceptance.py"),
)
READONLY = importlib.util.module_from_spec(READONLY_SPEC)
assert READONLY_SPEC.loader is not None
with mock.patch.object(sys, "path", [str(SCRIPT_PATH.parent), *sys.path]):
    READONLY_SPEC.loader.exec_module(READONLY)


class AcceptanceHttpTests(unittest.TestCase):
    @staticmethod
    def _response(req, *, status=200, location=None):
        headers = Message()
        if location is not None:
            headers["Location"] = location
        response = addinfourl(BytesIO(b'{"result":{"ok":true}}'), headers, req.full_url, status)
        response.msg = "Fixture"
        return response

    def test_http_acceptance_token_prefers_the_process_environment(self):
        token = "fixture-exported-token-0000000000000"
        with (
            mock.patch.dict(os.environ, {"WEEX_SERVICE_AUTH_TOKEN": token}, clear=True),
            mock.patch.object(Path, "read_text", side_effect=AssertionError("dotenv should not be read")) as read,
        ):
            self.assertEqual(READONLY.read_service_token(), token)
            self.assertEqual(MODULE.read_service_token(), token)
        read.assert_not_called()

    def test_http_acceptance_token_reads_quoted_literal_in_selected_dotenv(self):
        token = "fixture-literal-token-0000000000000#"
        for module, quote in ((READONLY, "'"), (MODULE, '"')):
            with (
                self.subTest(quote=quote),
                mock.patch.dict(os.environ, {"WEEX_MCP_ENV_FILE": "fixture.env"}, clear=True),
                mock.patch.object(Path, "read_text", autospec=True, return_value=f"WEEX_SERVICE_AUTH_TOKEN={quote}{token}{quote}\n") as read,
            ):
                self.assertEqual(module.read_service_token(), token)
                self.assertEqual(read.call_args.args[0], Path("fixture.env"))

    def test_http_acceptance_rejects_remote_cleartext_before_sending(self):
        for module, tool in ((READONLY, "account_get_balance"), (MODULE, "trade_preview_order")):
            with (
                self.subTest(tool=tool),
                mock.patch.dict(os.environ, {"WEEX_MCP_URL": "http://mcp.example.invalid/mcp"}, clear=True),
                mock.patch.object(request, "_opener", None),
                mock.patch.object(request, "getproxies", return_value={}),
                mock.patch.object(request.AbstractHTTPHandler, "do_open", side_effect=lambda _connection, req, **_: self._response(req)) as send,
                self.assertRaisesRegex(RuntimeError, "HTTPS"),
            ):
                module.call_tool("test-token", tool, {}, 1)
            send.assert_not_called()

    def test_http_acceptance_refuses_redirect_without_a_second_request(self):
        def send_response(_connection, req, **_):
            if req.get_method() == "POST":
                return self._response(req, status=302, location="https://redirect.example.invalid/mcp")
            return self._response(req)

        with (
            mock.patch.dict(os.environ, {"WEEX_MCP_URL": "http://127.0.0.1:8080/mcp"}, clear=True),
            mock.patch.object(request, "_opener", None),
            mock.patch.object(request, "getproxies", return_value={}),
            mock.patch.object(request.AbstractHTTPHandler, "do_open", side_effect=send_response) as send,
            self.assertRaisesRegex(RuntimeError, "redirect"),
        ):
            MODULE.call_tool("test-token", "trade_preview_order", {}, 1)
        self.assertEqual(send.call_count, 1)

    def test_http_acceptance_uses_only_the_status_in_error_diagnostics(self):
        def send_response(_connection, req, **_):
            response = self._response(req, status=401)
            response.msg = "fixture-remote-secret-text"
            return response

        with (
            mock.patch.dict(os.environ, {"WEEX_MCP_URL": "http://127.0.0.1:8080/mcp"}, clear=True),
            mock.patch.object(request.AbstractHTTPHandler, "do_open", side_effect=send_response),
            self.assertRaisesRegex(RuntimeError, "^MCP endpoint returned HTTP 401\.$") as caught,
        ):
            MODULE.call_tool("test-token", "trade_preview_order", {}, 1)
        self.assertNotIn("fixture-remote-secret-text", str(caught.exception))

    def test_http_acceptance_drivers_can_still_be_imported_as_scripts_modules(self):
        opened = subprocess.run(
            [sys.executable, "-B", "-c",
             "from scripts import run_readonly_acceptance, run_trade_preview_acceptance, run_trade_write_acceptance"],
            cwd=SCRIPT_PATH.parents[1], text=True, capture_output=True, check=False,
        )
        self.assertEqual(opened.returncode, 0, opened.stderr)

    def test_http_acceptance_sends_loopback_request_directly(self):
        for hostname in ("127.0.0.1", "localhost"):
            with (
                self.subTest(hostname=hostname),
                mock.patch.dict(os.environ, {"WEEX_MCP_URL": f"http://{hostname}:8080/mcp"}, clear=True),
                mock.patch.object(request, "_opener", None),
                mock.patch.object(request, "getproxies", return_value={"http": "http://proxy.example.invalid:8080"}),
                mock.patch.object(request, "proxy_bypass", return_value=False),
                mock.patch.object(request.AbstractHTTPHandler, "do_open", side_effect=lambda _connection, req, **_: self._response(req)) as send,
            ):
                self.assertEqual(READONLY.call_tool("test-token", "account_get_balance", {}, 1), {"ok": True})
            self.assertEqual(send.call_args.args[1].host, "127.0.0.1:8080")


class ReadonlyAcceptanceDriverTests(unittest.TestCase):
    def test_required_read_failure_is_nonzero_and_later_safe_success_counts(self):
        for allow_fallback, expected_exit in ((False, 1), (True, 0)):
            with self.subTest(allow_fallback=allow_fallback):
                creds = [("first", {"fixture": "first"})]
                if allow_fallback:
                    creds.append(("second", {"fixture": "second"}))

                def call(_token, tool, arguments, _request_id):
                    fails = tool == "account_get_balance" and arguments["credential"]["fixture"] == "first"
                    return {"ok": not fails}

                with (
                    mock.patch.object(READONLY, "read_service_token", return_value="fixture"),
                    mock.patch.object(READONLY, "read_credentials", return_value=creds),
                    mock.patch.object(READONLY, "call_tool", side_effect=call),
                    mock.patch.object(READONLY, "Path"),
                    mock.patch("builtins.print"),
                ):
                    self.assertEqual(READONLY.main(), expected_exit)


class TradePreviewAcceptanceDriverTests(unittest.TestCase):
    def test_missing_position_has_no_identifier(self):
        self.assertIsNone(MODULE.position_id(None))

    def test_batch_order_item_does_not_include_top_level_market_fields(self):
        batch_case = next(arguments for case, _, arguments in MODULE.cases({}) if case == "batch_order_futures")
        self.assertNotIn("market", batch_case["orders"][0])
        self.assertNotIn("trading_mode", batch_case["orders"][0])

    def test_missing_cases_and_success_without_preview_id_are_nonzero(self):
        context = {"open_position_id": "1", "open_position_symbol": "BTCUSDT", "isolated_position_id": "1"}
        for position_context, receipt, expected_exit in (
            ({}, {"ok": True, "preview_id": "fixture"}, 1),
            (context, {"ok": True}, 1),
            (context, {"ok": True, "preview_id": "fixture"}, 0),
        ):
            with (
                self.subTest(position_context=position_context, receipt=receipt),
                mock.patch.object(MODULE, "read_service_token", return_value="fixture"),
                mock.patch.object(MODULE, "read_credentials", return_value=[("fixture", {})]),
                mock.patch.object(MODULE, "load_position_context", return_value={"fixture": position_context}),
                mock.patch.object(MODULE, "call_tool", return_value=receipt),
                mock.patch.object(MODULE, "Path"),
                mock.patch("builtins.print"),
            ):
                self.assertEqual(MODULE.main(), expected_exit)


if __name__ == "__main__":
    unittest.main()
