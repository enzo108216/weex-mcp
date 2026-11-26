from __future__ import annotations

import importlib
import importlib.util
import json
import unittest


class RecordingTradeAdapter:
    def __init__(self, provider, events):
        self.provider = provider
        self.events = events
        self.execute_calls = 0
        self.resolve_calls = 0

    def resolve_credential(self, *, context, required_capabilities):
        self.resolve_calls += 1
        return self.provider.resolve(
            invocation_context=context,
            required_capabilities=required_capabilities,
        )

    def validate_trade_access(self, *, arguments, action, credential, context):
        del action
        self.events.append("access")
        return credential

    def preview_order(self, *, arguments, credential, context):
        self.events.append("preview")
        return {
            "risk_signature": "order-risk",
            "summary": {
                "action": "order",
                "market": arguments["market"],
                "trading_mode": arguments["trading_mode"],
                "endpoint": "/api/v3/order",
                "request_body": {
                    "symbol": arguments["symbol"],
                    "side": arguments["side"],
                    "type": arguments["order_type"],
                    "quantity": arguments["quantity"],
                    "newClientOrderId": arguments["client_order_id"],
                },
            },
            "risk": {"status": "review_required", "alerts": ["order"]},
        }

    def confirm_order(self, *, execution, credential, context):
        self.events.append("confirm")
        self.execute_calls += 1
        return {"success": True, "status": "accepted"}


class RecordingAuthorizer:
    def __init__(self, events, *, result="verified"):
        self.events = events
        self.result = result
        self.calls = []

    def authorize(self, **kwargs):
        self.events.append("authorize")
        self.calls.append(kwargs)
        if self.result != "verified":
            return self.result
        from weex_mcp.execution_authorization import VerifiedExecutionAuthorization

        return VerifiedExecutionAuthorization(
            authorization_id="authorization-1",
            scope_fingerprint="fp_scope",
            expires_at=1_900_000_000,
            audit_metadata={"strategy": "grid"},
        )


class DenyingAuthorizer:
    def __init__(self, events):
        self.events = events
        self.calls = 0

    def authorize(self, **_kwargs):
        from weex_mcp.execution_authorization import ExecutionAuthorizationError

        self.events.append("authorize")
        self.calls += 1
        raise ExecutionAuthorizationError(
            "execution_authorization_denied",
            "opaque-ref-must-not-escape",
        )


class ExecutionAuthorizationContractTests(unittest.TestCase):
    def _module(self):
        spec = importlib.util.find_spec("weex_mcp.execution_authorization")
        self.assertIsNotNone(spec, "weex_mcp.execution_authorization module is missing")
        return importlib.import_module("weex_mcp.execution_authorization")

    def test_default_authorizer_fails_closed_without_leaking_ref(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.trade_execution import TradeExecution

        module = self._module()
        authorizer = module.FailClosedExecutionAuthorizer()
        with self.assertRaises(module.ExecutionAuthorizationError) as raised:
            authorizer.authorize(
                context=authenticated_context(tenant_id="local", user_id="user", session_id="session"),
                credential_fingerprint="fp_credential",
                execution=TradeExecution(
                    action="order",
                    market="spot",
                    trading_mode="live",
                    summary={"action": "order"},
                    risk={"status": "review_required"},
                    risk_signature="risk-1",
                ),
                delegated_ref={"ref": "SECRET_AUTHORIZATION_REF"},
            )

        self.assertEqual(raised.exception.code, "execution_authorizer_unconfigured")
        self.assertNotIn("SECRET_AUTHORIZATION_REF", raised.exception.safe_message())

    def test_verified_authorization_exposes_only_redacted_audit_facts(self):
        module = self._module()
        verified = module.VerifiedExecutionAuthorization(
            authorization_id="authorization-1",
            scope_fingerprint="fp_scope",
            expires_at=1_900_000_000,
            audit_metadata={"strategy": "grid", "api_secret": "MUST_NOT_ESCAPE"},
        )

        audit = verified.safe_audit_dict()
        self.assertEqual(audit["authorization_id"], "authorization-1")
        self.assertEqual(audit["scope_fingerprint"], "fp_scope")
        self.assertEqual(audit["authorization_expires_at"], 1_900_000_000)
        serialized = json.dumps(audit, sort_keys=True)
        self.assertIn("grid", serialized)
        self.assertNotIn("MUST_NOT_ESCAPE", serialized)
