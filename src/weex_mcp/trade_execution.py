from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass, replace
from typing import Any

from .adapters.trade_guard import _ProvenPrewriteRejection

_CANONICAL_ARGUMENTS_DOMAIN = b"weex-mcp/canonical-arguments/v1\0"
_RISK_FACTS_DOMAIN = b"weex-mcp/risk-facts/v1\0"
_PREPARED_ARTIFACT_DOMAIN = b"weex-mcp/prepared-artifact/v1\0"
_EXECUTION_BINDING_DOMAIN = b"weex-mcp/execution-binding/v1\0"
_PRECONDITION_POLICIES = frozenset(
    {"STATIC", "EXPECTED_STATE", "POSITION_SNAPSHOT", "DYNAMIC_EXECUTION_SET"}
)

DIRECT_PRECONDITION_POLICIES = {
    "trade_place_order": frozenset({"STATIC"}),
    "trade_cancel_order": frozenset({"EXPECTED_STATE"}),
    "trade_update_leverage": frozenset({"EXPECTED_STATE"}),
    "trade_set_margin_mode": frozenset({"EXPECTED_STATE"}),
    "trade_place_batch_orders": frozenset({"STATIC"}),
    "trade_cancel_batch_orders": frozenset({"EXPECTED_STATE"}),
    "trade_cancel_open_orders": frozenset({"DYNAMIC_EXECUTION_SET"}),
    "trade_place_conditional_order": frozenset({"STATIC"}),
    "trade_cancel_conditional_order": frozenset({"EXPECTED_STATE"}),
    "trade_place_tp_sl": frozenset({"POSITION_SNAPSHOT"}),
    "trade_modify_tp_sl": frozenset({"EXPECTED_STATE"}),
    "trade_close_positions": frozenset(
        {"POSITION_SNAPSHOT", "DYNAMIC_EXECUTION_SET"}
    ),
    "trade_adjust_position_margin": frozenset({"POSITION_SNAPSHOT"}),
    "trade_set_auto_append_margin": frozenset({"POSITION_SNAPSHOT"}),
}


class PreparedMutationError(ValueError):
    pass


@dataclass(frozen=True)
class TradeExecution:
    action: str
    market: str
    trading_mode: str
    summary: dict[str, Any]
    risk: dict[str, Any]
    risk_signature: str


