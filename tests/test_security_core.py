import json
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


class CredentialContextTests(unittest.TestCase):
    def test_plaintext_credential_has_fingerprint_without_exposing_secret(self):
        from weex_mcp.credential_context import CredentialContext

        credential = CredentialContext.from_argument(
            {
                "type": "plaintext",
                "api_key": "AK_INLINE",
                "api_secret": "SK_INLINE",
                "api_passphrase": "PP_INLINE",
            }
        )

        self.assertEqual(credential.kind, "plaintext")
        self.assertRegex(credential.fingerprint, r"^fp_[0-9a-f]{16}$")
        serialized = json.dumps(credential.safe_audit_dict(), sort_keys=True)
        self.assertNotIn("AK_INLINE", serialized)
        self.assertNotIn("SK_INLINE", serialized)
        self.assertNotIn("PP_INLINE", serialized)

    def test_authenticated_context_rejects_invalid_principal_and_request_identity(self):
        from weex_mcp.invocation_context import CorrelationContext, VerifiedPrincipal

        for principal_id, tenant_id in (
            ("", "tenant"),
            ("user", ""),
            ("user", "tenant\n"),
        ):
            with self.subTest(principal_id=principal_id, tenant_id=tenant_id):
                with self.assertRaises(ValueError):
                    VerifiedPrincipal(
                        principal_id,
                        tenant_id,
                        "test",
                        1,
                        "local_process",
                    )
        with self.assertRaises(ValueError):
            CorrelationContext("")

    def test_credential_ref_has_stable_fingerprint_without_exposing_ref(self):
        from weex_mcp.credential_context import CredentialContext

        credential = CredentialContext.from_argument(
            {
                "type": "credential_ref",
                "ref": "credref_super_secret_reference",
                "key_id": "weex_key_123",
                "permissions": ["USER_DATA"],
            }
        )

        self.assertEqual(credential.kind, "credential_ref")
        self.assertEqual(credential.key_id, "weex_key_123")
        self.assertIn("USER_DATA", credential.permissions)
        self.assertRegex(credential.fingerprint, r"^fp_[0-9a-f]{16}$")
        self.assertNotIn("credref_super_secret_reference", credential.safe_audit_dict().values())

    def test_caller_key_id_is_absent_from_tool_response_and_memory_audit(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.audit import MemoryAuditSink
        from weex_mcp.service import build_default_service

        class AccountAdapter:
            def get_balance(self, **kwargs):
                return {"balances": []}

        caller_key_id = "weex_0123456789abcdef0123456789abcdef"
        sink = MemoryAuditSink()
        response = build_default_service(account_adapter=AccountAdapter(), audit_sink=sink).handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "key-id-redaction",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "credential": {
                            "type": "credential_ref",
                            "ref": "credref_key_id_redaction",
                            "key_id": caller_key_id,
                            "permissions": ["USER_DATA"],
                        },
                    },
                },
            },
            context=authenticated_context(tenant_id="tenant", user_id="user", session_id="session"),
        )

        result = response["result"]
        content_payload = json.loads(result["content"][0]["text"])
        self.assertNotIn(caller_key_id, json.dumps(result, sort_keys=True))
        self.assertNotIn(caller_key_id, json.dumps(result["structuredContent"], sort_keys=True))
        self.assertNotIn(caller_key_id, json.dumps(content_payload, sort_keys=True))
        self.assertNotIn(caller_key_id, json.dumps(sink.events, sort_keys=True))

        audits = [result["audit"], result["structuredContent"]["audit"], content_payload["audit"], sink.events[0]]
        fingerprints = {audit["credential_fingerprint"] for audit in audits}
        self.assertEqual(fingerprints, {"fp_credential"})
        for audit in audits:
            self.assertEqual(audit["credential_binding_id"], "credref_a")

    def test_resolved_credential_safe_audit_dict_excludes_raw_key_id(self):
        from weex_mcp.secret_provider import ResolvedWeexCredential

        caller_key_id = "weex_fedcba9876543210fedcba9876543210"
        credential = ResolvedWeexCredential(
            key_id=caller_key_id,
            api_key="api-key",
            api_secret="api-secret",
            api_passphrase="api-passphrase",
            permissions=frozenset({"TRADE"}),
            fingerprint="fp_0123456789abcdef",
        )

        safe_metadata = credential.safe_audit_dict()

        self.assertNotIn(caller_key_id, json.dumps(safe_metadata, sort_keys=True))
        self.assertEqual(safe_metadata["credential_fingerprint"], "fp_0123456789abcdef")
        self.assertEqual(safe_metadata["permissions"], ["TRADE"])

    def test_missing_credential_raises_structured_error(self):
        from weex_mcp.credential_context import CredentialContext, CredentialError

        with self.assertRaises(CredentialError) as ctx:
            CredentialContext.from_argument(None)

        self.assertEqual(ctx.exception.code, "credential_missing")

    def test_rejects_secret_material_in_query_string(self):
        from weex_mcp.credential_context import CredentialError, reject_secret_in_query

        with self.assertRaises(CredentialError) as ctx:
            reject_secret_in_query({"api_key": "AK", "symbol": "BTCUSDT"})

        self.assertEqual(ctx.exception.code, "credential_in_query")

    def test_rejects_token_and_key_query_names(self):
        from weex_mcp.credential_context import CredentialError, reject_secret_in_query

        for key in ("token", "key"):
            with self.subTest(key=key):
                with self.assertRaises(CredentialError) as ctx:
                    reject_secret_in_query({key: "secret"})
                self.assertEqual(ctx.exception.code, "credential_in_query")

    def test_redaction_removes_nested_secret_values(self):
        from weex_mcp.audit import redact_secrets

        payload = {
            "api_key": "AK",
            "nested": {
                "secret": "SK",
                "passphrase": "PP",
                "signature": "SIG",
                "ciphertext": "CIPHERTEXT",
                "safe": "visible",
            },
        }

        redacted = redact_secrets(payload)
        serialized = json.dumps(redacted, sort_keys=True)

        self.assertIn("visible", serialized)
        for forbidden in ["AK", "SK", "PP", "SIG", "CIPHERTEXT"]:
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(redacted["api_key"], "[REDACTED]")

    def test_redaction_covers_oauth_sensitive_fields_in_snake_and_camel_case(self):
        from weex_mcp.audit import redact_secrets

        payload = redact_secrets(
            {
                "access_token": "ACCESS_SNAKE",
                "accessToken": "ACCESS_CAMEL",
                "refresh_token": "REFRESH_SNAKE",
                "refreshToken": "REFRESH_CAMEL",
                "code_verifier": "VERIFIER_SNAKE",
                "codeVerifier": "VERIFIER_CAMEL",
                "authorization_code": "CODE_SNAKE",
                "authorizationCode": "CODE_CAMEL",
            }
        )

        self.assertTrue(all(value == "[REDACTED]" for value in payload.values()))

    def test_file_audit_sink_appends_jsonl_without_exposing_secrets(self):
        from weex_mcp.audit import FileAuditSink

        with tempfile.TemporaryDirectory() as directory:
            audit_path = Path(directory) / "nested" / "audit.log"
            sink = FileAuditSink(audit_path)

            sink.record(
                {
                    "tool_name": "trade_preview_order",
                    "module": "trade",
                    "api_key": "AK_FILE",
                    "api_secret": "SK_FILE",
                    "api_passphrase": "PP_FILE",
                    "success": True,
                }
            )

            lines = audit_path.read_text(encoding="utf-8").splitlines()

        self.assertEqual(len(lines), 1)
        payload = json.loads(lines[0])
        self.assertEqual(payload["tool_name"], "trade_preview_order")
        self.assertEqual(payload["module"], "trade")
        self.assertEqual(payload["success"], True)
        serialized = json.dumps(payload, sort_keys=True)
        for forbidden in ("AK_FILE", "SK_FILE", "PP_FILE"):
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(payload["api_key"], "[REDACTED]")

    def test_redaction_removes_secret_assignments_embedded_in_strings(self):
        from weex_mcp.audit import redact_secrets

        payload = redact_secrets(
            {
                "message": "provider failed for api_secret=TOPSECRET and api-key: AKVALUE",
                "url": "https://example.invalid/path?signature=SIGVALUE&symbol=BTCUSDT",
            }
        )
        serialized = json.dumps(payload, sort_keys=True)

        for forbidden in ("TOPSECRET", "AKVALUE", "SIGVALUE"):
            self.assertNotIn(forbidden, serialized)
        self.assertIn("BTCUSDT", serialized)

    def test_account_and_trade_provider_errors_never_echo_provider_message(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.adapters.trade_rest import WeexTradeRestAdapter
        from weex_mcp.secret_provider import SecretProviderError
        from weex_mcp.service import build_default_service

        class LeakingProvider:
            def resolve(self, **kwargs):
                raise SecretProviderError("provider_failed", "provider failed for api_secret=TOPSECRET")

        context = authenticated_context(tenant_id="tenant", user_id="user", session_id="session")
        credential = {"type": "credential_ref", "key_id": "key", "ref": "ref"}
        account_response = build_default_service(
            account_adapter=WeexAccountRestAdapter(secret_provider=LeakingProvider())
        ).handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "account-secret",
                "method": "tools/call",
                "params": {
                    "name": "account_get_balance",
                    "arguments": {"market": "spot", "trading_mode": "live", "credential": credential},
                },
            },
            context=context,
        )
        trade_response = build_default_service(
            trade_enabled=True,
            trade_adapter=WeexTradeRestAdapter(secret_provider=LeakingProvider()),
        ).handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "trade-secret",
                "method": "tools/call",
                "params": {
                    "name": "trade_preview_order",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "symbol": "BTCUSDT",
                        "side": "BUY",
                        "order_type": "MARKET",
                        "quantity": "1",
                        "client_order_id": "security-preview-1",
                        "credential": credential,
                    },
                },
            },
            context=context,
        )

        for response in (account_response, trade_response):
            serialized = json.dumps(response, sort_keys=True)
            self.assertNotIn("TOPSECRET", serialized)
            self.assertNotIn("api_secret", serialized)
            self.assertEqual(response["result"]["error"]["code"], "provider_failed")

    def test_concurrent_bound_account_requests_do_not_cross_credentials(self):
        from tests.context_helpers import authenticated_context, credential_fingerprint

        from weex_mcp.adapters.account import WeexAccountRestAdapter
        from weex_mcp.audit import MemoryAuditSink
        from weex_mcp.secret_provider import StaticMappingSecretProvider
        from weex_mcp.service import build_default_service

        barrier = threading.Barrier(2)
        captured_keys = []
        labels = {"AK_CONCURRENT_ONE": "ACCOUNT_ONE", "AK_CONCURRENT_TWO": "ACCOUNT_TWO"}

        def transport(prepared, timeout):
            api_key = prepared["headers"]["ACCESS-KEY"]
            captured_keys.append(api_key)
            barrier.wait(timeout=2)
            return json.dumps({"balances": [{"asset": labels[api_key], "free": "1", "locked": "0"}]}).encode()

        audit = MemoryAuditSink()
        fingerprints = {
            "binding-one": credential_fingerprint(
                key_id="key-one",
                api_key="AK_CONCURRENT_ONE",
                api_secret="SK_CONCURRENT_ONE",
                api_passphrase="PP_CONCURRENT_ONE",
            ),
            "binding-two": credential_fingerprint(
                key_id="key-two",
                api_key="AK_CONCURRENT_TWO",
                api_secret="SK_CONCURRENT_TWO",
                api_passphrase="PP_CONCURRENT_TWO",
            ),
        }
        records = {
            "binding-one": {
                "key_id": "key-one",
                "api_key": "AK_CONCURRENT_ONE",
                "api_secret": "SK_CONCURRENT_ONE",
                "api_passphrase": "PP_CONCURRENT_ONE",
                "valid_until": 3_000_000_000_000,
            },
            "binding-two": {
                "key_id": "key-two",
                "api_key": "AK_CONCURRENT_TWO",
                "api_secret": "SK_CONCURRENT_TWO",
                "api_passphrase": "PP_CONCURRENT_TWO",
                "valid_until": 3_000_000_000_000,
            },
        }
        service = build_default_service(
            account_adapter=WeexAccountRestAdapter(
                secret_provider=StaticMappingSecretProvider(records),
                transport=transport,
                time_func=lambda: 1234.567,
            ),
            audit_sink=audit,
        )

        def call(binding_id, fingerprint, api_key):
            response = service.handle_jsonrpc(
                {
                    "jsonrpc": "2.0",
                    "id": api_key[-3:],
                    "method": "tools/call",
                    "params": {
                        "name": "account_get_balance",
                        "arguments": {
                            "market": "spot",
                            "trading_mode": "live",
                            "credential": {
                                "type": "credential_ref",
                                "key_id": "caller-ignored",
                                "ref": "caller-ignored",
                            },
                        },
                    },
                },
                context=authenticated_context(
                    binding_id=binding_id,
                    credential_fingerprint=fingerprint,
                ),
            )["result"]
            return response["data"]["balances"][0]["asset"], response

        bindings = (
            ("binding-one", fingerprints["binding-one"], "AK_CONCURRENT_ONE"),
            ("binding-two", fingerprints["binding-two"], "AK_CONCURRENT_TWO"),
        )
        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(call, *binding) for binding in bindings]
            results = [future.result(timeout=3) for future in futures]

        self.assertEqual([label for label, _response in results], ["ACCOUNT_ONE", "ACCOUNT_TWO"])
        self.assertCountEqual(captured_keys, [binding[2] for binding in bindings])
        serialized = json.dumps([response for _label, response in results] + audit.events, sort_keys=True)
        for record in records.values():
            for field in ("api_key", "api_secret", "api_passphrase"):
                self.assertNotIn(record[field], serialized)
        self.assertEqual(len({event["credential_fingerprint"] for event in audit.events}), 2)

    def test_rest_business_error_safe_details_redacts_upstream_message(self):
        from weex_mcp.adapters.rest_errors import WeexRestBusinessError

        details = WeexRestBusinessError(
            code="bad_key",
            message="rejected api_secret=TOPSECRET",
        ).safe_details()

        self.assertNotIn("TOPSECRET", json.dumps(details, sort_keys=True))
if __name__ == "__main__":
    unittest.main()
