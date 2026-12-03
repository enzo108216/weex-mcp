from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import URLError

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_demo_full_smoke.py"


class DemoFullSmokeSafetyTests(unittest.TestCase):
    def _load_module(self):
        self.assertTrue(SCRIPT_PATH.is_file(), "demo full smoke script must exist")
        spec = importlib.util.spec_from_file_location("run_demo_full_smoke", SCRIPT_PATH)
        self.assertIsNotNone(spec)
        self.assertIsNotNone(spec.loader)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_actual_catalog_can_start_without_a_fixed_total(self):
        module = self._load_module()
        stop = RuntimeError("first mock market call")
        with patch.object(module, "_call_tool", side_effect=stop) as call:
            with self.assertRaises(RuntimeError) as caught:
                module.run_full_smoke(
                    api_key="fixture-key", api_secret="fixture-secret", api_passphrase="fixture-pass",
                    symbol="ETHUSDT", quantity="0.01",
                )
        self.assertIs(caught.exception, stop)
        self.assertEqual(call.call_args.args[2], "market_get_symbol_price")

    def test_missing_required_tool_is_reported_before_dispatch(self):
        module = self._load_module()
        service = Mock()
        service.handle_jsonrpc.return_value = {"result": {"tools": [{"name": "market_get_symbol_price"}]}}
        with patch.object(module, "build_default_service", return_value=service), patch.object(module, "_call_tool") as call:
            with self.assertRaisesRegex(module.SmokeFailure, "market_get_depth"):
                module.run_full_smoke(
                    api_key="fixture-key", api_secret="fixture-secret", api_passphrase="fixture-pass",
                    symbol="ETHUSDT", quantity="0.01",
                )
        call.assert_not_called()

    def _demo_fixture(
        self, module, *, baseline=(), open_changes=None, open_receipt=None, after_open=None, history_missing=False,
        delayed_position_reads=0, history_steps=None, confirm_failure=None,
    ):
        events = []
        submitted = []
        positions = [{"symbol": "ETHUSDT", "side": "LONG", "size": "0.01"}] if after_open is None else after_open

        def call_tool(_service, _context, tool, arguments):
            def data(**fields):
                return {"ok": True, "data": fields}

            if tool.startswith("market_get_"):
                return data()
            if arguments["market"] != "futures" or tool in {
                "account_get_trades", "account_get_bills", "trade_preview_cancel_order",
                "trade_preview_leverage", "trade_preview_margin_mode",
            }:
                return {"ok": False, "error": {"code": "invalid_arguments"}}
            if tool == "account_get_balance":
                return data(balances=[])
            if tool == "account_get_positions":
                events.append(("positions", len(submitted)))
                if len(submitted) == 1 and events.count(("positions", 1)) <= delayed_position_reads:
                    return data(positions=[])
                return data(positions=positions if len(submitted) == 1 else list(baseline))
            if tool == "account_get_orders":
                events.append(("history", len(submitted)))
                if not submitted or len(submitted) == 1 and history_missing:
                    return data(orders=[])
                order = submitted[-1]
                row = {
                    "orderId": str(100 + len(submitted)), "clientOrderId": order["client_order_id"],
                    "symbol": "ETHSUSDT", "side": order["side"], "positionSide": "LONG",
                    "status": "FILLED", "executedQty": "0.0100",
                }
                if len(submitted) == 1 and open_changes:
                    row.update(open_changes)
                if history_steps and len(submitted) in history_steps:
                    steps = history_steps[len(submitted)]
                    index = events.count(("history", len(submitted))) - 1
                    row.update(steps[min(index, len(steps) - 1)])
                return data(orders=[row])
            if tool == "trade_preview_order":
                return {"ok": True, "preview_id": "fixture-preview"}
            if tool == "trade_confirm_order":
                submitted.append(dict(arguments))
                events.append(("submitted", arguments["side"]))
                if confirm_failure and len(submitted) == confirm_failure[0]:
                    error = confirm_failure[1]
                    if isinstance(error, Exception):
                        raise error
                    return error
                receipt = {
                    "exchange_order_id": str(100 + len(submitted)), "client_order_id": arguments["client_order_id"],
                }
                if len(submitted) == 1 and open_receipt:
                    receipt.update(open_receipt)
                return {"ok": True, "result": receipt}
            raise AssertionError(f"unexpected fixture tool: {tool}")

        return patch.object(module, "_call_tool", side_effect=call_tool), submitted, events

    def _run_demo(self, module):
        return module.run_full_smoke(
            api_key="fixture-key", api_secret="fixture-secret", api_passphrase="fixture-pass",
            symbol="ETHUSDT", quantity="0.01",
        )

    def test_demo_rejects_preexisting_target_position_before_open(self):
        module = self._load_module()
        fixture, submitted, _ = self._demo_fixture(module, baseline=(
            {"symbol": "ETHSUSDT", "side": "LONG", "size": "0.02"},
        ))
        with fixture, self.assertRaisesRegex(module.SmokeFailure, "baseline"):
            self._run_demo(module)
        self.assertEqual(submitted, [])

    def test_demo_does_not_sell_when_open_history_or_full_fill_is_unproven(self):
        module = self._load_module()
        for changes in (
            None, {"clientOrderId": "another-order"}, {"orderId": "501"}, {"symbol": "BTCUSDT"},
            {"side": "SELL"}, {"positionSide": "SHORT"},
            {"status": "PARTIALLY_FILLED", "executedQty": "0.005"}, {"executedQty": "0.005"},
        ):
            with self.subTest(changes=changes):
                fixture, submitted, _ = self._demo_fixture(module, open_changes=changes, history_missing=changes is None)
                with fixture, patch.object(module.time, "sleep"), self.assertRaisesRegex(module.SmokeFailure, "manual review"):
                    self._run_demo(module)
                self.assertEqual([order["side"] for order in submitted], ["BUY"])

    def test_demo_does_not_sell_when_the_open_receipt_is_missing_or_conflicts(self):
        module = self._load_module()
        for receipt in ({"exchange_order_id": None}, {"client_order_id": "another-order"}):
            with self.subTest(receipt=receipt):
                fixture, submitted, _ = self._demo_fixture(module, open_receipt=receipt)
                with fixture, self.assertRaisesRegex(module.SmokeFailure, "manual review"):
                    self._run_demo(module)
                self.assertEqual([order["side"] for order in submitted], ["BUY"])

    def test_demo_does_not_sell_when_the_position_delta_mismatches_the_fill(self):
        module = self._load_module()
        for positions in (
            [], [{"symbol": "ETHUSDT", "side": "LONG", "size": "0.02"}],
            [{"symbol": "ETHUSDT", "side": "SHORT", "size": "0.01"}],
        ):
            with self.subTest(positions=positions):
                fixture, submitted, events = self._demo_fixture(module, after_open=positions)
                with fixture, patch.object(module.time, "sleep"), self.assertRaisesRegex(module.SmokeFailure, "manual review"):
                    self._run_demo(module)
                self.assertEqual([order["side"] for order in submitted], ["BUY"])
                self.assertEqual(events.count(("positions", 1)), 1 if positions else 12)

    def test_demo_rechecks_an_empty_position_until_the_verified_fill_is_visible(self):
        module = self._load_module()
        fixture, submitted, events = self._demo_fixture(module, delayed_position_reads=2)
        with fixture, patch.object(module.time, "sleep") as sleep:
            report = self._run_demo(module)
        self.assertTrue(report["trade"]["position"]["restored"])
        self.assertEqual([order["side"] for order in submitted], ["BUY", "SELL"])
        close = events.index(("submitted", "SELL"))
        self.assertEqual(events[:close].count(("positions", 1)), 3)
        self.assertEqual(sleep.call_count, 2)

    def test_demo_closes_only_after_matching_filled_order_and_position_are_read_back(self):
        module = self._load_module()
        fixture, submitted, events = self._demo_fixture(module)
        with fixture:
            report = self._run_demo(module)
        self.assertTrue(report["trade"]["position"]["restored"])
        self.assertEqual([order["side"] for order in submitted], ["BUY", "SELL"])
        close = events.index(("submitted", "SELL"))
        self.assertIn(("history", 1), events[:close])
        self.assertIn(("positions", 1), events[:close])
        self.assertEqual(submitted[1]["quantity"], submitted[0]["quantity"])

    def test_demo_polls_nonterminal_history_for_both_orders_without_resubmission(self):
        module = self._load_module()
        history_steps = [
            {"status": "NEW", "executedQty": "0"},
            {"status": "PARTIALLY_FILLED", "executedQty": "0.0050"},
            {"status": "FILLED", "executedQty": "0.0100"},
        ]
        fixture, submitted, events = self._demo_fixture(module, history_steps={1: history_steps, 2: history_steps})
        with fixture, patch.object(module.time, "sleep"):
            report = self._run_demo(module)
        self.assertTrue(report["trade"]["position"]["restored"])
        self.assertEqual([order["side"] for order in submitted], ["BUY", "SELL"])
        for leg in (1, 2):
            self.assertEqual(events.count(("history", leg)), 3)

    def test_demo_stops_on_terminal_partial_or_conflicting_history(self):
        module = self._load_module()
        for evidence in (
            {"status": "CANCELED", "executedQty": "0.0050"},
            {"status": "NEW", "executedQty": "0", "symbol": "BTCUSDT"},
        ):
            with self.subTest(evidence=evidence):
                fixture, submitted, events = self._demo_fixture(module, history_steps={1: [evidence, {}]})
                with fixture, patch.object(module.time, "sleep"), self.assertRaisesRegex(module.SmokeFailure, "manual review"):
                    self._run_demo(module)
                self.assertEqual([order["side"] for order in submitted], ["BUY"])
                self.assertEqual(events.count(("history", 1)), 1)

    def test_demo_confirm_timeout_retains_the_generated_id_and_phase_without_retry(self):
        module = self._load_module()
        for failed_leg, error in (
            (1, TimeoutError("fixture-secret")),
            (2, URLError(TimeoutError("fixture-secret"))),
            (1, {"ok": False, "outcome": {"class": "unknown", "action": "order", "write_attempted": True},
                 "error": {"code": "transport_error", "message": "fixture-secret"}}),
        ):
            with self.subTest(failed_leg=failed_leg, error=type(error).__name__):
                fixture, submitted, events = self._demo_fixture(module, confirm_failure=(failed_leg, error))
                with fixture, self.assertRaisesRegex(module.SmokeFailure, "manual review") as caught:
                    self._run_demo(module)
                self.assertEqual([order["side"] for order in submitted], ["BUY", "SELL"][:failed_leg])
                message = str(caught.exception)
                self.assertIn("open confirm" if failed_leg == 1 else "close confirm", message)
                self.assertIn(submitted[-1]["client_order_id"], message)
                self.assertNotIn("fixture-secret", message)
                self.assertNotIn("fixture-preview", message)
                self.assertNotIn(("history", failed_leg), events)

    def test_private_transport_allows_exact_demo_catalog(self):
        module = self._load_module()
        transport_type = getattr(module, "DemoOnlyPrivateTransport", None)
        self.assertTrue(callable(transport_type))
        seen = []

        def delegate(prepared, timeout_seconds):
            seen.append((prepared["method"], prepared["url"], timeout_seconds))
            return b"{}"

        transport = transport_type(delegate=delegate)
        expected = {
            ("GET", "/capi/v3/account/accountConfig"),
            ("GET", "/capi/v3/sim/balance"),
            ("GET", "/capi/v3/sim/position/allPosition"),
            ("GET", "/capi/v3/sim/order/history"),
            ("POST", "/capi/v3/sim/order"),
        }
        self.assertEqual(set(transport.allowed_requests), expected)
        for method, path in sorted(expected):
            transport({"method": method, "url": f"https://api-contract.weex.com{path}", "headers": {}, "data": None}, 1.5)

        self.assertEqual(len(seen), 5)
        self.assertEqual(set(transport.calls), expected)

    def test_private_transport_blocks_live_before_delegate(self):
        module = self._load_module()
        transport_type = getattr(module, "DemoOnlyPrivateTransport", None)
        self.assertTrue(callable(transport_type))
        seen = []
        transport = transport_type(delegate=lambda prepared, timeout: seen.append(prepared) or b"{}")

        with self.assertRaisesRegex(RuntimeError, "blocked non-demo private request"):
            transport(
                {
                    "method": "POST",
                    "url": "https://api-contract.weex.com/capi/v3/order",
                    "headers": {},
                    "data": b"{}",
                },
                1.5,
            )

        self.assertEqual(seen, [])
        self.assertEqual(transport.calls, [])

    def test_secret_guard_rejects_any_credential_value_in_report(self):
        module = self._load_module()
        guard = getattr(module, "assert_secret_free", None)
        self.assertTrue(callable(guard))
        secrets = ["key-material", "secret-material", "passphrase-material"]

        guard({"result": "clean", "nested": ["order-1"]}, secrets)
        with self.assertRaisesRegex(RuntimeError, "credential material"):
            guard({"result": "secret-material"}, secrets)

    def test_demo_order_helper_uses_stateless_confirm_contract(self):
        module = self._load_module()

        class FakeService:
            def __init__(self):
                self.calls = []

            def handle_jsonrpc(self, request, *, context=None):
                params = request["params"]
                self.calls.append((params["name"], dict(params["arguments"])))
                if params["name"] == "trade_preview_order":
                    return {"result": {"ok": True, "preview_id": "signed-preview"}}
                return {"result": {"ok": True, "result": {"success": True}}}

        service = FakeService()
        credential = {
            "type": "plaintext",
            "api_key": "AK_TEST",
            "api_secret": "SK_TEST",
            "api_passphrase": "PP_TEST",
        }
        context = object()

        _, _, confirmation = module._submit_demo_market_order(
            service,
            context,
            credential,
            symbol="BTCUSDT",
            side="BUY",
            position_side="LONG",
            quantity="0.001",
            label="open",
        )

        preview_arguments = service.calls[0][1]
        confirm_arguments = service.calls[1][1]
        self.assertEqual(confirm_arguments["preview_id"], "signed-preview")
        self.assertEqual(confirm_arguments["client_order_id"], preview_arguments["client_order_id"])
        self.assertEqual([name for name, _ in service.calls], ["trade_preview_order", "trade_confirm_order"])
        for field in ("market", "trading_mode", "symbol", "side", "position_side", "order_type", "quantity", "credential"):
            self.assertEqual(confirm_arguments[field], preview_arguments[field])
        self.assertNotIn("approval_token", confirmation)
        self.assertNotIn("idempotency_key", confirmation)
        script_source = SCRIPT_PATH.read_text(encoding="utf-8")
        self.assertNotIn("trade_confirm_order idempotent retry", script_source)
        self.assertNotIn('"idempotent_retry"', script_source)
        self.assertNotIn("cached exchange result", script_source)

    def test_demo_smoke_builds_plaintext_request_credential(self):
        module = self._load_module()

        credential = module._credential_argument(
            api_key="AK_TEST",
            api_secret="SK_TEST",
            api_passphrase="PP_TEST",
        )

        self.assertEqual(
            credential,
            {
                "type": "plaintext",
                "api_key": "AK_TEST",
                "api_secret": "SK_TEST",
                "api_passphrase": "PP_TEST",
            },
        )


if __name__ == "__main__":
    unittest.main()