@dataclass(frozen=True)
class Precondition:
    policy: str
    digest: str
    observed_at: int
    expires_at: int
    facts: dict[str, Any]

    def __post_init__(self) -> None:
        if self.policy not in _PRECONDITION_POLICIES:
            raise PreparedMutationError("precondition policy is invalid")
        _require_digest("precondition digest", self.digest)
        for name, value in (
            ("observed_at", self.observed_at),
            ("expires_at", self.expires_at),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise PreparedMutationError(f"{name} must be a non-negative integer")
        if self.expires_at < self.observed_at:
            raise PreparedMutationError("precondition expires before it was observed")
        if not isinstance(self.facts, dict):
            raise PreparedMutationError("precondition facts must be an object")

    def to_dict(self) -> dict[str, Any]:
        return {
            "policy": self.policy,
            "digest": self.digest,
            "observed_at": self.observed_at,
            "expires_at": self.expires_at,
            "facts": deepcopy(self.facts),
        }


@dataclass(frozen=True)
class PreparedMutation:
    contract_version: str
    tool_name: str
    action: str
    market: str
    trading_mode: str
    canonical_arguments: dict[str, Any]
    canonical_arguments_digest: str
    risk_facts_digest: str
    route_fingerprint: str
    credential_fingerprint: str
    precondition: Precondition
    risk_facts: dict[str, Any]
    reconciliation_template: dict[str, Any]
    expires_at: int
    execution_binding_digest: str
    prepared_artifact_digest: str

    def to_dict(self, *, include_artifact_digest: bool = True) -> dict[str, Any]:
        result: dict[str, Any] = {
            "contract_version": self.contract_version,
            "tool_name": self.tool_name,
            "action": self.action,
            "market": self.market,
            "trading_mode": self.trading_mode,
            "canonical_arguments": deepcopy(self.canonical_arguments),
            "canonical_arguments_digest": self.canonical_arguments_digest,
            "risk_facts_digest": self.risk_facts_digest,
            "route_fingerprint": self.route_fingerprint,
            "credential_fingerprint": self.credential_fingerprint,
            "precondition": self.precondition.to_dict(),
            "risk_facts": deepcopy(self.risk_facts),
            "reconciliation_template": deepcopy(self.reconciliation_template),
            "expires_at": self.expires_at,
            "execution_binding_digest": self.execution_binding_digest,
        }
        if include_artifact_digest:
            result["prepared_artifact_digest"] = self.prepared_artifact_digest
        return result


def build_prepared_mutation(
    *,
    tool_name: str,
    action: str,
    market: str,
    trading_mode: str,
    canonical_arguments: dict[str, Any],
    route_fingerprint: str,
    credential_fingerprint: str,
    precondition: Precondition,
    risk_facts: dict[str, Any],
    reconciliation_template: dict[str, Any],
    binding_valid_until: int | None,
    resolved_valid_until: int | None,
    prepare_expires_at: int,
) -> PreparedMutation:
    policies = frozenset({"STATIC"}) if tool_name == "wallet_transfer_self" else DIRECT_PRECONDITION_POLICIES.get(tool_name)
    if policies is None:
        raise PreparedMutationError("unknown direct mutation tool")
    if precondition.policy not in policies:
        raise PreparedMutationError("precondition policy does not match the tool")
    for name, value in (
        ("tool_name", tool_name),
        ("action", action),
        ("market", market),
        ("trading_mode", trading_mode),
        ("route_fingerprint", route_fingerprint),
        ("credential_fingerprint", credential_fingerprint),
    ):
        if not isinstance(value, str) or not value:
            raise PreparedMutationError(f"{name} must be a non-empty string")
    _require_digest("route_fingerprint", route_fingerprint)
    if not isinstance(canonical_arguments, dict):
        raise PreparedMutationError("canonical_arguments must be an object")
    if not isinstance(risk_facts, dict):
        raise PreparedMutationError("risk_facts must be an object")
    if not isinstance(reconciliation_template, dict):
        raise PreparedMutationError("reconciliation_template must be an object")

    expiry_candidates: list[int] = [precondition.expires_at, prepare_expires_at]
    for valid_until in (binding_valid_until, resolved_valid_until):
        if valid_until is not None:
            expiry_candidates.append(valid_until)
    if any(
        isinstance(value, bool) or not isinstance(value, int) or value < 0
        for value in expiry_candidates
    ):
        raise PreparedMutationError("prepared mutation expiry is invalid")
    expires_at = min(expiry_candidates)

    canonical_copy = deepcopy(canonical_arguments)
    risk_copy = deepcopy(risk_facts)
    reconciliation_copy = deepcopy(reconciliation_template)
    canonical_arguments_digest = _domain_digest(
        _CANONICAL_ARGUMENTS_DOMAIN,
        canonical_copy,
    )
    risk_facts_digest = _domain_digest(_RISK_FACTS_DOMAIN, risk_copy)
    execution_binding_digest = _execution_binding_digest(
        contract_version="1",
        tool_name=tool_name,
        action=action,
        market=market,
        trading_mode=trading_mode,
        canonical_arguments_digest=canonical_arguments_digest,
        route_fingerprint=route_fingerprint,
        credential_fingerprint=credential_fingerprint,
        precondition=precondition,
    )
    provisional = PreparedMutation(
        contract_version="1",
        tool_name=tool_name,
        action=action,
        market=market,
        trading_mode=trading_mode,
        canonical_arguments=canonical_copy,
        canonical_arguments_digest=canonical_arguments_digest,
        risk_facts_digest=risk_facts_digest,
        route_fingerprint=route_fingerprint,
        credential_fingerprint=credential_fingerprint,
        precondition=precondition,
        risk_facts=risk_copy,
        reconciliation_template=reconciliation_copy,
        expires_at=expires_at,
        execution_binding_digest=execution_binding_digest,
        prepared_artifact_digest="",
    )
    artifact_digest = _domain_digest(
        _PREPARED_ARTIFACT_DOMAIN,
        provisional.to_dict(include_artifact_digest=False),
    )
    return replace(
        provisional,
        prepared_artifact_digest=artifact_digest,
    )


def verify_prepared_mutation(prepared: PreparedMutation) -> None:
    if not isinstance(prepared, PreparedMutation):
        raise PreparedMutationError("prepared mutation is invalid")
    expected_canonical = _domain_digest(
        _CANONICAL_ARGUMENTS_DOMAIN,
        prepared.canonical_arguments,
    )
    expected_risk = _domain_digest(_RISK_FACTS_DOMAIN, prepared.risk_facts)
    expected_execution = _execution_binding_digest(
        contract_version=prepared.contract_version,
        tool_name=prepared.tool_name,
        action=prepared.action,
        market=prepared.market,
        trading_mode=prepared.trading_mode,
        canonical_arguments_digest=prepared.canonical_arguments_digest,
        route_fingerprint=prepared.route_fingerprint,
        credential_fingerprint=prepared.credential_fingerprint,
        precondition=prepared.precondition,
    )
    expected_artifact = _domain_digest(
        _PREPARED_ARTIFACT_DOMAIN,
        prepared.to_dict(include_artifact_digest=False),
    )
    if (
        prepared.canonical_arguments_digest != expected_canonical
        or prepared.risk_facts_digest != expected_risk
        or prepared.execution_binding_digest != expected_execution
        or prepared.prepared_artifact_digest != expected_artifact
    ):
        raise PreparedMutationError("prepared mutation digest mismatch")
    if prepared.expires_at > prepared.precondition.expires_at:
        raise PreparedMutationError("prepared mutation expiry exceeds precondition")


def canonical_arguments_digest(arguments: dict[str, Any]) -> str:
    if not isinstance(arguments, dict):
        raise PreparedMutationError("canonical arguments must be an object")
    return _domain_digest(_CANONICAL_ARGUMENTS_DOMAIN, arguments)


def canonical_object_digest(payload: dict[str, Any]) -> str:
    if not isinstance(payload, dict):
        raise PreparedMutationError("digest payload must be an object")
    return _plain_digest(payload)


def execute_granted_mutation(
    *,
    tool_name: str,
    arguments: dict[str, Any],
    invocation_context: Any,
    grant_consumer: Any,
    final_prepare: Callable[[], PreparedMutation],
    write: Callable[[PreparedMutation], dict[str, Any]],
    now: Callable[[], int],
    on_load: Callable[[Any], None] | None = None,
) -> dict[str, Any]:
    from .execution_authorization import (
        NOT_SENT_TERMINAL_OUTCOME_DIGEST,
        ExecutionGrant,
        GrantClaim,
        GrantTerminalReceipt,
        IssuedGrant,
    )
    from .invocation_context import AuthenticatedInvocationContext

    if (
        not isinstance(invocation_context, AuthenticatedInvocationContext)
        or invocation_context.account_binding is None
        or invocation_context.credential_binding is None
        or not isinstance(invocation_context.execution_grant, ExecutionGrant)
    ):
        return _execution_outcome("invocation_rejected", False, "unchanged")
    active_grant = invocation_context.execution_grant
    principal_id = invocation_context.principal.principal_id
    account_binding_id = invocation_context.account_binding.account_binding_id
    current_time = now()
    if isinstance(current_time, bool) or not isinstance(current_time, int):
        return _execution_outcome("invocation_rejected", False, "unchanged")

    try:
        issued = grant_consumer.load(
            grant_id=active_grant.grant_id,
            principal_id=principal_id,
            account_binding_id=account_binding_id,
            tool_name=tool_name,
        )
        if not isinstance(issued, IssuedGrant):
            raise PreparedMutationError("grant consumer returned an invalid issued grant")
        verify_prepared_mutation(issued.prepared_mutation)
        if on_load is not None:
            on_load(issued)
        _verify_static_grant_binding(
            issued=issued,
            active_grant=active_grant,
            tool_name=tool_name,
            arguments=arguments,
            invocation_context=invocation_context,
        )
    except Exception:
        return _execution_outcome("invocation_rejected", False, "unchanged")

    try:
        claim_result = grant_consumer.claim(
            grant_id=active_grant.grant_id,
            principal_id=principal_id,
            account_binding_id=account_binding_id,
            tool_name=tool_name,
            prepared_artifact_digest=issued.prepared_mutation.prepared_artifact_digest,
            execution_binding_digest=issued.prepared_mutation.execution_binding_digest,
            now=current_time,
        )
        if isinstance(claim_result, GrantTerminalReceipt):
            if (
                claim_result.grant_id != active_grant.grant_id
                or claim_result.outcome_digest
                != NOT_SENT_TERMINAL_OUTCOME_DIGEST
            ):
                raise PreparedMutationError(
                    "grant consumer returned an invalid terminal receipt"
                )
            outcome = _execution_outcome(
                "not_sent",
                False,
                "not_sent_terminal",
            )
            if _plain_digest(outcome) != NOT_SENT_TERMINAL_OUTCOME_DIGEST:
                raise PreparedMutationError(
                    "not-sent terminal outcome digest is invalid"
                )
            return outcome
        claim = claim_result
        if (
            not isinstance(claim, GrantClaim)
            or claim.state != "CLAIMED"
            or claim.grant_id != active_grant.grant_id
        ):
            raise PreparedMutationError("grant consumer returned an invalid claim")
    except Exception:
        return _execution_outcome("invocation_rejected", False, "unchanged")

    try:
        final_prepared = final_prepare()
        verify_prepared_mutation(final_prepared)
        write_time = now()
        if (
            isinstance(write_time, bool)
            or not isinstance(write_time, int)
            or final_prepared.execution_binding_digest
            != issued.prepared_mutation.execution_binding_digest
            or final_prepared.expires_at <= write_time
            or issued.grant.expires_at <= write_time
            or (tool_name == "wallet_transfer_self" and issued.prepared_mutation.expires_at <= write_time)
            or (
                invocation_context.credential_binding.valid_until is not None
                and invocation_context.credential_binding.valid_until <= write_time
            )
        ):
            raise PreparedMutationError("final prepared mutation is stale or expired")
    except Exception:
        outcome = _execution_outcome(
            "not_sent",
            False,
            "not_sent_terminal",
        )
        return _finalize_or_recover(
            grant_consumer=grant_consumer,
            active_grant=active_grant,
            claim=claim,
            principal_id=principal_id,
            account_binding_id=account_binding_id,
            tool_name=tool_name,
            terminal_state="NOT_SENT_TERMINAL",
            outcome=outcome,
            now=now,
        )

    rejection_proof: dict[str, str] | None = None
    try:
        outcome = write(final_prepared)
    except Exception as exc:
        outcome_class = getattr(exc, "outcome_class", "unknown")
        write_attempted = getattr(exc, "write_attempted", True)
        if (
            not isinstance(outcome_class, str)
            or outcome_class not in {
                "not_sent",
                "definitive_rejection",
                "unknown",
            }
            or not isinstance(write_attempted, bool)
        ):
            outcome_class = "unknown"
            write_attempted = True
        outcome = _execution_outcome(
            outcome_class,
            bool(write_attempted),
            _grant_disposition(outcome_class),
        )
        if (
            type(exc) is _ProvenPrewriteRejection
            and outcome_class == "definitive_rejection"
            and write_attempted is True
            and final_prepared.trading_mode == "live"
            and tool_name in {
                "trade_place_order", "trade_place_batch_orders", "trade_place_conditional_order", "trade_place_tp_sl",
            }
        ):
            rejection_proof = {
                "version": "1",
                "kind": "upstream_prewrite_denial",
                "upstream_code": exc.upstream_code,
            }
    if not _valid_execution_outcome(outcome):
        outcome = _execution_outcome("unknown", True, "review_required")
    outcome_class = str(outcome["class"])
    terminal_state = {
        "accepted": "ACCEPTED",
        "definitive_rejection": "DEFINITIVE_REJECTION",
        "not_sent": "NOT_SENT_TERMINAL",
        "unknown": "REVIEW_REQUIRED",
        "partial": "REVIEW_REQUIRED",
    }[outcome_class]
    return _finalize_or_recover(
        grant_consumer=grant_consumer,
        active_grant=active_grant,
        claim=claim,
        principal_id=principal_id,
        account_binding_id=account_binding_id,
        tool_name=tool_name,
        terminal_state=terminal_state,
        outcome=outcome,
        now=now,
        rejection_proof=rejection_proof,
    )


def _verify_static_grant_binding(
    *,
    issued: Any,
    active_grant: Any,
    tool_name: str,
    arguments: dict[str, Any],
    invocation_context: Any,
) -> None:
    stored_grant = issued.grant
    prepared = issued.prepared_mutation
    if (
        stored_grant.state != "ISSUED"
        or stored_grant != active_grant
        or stored_grant.principal_id != invocation_context.principal.principal_id
        or stored_grant.account_binding_id
        != invocation_context.account_binding.account_binding_id
        or stored_grant.credential_fingerprint
        != invocation_context.credential_binding.credential_fingerprint
        or stored_grant.tool_name != tool_name
        or prepared.tool_name != tool_name
        or stored_grant.prepared_artifact_digest
        != prepared.prepared_artifact_digest
        or stored_grant.execution_binding_digest
        != prepared.execution_binding_digest
        or active_grant.prepared_artifact_digest
        != prepared.prepared_artifact_digest
        or active_grant.execution_binding_digest
        != prepared.execution_binding_digest
        or prepared.route_fingerprint
        != invocation_context.account_binding.route_fingerprint
        or prepared.credential_fingerprint
        != invocation_context.credential_binding.credential_fingerprint
        or canonical_arguments_digest(arguments)
        != prepared.canonical_arguments_digest
    ):
        raise PreparedMutationError("grant binding mismatch")


def _finalize_or_recover(
    *,
    grant_consumer: Any,
    active_grant: Any,
    claim: Any,
    principal_id: str,
    account_binding_id: str,
    tool_name: str,
    terminal_state: str,
    outcome: dict[str, Any],
    now: Callable[[], int],
    rejection_proof: dict[str, str] | None = None,
) -> dict[str, Any]:
    outcome_digest = _plain_digest(outcome)
    try:
        settlement = {
            "grant_id": active_grant.grant_id,
            "principal_id": principal_id,
            "account_binding_id": account_binding_id,
            "tool_name": tool_name,
            "claim_id": claim.claim_id,
            "terminal_state": terminal_state,
            "outcome_digest": outcome_digest,
        }
        if rejection_proof is not None and callable(
            finalize_proven_rejection := getattr(grant_consumer, "finalize_proven_rejection", None)
        ):
            finalized = finalize_proven_rejection(**settlement, rejection_proof=rejection_proof)
        else:
            finalized = grant_consumer.finalize(**settlement)
        if finalized is not None:
            raise PreparedMutationError("grant consumer returned an invalid finalize result")
        return outcome
    except Exception:
        try:
            grant_consumer.recover(
                grant_id=active_grant.grant_id,
                principal_id=principal_id,
                account_binding_id=account_binding_id,
                tool_name=tool_name,
                now=now(),
            )
        except Exception:
            pass
        return _execution_outcome("unknown", True, "review_required")


def _execution_outcome(
    outcome_class: str,
    write_attempted: bool,
    grant_disposition: str,
) -> dict[str, Any]:
    return {
        "class": outcome_class,
        "write_attempted": write_attempted,
        "grant_disposition": grant_disposition,
    }


def _valid_execution_outcome(outcome: Any) -> bool:
    if not isinstance(outcome, dict):
        return False
    if set(outcome) != {"class", "write_attempted", "grant_disposition"}:
        return False
    expected = {
        "accepted": (True, "accepted"),
        "definitive_rejection": (True, "definitive_rejection"),
        "not_sent": (False, "not_sent_terminal"),
        "unknown": (True, "review_required"),
        "partial": (True, "review_required"),
    }
    outcome_class = outcome.get("class")
    if not isinstance(outcome_class, str) or outcome_class not in expected:
        return False
    attempted, disposition = expected[outcome_class]
    return (
        outcome.get("write_attempted") is attempted
        and outcome.get("grant_disposition") == disposition
    )


def _grant_disposition(outcome_class: str) -> str:
    return {
        "accepted": "accepted",
        "definitive_rejection": "definitive_rejection",
        "not_sent": "not_sent_terminal",
        "unknown": "review_required",
        "partial": "review_required",
    }[outcome_class]


def _plain_digest(payload: dict[str, Any]) -> str:
    return f"sha256:{hashlib.sha256(canonical_payload_bytes(payload)).hexdigest()}"


def _execution_binding_digest(
    *,
    contract_version: str,
    tool_name: str,
    action: str,
    market: str,
    trading_mode: str,
    canonical_arguments_digest: str,
    route_fingerprint: str,
    credential_fingerprint: str,
    precondition: Precondition,
) -> str:
    projection = {
        "contract": contract_version,
        "tool": tool_name,
        "action": action,
        "market": market,
        "trading_mode": trading_mode,
        "canonical_arguments_digest": canonical_arguments_digest,
        "route_fingerprint": route_fingerprint,
        "credential_fingerprint": credential_fingerprint,
        "precondition": {
            "policy": precondition.policy,
            "digest": precondition.digest,
        },
    }
    return _domain_digest(_EXECUTION_BINDING_DOMAIN, projection)


def _domain_digest(domain: bytes, payload: dict[str, Any]) -> str:
    digest = hashlib.sha256(domain + canonical_payload_bytes(payload)).hexdigest()
    return f"sha256:{digest}"


def _require_digest(name: str, value: str) -> None:
    if (
        not isinstance(value, str)
        or not value.startswith("sha256:")
        or len(value) != 71
        or any(char not in "0123456789abcdef" for char in value[7:])
    ):
        raise PreparedMutationError(f"{name} must be a canonical sha256 digest")


def canonical_payload_bytes(payload: dict[str, Any]) -> bytes:
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    return hashlib.sha256(canonical_payload_bytes(payload)).hexdigest()
