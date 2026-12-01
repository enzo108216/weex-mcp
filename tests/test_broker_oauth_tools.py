from __future__ import annotations

import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter
from weex_mcp.tools.broker_oauth import BrokerOAuthWorkflow

_STATE = "broker-state-opaque-fixture-123456"
_VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
_CODE = "broker-callback-fixture-123456"
_CLIENT_SECRET = "broker-client-secret-fixture"
_KEY = "broker-api-key-fixture"
_SECRET = "broker-api-secret-fixture"
_PASSPHRASE = "broker-api-passphrase-fixture"
_TOKEN = "broker-token-fixture"
_START = {"client_id": "broker-client", "redirect_uri": "https://broker.example/return"}
_EXCHANGE = {**_START, "client_secret": _CLIENT_SECRET, "code": _CODE, "code_verifier": _VERIFIER}
_SECURITY = {"state": _STATE, "code_verifier": _VERIFIER, "code_challenge": _CHALLENGE}


class BrokerOAuthWorkflowTests(unittest.TestCase):
    def setUp(self) -> None:
        self.requests: list[dict[str, object]] = []
        self.fail_create = False
        self.adapter = WeexBrokerOAuthAdapter(
            state_func=lambda: _STATE, verifier_func=lambda: _VERIFIER,
            transport=self.transport,
        )

    def transport(self, request: dict[str, object], _timeout: float) -> bytes:
        self.requests.append(request)
        if str(request["url"]).endswith("/token"):
            return json.dumps({"code": "00000", "data": {"accessToken": _TOKEN}}).encode()
        if self.fail_create:
            raise TimeoutError(_CLIENT_SECRET)
        return json.dumps({
            "code": "00000", "data": {"apiKey": _KEY, "secret": _SECRET, "passphrase": _PASSPHRASE},
        }).encode()

    def assert_no_secrets(self, response: object) -> None:
        encoded = json.dumps(response)
        for secret in (_VERIFIER, _CODE, _CLIENT_SECRET, _KEY, _SECRET, _PASSPHRASE, _TOKEN):
            self.assertNotIn(secret, encoded)

    def test_start_returns_exact_stateless_authorization_data(self) -> None:
        result = BrokerOAuthWorkflow(adapter=self.adapter).start(dict(_START))
        self.assertEqual(set(result), {"ok", "data"})
        self.assertTrue(result["ok"])
        url = result["data"]["authorization_url"]
        self.assertEqual(result["data"], {
            **_START,
            "authorization_url": url,
            "oauth_security": {**_SECURITY, "code_challenge_method": "S256"},
        })
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["state"], [_STATE])
        self.assertEqual(query["codeChallengeMethod"], ["S256"])
        self.assertEqual(query["redirectUri"], [_START["redirect_uri"]])
        self.assertEqual(self.requests, [])

    def test_start_accepts_exact_caller_pkce_for_the_current_request(self) -> None:
        workflow = BrokerOAuthWorkflow(adapter=self.adapter)
        supplied_security = {**_SECURITY, "state": "alternative-broker-state-fixture"}
        request = {**_START, "client_id": "another-broker", "oauth_security": supplied_security}
        result = workflow.start(request)
        self.assertEqual(result["data"]["client_id"], "another-broker")
        self.assertEqual(result["data"]["oauth_security"], {**supplied_security, "code_challenge_method": "S256"})
        self.assertEqual(workflow.start(dict(_START))["data"]["oauth_security"]["state"], _STATE)
        self.assertEqual(self.requests, [])

    def test_mismatched_pkce_is_a_caller_error_without_secret_echo(self) -> None:
        security = {**_SECURITY, "code_challenge": "a" * 43}
        result = BrokerOAuthWorkflow(adapter=self.adapter).start(dict(_START, oauth_security=security))
        self.assertEqual(result["error"]["code"], "invalid_arguments")
        self.assert_no_secrets(result)
        self.assertEqual(self.requests, [])

    def test_invalid_arguments_do_not_reach_the_adapter(self) -> None:
        adapter = Mock()
        workflow = BrokerOAuthWorkflow(adapter=adapter)
        for invalid in (None, {"state": _STATE}, {**_SECURITY, "extra": _CLIENT_SECRET}, {**_SECURITY, "state": 1}):
            with self.subTest(security=invalid):
                result = workflow.start(dict(_START, oauth_security=invalid))
                self.assertFalse(result["ok"])
                self.assert_no_secrets(result)
        self.assertFalse(workflow.start(dict(_START, client_secret=_CLIENT_SECRET))["ok"])
        self.assertFalse(workflow.exchange(dict(_EXCHANGE, code_verifier=10))["ok"])
        adapter.generate_authorization_url.assert_not_called()
        adapter.exchange_code_for_api_key.assert_not_called()

    def test_exchange_without_local_flow_returns_exact_plaintext_credential(self) -> None:
        result = BrokerOAuthWorkflow(adapter=self.adapter).exchange(dict(_EXCHANGE))
        self.assertEqual(result, {"ok": True, "data": {"credential": {
            "type": "plaintext", "api_key": _KEY, "api_secret": _SECRET, "api_passphrase": _PASSPHRASE,
        }}})
        self.assertEqual([urlsplit(str(item["url"])).path for item in self.requests], [
            "/v1/oauth/token", "/v1/oauth/resource/create-api",
        ])

    def test_incomplete_or_extra_adapter_fields_do_not_expand_success_shape(self) -> None:
        adapter = Mock()
        workflow = BrokerOAuthWorkflow(adapter=adapter)
        adapter.generate_authorization_url.return_value = {
            **_START, "authorization_url": "https://broker.example/authorize", "oauth_security": _SECURITY,
        }
        self.assertFalse(workflow.start(dict(_START))["ok"])
        adapter.exchange_code_for_api_key.return_value = {"api_key": _KEY, "api_secret": _SECRET}
        incomplete = workflow.exchange(dict(_EXCHANGE))
        self.assertEqual(incomplete["error"]["code"], "api_key_creation_result_unknown")
        self.assert_no_secrets(incomplete)
        adapter.exchange_code_for_api_key.return_value = {
            "api_key": _KEY, "api_secret": _SECRET, "api_passphrase": _PASSPHRASE, "access_token": _TOKEN,
        }
        credential = workflow.exchange(dict(_EXCHANGE))["data"]["credential"]
        self.assertEqual(set(credential), {"type", "api_key", "api_secret", "api_passphrase"})

    def test_unknown_create_is_not_retried_and_keeps_secret_out_of_error(self) -> None:
        self.fail_create = True
        response = BrokerOAuthWorkflow(adapter=self.adapter).exchange(dict(_EXCHANGE))
        self.assertEqual(response["error"]["code"], "api_key_creation_result_unknown")
        self.assertEqual(len(self.requests), 2)
        self.assert_no_secrets(response)

    def test_adapter_exception_codes_and_messages_are_not_reflected(self) -> None:
        adapter = Mock()
        adapter.generate_authorization_url.side_effect = ValueError(_CLIENT_SECRET)
        adapter.exchange_code_for_api_key.side_effect = BrokerOAuthError(
            _SECRET, _CLIENT_SECRET, stage=_PASSPHRASE, upstream_code=_TOKEN,
        )
        workflow = BrokerOAuthWorkflow(adapter=adapter)
        started = workflow.start(dict(_START))
        exchanged = workflow.exchange(dict(_EXCHANGE))
        self.assertFalse(started["ok"])
        self.assertEqual(exchanged["error"]["code"], "api_key_creation_result_unknown")
        self.assert_no_secrets([started, exchanged])


if __name__ == "__main__":
    unittest.main()
