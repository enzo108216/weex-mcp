from __future__ import annotations

import dataclasses
import inspect
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from typing import get_type_hints


class ExecutionGrantModelTests(unittest.TestCase):
    def _prepared(self):
        from weex_mcp.trade_execution import Precondition, build_prepared_mutation

        return build_prepared_mutation(
            tool_name="trade_place_order",
            action="place_order",
            market="spot",
            trading_mode="live",
            canonical_arguments={
                "market": "spot",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": "1",
                "client_order_id": "client-1",
            },
            route_fingerprint="sha256:" + "a" * 64,
            credential_fingerprint="fp_credential",
            precondition=Precondition(
                policy="STATIC",
                digest="sha256:" + "1" * 64,
                observed_at=1_800_000_000_000,
                expires_at=1_800_000_300_000,
                facts={"symbol": "BTCUSDT", "rules_version": "v1"},
            ),
            risk_facts={
                "market": "spot",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
                "side": "BUY",
                "order_type": "MARKET",
                "quantity": "1",
            },
            reconciliation_template={
                "strategy": "query_exact_identity",
                "read_tool": "account_get_orders",
                "arguments": {"client_order_id": "client-1"},
                "expected": {"client_order_id": "client-1"},
                "identity": {"client_order_id": "client-1"},
                "completeness": "deterministic",
            },
            binding_valid_until=1_800_000_400_000,
            resolved_valid_until=1_800_000_350_000,
            prepare_expires_at=1_800_000_300_000,
        )

    def _grant(self, *, state="ISSUED"):
        from weex_mcp.execution_authorization import ExecutionGrant

        prepared = self._prepared()
        return ExecutionGrant(
            grant_id="grant-1",
            state=state,
            principal_id="user-1",
            account_binding_id="account-1",
            credential_fingerprint="fp_credential",
            tool_name="trade_place_order",
            prepared_artifact_digest=prepared.prepared_artifact_digest,
            execution_binding_digest=prepared.execution_binding_digest,
            issued_at=1_800_000_000_000,
            expires_at=prepared.expires_at,
        )

    def test_models_are_frozen_and_validate_state_specific_fields(self) -> None:
        from weex_mcp.execution_authorization import (
            NOT_SENT_TERMINAL_OUTCOME_DIGEST,
            ExecutionGrant,
            GrantClaim,
            GrantRecovery,
            GrantTerminalReceipt,
            IssuedGrant,
        )

        grant = self._grant()
        issued = IssuedGrant(
            grant=grant,
            prepared_mutation=self._prepared(),
            confirmed_at=1_800_000_000_100,
        )
        claim = GrantClaim(
            grant_id="grant-1",
            claim_id="claim-1",
            state="CLAIMED",
            claimed_at=1_800_000_000_200,
        )
        recovery = GrantRecovery(
            grant_id="grant-1",
            state="REVIEW_REQUIRED",
            recovered_at=1_800_000_000_300,
            reason="unfinalized_claim",
        )
        terminal = GrantTerminalReceipt(
            grant_id="grant-1",
            state="NOT_SENT_TERMINAL",
            terminal_state="NOT_SENT_TERMINAL",
            resolved_at=1_800_000_000_250,
            reason="grant_expired",
            outcome_digest=NOT_SENT_TERMINAL_OUTCOME_DIGEST,
        )

        with self.assertRaises(dataclasses.FrozenInstanceError):
            grant.state = "CLAIMED"
        self.assertEqual(issued.grant.state, "ISSUED")
        self.assertEqual(claim.state, "CLAIMED")
        self.assertEqual(recovery.state, "REVIEW_REQUIRED")
        self.assertEqual(terminal.state, "NOT_SENT_TERMINAL")
        self.assertEqual(
            terminal.outcome_digest,
            "sha256:8f587cdbad0e314e82c20fefe6edf4379243e56eb154cb8ca47b198db2198027",
        )
        with self.assertRaises(ValueError):
            GrantTerminalReceipt(
                "grant-1",
                "NOT_SENT_TERMINAL",
                "NOT_SENT_TERMINAL",
                1,
                "unknown",
                NOT_SENT_TERMINAL_OUTCOME_DIGEST,
            )
        with self.assertRaises(ValueError):
            GrantTerminalReceipt(
                "grant-1",
                "NOT_SENT_TERMINAL",
                "NOT_SENT_TERMINAL",
                1,
                "revoked",
                "sha256:" + "0" * 64,
            )
        with self.assertRaises(ValueError):
            ExecutionGrant(
                **{
                    **grant.__dict__,
                    "state": "TERMINAL_UNKNOWN",
                }
            )
        with self.assertRaises(ValueError):
            GrantClaim("grant-1", "claim-1", "ISSUED", 1)
        with self.assertRaises(ValueError):
            GrantClaim(123, "claim-1", "CLAIMED", 1)
        with self.assertRaises(ValueError):
            GrantClaim("grant-1", 456, "CLAIMED", 1)
        with self.assertRaises(ValueError):
            GrantRecovery(123, "REVIEW_REQUIRED", 1, "unfinalized_claim")

    def test_grant_consumer_signatures_match_tracked_contract(self) -> None:
        from weex_mcp.execution_authorization import (
            GrantClaim,
            GrantConsumer,
            GrantTerminalReceipt,
        )

        expected = {
            "load": ("self", "grant_id", "principal_id", "account_binding_id", "tool_name"),
            "claim": (
                "self",
                "grant_id",
                "principal_id",
                "account_binding_id",
                "tool_name",
                "prepared_artifact_digest",
                "execution_binding_digest",
                "now",
            ),
            "finalize": (
                "self",
                "grant_id",
                "principal_id",
                "account_binding_id",
                "tool_name",
                "claim_id",
                "terminal_state",
                "outcome_digest",
            ),
            "recover": (
                "self",
                "grant_id",
                "principal_id",
                "account_binding_id",
                "tool_name",
                "now",
            ),
        }
        for method_name, parameter_names in expected.items():
            with self.subTest(method=method_name):
                signature = inspect.signature(getattr(GrantConsumer, method_name))
                self.assertEqual(tuple(signature.parameters), parameter_names)
        self.assertEqual(
            get_type_hints(GrantConsumer.claim)["return"],
            GrantClaim | GrantTerminalReceipt,
        )

    def test_fail_closed_consumer_never_fabricates_grant_state(self) -> None:
        from weex_mcp.execution_authorization import (
            FailClosedGrantConsumer,
            GrantConsumerError,
        )

        consumer = FailClosedGrantConsumer()
        calls = (
            lambda: consumer.load(
                grant_id="grant",
                principal_id="user",
                account_binding_id="account",
                tool_name="trade_place_order",
            ),
            lambda: consumer.claim(
                grant_id="grant",
                principal_id="user",
                account_binding_id="account",
                tool_name="trade_place_order",
                prepared_artifact_digest="sha256:" + "1" * 64,
                execution_binding_digest="sha256:" + "2" * 64,
                now=1,
            ),
            lambda: consumer.finalize(
                grant_id="grant",
                principal_id="user",
                account_binding_id="account",
                tool_name="trade_place_order",
                claim_id="claim",
                terminal_state="ACCEPTED",
                outcome_digest="sha256:" + "3" * 64,
            ),
            lambda: consumer.recover(
                grant_id="grant",
                principal_id="user",
                account_binding_id="account",
                tool_name="trade_place_order",
                now=1,
            ),
        )
        for call in calls:
            with self.assertRaises(GrantConsumerError) as raised:
                call()
            self.assertEqual(raised.exception.code, "grant_consumer_unconfigured")


