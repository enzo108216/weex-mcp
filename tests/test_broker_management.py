import base64
import hashlib
import hmac
import json
import unittest
from unittest.mock import Mock
from urllib.parse import parse_qs, urlsplit

from jsonschema import Draft202012Validator
from tests.context_helpers import authenticated_context

from weex_mcp.adapters.rest_errors import WeexHttpResponse
from weex_mcp.secret_provider import ResolvedWeexCredential, SecretProviderError

_UID = "9007199254740993"
_EMAIL = "fixture@example.com"
_PASSWORD = "FixturePassword123"
_PASSPHRASE = "FixturePassphrase123"
_API_KEY = "fixture-child-key"
_API_SECRET = "fixture-child-secret"


class BrokerManagementTests(unittest.TestCase):
    def _adapter(self, transport):
        from weex_mcp.adapters.broker_management import WeexBrokerManagementRestAdapter

        self.provider = Mock()
        self.provider.resolve.side_effect = lambda *, invocation_context, required_capabilities: (
            ResolvedWeexCredential(
                key_id=invocation_context.credential_binding.binding_id,
                api_key="fixture-host-key",
                api_secret="fixture-host-secret",
                api_passphrase="fixture-host-passphrase",
                permissions=frozenset(),
                fingerprint=invocation_context.credential_binding.credential_fingerprint,
                valid_until=invocation_context.credential_binding.valid_until,
            )
        )
        return WeexBrokerManagementRestAdapter(
            secret_provider=self.provider, spot_base_url="https://api-spot.weex.com",
            timeout_seconds=2.0, locale="en-US", time_func=lambda: 1_800_000_000,
            transport=transport,
        )

    @staticmethod
    def _call(suffix, arguments, *, adapter, context=None):
        from weex_mcp.tools.broker_management import call_broker_management

        return call_broker_management(
            f"broker_management_{suffix}", arguments, context or authenticated_context(), adapter=adapter,
        )

    def test_all_eight_operations_sign_one_exact_spot_request(self):
        from weex_mcp.tools.broker_management import broker_management_tools

        definitions = {tool.name.removeprefix("broker_management_"): tool for tool in broker_management_tools()}
        self.assertEqual(set(definitions), {
            "register_user", "get_user_status", "update_user_status", "transfer",
            "get_transfer_history", "create_api_key", "update_api_key_permissions", "delete_api_key",
        })
        self.assertTrue(all(tool.module == "broker_management" for tool in definitions.values()))
        self.assertTrue(all("credential" not in tool.input_schema.get("properties", {}) for tool in definitions.values()))
        long_uid = int(_UID)
        history_args = {
            "coin": "USDT", "client_withdraw_id": "fixture000000000001", "status": 1,
            "start_time": "1800000000000", "end_time": "1800000000001", "page_no": 2, "page_size": 7,
        }
        cases = (
            ("register_user", "POST", "/api/v3/accountCenter/registerUser",
             {"locale": "en", "vip_code": "fixture", "user_infos": [{"email": _EMAIL, "password": _PASSWORD}]},
             {"locale": "en", "vipCode": "fixture", "userInfos": [{"email": _EMAIL, "password": _PASSWORD}]},
             {"successUserInfoList": [{"email": _EMAIL, "subUserId": long_uid}], "failUserInfoList": []}),
            ("get_user_status", "GET", "/api/v3/accountCenter/userStatus",
             {"sub_user_id": _UID, "action": 1}, {"subUserId": _UID, "action": "1"},
             {"subUserId": long_uid, "action": 1, "status": 0}),
            ("update_user_status", "POST", "/api/v3/accountCenter/userStatus",
             {"sub_user_id": _UID, "action": 1, "status": 1},
             {"subUserId": long_uid, "action": 1, "status": 1},
             {"subUserId": long_uid, "status": 1, "ts": 1800000000000}),
            ("transfer", "POST", "/api/v3/wallet/transfer",
             {"receive_uid": _UID, "coin": "USDT", "amount": "0.010000000000000001",
              "account_list": ["SPOT", "FUNDING"], "network": "fixture"},
             {"receiveUid": long_uid, "coin": "USDT", "amount": "0.010000000000000001",
              "accountList": ["SPOT", "FUNDING"], "network": "fixture"},
             {"clientWithdrawId": "openapi_fixture000000000001"}),
            ("get_transfer_history", "GET", "/api/v3/wallet/transfer/history", history_args,
             {"coin": "USDT", "clientWithdrawId": "fixture000000000001", "status": "1",
              "startTime": "1800000000000", "endTime": "1800000000001", "pageNo": "2", "pageSize": "7"},
             {"items": [], "total": 0, "page": 2}),
            ("create_api_key", "POST", "/api/v3/accountCenter/apiKey",
             {"sub_user_id": _UID, "passphrase": _PASSPHRASE, "authorities": ["ACCOUNT_DETAILS"],
              "ip_white_list": ["192.0.2.1"], "remark": "fixture"},
             {"subUserId": long_uid, "passphrase": _PASSPHRASE, "authorities": ["ACCOUNT_DETAILS"],
              "ipWhiteList": ["192.0.2.1"], "remark": "fixture"},
             {"subUserId": long_uid, "apiKey": _API_KEY, "secret": _API_SECRET,
              "authorities": ["ACCOUNT_DETAILS"], "ipWhiteList": ["192.0.2.1"]}),
            ("update_api_key_permissions", "POST", "/api/v3/accountCenter/apiKey/permissions",
             {"sub_user_id": _UID, "api_key": _API_KEY, "authorities": ["TRANSFER"],
              "ip_white_list": ["192.0.2.1"], "remark": "fixture"},
             {"subUserId": long_uid, "apiKey": _API_KEY, "authorities": ["TRANSFER"],
              "ipWhiteList": ["192.0.2.1"], "remark": "fixture"},
             {"subUserId": long_uid, "authorities": ["TRANSFER"], "ipWhiteList": ["192.0.2.1"], "ts": 1800000000000}),
            ("delete_api_key", "DELETE", "/api/v3/accountCenter/apiKey",
             {"sub_user_id": _UID, "api_key": _API_KEY}, {"subUserId": long_uid, "apiKey": _API_KEY},
             {"subUserId": long_uid, "apiKey": _API_KEY, "ts": 1800000000000}),
        )

        for suffix, method, endpoint, arguments, expected_request, upstream in cases:
            with self.subTest(tool=suffix):
                transport = Mock(return_value=json.dumps(upstream).encode())
                adapter = self._adapter(transport)
                context = authenticated_context(host_policy_capabilities=frozenset())
                result = self._call(suffix, arguments, adapter=adapter, context=context)
                transport.assert_called_once()
                prepared, timeout = transport.call_args.args
                self.provider.resolve.assert_called_once_with(
                    invocation_context=context, required_capabilities=frozenset(),
                )
                url = urlsplit(prepared["url"])
                self.assertEqual((prepared["method"], url.scheme, url.netloc, url.path, timeout),
                                 (method, "https", "api-spot.weex.com", endpoint, 2.0))
                if method == "GET":
                    self.assertIsNone(prepared["data"])
                    self.assertEqual(parse_qs(url.query), {key: [value] for key, value in expected_request.items()})
                else:
                    self.assertEqual(url.query, "")
                    self.assertEqual(json.loads(prepared["data"]), expected_request)
                signature_data = (
                    f"1800000000000{method}{endpoint}" + (f"?{url.query}" if url.query else "")
                ).encode() + (prepared["data"] or b"")
                signature = base64.b64encode(hmac.new(b"fixture-host-secret", signature_data, hashlib.sha256).digest())
                self.assertEqual(prepared["headers"]["ACCESS-SIGN"], signature.decode())
                self.assertTrue(result["ok"])
                Draft202012Validator(definitions[suffix].to_mcp_tool()["outputSchema"]).validate(result)
                if "subUserId" in result["data"]:
                    self.assertEqual(result["data"]["subUserId"], _UID)
                if suffix == "register_user":
                    self.assertEqual(result["data"]["successUserInfoList"],
                                     [{"email": _EMAIL, "subUserId": _UID, "password": _PASSWORD}])
                if suffix == "create_api_key":
                    self.assertEqual(result["data"]["apiKey"], _API_KEY)
                    self.assertEqual(result["data"]["secret"], _API_SECRET)
                    self.assertEqual(result["data"]["passphrase"], _PASSPHRASE)
                if suffix == "delete_api_key":
                    self.assertNotIn(_API_KEY, json.dumps(result))

    def test_registration_only_enriches_unique_exact_success_and_sanitizes_failures(self):
        user_infos = [
            {"email": _EMAIL, "password": _PASSWORD},
            {"email": "failed@example.com", "password": "FixtureFailed123"},
            {"email": "duplicate@example.com", "password": "FixtureFirst123"},
            {"email": "duplicate@example.com", "password": "FixtureSecond123"},
        ]
        response = {
            "successUserInfoList": [
                {"email": _EMAIL, "subUserId": int(_UID)},
                {"email": "duplicate@example.com", "subUserId": 1},
                {"email": "unknown@example.com", "subUserId": 2, "password": "FixtureUnexpected123"},
            ],
            "failUserInfoList": [{"email": "failed@example.com", "failCode": -4304, "msg": "FixtureFailed123"}],
        }
        transport = Mock(return_value=json.dumps(response).encode())
        result = self._call("register_user", {"user_infos": user_infos}, adapter=self._adapter(transport))
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["successUserInfoList"][0]["password"], _PASSWORD)
        self.assertEqual(result["data"]["failUserInfoList"][0]["failCode"], -4304)
        for unrelated in ("FixtureFailed123", "FixtureFirst123", "FixtureSecond123", "FixtureUnexpected123"):
            self.assertNotIn(unrelated, json.dumps(result))
        transport.assert_called_once()

    def test_transfer_history_preserves_long_decimal_literals_without_extra_requests(self):
        transport = Mock(return_value=(
            b'{"items":[{"amount":0.010000000000000001,"fee":0.000000000000000003}],"total":1}'
        ))
        result = self._call("get_transfer_history", {}, adapter=self._adapter(transport))
        self.assertEqual(result["data"], {
            "items": [{"amount": "0.010000000000000001", "fee": "0.000000000000000003"}], "total": 1,
        })
        transport.assert_called_once()

    def test_unproven_key_creation_never_returns_key_or_passphrase_or_retries(self):
        for response in (
            {"subUserId": int(_UID), "apiKey": _API_KEY},
            {"subUserId": 1, "apiKey": _API_KEY, "secret": _API_SECRET},
        ):
            with self.subTest(response=response):
                transport = Mock(return_value=json.dumps(response).encode())
                result = self._call(
                    "create_api_key", {"sub_user_id": _UID, "passphrase": _PASSPHRASE},
                    adapter=self._adapter(transport),
                )
                self.assertEqual(result["error"]["code"], "write_outcome_unknown")
                for value in (_API_KEY, _API_SECRET, _PASSPHRASE):
                    self.assertNotIn(value, json.dumps(result))
                transport.assert_called_once()

    def test_upstream_denial_is_sanitized_and_transport_failure_is_not_retried(self):
        cases = (
            (Mock(return_value=WeexHttpResponse(403, json.dumps({"code": -1056, "msg": _API_KEY}).encode())),
             "upstream_error", "-1056"),
            (Mock(side_effect=TimeoutError(_API_KEY)), "write_outcome_unknown", None),
        )
        for transport, outcome, upstream_code in cases:
            result = self._call("delete_api_key", {"sub_user_id": _UID, "api_key": _API_KEY},
                                adapter=self._adapter(transport))
            self.assertEqual(result["error"]["code"], outcome)
            if upstream_code is not None:
                self.assertEqual(result["error"]["details"]["upstream_code"], upstream_code)
            self.assertNotIn(_API_KEY, json.dumps(result))
            transport.assert_called_once()

    def test_numeric_request_secret_is_not_returned_as_an_error_code(self):
        passphrase = "0123456789"
        transport = Mock(return_value=WeexHttpResponse(
            403, json.dumps({"code": passphrase, "msg": passphrase}).encode(),
        ))
        result = self._call("create_api_key", {"sub_user_id": _UID, "passphrase": passphrase},
                            adapter=self._adapter(transport))
        self.assertEqual(result["error"]["code"], "upstream_error")
        self.assertNotIn(passphrase, json.dumps(result))
        transport.assert_called_once()

    def test_credential_provider_cannot_return_its_exception_text_or_untrusted_code(self):
        transport = Mock()
        adapter = self._adapter(transport)
        self.provider.resolve.side_effect = SecretProviderError(_API_KEY, _PASSPHRASE)
        result = self._call("delete_api_key", {"sub_user_id": _UID, "api_key": _API_KEY}, adapter=adapter)
        self.assertEqual(result["error"]["code"], "credential_invalid")
        self.assertNotIn(_API_KEY, json.dumps(result))
        self.assertNotIn(_PASSPHRASE, json.dumps(result))
        transport.assert_not_called()

    def test_futures_only_binding_cannot_dispatch_broker_management(self):
        transport = Mock()
        context = authenticated_context(allowed_markets=frozenset({"futures"}))
        result = self._call("get_user_status", {"sub_user_id": _UID, "action": 1},
                            adapter=self._adapter(transport), context=context)
        self.assertEqual(result["error"]["code"], "permission_denied")
        self.provider.resolve.assert_not_called()
        transport.assert_not_called()

    def test_required_fields_and_types_are_validated_before_dispatch(self):
        for operation, arguments in (
            ("create_api_key", {"sub_user_id": _UID}),
            ("register_user", {"user_infos": [{"email": _EMAIL}]}),
            ("get_user_status", {"sub_user_id": _UID, "action": True}),
            ("update_user_status", {"sub_user_id": _UID, "action": 1, "status": "1"}),
            ("delete_api_key", {"sub_user_id": True, "api_key": _API_KEY}),
            ("get_transfer_history", {"page_size": False}),
        ):
            with self.subTest(operation=operation):
                transport = Mock()
                result = self._call(operation, arguments, adapter=self._adapter(transport))
                self.assertEqual(result["error"]["code"], "invalid_arguments")
                self.provider.resolve.assert_not_called()
                transport.assert_not_called()

    def test_permission_update_requires_the_requested_authorities_in_the_receipt(self):
        for requested, returned in (
            (["accountDetails"], ["TRANSFER"]),
            (["ACCOUNT_DETAILS"], ["ACCOUNT_DETAILS", "TRANSFER"]),
            (["ACCOUNT_DETAILS", "TRANSFER"], ["ACCOUNT_DETAILS"]),
            (["ACCOUNT_DETAILS"], []),
            (["ACCOUNT_DETAILS"], ["ACCOUNT_DETAILS", 7]),
            ([], []),
            (["unknownPermission"], ["unknownPermission"]),
        ):
            with self.subTest(requested=requested, returned=returned):
                transport = Mock(return_value=WeexHttpResponse(200, json.dumps({
                    "code": "00000",
                    "data": {"subUserId": int(_UID), "authorities": returned},
                }).encode()))
                result = self._call("update_api_key_permissions",
                                    {"sub_user_id": _UID, "api_key": _API_KEY, "authorities": requested},
                                    adapter=self._adapter(transport))
                transport.assert_called_once()
                self.assertFalse(result["ok"])
                self.assertEqual(result["error"]["code"], "write_outcome_unknown")

    def test_permission_update_accepts_the_same_scope_after_alias_normalization(self):
        requested = [" accountDetails ", "spotTrading", "FuturesTrading", "transfer", "withdraw"]
        returned = ["WITHDRAW", "TRANSFER", "FUTURES_TRADING", "SPOT_TRADING", "ACCOUNT_DETAILS"]
        transport = Mock(return_value=WeexHttpResponse(200, json.dumps({
            "code": "00000",
            "data": {"subUserId": int(_UID), "authorities": returned},
        }).encode()))
        result = self._call("update_api_key_permissions",
                            {"sub_user_id": _UID, "api_key": _API_KEY, "authorities": requested},
                            adapter=self._adapter(transport))
        transport.assert_called_once()
        self.assertEqual(json.loads(transport.call_args.args[0]["data"])["authorities"], requested)
        self.assertTrue(result["ok"])
        self.assertEqual(result["data"]["authorities"], returned)

    def test_status_receipt_does_not_confirm_an_opposite_action_or_state(self):
        for operation, arguments, unexpected, expected_error in (
            ("get_user_status", {"sub_user_id": _UID, "action": 1},
             {"subUserId": int(_UID), "action": 2, "status": 0}, "upstream_error"),
            ("update_user_status", {"sub_user_id": _UID, "action": 1, "status": 1},
             {"subUserId": int(_UID), "status": 0, "ts": 1800000000000}, "write_outcome_unknown"),
        ):
            with self.subTest(operation=operation):
                transport = Mock(return_value=json.dumps(unexpected).encode())
                result = self._call(operation, arguments, adapter=self._adapter(transport))
                self.assertEqual(result["error"]["code"], expected_error)
                transport.assert_called_once()
