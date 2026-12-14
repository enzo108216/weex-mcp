import base64
import hashlib
import hmac
import json
import unittest
from importlib.util import find_spec

from tests.context_helpers import authenticated_context, credential_fingerprint

from weex_mcp.adapters.rest_errors import WeexHttpResponse
from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
from weex_mcp.secret_provider import StaticMappingSecretProvider

_ARGUMENTS = {
    "from_account_type": "SPOT",
    "to_account_type": "FUNDING",
    "coin": "USDT",
    "amount": "0.000000000012345678",
}
_BIZ_ID = "test202612130001"
_ACCOUNT = {"key_id": "wallet_test", "api_key": "AK_TEST", "api_secret": "SK_TEST", "api_passphrase": "PP_TEST"}


class WalletTransferTests(unittest.TestCase):
    def _call(self, response, *, arguments=None, allowed_markets=frozenset({"spot"})):
        self.assertIsNotNone(find_spec("weex_mcp.tools.wallet"), "Wallet self-transfer tool is not registered yet.")
        from weex_mcp.adapters.wallet import WeexWalletRestAdapter
        from weex_mcp.tools.wallet import transfer_self

        requests = []

        def transport(prepared, timeout):
            requests.append((prepared, timeout))
            if isinstance(response, Exception):
                raise response
            return response

        provider = StaticMappingSecretProvider({"credref_a": {**_ACCOUNT, "valid_until": 4_000_000_000_000}})
        adapter = WeexWalletRestAdapter(
            secret_provider=provider,
            spot_base_url="https://stg-spotpro-openapi.weex.tech",
            locale="en-US",
            timeout_seconds=2.5,
            time_func=lambda: 1_800_000_000.125,
            transport=transport,
        )
        context = authenticated_context(
            allowed_markets=allowed_markets,
            credential_fingerprint=credential_fingerprint(**_ACCOUNT),
            host_policy_capabilities=frozenset(),
            upstream_permission_evidence={"accountDetails": "denied"},
        )
        return transfer_self(_ARGUMENTS if arguments is None else arguments, context, adapter=adapter), requests

    def test_signed_spot_post_preserves_the_decimal_and_accepts_null_transfer_id(self):
        response_data = {"bizId": f"openapi_{_BIZ_ID}", "result": True, "transferId": None}
        response = WeexHttpResponse(status=200, body=json.dumps({"code": 0, "data": response_data}).encode())
        result, requests = self._call(response, arguments={**_ARGUMENTS, "biz_id": _BIZ_ID, "params": "划转"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"], response_data)
        self.assertEqual(len(requests), 1)
        request, timeout = requests[0]
        self.assertEqual(timeout, 2.5)
        self.assertEqual(request["url"], "https://stg-spotpro-openapi.weex.tech/api/v3/wallet/transfer/self")
        self.assertEqual(request["method"], "POST")
        self.assertEqual(
            json.loads(request["data"]),
            {
                "fromAccountType": "SPOT",
                "toAccountType": "FUNDING",
                "coin": "USDT",
                "amount": _ARGUMENTS["amount"],
                "bizId": _BIZ_ID,
                "params": "划转",
            },
        )
        expected = base64.b64encode(
            hmac.new(b"SK_TEST", b"1800000000125POST/api/v3/wallet/transfer/self" + request["data"], hashlib.sha256).digest()
        ).decode()
        self.assertEqual(
            {key: request["headers"][key] for key in (
                "ACCESS-KEY", "ACCESS-PASSPHRASE", "ACCESS-TIMESTAMP", "ACCESS-SIGN", "locale",
            )},
            {
                "ACCESS-KEY": "AK_TEST",
                "ACCESS-PASSPHRASE": "PP_TEST",
                "ACCESS-TIMESTAMP": "1800000000125",
                "ACCESS-SIGN": expected,
                "locale": "en-US",
            },
        )

    def test_omitted_optional_fields_are_not_generated(self):
        result, requests = self._call(
            b'{"code":0,"data":{"bizId":"openapi_servergenerated0001","result":true,"transferId":"123"}}',
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["data"], {"bizId": "openapi_servergenerated0001", "result": True, "transferId": "123"})
        self.assertEqual(
            set(json.loads(requests[0][0]["data"])),
            {"fromAccountType", "toAccountType", "coin", "amount"},
        )

    def test_tool_schema_excludes_recipient_uid_and_numeric_amount(self):
        self.assertIsNotNone(find_spec("weex_mcp.tools.wallet"), "Wallet self-transfer tool is not registered yet.")
        from weex_mcp.tools.wallet import wallet_transfer_self_tool

        definition = wallet_transfer_self_tool()
        self.assertEqual((definition.name, definition.module, definition.permission), ("wallet_transfer_self", "wallet", "TRANSFER"))
        validate_tool_arguments(_ARGUMENTS, definition.input_schema)
        for extra in ({"receive_uid": "42"}, {"amount": 2}):
            with self.subTest(extra=extra), self.assertRaises(SchemaValidationError):
                validate_tool_arguments({**_ARGUMENTS, **extra}, definition.input_schema)

    def test_futures_only_binding_does_not_send_a_wallet_request(self):
        result, requests = self._call(b"{}", allowed_markets=frozenset({"futures"}))
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.assertEqual(requests, [])

    def test_official_pending_conflict_and_rejection_codes_do_not_leak_upstream_echoes(self):
        for code, expected in (
            (-2443, "wallet_transfer_pending"),
            (-2445, "wallet_transfer_conflict"),
            (-2452, "upstream_error"),
        ):
            with self.subTest(code=code):
                body = json.dumps({"code": code, "msg": "UNSAFE_ECHO", "data": {"raw": "UNSAFE_ECHO"}}).encode()
                result, requests = self._call(
                    WeexHttpResponse(status=200, body=body), arguments={**_ARGUMENTS, "biz_id": _BIZ_ID}
                )
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], expected)
                self.assertEqual(
                    result["error"]["details"], {"upstream_code": str(code), "http_status": 200, "biz_id": _BIZ_ID}
                )
                self.assertNotIn("UNSAFE_ECHO", json.dumps(result))
                self.assertEqual(len(requests), 1)

    def test_http_403_preserves_the_official_rejection_code(self):
        result, requests = self._call(WeexHttpResponse(status=403, body=b'{"code":-1056}'))
        self.assertEqual(result["error"]["code"], "upstream_error")
        self.assertEqual(result["error"]["details"], {"upstream_code": "-1056", "http_status": 403})
        self.assertEqual(len(requests), 1)

    def test_timeout_or_unproven_success_does_not_retry_or_lose_the_requested_biz_id(self):
        for response in (
            TimeoutError("UNSAFE_ECHO"),
            WeexHttpResponse(status=200, body=b'{"data":{"result":true}}'),
            WeexHttpResponse(status=200, body=b'{"code":0,"data":{"result":false}}'),
            WeexHttpResponse(status=200, body=b'{"code":false,"data":{"result":true}}'),
            WeexHttpResponse(status=502, body=b"UNSAFE_ECHO"),
            WeexHttpResponse(status=502, body=b'{"code":-1000,"msg":"UNSAFE_ECHO"}'),
            WeexHttpResponse(status=200, body=b'{"code":0,"data":{"result":true}}'),
            WeexHttpResponse(status=200, body=b'{"code":0,"data":{"result":true,"bizId":"openapi_otherrequest0001"}}'),
        ):
            with self.subTest(response=response):
                result, requests = self._call(response, arguments={**_ARGUMENTS, "biz_id": _BIZ_ID})
                self.assertEqual(result["error"]["code"], "write_outcome_unknown")
                self.assertEqual(result["error"]["details"]["biz_id"], _BIZ_ID)
                self.assertNotIn("UNSAFE_ECHO", json.dumps(result))
                self.assertEqual(len(requests), 1)
