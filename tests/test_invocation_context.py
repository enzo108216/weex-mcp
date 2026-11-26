from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path


class InvocationContextTests(unittest.TestCase):
    def _binding(self):
        from weex_mcp.invocation_context import CredentialBinding

        return CredentialBinding(
            binding_id="profile-main",
            credential_fingerprint="fp_credential",
            host_policy_capabilities=frozenset(
                {"account.spot.get_balance", "trade.spot.place_order"}
            ),
            upstream_permission_evidence={
                "accountDetails": "verified",
                "spotTrading": "unverified",
            },
            valid_until=2_000_000_000_000,
        )

    def _context(self):
        from weex_mcp.invocation_context import (
            AccountBinding,
            AuthenticatedInvocationContext,
            CorrelationContext,
            VerifiedPrincipal,
        )

        return AuthenticatedInvocationContext(
            principal=VerifiedPrincipal(
                principal_id="user-1",
                tenant_id="tenant-1",
                authn_method="local_host",
                authenticated_at=1_800_000_000_000,
                trust_level="local_process",
            ),
            account_binding=AccountBinding(
                account_binding_id="account-main",
                profile_id="profile-main",
                allowed_markets=frozenset({"spot", "futures"}),
                route_fingerprint="sha256:" + "a" * 64,
            ),
            credential_binding=self._binding(),
            execution_grant=None,
            correlation=CorrelationContext(
                request_id="request-1",
                session_id="session-1",
            ),
        )

    def test_models_are_frozen_and_expose_only_safe_audit_fields(self) -> None:
        context = self._context()

        with self.assertRaises(dataclasses.FrozenInstanceError):
            context.principal.principal_id = "changed"
        with self.assertRaises(TypeError):
            context.credential_binding.upstream_permission_evidence[
                "accountDetails"
            ] = "denied"

        audit = context.audit_dict()
        self.assertEqual(audit["principal_id"], "user-1")
        self.assertEqual(audit["account_binding_id"], "account-main")
        self.assertEqual(audit["credential_fingerprint"], "fp_credential")
        self.assertEqual(audit["request_id"], "request-1")
        serialized = repr(audit).lower()
        for forbidden in ("api_key", "api_secret", "passphrase", "credential_ref"):
            self.assertNotIn(forbidden, serialized)

    def test_models_reject_invalid_identity_enum_digest_and_time(self) -> None:
        from weex_mcp.invocation_context import (
            AccountBinding,
            CorrelationContext,
            CredentialBinding,
            VerifiedPrincipal,
        )

        with self.assertRaisesRegex(ValueError, "principal_id"):
            VerifiedPrincipal("", "tenant", "local", 1, "local_process")
        with self.assertRaisesRegex(ValueError, "trust_level"):
            VerifiedPrincipal("user", "tenant", "local", 1, "caller_header")
        with self.assertRaisesRegex(ValueError, "authenticated_at"):
            VerifiedPrincipal("user", "tenant", "local", -1, "local_process")
        with self.assertRaisesRegex(ValueError, "route_fingerprint"):
            AccountBinding("account", "profile", frozenset({"spot"}), "bad")
        with self.assertRaisesRegex(ValueError, "allowed_markets"):
            AccountBinding(
                "account",
                "profile",
                frozenset({"options"}),
                "sha256:" + "a" * 64,
            )
        with self.assertRaisesRegex(ValueError, "request_id"):
            CorrelationContext(request_id="", session_id="session")
        with self.assertRaisesRegex(ValueError, "valid_until"):
            CredentialBinding(
                "binding",
                "fp",
                frozenset(),
                {},
                -1,
            )

    def test_permission_evidence_is_closed_and_typed(self) -> None:
        from weex_mcp.invocation_context import CredentialBinding

        with self.assertRaisesRegex(ValueError, "upstream_permission_evidence"):
            CredentialBinding(
                "binding",
                "fp",
                frozenset(),
                {"affiliate": "verified"},
                None,
            )
        with self.assertRaisesRegex(ValueError, "upstream_permission_evidence"):
            CredentialBinding(
                "binding",
                "fp",
                frozenset(),
                {"accountDetails": "assumed"},
                None,
            )

    def test_models_have_no_public_deserializer_from_caller_data(self) -> None:
        from weex_mcp.invocation_context import AuthenticatedInvocationContext

        self.assertFalse(hasattr(AuthenticatedInvocationContext, "from_dict"))
        self.assertFalse(hasattr(AuthenticatedInvocationContext, "from_argument"))

    def test_private_runtime_does_not_consume_caller_credential_arguments(self) -> None:
        root = Path(__file__).resolve().parents[1] / "src" / "weex_mcp"
        runtime_paths = (
            root / "service.py",
            root / "request_description.py",
            root / "tools" / "account.py",
            root / "tools" / "partner.py",
            root / "tools" / "trade.py",
            root / "adapters" / "account.py",
            root / "adapters" / "partner.py",
            root / "adapters" / "trade_guard.py",
            root / "adapters" / "trade_rest.py",
        )
        for path in runtime_paths:
            source = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertNotIn("CredentialContext.from_argument", source)
                self.assertNotIn("credential_argument", source)

    def test_private_composition_no_longer_depends_on_tenant_context(self) -> None:
        root = Path(__file__).resolve().parents[1] / "src" / "weex_mcp"
        for relative in (
            "service.py",
            "asgi_app.py",
            "http_app.py",
            "stdio_server.py",
            "server.py",
        ):
            source = (root / relative).read_text(encoding="utf-8")
            with self.subTest(relative=relative):
                self.assertNotIn("TenantContext", source)


if __name__ == "__main__":
    unittest.main()