class GrantExecutionCoordinatorTests(unittest.TestCase):
    def _fixture(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.execution_authorization import ExecutionGrant, IssuedGrant

        prepared = ExecutionGrantModelTests()._prepared()
        context = authenticated_context(
            credential_fingerprint="fp_credential",
            valid_until=1_800_000_400_000,
        )
        grant = ExecutionGrant(
            grant_id="grant-1",
            state="ISSUED",
            principal_id=context.principal.principal_id,
            account_binding_id=context.account_binding.account_binding_id,
            credential_fingerprint=context.credential_binding.credential_fingerprint,
            tool_name=prepared.tool_name,
            prepared_artifact_digest=prepared.prepared_artifact_digest,
            execution_binding_digest=prepared.execution_binding_digest,
            issued_at=1_800_000_000_000,
            expires_at=prepared.expires_at,
        )
        context = authenticated_context(
            credential_fingerprint="fp_credential",
            valid_until=1_800_000_400_000,
            execution_grant=grant,
        )
        return context, IssuedGrant(grant, prepared, 1_800_000_000_100)

    def _consumer(self, issued, *, fail_finalize=False):
        from weex_mcp.execution_authorization import (
            GrantClaim,
            GrantConsumerError,
            GrantRecovery,
        )

        class Consumer:
            def __init__(self):
                self.lock = threading.Lock()
                self.claimed = False
                self.claim_calls = 0
                self.finalize_calls = []
                self.recover_calls = 0

            def load(self, **_kwargs):
                return issued

            def claim(self, **kwargs):
                with self.lock:
                    self.claim_calls += 1
                    if self.claimed:
                        raise GrantConsumerError(
                            "grant_unavailable",
                            "Grant has already been claimed.",
                        )
                    self.claimed = True
                return GrantClaim(
                    kwargs["grant_id"],
                    "claim-1",
                    "CLAIMED",
                    kwargs["now"],
                )

            def finalize(self, **kwargs):
                self.finalize_calls.append(kwargs)
                if fail_finalize:
                    raise GrantConsumerError(
                        "grant_finalize_failed",
                        "Finalize failed.",
                    )

            def recover(self, **kwargs):
                self.recover_calls += 1
                return GrantRecovery(
                    kwargs["grant_id"],
                    "REVIEW_REQUIRED",
                    kwargs["now"],
                    "unfinalized_claim",
                )

        return Consumer()

    def _execute(
        self,
        *,
        consumer,
        context,
        arguments=None,
        final_prepare=None,
        write=None,
        now=None,
    ):
        from weex_mcp.trade_execution import execute_granted_mutation

        issued = consumer.load()
        return execute_granted_mutation(
            tool_name=issued.prepared_mutation.tool_name,
            arguments=arguments or issued.prepared_mutation.canonical_arguments,
            invocation_context=context,
            grant_consumer=consumer,
            final_prepare=final_prepare or (lambda: issued.prepared_mutation),
            write=write
            or (
                lambda _prepared: {
                    "class": "accepted",
                    "write_attempted": True,
                    "grant_disposition": "accepted",
                    "result": {"status": "accepted"},
                }
            ),
            now=now or (lambda: 1_800_000_000_200),
        )

    def test_static_mismatch_does_not_claim_or_write(self) -> None:
        context, issued = self._fixture()
        consumer = self._consumer(issued)
        writes = []

        result = self._execute(
            consumer=consumer,
            context=context,
            arguments={**issued.prepared_mutation.canonical_arguments, "quantity": "2"},
            write=lambda prepared: writes.append(prepared),
        )

        self.assertEqual(result["class"], "invocation_rejected")
        self.assertEqual(consumer.claim_calls, 0)
        self.assertEqual(writes, [])

    def test_claim_then_final_drift_is_not_sent_without_write(self) -> None:
        context, issued = self._fixture()
        consumer = self._consumer(issued)
        drifted = ExecutionGrantModelTests()._prepared()
        object.__setattr__(
            drifted,
            "execution_binding_digest",
            "sha256:" + "9" * 64,
        )
        writes = []

        result = self._execute(
            consumer=consumer,
            context=context,
            final_prepare=lambda: drifted,
            write=lambda prepared: writes.append(prepared),
        )

        self.assertEqual(result["class"], "not_sent")
        self.assertEqual(writes, [])
        self.assertEqual(
            consumer.finalize_calls[-1]["terminal_state"],
            "NOT_SENT_TERMINAL",
        )

    def test_credential_expiry_shortening_is_checked_after_claim_before_write(self) -> None:
        from tests.context_helpers import authenticated_context

        context, issued = self._fixture()
        context = authenticated_context(
            credential_fingerprint="fp_credential",
            valid_until=1_800_000_000_250,
            execution_grant=issued.grant,
        )
        consumer = self._consumer(issued)
        writes = []
        times = iter((1_800_000_000_200, 1_800_000_000_300))

        result = self._execute(
            consumer=consumer,
            context=context,
            write=lambda prepared: writes.append(prepared),
            now=lambda: next(times),
        )

        self.assertEqual(result["class"], "not_sent")
        self.assertEqual(consumer.claim_calls, 1)
        self.assertEqual(writes, [])
        self.assertEqual(
            consumer.finalize_calls[-1]["terminal_state"],
            "NOT_SENT_TERMINAL",
        )

    def test_stored_grant_expiry_is_terminalized_by_claim_without_write(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.execution_authorization import (
            NOT_SENT_TERMINAL_OUTCOME_DIGEST,
            GrantTerminalReceipt,
            IssuedGrant,
        )

        context, issued = self._fixture()
        stored_grant = dataclasses.replace(
            issued.grant,
            expires_at=1_800_000_000_100,
        )
        context = authenticated_context(
            credential_fingerprint="fp_credential",
            valid_until=1_800_000_400_000,
            execution_grant=stored_grant,
        )
        consumer = self._consumer(
            IssuedGrant(stored_grant, issued.prepared_mutation, issued.confirmed_at)
        )
        original_claim = consumer.claim

        def terminal_claim(**kwargs):
            if kwargs["now"] >= stored_grant.expires_at:
                consumer.claim_calls += 1
                return GrantTerminalReceipt(
                    grant_id=kwargs["grant_id"],
                    state="NOT_SENT_TERMINAL",
                    terminal_state="NOT_SENT_TERMINAL",
                    resolved_at=kwargs["now"],
                    reason="grant_expired",
                    outcome_digest=NOT_SENT_TERMINAL_OUTCOME_DIGEST,
                )
            return original_claim(**kwargs)

        consumer.claim = terminal_claim
        writes = []

        result = self._execute(
            consumer=consumer,
            context=context,
            write=lambda prepared: writes.append(prepared),
            now=lambda: 1_800_000_000_150,
        )

        self.assertEqual(result["class"], "not_sent")
        self.assertEqual(result["grant_disposition"], "not_sent_terminal")
        self.assertEqual(writes, [])
        self.assertEqual(consumer.claim_calls, 1)
        self.assertEqual(consumer.finalize_calls, [])
        self.assertEqual(consumer.recover_calls, 0)

    def test_terminal_claim_receipt_for_expired_or_revoked_grant_is_zero_write(self) -> None:
        from weex_mcp.execution_authorization import (
            NOT_SENT_TERMINAL_OUTCOME_DIGEST,
            GrantTerminalReceipt,
        )

        for reason in ("grant_expired", "prepared_expired", "revoked"):
            with self.subTest(reason=reason):
                context, issued = self._fixture()
                consumer = self._consumer(issued)

                def terminal_claim(
                    *,
                    _consumer=consumer,
                    _reason=reason,
                    **kwargs,
                ):
                    _consumer.claim_calls += 1
                    return GrantTerminalReceipt(
                        grant_id=kwargs["grant_id"],
                        state="NOT_SENT_TERMINAL",
                        terminal_state="NOT_SENT_TERMINAL",
                        resolved_at=kwargs["now"],
                        reason=_reason,
                        outcome_digest=NOT_SENT_TERMINAL_OUTCOME_DIGEST,
                    )

                consumer.claim = terminal_claim
                writes = []
                result = self._execute(
                    consumer=consumer,
                    context=context,
                    write=lambda prepared, target=writes: target.append(prepared),
                )

                self.assertEqual(result["class"], "not_sent")
                self.assertEqual(result["write_attempted"], False)
                self.assertEqual(result["grant_disposition"], "not_sent_terminal")
                self.assertEqual(writes, [])
                self.assertEqual(consumer.finalize_calls, [])
                self.assertEqual(consumer.recover_calls, 0)

    def test_concurrent_replay_allows_only_one_write(self) -> None:
        context, issued = self._fixture()
        consumer = self._consumer(issued)
        writes = []
        write_lock = threading.Lock()

        def write(prepared):
            with write_lock:
                writes.append(prepared)
            return {
                "class": "accepted",
                "write_attempted": True,
                "grant_disposition": "accepted",
            }

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(
                executor.map(
                    lambda _index: self._execute(
                        consumer=consumer,
                        context=context,
                        write=write,
                    ),
                    range(2),
                )
            )

        self.assertEqual(len(writes), 1)
        self.assertEqual(
            sorted(result["class"] for result in results),
            ["accepted", "invocation_rejected"],
        )

    def test_unknown_and_finalize_failure_require_review(self) -> None:
        context, issued = self._fixture()
        unknown_consumer = self._consumer(issued)
        unknown = self._execute(
            consumer=unknown_consumer,
            context=context,
            write=lambda _prepared: {
                "class": "unknown",
                "write_attempted": True,
                "grant_disposition": "review_required",
            },
        )
        self.assertEqual(unknown["class"], "unknown")
        self.assertEqual(
            unknown_consumer.finalize_calls[-1]["terminal_state"],
            "REVIEW_REQUIRED",
        )

        failing_consumer = self._consumer(issued, fail_finalize=True)
        recovered = self._execute(
            consumer=failing_consumer,
            context=context,
        )
        self.assertEqual(recovered["class"], "unknown")
        self.assertEqual(recovered["grant_disposition"], "review_required")
        self.assertEqual(failing_consumer.recover_calls, 1)

    def test_invalid_write_outcome_is_collapsed_to_review_required(self) -> None:
        context, issued = self._fixture()
        consumer = self._consumer(issued)

        result = self._execute(
            consumer=consumer,
            context=context,
            write=lambda _prepared: {
                "class": "accepted",
                "write_attempted": False,
                "grant_disposition": "accepted",
            },
        )

        self.assertEqual(result["class"], "unknown")
        self.assertEqual(result["grant_disposition"], "review_required")
        self.assertEqual(
            consumer.finalize_calls[-1]["terminal_state"],
            "REVIEW_REQUIRED",
        )

    def test_noncanonical_write_outcomes_still_finalize_review_required(self) -> None:
        malformed_outcomes = (
            {
                "class": [],
                "write_attempted": True,
                "grant_disposition": "review_required",
            },
            {
                "class": "accepted",
                "write_attempted": True,
                "grant_disposition": "accepted",
                "details": {"price": float("nan")},
            },
        )

        for malformed in malformed_outcomes:
            with self.subTest(outcome=malformed):
                context, issued = self._fixture()
                consumer = self._consumer(issued)

                result = self._execute(
                    consumer=consumer,
                    context=context,
                    write=lambda _prepared, value=malformed: value,
                )

                self.assertEqual(result["class"], "unknown")
                self.assertEqual(result["grant_disposition"], "review_required")
                self.assertEqual(
                    consumer.finalize_calls[-1]["terminal_state"],
                    "REVIEW_REQUIRED",
                )

    def test_malformed_write_exception_metadata_still_finalizes_review(self) -> None:
        context, issued = self._fixture()
        consumer = self._consumer(issued)

        class MalformedWriteError(RuntimeError):
            outcome_class = []
            write_attempted = "yes"

        def write(_prepared):
            raise MalformedWriteError("malformed metadata")

        result = self._execute(
            consumer=consumer,
            context=context,
            write=write,
        )

        self.assertEqual(result["class"], "unknown")
        self.assertEqual(result["grant_disposition"], "review_required")
        self.assertEqual(
            consumer.finalize_calls[-1]["terminal_state"],
            "REVIEW_REQUIRED",
        )

    def test_mismatched_claim_is_rejected_without_write(self) -> None:
        from weex_mcp.execution_authorization import GrantClaim

        context, issued = self._fixture()
        consumer = self._consumer(issued)
        consumer.claim = lambda **kwargs: GrantClaim(
            "other-grant",
            "claim-1",
            "CLAIMED",
            kwargs["now"],
        )
        writes = []

        result = self._execute(
            consumer=consumer,
            context=context,
            write=lambda prepared: writes.append(prepared),
        )

        self.assertEqual(result["class"], "invocation_rejected")
        self.assertEqual(result["grant_disposition"], "unchanged")
        self.assertEqual(writes, [])
        self.assertEqual(consumer.finalize_calls, [])

    def test_invalid_finalize_return_recovers_to_review_required(self) -> None:
        context, issued = self._fixture()
        consumer = self._consumer(issued)

        def invalid_finalize(**kwargs):
            consumer.finalize_calls.append(kwargs)
            return False

        consumer.finalize = invalid_finalize
        result = self._execute(
            consumer=consumer,
            context=context,
            write=lambda _prepared: {
                "class": "accepted",
                "write_attempted": True,
                "grant_disposition": "accepted",
            },
        )

        self.assertEqual(result["class"], "unknown")
        self.assertEqual(result["grant_disposition"], "review_required")
        self.assertEqual(consumer.recover_calls, 1)

    def test_service_execute_remains_host_private_and_fails_without_grant(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.trade_guard import FailClosedTradeAdapter
        from weex_mcp.execution_authorization import FailClosedGrantConsumer
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        writes = []
        service = build_default_service(
            settings=Settings(trade_enabled=True),
            trade_adapter=FailClosedTradeAdapter(),
            grant_consumer=FailClosedGrantConsumer(),
        )
        result = service.execute_mutation(
            tool_name="trade_place_order",
            arguments={"market": "spot"},
            invocation_context=authenticated_context(execution_grant=None),
            write=lambda prepared: writes.append(prepared),
            now=lambda: 1_800_000_000_000,
        )

        self.assertEqual(result["class"], "invocation_rejected")
        self.assertEqual(writes, [])
        listed = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "list", "method": "tools/list", "params": {}}
        )
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertIn("trade_place_order", names)
        self.assertNotIn("execute_mutation", names)

    def test_service_restart_recovery_is_host_private_and_requires_claimed_grant(self) -> None:
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.trade_guard import FailClosedTradeAdapter
        from weex_mcp.execution_authorization import GrantRecovery
        from weex_mcp.service import build_default_service
        from weex_mcp.settings import Settings

        context, issued = self._fixture()
        claimed_grant = dataclasses.replace(
            issued.grant,
            state="CLAIMED",
            claim_id="claim-1",
        )
        claimed_context = authenticated_context(
            credential_fingerprint="fp_credential",
            valid_until=1_800_000_400_000,
            execution_grant=claimed_grant,
        )

        class Consumer:
            def __init__(self):
                self.calls = []

            def recover(self, **kwargs):
                self.calls.append(kwargs)
                return GrantRecovery(
                    grant_id=kwargs["grant_id"],
                    state="REVIEW_REQUIRED",
                    recovered_at=kwargs["now"],
                    reason="unfinalized_claim",
                )

        consumer = Consumer()
        service = build_default_service(
            settings=Settings(trade_enabled=True),
            trade_adapter=FailClosedTradeAdapter(),
            grant_consumer=consumer,
        )
        recovered = service.recover_mutation(
            tool_name="trade_place_order",
            invocation_context=claimed_context,
            now_ms=1_800_000_000_300,
        )

        self.assertEqual(recovered.state, "REVIEW_REQUIRED")
        self.assertEqual(consumer.calls[0]["grant_id"], "grant-1")
        with self.assertRaises(ValueError):
            service.recover_mutation(
                tool_name="trade_cancel_order",
                invocation_context=claimed_context,
                now_ms=1_800_000_000_300,
            )
        with self.assertRaises(ValueError):
            service.recover_mutation(
                tool_name="trade_place_order",
                invocation_context=context,
                now_ms=1_800_000_000_300,
            )
        consumer.recover = lambda **_kwargs: {"state": "REVIEW_REQUIRED"}
        with self.assertRaises(ValueError):
            service.recover_mutation(
                tool_name="trade_place_order",
                invocation_context=claimed_context,
                now_ms=1_800_000_000_300,
            )
        listed = service.handle_jsonrpc(
            {"jsonrpc": "2.0", "id": "list", "method": "tools/list", "params": {}}
        )
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertNotIn("recover_mutation", names)


if __name__ == "__main__":
    unittest.main()
