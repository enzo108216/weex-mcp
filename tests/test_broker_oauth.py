import base64
import hashlib
import hmac
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

RFC7636_VERIFIER = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
RFC7636_CHALLENGE = "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"
VALID_STATE = "merchantState_20261124.ABC"


class RedirectingBrokerHandler(BaseHTTPRequestHandler):
    mode = "token"
    captured_requests = []

    def log_message(self, format, *args):
        return

    def _send_json(self, payload):
        body = json.dumps(payload).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _redirect(self):
        self.send_response(302)
        self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/capture")
        self.end_headers()

    def do_POST(self):
        if self.path == "/v1/oauth/token":
            if self.mode == "token":
                self._redirect()
            else:
                self._send_json({"code": "00000", "data": {"accessToken": "ACCESS_TOKEN"}})
            return
        if self.path == "/v1/oauth/resource/create-api":
            if self.mode == "create":
                self._redirect()
            else:
                self._send_json(
                    {
                        "code": "00000",
                        "data": {"apiKey": "AK", "secret": "SK", "passphrase": "PP"},
                    }
                )
            return
        self.send_error(404)

    def do_GET(self):
        if self.path != "/capture":
            self.send_error(404)
            return
        type(self).captured_requests.append(dict(self.headers.items()))
        if self.mode == "token":
            self._send_json({"code": "00000", "data": {"accessToken": "REDIRECTED_TOKEN"}})
        else:
            self._send_json(
                {
                    "code": "00000",
                    "data": {"apiKey": "REDIRECTED_AK", "secret": "REDIRECTED_SK", "passphrase": "REDIRECTED_PP"},
                }
            )


