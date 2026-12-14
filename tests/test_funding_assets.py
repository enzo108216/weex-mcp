from __future__ import annotations

import base64
import hmac
import json
import unittest

from tests.context_helpers import authenticated_context, credential_fingerprint

from weex_mcp.adapters.account import WeexAccountRestAdapter
from weex_mcp.adapters.rest_errors import WeexHttpResponse, WeexRestBusinessError
from weex_mcp.secret_provider import SecretProviderError, StaticMappingSecretProvider

_BALANCE = {
    "asset": "USDT",
    "balance": "1.000000000000000012",
    "available": "1.000000000000000001",
    "frozen": "0.000000000000000010",
    "locked": "0.000000000000000001",
}
_REQUEST_TIME = 1_800_000_000_123


class FundingAssetsTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.credential = {
            "key_id": "fixture",
            "api_key": "funding-fixture-key",
            "api_secret": "funding-fixture-secret",
            "api_passphrase": "funding-fixture-passphrase",
        }
        self.provider = StaticMappingSecretProvider(
            {"credref_a": {**self.credential, "valid_until": None}},
        )

    def context(self, **kwargs):
        return authenticated_context(
            credential_fingerprint=credential_fingerprint(**self.credential),
            valid_until=None,
            **kwargs,
        )

    def adapter(self, payload, *, status=200):
        def transport(prepared, timeout):
            self.calls.append((prepared, timeout))
            return WeexHttpResponse(status=status, body=json.dumps(payload).encode())

        return WeexAccountRestAdapter(
            secret_provider=self.provider,
            spot_base_url="https://fixture-spot.weex.tech/",
            futures_base_url="https://fixture-futures.weex.tech/",
            timeout_seconds=2.5,
            locale="zh-CN",
            time_func=lambda: 1_800_000_000,
            transport=transport,
        )

    def test_funding_uses_signed_spot_get_and_preserves_reported_precision(self):
        adapter = self.adapter({"code": 0, "msg": "success", "requestTime": _REQUEST_TIME, "data": [_BALANCE]})
        result = adapter.get_funding_balances(
            coin=" usdt ",
            context=self.context(
                upstream_permission_evidence={"accountDetails": "denied"},
                host_policy_capabilities=frozenset(),
            ),
        )

        self.assertEqual(result["balances"], [_BALANCE])
        self.assertEqual(result["request_time"], _REQUEST_TIME)
        self.assertEqual(result["http_status"], 200)
        self.assertEqual(len(self.calls), 1)
        prepared, timeout = self.calls[0]
        self.assertEqual(timeout, 2.5)
        self.assertEqual(prepared["method"], "GET")
        self.assertEqual(prepared["url"], "https://fixture-spot.weex.tech/api/v3/account/funding-assets?coin=+usdt+")
        self.assertIsNone(prepared["data"])
        expected_signature = base64.b64encode(hmac.digest(
            b"funding-fixture-secret", b"1800000000000GET/api/v3/account/funding-assets?coin=+usdt+", "sha256",
        )).decode("ascii")
        self.assertEqual(prepared["headers"], {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "locale": "zh-CN",
            "User-Agent": "weex-mcp/0.1 account-readonly",
            "ACCESS-KEY": "funding-fixture-key",
            "ACCESS-PASSPHRASE": "funding-fixture-passphrase",
            "ACCESS-TIMESTAMP": "1800000000000",
            "ACCESS-SIGN": expected_signature,
        })

    def test_funding_omits_coin_and_retains_an_explicit_empty_list(self):
        adapter = self.adapter({"code": 0, "msg": "success", "requestTime": _REQUEST_TIME, "data": []})

        result = adapter.get_funding_balances(context=self.context())

        self.assertEqual(result["balances"], [])
        self.assertEqual(self.calls[0][0]["url"], "https://fixture-spot.weex.tech/api/v3/account/funding-assets")

    def test_funding_rejects_malformed_envelopes_and_balances(self):
        for payload in (
            [],
            {"data": []},
            {"code": 0},
            {"code": 0, "data": None},
            {"code": 0, "data": {"balances": []}},
            {"code": 0, "data": [{"asset": "USDT", "balance": "0"}]},
            {"code": 0, "data": [{**_BALANCE, "available": 1.0}]},
            {"code": 0, "data": [{**_BALANCE, "available": "NaN"}]},
        ):
            with self.subTest(payload=payload), self.assertRaises(WeexRestBusinessError) as rejected:
                self.adapter(payload).get_funding_balances(context=self.context())
            self.assertEqual(rejected.exception.code, "invalid_response")

    def test_funding_does_not_treat_upstream_denial_as_no_assets(self):
        for status in (200, 403):
            with self.subTest(status=status), self.assertRaises(WeexRestBusinessError) as denied:
                self.adapter({"code": -1056, "data": []}, status=status).get_funding_balances(context=self.context())
            self.assertEqual(denied.exception.code, "-1056")
            self.assertEqual(denied.exception.http_status, status)

    def test_funding_requires_a_spot_account_binding_before_transport(self):
        adapter = self.adapter({"code": 0, "data": []})

        with self.assertRaises(SecretProviderError) as denied:
            adapter.get_funding_balances(context=self.context(allowed_markets=frozenset({"futures"})))

        self.assertEqual(denied.exception.code, "permission_denied")
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()
