import unittest


class SecretProviderTests(unittest.TestCase):
    def _authenticated_context(
        self,
        *,
        host_capabilities=frozenset({"account.spot.get_balance"}),
        evidence=None,
        fingerprint=None,
        valid_until=4_000_000_000_000,
    ):
        from weex_mcp.invocation_context import (
            AccountBinding,
            AuthenticatedInvocationContext,
            CorrelationContext,
            CredentialBinding,
            VerifiedPrincipal,
        )

        if fingerprint is None:
            from tests.context_helpers import credential_fingerprint

            fingerprint = credential_fingerprint(
                key_id="key-a",
                api_key="AK",
                api_secret="SK",
                api_passphrase="PP",
            )
        return AuthenticatedInvocationContext(
            principal=VerifiedPrincipal(
                "user",
                "tenant",
                "local_host",
                1_800_000_000_000,
                "local_process",
            ),
            account_binding=AccountBinding(
                "account",
                "profile",
                frozenset({"spot"}),
                "sha256:" + "a" * 64,
            ),
            credential_binding=CredentialBinding(
                "binding-a",
                fingerprint,
                host_capabilities,
                evidence or {"accountDetails": "verified"},
                valid_until,
            ),
            execution_grant=None,
            correlation=CorrelationContext("request", "session"),
        )

    def test_static_provider_resolves_only_from_authenticated_binding(self):
        from weex_mcp.secret_provider import StaticMappingSecretProvider

        provider = StaticMappingSecretProvider(
            {
                "binding-a": {
                    "key_id": "key-a",
                    "api_key": "AK",
                    "api_secret": "SK",
                    "api_passphrase": "PP",
                    "fingerprint": "fp_credential",
                    "valid_until": 3_000_000_000_000,
                }
            }
        )
        resolved = provider.resolve(
            invocation_context=self._authenticated_context(),
            required_capabilities=frozenset(
                {"account.spot.get_balance", "accountDetails"}
            ),
        )

        self.assertEqual(resolved.key_id, "key-a")
        self.assertEqual(
            resolved.fingerprint,
            self._authenticated_context().credential_binding.credential_fingerprint,
        )
        self.assertEqual(resolved.valid_until, 3_000_000_000_000)
        self.assertNotIn("SK", repr(resolved.safe_audit_dict()))

    def test_provider_rejects_host_capability_and_denied_evidence(self):
        from weex_mcp.secret_provider import SecretProviderError, StaticMappingSecretProvider

        provider = StaticMappingSecretProvider(
            {
                "binding-a": {
                    "key_id": "key-a",
                    "api_key": "AK",
                    "api_secret": "SK",
                    "api_passphrase": "PP",
                    "fingerprint": "fp_credential",
                    "valid_until": 3_000_000_000_000,
                }
            }
        )
        with self.assertRaises(SecretProviderError) as missing:
            provider.resolve(
                invocation_context=self._authenticated_context(
                    host_capabilities=frozenset()
                ),
                required_capabilities=frozenset(
                    {"account.spot.get_balance", "accountDetails"}
                ),
            )
        self.assertEqual(missing.exception.code, "permission_denied")

        with self.assertRaises(SecretProviderError) as denied:
            provider.resolve(
                invocation_context=self._authenticated_context(
                    evidence={"accountDetails": "denied"}
                ),
                required_capabilities=frozenset(
                    {"account.spot.get_balance", "accountDetails"}
                ),
            )
        self.assertEqual(denied.exception.code, "permission_denied")

    def test_provider_rejects_fingerprint_and_expiry_mismatch(self):
        from weex_mcp.secret_provider import SecretProviderError, StaticMappingSecretProvider

        record = {
            "key_id": "key-a",
            "api_key": "AK",
            "api_secret": "SK_ROTATED",
            "api_passphrase": "PP",
            "valid_until": 3_000_000_000_000,
        }
        provider = StaticMappingSecretProvider({"binding-a": record})
        with self.assertRaises(SecretProviderError) as fingerprint:
            provider.resolve(
                invocation_context=self._authenticated_context(),
                required_capabilities=frozenset(
                    {"account.spot.get_balance", "accountDetails"}
                ),
            )
        self.assertEqual(fingerprint.exception.code, "credential_invalid")

        record["api_secret"] = "SK"
        record["valid_until"] = 5_000_000_000_000
        with self.assertRaises(SecretProviderError) as expiry:
            provider.resolve(
                invocation_context=self._authenticated_context(),
                required_capabilities=frozenset(
                    {"account.spot.get_balance", "accountDetails"}
                ),
            )
        self.assertEqual(expiry.exception.code, "credential_invalid")

    def test_provider_rejects_market_outside_account_binding(self):
        from weex_mcp.secret_provider import SecretProviderError, StaticMappingSecretProvider

        provider = StaticMappingSecretProvider(
            {
                "binding-a": {
                    "key_id": "key-a",
                    "api_key": "AK",
                    "api_secret": "SK",
                    "api_passphrase": "PP",
                    "valid_until": 3_000_000_000_000,
                }
            }
        )
        with self.assertRaises(SecretProviderError) as raised:
            provider.resolve(
                invocation_context=self._authenticated_context(
                    host_capabilities=frozenset({"account.futures.get_balance"})
                ),
                required_capabilities=frozenset(
                    {"account.futures.get_balance", "accountDetails"}
                ),
            )
        self.assertEqual(raised.exception.code, "permission_denied")

    def test_bound_resolution_rejects_lax_provider_output(self):
        from weex_mcp.secret_provider import (
            ResolvedWeexCredential,
            SecretProviderError,
            resolve_bound_credential,
        )

        class LaxProvider:
            def resolve(self, *, invocation_context, required_capabilities):
                return ResolvedWeexCredential(
                    key_id="key",
                    api_key="AK",
                    api_secret="SK",
                    api_passphrase="PP",
                    permissions=required_capabilities,
                    fingerprint="fp_wrong",
                    valid_until=invocation_context.credential_binding.valid_until,
                )

        with self.assertRaises(SecretProviderError) as raised:
            resolve_bound_credential(
                LaxProvider(),
                invocation_context=self._authenticated_context(),
                required_capabilities=frozenset(
                    {"account.spot.get_balance", "accountDetails"}
                ),
            )
        self.assertEqual(raised.exception.code, "credential_invalid")

    def test_plaintext_provider_is_no_longer_a_request_boundary(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.secret_provider import PlaintextSecretProvider, SecretProviderError

        with self.assertRaises(SecretProviderError) as ctx:
            PlaintextSecretProvider().resolve(
                invocation_context=authenticated_context(),
                required_capabilities=frozenset({"accountDetails"}),
            )
        self.assertEqual(ctx.exception.code, "credential_invalid")

    def test_unconfigured_secret_provider_fails_closed(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.secret_provider import SecretProviderError, UnconfiguredSecretProvider

        with self.assertRaises(SecretProviderError) as ctx:
            UnconfiguredSecretProvider().resolve(
                invocation_context=authenticated_context(),
                required_capabilities=frozenset({"accountDetails"}),
            )
        self.assertEqual(ctx.exception.code, "secret_provider_unconfigured")



if __name__ == "__main__":
    unittest.main()