class BrokerOAuthAdapterTests(unittest.TestCase):
    def _run_redirect_case(self, mode):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        RedirectingBrokerHandler.mode = mode
        RedirectingBrokerHandler.captured_requests = []
        server = ThreadingHTTPServer(("127.0.0.1", 0), RedirectingBrokerHandler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            adapter = WeexBrokerOAuthAdapter(gateway_base_url=f"http://127.0.0.1:{server.server_port}")
            with self.assertRaises(BrokerOAuthError) as ctx:
                adapter.exchange_code_for_api_key(
                    client_id="client",
                    client_secret="secret",
                    redirect_uri="https://merchant.example.com/callback",
                    code="code",
                    code_verifier=RFC7636_VERIFIER,
                )
            return ctx.exception
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2)

    def test_token_redirect_is_not_followed(self):
        error = self._run_redirect_case("token")

        self.assertEqual(error.code, "token_exchange_failed")
        self.assertEqual(RedirectingBrokerHandler.captured_requests, [])

    def test_create_api_redirect_is_not_followed(self):
        error = self._run_redirect_case("create")

        self.assertEqual(error.code, "api_key_creation_result_unknown")
        self.assertEqual(RedirectingBrokerHandler.captured_requests, [])

    def test_generate_authorization_url_uses_supplied_rfc7636_values(self):
        from weex_mcp.adapters.broker_oauth import WeexBrokerOAuthAdapter

        adapter = WeexBrokerOAuthAdapter()
        result = adapter.generate_authorization_url(
            client_id="weex_merchant_123456",
            redirect_uri="https://merchant.example.com/oauth/weex/callback",
            oauth_security={
                "state": VALID_STATE,
                "code_verifier": RFC7636_VERIFIER,
                "code_challenge": RFC7636_CHALLENGE,
            },
        )

        parsed = urlsplit(result["authorization_url"])
        query = parse_qs(parsed.query)
        self.assertEqual(f"{parsed.scheme}://{parsed.netloc}{parsed.path}", "https://www.weex.com/oauth")
        self.assertEqual(
            query,
            {
                "clientId": ["weex_merchant_123456"],
                "responseType": ["code"],
                "scope": ["create:apikey"],
                "redirectUri": ["https://merchant.example.com/oauth/weex/callback"],
                "state": [VALID_STATE],
                "codeChallenge": [RFC7636_CHALLENGE],
                "codeChallengeMethod": ["S256"],
            },
        )
        self.assertEqual(
            result["oauth_security"],
            {
                "state": VALID_STATE,
                "code_verifier": RFC7636_VERIFIER,
                "code_challenge": RFC7636_CHALLENGE,
                "code_challenge_method": "S256",
            },
        )

    def test_generate_authorization_url_creates_complete_security_group_when_omitted(self):
        from weex_mcp.adapters.broker_oauth import WeexBrokerOAuthAdapter

        adapter = WeexBrokerOAuthAdapter(
            state_func=lambda: "s" * 22,
            verifier_func=lambda: RFC7636_VERIFIER,
        )

        result = adapter.generate_authorization_url(
            client_id="client",
            redirect_uri="https://merchant.example.com/callback",
            oauth_security=None,
        )

        self.assertEqual(result["oauth_security"]["state"], "s" * 22)
        self.assertEqual(result["oauth_security"]["code_verifier"], RFC7636_VERIFIER)
        self.assertEqual(result["oauth_security"]["code_challenge"], RFC7636_CHALLENGE)

    def test_generate_authorization_url_rejects_mismatched_pkce(self):
        from weex_mcp.adapters.broker_oauth import WeexBrokerOAuthAdapter

        adapter = WeexBrokerOAuthAdapter()

        with self.assertRaisesRegex(ValueError, "code_challenge"):
            adapter.generate_authorization_url(
                client_id="client",
                redirect_uri="https://merchant.example.com/callback",
                oauth_security={
                    "state": VALID_STATE,
                    "code_verifier": RFC7636_VERIFIER,
                    "code_challenge": "x" * 43,
                },
            )

    def test_exchange_code_signs_exact_token_body_then_creates_api_key(self):
        from weex_mcp.adapters.broker_oauth import WeexBrokerOAuthAdapter

        prepared_requests = []
        responses = [
            {
                "code": "00000",
                "msg": "success",
                "data": {
                    "accessToken": "ACCESS_TOKEN",
                    "refreshToken": "REFRESH_TOKEN",
                    "tokenType": "Bearer",
                    "expiresIn": 3600,
                },
            },
            {
                "code": "00000",
                "msg": "success",
                "data": {"apiKey": "AK_VALUE", "secret": "SK_VALUE", "passphrase": "PP_VALUE"},
            },
        ]

        def transport(prepared, timeout):
            prepared_requests.append(prepared)
            return json.dumps(responses[len(prepared_requests) - 1]).encode()

        adapter = WeexBrokerOAuthAdapter(
            transport=transport,
            time_func=lambda: 1_710_000_000.0,
            nonce_func=lambda: "abc123xyz",
        )

        result = adapter.exchange_code_for_api_key(
            client_id="weex123456",
            client_secret="CLIENT_SECRET",
            redirect_uri="https://client.example.com/callback",
            code="code123",
            code_verifier="verifier1234567890123456789012345678901234abc",
        )

        self.assertEqual(
            result,
            {"api_key": "AK_VALUE", "api_secret": "SK_VALUE", "api_passphrase": "PP_VALUE"},
        )
        self.assertEqual(len(prepared_requests), 2)
        token_request = prepared_requests[0]
        expected_body = (
            '{"grantType":"authorization_code","code":"code123",'
            '"redirectUri":"https://client.example.com/callback",'
            '"codeVerifier":"verifier1234567890123456789012345678901234abc"}'
        )
        expected_message = f"1710000000000abc123xyzPOST/v1/oauth/token{expected_body}"
        expected_sign = base64.b64encode(
            hmac.new(b"CLIENT_SECRET", expected_message.encode(), hashlib.sha256).digest()
        ).decode()
        self.assertEqual(token_request["url"], "https://gateway.weex.com/v1/oauth/token")
        self.assertEqual(token_request["method"], "POST")
        self.assertEqual(token_request["data"], expected_body.encode())
        self.assertEqual(token_request["headers"]["Client-Id"], "weex123456")
        self.assertEqual(token_request["headers"]["Timestamp"], "1710000000000")
        self.assertEqual(token_request["headers"]["Nonce"], "abc123xyz")
        self.assertEqual(token_request["headers"]["Sign"], expected_sign)

        create_request = prepared_requests[1]
        self.assertEqual(create_request["url"], "https://gateway.weex.com/v1/oauth/resource/create-api")
        self.assertEqual(create_request["method"], "POST")
        self.assertIsNone(create_request["data"])
        self.assertEqual(create_request["headers"]["Authorization"], "Bearer ACCESS_TOKEN")

    def test_token_failure_does_not_call_create_api(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            return b'{"code":"80003","msg":"client auth failed"}'

        adapter = WeexBrokerOAuthAdapter(transport=transport)
        with self.assertRaises(BrokerOAuthError) as ctx:
            adapter.exchange_code_for_api_key(
                client_id="client",
                client_secret="secret",
                redirect_uri="https://merchant.example.com/callback",
                code="code",
                code_verifier=RFC7636_VERIFIER,
            )

        self.assertEqual(ctx.exception.code, "token_exchange_failed")
        self.assertEqual(ctx.exception.safe_details(), {"stage": "token_exchange", "upstream_code": "80003"})
        self.assertEqual(len(calls), 1)

    def test_token_integer_zero_is_rejected_before_key_creation(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        for token_payload in (
            b'{"code":0,"data":{"accessToken":"FIXTURE_TOKEN"}}',
            b'{"code":"00000","data":{"code":0,"accessToken":"FIXTURE_TOKEN"}}',
        ):
            with self.subTest(token_payload=token_payload):
                calls = []

                def transport(prepared, _timeout, *, recorded=calls, token_response=token_payload):
                    recorded.append(prepared)
                    if len(recorded) == 1:
                        return token_response
                    return b'{"code":"00000","data":{"apiKey":"AK","secret":"SK","passphrase":"PP"}}'

                with self.assertRaises(BrokerOAuthError) as ctx:
                    WeexBrokerOAuthAdapter(transport=transport).exchange_code_for_api_key(
                        client_id="client",
                        client_secret="secret",
                        redirect_uri="https://merchant.example.com/callback",
                        code="code",
                        code_verifier=RFC7636_VERIFIER,
                    )

                self.assertEqual(ctx.exception.code, "token_exchange_failed")
                self.assertEqual(ctx.exception.safe_details(), {"stage": "token_exchange", "upstream_code": "upstream_error"})
                self.assertEqual(len(calls), 1)

    def test_already_bound_maps_81001(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        responses = [
            b'{"code":"00000","data":{"accessToken":"ACCESS_TOKEN"}}',
            b'{"code":"81001","msg":"API Key already bound"}',
        ]
        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            return responses[len(calls) - 1]

        adapter = WeexBrokerOAuthAdapter(transport=transport)
        with self.assertRaises(BrokerOAuthError) as ctx:
            adapter.exchange_code_for_api_key(
                client_id="client",
                client_secret="secret",
                redirect_uri="https://merchant.example.com/callback",
                code="code",
                code_verifier=RFC7636_VERIFIER,
            )

        self.assertEqual(ctx.exception.code, "api_key_already_bound")
        self.assertEqual(ctx.exception.safe_details()["upstream_code"], "81001")

    def test_create_api_timeout_reports_unknown_result_without_retry(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            if len(calls) == 1:
                return b'{"code":"00000","data":{"accessToken":"ACCESS_TOKEN"}}'
            raise TimeoutError("secret-bearing timeout detail")

        adapter = WeexBrokerOAuthAdapter(transport=transport)
        with self.assertRaises(BrokerOAuthError) as ctx:
            adapter.exchange_code_for_api_key(
                client_id="client",
                client_secret="secret",
                redirect_uri="https://merchant.example.com/callback",
                code="code",
                code_verifier=RFC7636_VERIFIER,
            )

        self.assertEqual(ctx.exception.code, "api_key_creation_result_unknown")
        self.assertEqual(len(calls), 2)

    def test_create_api_accepts_nested_integer_zero_for_explicit_success(self):
        from weex_mcp.adapters.broker_oauth import WeexBrokerOAuthAdapter

        calls = []
        responses = (
            b'{"code":"00000","data":{"accessToken":"FIXTURE_TOKEN"}}',
            b'{"code":"00000","data":{"code":0,"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
        )

        def transport(prepared, _timeout):
            calls.append(prepared)
            return responses[len(calls) - 1]

        result = WeexBrokerOAuthAdapter(transport=transport).exchange_code_for_api_key(
            client_id="client",
            client_secret="secret",
            redirect_uri="https://merchant.example.com/callback",
            code="code",
            code_verifier=RFC7636_VERIFIER,
        )

        self.assertEqual(result, {"api_key": "AK", "api_secret": "SK", "api_passphrase": "PP"})
        self.assertEqual(len(calls), 2)

    def test_create_api_ambiguous_status_does_not_claim_success_or_rejection(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        for create_payload in (
            b'{"code":0,"data":{"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
            b'{"code":"0","data":{"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
            b'{"code":null,"data":{"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
            b'{"code":"00000","success":false,"msg":"FIXTURE_TOKEN"}',
            b'{"code":"00000","data":{"success":false,"msg":"FIXTURE_TOKEN"}}',
            b'{"code":"00000","data":{"code":false,"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
            b'{"code":"81001","data":{"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
            b'{"code":"81001","success":true}',
            b'{"code":"81001","data":{"code":0}}',
            b'{"code":"81001","data":{"code":"0"}}',
            b'{"code":"81001","data":{"code":"00000"}}',
            b'{"code":"00000","data":{"code":0,"apiKey":"AK","secret":"SK","passphrase":" "}}',
        ):
            with self.subTest(create_payload=create_payload):
                calls = []

                def transport(prepared, _timeout, *, recorded=calls, create_response=create_payload):
                    recorded.append(prepared)
                    if len(recorded) == 1:
                        return b'{"code":"00000","data":{"accessToken":"FIXTURE_TOKEN"}}'
                    return create_response

                with self.assertRaises(BrokerOAuthError) as ctx:
                    WeexBrokerOAuthAdapter(transport=transport).exchange_code_for_api_key(
                        client_id="client",
                        client_secret="secret",
                        redirect_uri="https://merchant.example.com/callback",
                        code="code",
                        code_verifier=RFC7636_VERIFIER,
                    )

                self.assertEqual(ctx.exception.code, "api_key_creation_result_unknown")
                self.assertEqual(ctx.exception.safe_details(), {"stage": "api_key_creation"})
                self.assertNotIn("FIXTURE_TOKEN", str(ctx.exception))
                self.assertEqual(len(calls), 2)

    def test_create_api_http_errors_require_a_noncontradictory_receipt(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        cases = (
            (403, b'{"code":0,"data":{"code":"81001"}}', "api_key_creation_result_unknown", None),
            (403, b'{"code":"00000","data":{"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
             "api_key_creation_result_unknown", None),
            (403, b'{"code":"81001"}', "api_key_already_bound", "81001"),
            (403, b'{"code":"81001","data":{"code":0}}', "api_key_creation_result_unknown", None),
            (403, b'{"code":"81001","data":{"code":"0"}}', "api_key_creation_result_unknown", None),
            (403, b'{"code":"81001","data":{"code":"00000"}}', "api_key_creation_result_unknown", None),
            (403, b'{"code":"81001","data":{"code":false}}', "api_key_already_bound", "81001"),
            (403, b'{"code":"81001","data":{"code":0.0}}', "api_key_already_bound", "81001"),
            (403, b'{"code":"81001","data":{"code":" 0 "}}', "api_key_already_bound", "81001"),
            (403, b'{"code":"81001","data":{"code":"OK"}}', "api_key_already_bound", "81001"),
            (403, b'{"code":"81000"}', "api_key_creation_failed", "81000"),
            (408, b'{"code":0,"data":{"code":"81001"}}', "api_key_creation_result_unknown", None),
            (429, b"", "api_key_creation_result_unknown", None),
            (429, b"Too Many Requests", "api_key_creation_result_unknown", None),
            (429, b'{"code":"81001"}', "api_key_creation_result_unknown", "81001"),
        )
        for status, body, expected, upstream_code in cases:
            with self.subTest(status=status, expected=expected):
                http_error = HTTPError(
                    "https://gateway.weex.com/v1/oauth/resource/create-api",
                    status,
                    "Fixture error",
                    hdrs=None,
                    fp=io.BytesIO(body),
                )
                side_effects = [
                    io.BytesIO(b'{"code":"00000","data":{"accessToken":"FIXTURE_TOKEN"}}'),
                    http_error,
                ]
                with patch("weex_mcp.adapters.broker_oauth._open_no_redirect", side_effect=side_effects) as mocked_urlopen:
                    with self.assertRaises(BrokerOAuthError) as ctx:
                        WeexBrokerOAuthAdapter().exchange_code_for_api_key(
                            client_id="client",
                            client_secret="secret",
                            redirect_uri="https://merchant.example.com/callback",
                            code="code",
                            code_verifier=RFC7636_VERIFIER,
                        )

                self.assertEqual(ctx.exception.code, expected)
                self.assertEqual(ctx.exception.stage, "api_key_creation")
                if upstream_code is not None:
                    self.assertEqual(ctx.exception.safe_details()["upstream_code"], upstream_code)
                self.assertEqual(mocked_urlopen.call_count, 2)
                self.assertTrue(http_error.fp.closed)

    def test_non_2xx_token_response_never_enters_success_path(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        body = b'{"code":"00000","data":{"accessToken":"MUST_NOT_BE_USED"}}'
        for status in (400, 429):
            with self.subTest(status=status):
                http_error = HTTPError(
                    "https://gateway.weex.com/v1/oauth/token",
                    status,
                    "Fixture error",
                    hdrs=None,
                    fp=io.BytesIO(body),
                )
                adapter = WeexBrokerOAuthAdapter()

                with patch("weex_mcp.adapters.broker_oauth._open_no_redirect", side_effect=http_error) as mocked_urlopen:
                    with self.assertRaises(BrokerOAuthError) as ctx:
                        adapter.exchange_code_for_api_key(
                            client_id="client",
                            client_secret="secret",
                            redirect_uri="https://merchant.example.com/callback",
                            code="code",
                            code_verifier=RFC7636_VERIFIER,
                        )

                self.assertEqual(ctx.exception.code, "token_exchange_failed")
                self.assertEqual(ctx.exception.stage, "token_exchange")
                self.assertEqual(mocked_urlopen.call_count, 1)
                self.assertTrue(http_error.fp.closed)

    def test_missing_access_token_stops_before_create_api(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            return b'{"code":"00000","data":{}}'

        with self.assertRaises(BrokerOAuthError) as ctx:
            WeexBrokerOAuthAdapter(transport=transport).exchange_code_for_api_key(
                client_id="client",
                client_secret="secret",
                redirect_uri="https://merchant.example.com/callback",
                code="code",
                code_verifier=RFC7636_VERIFIER,
            )

        self.assertEqual(ctx.exception.code, "token_exchange_failed")
        self.assertEqual(len(calls), 1)

    def test_token_response_requires_explicit_success_code(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            return b'{"data":{"accessToken":"MUST_NOT_BE_USED"}}'

        with self.assertRaises(BrokerOAuthError) as ctx:
            WeexBrokerOAuthAdapter(transport=transport).exchange_code_for_api_key(
                client_id="client",
                client_secret="secret",
                redirect_uri="https://merchant.example.com/callback",
                code="code",
                code_verifier=RFC7636_VERIFIER,
            )

        self.assertEqual(ctx.exception.code, "token_exchange_failed")
        self.assertEqual(len(calls), 1)

    def test_incomplete_api_key_success_response_reports_unknown(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        responses = [
            b'{"code":"00000","data":{"accessToken":"ACCESS_TOKEN"}}',
            b'{"code":"00000","data":{"apiKey":"AK_ONLY"}}',
        ]
        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            return responses[len(calls) - 1]

        with self.assertRaises(BrokerOAuthError) as ctx:
            WeexBrokerOAuthAdapter(transport=transport).exchange_code_for_api_key(
                client_id="client",
                client_secret="secret",
                redirect_uri="https://merchant.example.com/callback",
                code="code",
                code_verifier=RFC7636_VERIFIER,
            )

        self.assertEqual(ctx.exception.code, "api_key_creation_result_unknown")

    def test_create_api_response_requires_explicit_success_code(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        responses = [
            b'{"code":"00000","data":{"accessToken":"ACCESS_TOKEN"}}',
            b'{"data":{"apiKey":"AK","secret":"SK","passphrase":"PP"}}',
        ]
        calls = []

        def transport(prepared, timeout):
            calls.append(prepared)
            return responses[len(calls) - 1]

        with self.assertRaises(BrokerOAuthError) as ctx:
            WeexBrokerOAuthAdapter(transport=transport).exchange_code_for_api_key(
                client_id="client",
                client_secret="secret",
                redirect_uri="https://merchant.example.com/callback",
                code="code",
                code_verifier=RFC7636_VERIFIER,
            )

        self.assertEqual(ctx.exception.code, "api_key_creation_result_unknown")
        self.assertEqual(len(calls), 2)

    def test_create_api_http_408_reports_unknown_result(self):
        from weex_mcp.adapters.broker_oauth import BrokerOAuthError, WeexBrokerOAuthAdapter

        class FakeResponse:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, traceback):
                return False

            def read(self):
                return self.body

        timeout_error = HTTPError(
            "https://gateway.weex.com/v1/oauth/resource/create-api",
            408,
            "Request Timeout",
            hdrs=None,
            fp=io.BytesIO(b'{"code":"80006","msg":"expired request"}'),
        )
        adapter = WeexBrokerOAuthAdapter()
        side_effects = [
            FakeResponse(b'{"code":"00000","data":{"accessToken":"ACCESS_TOKEN"}}'),
            timeout_error,
        ]

        with patch("weex_mcp.adapters.broker_oauth._open_no_redirect", side_effect=side_effects) as mocked_urlopen:
            with self.assertRaises(BrokerOAuthError) as ctx:
                adapter.exchange_code_for_api_key(
                    client_id="client",
                    client_secret="secret",
                    redirect_uri="https://merchant.example.com/callback",
                    code="code",
                    code_verifier=RFC7636_VERIFIER,
                )

        self.assertEqual(ctx.exception.code, "api_key_creation_result_unknown")
        self.assertEqual(mocked_urlopen.call_count, 2)


if __name__ == "__main__":
    unittest.main()
