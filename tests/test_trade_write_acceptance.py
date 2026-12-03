import importlib.util
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib.error import URLError

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "run_trade_write_acceptance.py"
SPEC = importlib.util.spec_from_file_location("run_trade_write_acceptance", SCRIPT_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
sys.modules[SPEC.name] = MODULE
with mock.patch.object(sys, "path", [str(SCRIPT_PATH.parent), *sys.path]):
    SPEC.loader.exec_module(MODULE)


class TradeWriteAcceptanceDriverTests(unittest.TestCase):
    def test_limit_guard_rejects_orders_over_ten_usdt(self):
        with self.assertRaisesRegex(ValueError, "exceeds 10 USDT"):
            MODULE.ensure_order_limit(
                {
                    "symbol": "BTCUSDT",
                    "order_type": "LIMIT",
                    "quantity": "0.001",
                    "price": "70000",
                },
                {"BTCUSDT": Decimal("70000")},
            )

    def test_limit_guard_accepts_small_market_order_when_price_known(self):
        MODULE.ensure_order_limit(
            {
                "symbol": "BTCUSDT",
                "order_type": "MARKET",
                "quantity": "0.0001",
            },
            {"BTCUSDT": Decimal("70000")},
        )

    def test_confirm_arguments_use_preview_id_and_required_confirmation(self):
        arguments = {"market": "futures", "trading_mode": "demo", "symbol": "BTCUSDT"}
        confirmed = MODULE.confirm_arguments(arguments, "preview-token")
        self.assertEqual(confirmed["preview_id"], "preview-token")
        self.assertNotIn("approval_token", confirmed)
        self.assertEqual(confirmed["confirmation"], {"accepted": True})

    def test_call_tool_blocks_unexpected_tools(self):
        with self.assertRaisesRegex(RuntimeError, "unsafe tool blocked"):
            MODULE.validate_tool_allowed("account_get_transfer_records")

    def _case(self, name):
        return next(case for case in MODULE.base_cases("fixture-run", Decimal("2000")) if case.name == name)

    def _cleanup(self, case, result, *, readback=None):
        with (
            mock.patch.object(MODULE, "run_preview_confirm", return_value=({"confirm": {"ok": True}}, 11)) as send,
            mock.patch.object(MODULE, "call_tool", return_value=readback or {"ok": False}) as read,
        ):
            rows, _ = MODULE.cleanup_for_result(
                token="offline", source_case=case, source_result=result, credential={}, prices={}, request_id=10,
            )
        return [call.kwargs["case"] for call in send.call_args_list], rows, read

    def _receipt(self, order_id, client, *, action="order", status="accepted"):
        identity = {"order_id": order_id, "client_order_id": client}
        outcome = {"class": "accepted", "write_attempted": True, "action": action}
        payload = {"success": True, "status": status}
        identity_outcome = {"operation_reference": order_id, "client_order_id": client}
        if action == "tp_sl":
            outcome["items"] = [{**outcome, **identity_outcome}]
            payload["items"] = [{**identity, "ok": True}]
        else:
            outcome.update(identity_outcome)
            payload.update(identity)
        return {"confirm": {"ok": True}, "identity": identity, "confirm_raw": {
            "ok": True, "result": payload, "outcome": outcome,
        }}

    def _batch_receipt(self, action, client_id, *, status="accepted", outcome_class="accepted"):
        accepted = outcome_class == "accepted"
        result_item = {"ok": accepted, "status": status, "order_id": "55", "client_order_id": client_id}
        outcome_item = {
            "class": outcome_class, "action": action, "write_attempted": True,
            "operation_reference": "55", "client_order_id": client_id,
        }
        return {"confirm": {"ok": True}, "confirm_raw": {
            "ok": True, "result": {"success": True, "items": [result_item]},
            "outcome": {"class": outcome_class, "action": action, "write_attempted": True, "items": [outcome_item]},
        }}

    def test_position_margin_uses_its_own_selector_and_runs_before_close(self):
        cases = MODULE.base_cases("fixture", Decimal("2000"))
        close_index = next(index for index, case in enumerate(cases) if case.requires_live_position)
        context = {"open_position_id": "55", "isolated_position_id": "55"}
        for index, case in enumerate(cases):
            if not case.requires_isolated_position:
                continue
            with self.subTest(case=case.name):
                arguments = MODULE.contextualize_case(case, context).arguments
                selector = "isolated_position_id" if case.confirm_tool == "trade_confirm_position_margin" else "position_id"
                self.assertEqual({key: value for key, value in arguments.items() if key.endswith("position_id")}, {selector: "55"})
                self.assertLess(index, close_index)

    def test_batch_cleanup_ack_requires_terminal_matching_readback(self):
        case = self._case("batch_order_futures_live_limit")
        client = case.arguments["orders"][0]["client_order_id"]
        supplied = self._batch_receipt("batch_order", client)
        for receipt_status, read_status, read_client, executed_qty, needs_review in (
            ("cancel_submitted", "NEW", client, "0", True),
            ("cancel_submitted", "CANCELED", "foreign-lookup", "0", True),
            ("cancel_pending", "CANCELED", client, "0.000", False),
            ("canceled", "CANCELED", client, "0", False),
            ("canceled", "CANCELED", client, "0.0001", True),
            ("canceled", "CANCELED", client, "NaN", True),
            ("canceled", "CANCELED", client, None, True),
        ):
            with self.subTest(receipt_status=receipt_status, read_status=read_status, read_client=read_client,
                              executed_qty=executed_qty):
                ack = self._batch_receipt("batch_cancel", client, status=receipt_status)
                order = {"orderId": "55", "clientOrderId": read_client, "symbol": MODULE.SYMBOL, "status": read_status}
                if executed_qty is not None:
                    order["executedQty"] = executed_qty
                with (
                    mock.patch.object(MODULE, "run_preview_confirm", return_value=(ack, 11)) as send,
                    mock.patch.object(MODULE, "call_tool", return_value={"ok": True, "data": {"orders": order}}) as read,
                ):
                    rows, _ = MODULE.cleanup_for_result(
                        token="offline", source_case=case, source_result=supplied,
                        credential={}, prices={}, request_id=10,
                    )
                send.assert_called_once()
                self.assertEqual(MODULE._needs_manual_review(supplied, rows), needs_review)
                read.assert_called_once()
                self.assertEqual(read.call_args.args[1], "account_get_orders")
                self.assertEqual(read.call_args.args[2]["order_id"], "55")

    def test_unknown_batch_cleanup_stops_before_the_next_live_write_and_exits_nonzero(self):
        case = self._case("batch_order_futures_live_limit")
        later = self._case("leverage_futures_live")
        client = case.arguments["orders"][0]["client_order_id"]
        placed = self._batch_receipt("batch_order", client)
        unknown = self._batch_receipt("batch_cancel", client, status="unknown", outcome_class="unknown")
        with (
            tempfile.TemporaryDirectory() as tempdir,
            mock.patch.object(MODULE, "read_service_token", return_value="fixture-token"),
            mock.patch.object(MODULE, "get_price", return_value=Decimal("2000")),
            mock.patch.object(MODULE, "base_cases", return_value=[case, later]),
            mock.patch.object(MODULE, "load_position_context", return_value={}),
            mock.patch.object(MODULE, "CREDENTIAL_ORDER", ("first",)),
            mock.patch.object(MODULE, "read_credential", return_value={}),
            mock.patch.object(MODULE, "run_preview_confirm", side_effect=[(placed, 20), (unknown, 21), (placed, 22)]) as send,
            mock.patch.object(MODULE, "RESULT_PATH", Path(tempdir) / "report.json"),
            mock.patch("builtins.print"),
        ):
            code = MODULE.main(["--confirm-isolated-live-account"])
        self.assertEqual([call.kwargs["case"].confirm_tool for call in send.call_args_list], [
            "trade_confirm_batch_order", "trade_confirm_batch_cancel",
        ])
        self.assertEqual(code, 1)

    def test_accepted_envelope_without_validated_result_stops_subsequent_write(self):
        result = {"confirm": {"ok": True}, "confirm_raw": {"ok": True, "outcome": {
            "class": "accepted", "write_attempted": True, "action": "update_leverage",
        }}}
        self.assertTrue(MODULE._needs_manual_review(result, [], action="update_leverage"))

    def test_write_main_allows_known_failed_attempt_before_later_verified_completion(self):
        case = MODULE.make_case("fixture_cancel", "cancel_order", {
            "market": "futures", "trading_mode": "live", "client_order_id": "fixture-order",
        })

        def receipt(outcome_class, attempted, ok):
            return {"confirm": {"ok": ok}, "confirm_raw": {"ok": ok, "outcome": {
                "class": outcome_class, "write_attempted": attempted, "action": "cancel_order",
            }, "result": {"success": ok}}}

        with (
            tempfile.TemporaryDirectory() as tempdir,
            mock.patch.object(MODULE, "read_service_token", return_value="fixture-token"),
            mock.patch.object(MODULE, "get_price", return_value=Decimal("2000")),
            mock.patch.object(MODULE, "base_cases", return_value=[case]),
            mock.patch.object(MODULE, "load_position_context", return_value={}),
            mock.patch.object(MODULE, "CREDENTIAL_ORDER", ("first", "second")),
            mock.patch.object(MODULE, "read_credential", return_value={}) as read,
            mock.patch.object(MODULE, "run_preview_confirm", side_effect=[
                (receipt("not_sent", False, False), 20), (receipt("accepted", True, True), 21),
            ]),
            mock.patch.object(MODULE, "RESULT_PATH", Path(tempdir) / "report.json"),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(MODULE.main(["--confirm-isolated-live-account"]), 0)
        self.assertEqual([call.args[0] for call in read.call_args_list], ["first", "second"])

    def test_write_driver_leaves_unrestorable_account_and_position_cases_incomplete(self):
        cases = [case for case in MODULE.base_cases("fixture-run", Decimal("2000")) if case.cleanup is None]
        with (
            tempfile.TemporaryDirectory() as tempdir,
            mock.patch.object(MODULE, "read_service_token", return_value="fixture-token"),
            mock.patch.object(MODULE, "get_price", return_value=Decimal("2000")),
            mock.patch.object(MODULE, "base_cases", return_value=cases),
            mock.patch.object(MODULE, "load_position_context", return_value={
                "open_position_id": "55", "open_position_symbol": MODULE.SYMBOL, "isolated_position_id": "55",
            }),
            mock.patch.object(MODULE, "CREDENTIAL_ORDER", ("first",)),
            mock.patch.object(MODULE, "read_credential", return_value={}),
            mock.patch.object(MODULE, "run_preview_confirm", return_value=({"confirm": None}, 20)) as send,
            mock.patch.object(MODULE, "RESULT_PATH", Path(tempdir) / "report.json"),
            mock.patch("builtins.print") as display,
        ):
            code = MODULE.main(["--confirm-isolated-live-account"])
        self.assertEqual(code, 1)
        send.assert_not_called()
        summary = json.loads(display.call_args.args[0])
        self.assertEqual(summary["missing"], sorted(case.name for case in cases))
        self.assertFalse(summary["manual_review_required"])

    def test_confirm_timeout_reports_run_owned_ids_and_does_not_try_the_next_account(self):
        case = self._case("batch_order_futures_live_limit")
        client_id = case.arguments["orders"][0]["client_order_id"]
        for error in (TimeoutError("fixture-secret"), URLError(TimeoutError("fixture-secret"))):
            with (
                self.subTest(error=type(error).__name__),
                tempfile.TemporaryDirectory() as tempdir,
                mock.patch.object(MODULE, "read_service_token", return_value="fixture-token"),
                mock.patch.object(MODULE, "get_price", return_value=Decimal("2000")),
                mock.patch.object(MODULE, "base_cases", return_value=[case]),
                mock.patch.object(MODULE, "load_position_context", return_value={}),
                mock.patch.object(MODULE, "CREDENTIAL_ORDER", ("first", "later")),
                mock.patch.object(MODULE, "read_credential", return_value={"api_secret": "fixture-secret"}) as credentials,
                mock.patch.object(MODULE, "call_tool", side_effect=[
                    {"ok": True, "preview_id": "fixture-preview"}, error,
                ]) as call,
                mock.patch.object(MODULE, "RESULT_PATH", Path(tempdir) / "report.json"),
                mock.patch("builtins.print"),
            ):
                code = MODULE.main(["--confirm-isolated-live-account"])
                report_text = MODULE.RESULT_PATH.read_text()
            self.assertEqual(code, 1)
            credentials.assert_called_once_with("first")
            self.assertEqual([args.args[1] for args in call.call_args_list], [case.preview_tool, case.confirm_tool])
            [row] = json.loads(report_text)
            self.assertTrue(row["manual_review_required"])
            self.assertEqual(row["result"]["reconciliation"]["phase"], "confirm")
            self.assertIn(client_id, json.dumps(row["result"]["reconciliation"]))
            self.assertNotIn("fixture-secret", report_text)
            self.assertNotIn("fixture-preview", report_text)

    def test_live_driver_has_no_scope_cancel_case_or_permission(self):
        names = [case.confirm_tool for case in MODULE.base_cases("fixture-run", Decimal("2000"))]
        self.assertNotIn("trade_confirm_cancel_scope", names)
        for name in ("trade_preview_cancel_scope", "trade_confirm_cancel_scope"):
            with self.assertRaisesRegex(RuntimeError, "unsafe tool blocked"):
                MODULE.validate_tool_allowed(name)

    def test_missing_failed_or_foreign_receipt_never_delegates_cleanup(self):
        case = self._case("order_futures_live_limit")
        for result in (
            {"confirm": None},
            {"confirm": {"ok": False}, "identity": {"order_id": "55", "client_order_id": case.arguments["client_order_id"]}},
            {"confirm": {"ok": True}, "identity": {"order_id": "55", "client_order_id": "older-order"}},
        ):
            with self.subTest(result=result):
                sent, _, _ = self._cleanup(case, result)
                self.assertEqual(sent, [])

    def test_owned_normal_receipt_cleans_only_its_generated_client_id(self):
        case = self._case("order_futures_live_limit")
        client = case.arguments["client_order_id"]
        sent, _, read = self._cleanup(case, self._receipt("555", client))
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0].arguments, {"market": "futures", "trading_mode": "live", "client_order_id": client})
        read.assert_not_called()

    def test_summary_without_raw_confirmation_never_delegates_cleanup(self):
        case = self._case("order_futures_live_limit")
        result = self._receipt("55", case.arguments["client_order_id"])
        result.pop("confirm_raw")
        sent, _, _ = self._cleanup(case, result)
        self.assertEqual(sent, [])

    def test_batch_cleanup_stops_on_untyped_or_foreign_receipts(self):
        case = self._case("batch_order_futures_live_limit")
        client = case.arguments["orders"][0]["client_order_id"]
        untyped = self._batch_receipt("batch_order", client)
        del untyped["confirm_raw"]["outcome"]
        for result in (untyped, self._batch_receipt("batch_order", "older-order")):
            with self.subTest(result=result):
                sent, _, read = self._cleanup(case, result)
                self.assertEqual(sent, [])
                read.assert_not_called()

    def test_partial_batch_cleans_only_the_bound_accepted_leg_then_requires_review(self):
        single = self._case("batch_order_futures_live_limit")
        first = single.arguments["orders"][0]
        client = first["client_order_id"]
        second_id = client + "2"
        case = MODULE.Case(single.name, single.preview_tool, single.confirm_tool, {
            **single.arguments, "orders": [first, {**first, "client_order_id": second_id}],
        }, cleanup="batch_cancel")
        placed = self._batch_receipt("batch_order", client)
        placed["confirm_raw"]["outcome"]["class"] = "partial"
        placed["confirm_raw"]["outcome"]["items"].append({
            "class": "definitive_rejection", "action": "batch_order", "write_attempted": True,
            "client_order_id": second_id,
        })
        placed["confirm_raw"]["result"]["items"].append({"ok": False, "client_order_id": second_id})
        cleared = self._batch_receipt("batch_cancel", client, status="canceled")
        with (
            mock.patch.object(MODULE, "run_preview_confirm", return_value=(cleared, 11)) as send,
            mock.patch.object(MODULE, "call_tool", return_value={"ok": True, "data": {"orders": {
                "orderId": "55", "clientOrderId": client, "symbol": MODULE.SYMBOL,
                "status": "CANCELED", "executedQty": "0",
            }}}) as read,
        ):
            rows, _ = MODULE.cleanup_for_result(
                token="offline", source_case=case, source_result=placed, credential={}, prices={}, request_id=10,
            )
        send.assert_called_once()
        read.assert_called_once()
        self.assertEqual(send.call_args.kwargs["case"].arguments["client_order_ids"], [client])
        self.assertIs(rows[0]["terminal"], True)
        self.assertTrue(MODULE._needs_manual_review(placed, rows))

    def test_conditional_cleanup_requires_exact_same_account_readback(self):
        for name in ("conditional_order_futures_live", "tp_sl_place_futures_live"):
            case = self._case(name)
            client = case.arguments["client_algo_id"]
            result = self._receipt("55", client, action="tp_sl" if name.startswith("tp_sl_") else "conditional_order")
            symbol = case.arguments["symbol"]
            with self.subTest(case=name):
                owned = {"algoId": 55, "clientAlgoId": client, "symbol": symbol}
                for orders in ([], [dict(owned, clientAlgoId="older-order")], [dict(owned, symbol="BTCUSDT")],
                               [owned, dict(owned, clientAlgoId="older-order")]):
                    sent, _, _ = self._cleanup(case, result, readback={"ok": True, "data": {"conditional_orders": orders}})
                    self.assertEqual(sent, [])
                sent, _, read = self._cleanup(case, result, readback={"ok": True, "data": {"conditional_orders": [owned]}})
                self.assertEqual(len(sent), 1)
                self.assertEqual(sent[0].confirm_tool, "trade_confirm_conditional_cancel")
                self.assertEqual(sent[0].arguments["order_id"], "55")
                read.assert_called_once()
                self.assertEqual(read.call_args.args[1], "account_get_conditional_orders")

    def test_conditional_cancel_requires_exact_terminal_and_untriggered_history(self):
        case = self._case("conditional_order_futures_live")
        client = case.arguments["client_algo_id"]
        placed = self._receipt("55", client, action="conditional_order")
        owned = {"algoId": 55, "clientAlgoId": client, "symbol": case.arguments["symbol"]}
        for receipt_status, evidence, terminal in (
            ("cancel_submitted", {"triggerTime": 0}, True),
            ("canceled", {"triggerTime": "0", "actualOrderId": 0}, True),
            ("canceled", {"triggerTime": 0, "actualOrderId": "71"}, False),
            ("canceled", {"triggerTime": "1700000000000"}, False),
            ("canceled", {}, False),
        ):
            with self.subTest(receipt_status=receipt_status, evidence=evidence):
                ack = self._receipt("55", client, action="conditional_cancel", status=receipt_status)
                with (
                    mock.patch.object(MODULE, "run_preview_confirm", return_value=(ack, 20)) as send,
                    mock.patch.object(MODULE, "call_tool", side_effect=[
                        {"ok": True, "data": {"conditional_orders": [owned]}},
                        {"ok": True, "data": {"conditional_orders": [{**owned, "algoStatus": "CANCELED", **evidence}]}},
                    ]) as read,
                ):
                    rows, _ = MODULE.cleanup_for_result(
                        token="offline", source_case=case, source_result=placed, credential={}, prices={}, request_id=10,
                    )
                send.assert_called_once()
                self.assertEqual([call.args[2]["status"] for call in read.call_args_list], ["open", "history"])
                self.assertIs(rows[0]["terminal"], terminal)

    def test_unknown_confirmation_stops_writes_before_switching_credentials(self):
        case = self._case("order_futures_live_limit")
        result = {"confirm": {"ok": False}, "confirm_raw": {"outcome": {"class": "unknown"}}}
        with (
            tempfile.TemporaryDirectory() as tempdir,
            mock.patch.object(MODULE, "read_service_token", return_value="fixture-token"),
            mock.patch.object(MODULE, "get_price", return_value=Decimal("2000")),
            mock.patch.object(MODULE, "base_cases", return_value=[case]),
            mock.patch.object(MODULE, "load_position_context", return_value={}),
            mock.patch.object(MODULE, "CREDENTIAL_ORDER", ("first", "must-not-be-used")),
            mock.patch.object(MODULE, "read_credential", return_value={}) as read,
            mock.patch.object(MODULE, "run_preview_confirm", return_value=(result, 20)) as send,
            mock.patch.object(MODULE, "RESULT_PATH", Path(tempdir) / "report.json"),
            mock.patch("builtins.print"),
        ):
            MODULE.main(["--confirm-isolated-live-account"])
        read.assert_called_once_with("first")
        send.assert_called_once()

    def test_live_cli_requires_explicit_dedicated_account_acknowledgement(self):
        with mock.patch.object(sys, "argv", ["run_trade_write_acceptance.py"]), mock.patch.object(
            MODULE, "read_service_token", side_effect=AssertionError("token must not be read"),
        ):
            with self.assertRaises(SystemExit) as err:
                MODULE.main()
        self.assertEqual(err.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
