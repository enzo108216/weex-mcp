import unittest


class RestErrorTests(unittest.TestCase):
    def test_resource_item_code_is_not_treated_as_envelope_error(self):
        from weex_mcp.adapters.rest_errors import raise_for_weex_business_error

        raise_for_weex_business_error({"code": "0", "data": [{"code": "BID", "price": "1"}]})

    def test_numeric_zero_is_success_only_without_http_or_business_failure(self):
        from weex_mcp.adapters.rest_errors import WeexHttpResponse, WeexRestBusinessError, decode_json_transport

        success = b'{"code":0,"data":{"code":0,"items":[]}}'
        self.assertEqual(
            decode_json_transport(WeexHttpResponse(status=200, body=success)).payload,
            {"code": 0, "data": {"code": 0, "items": []}},
        )

        with self.assertRaises(WeexRestBusinessError) as forbidden:
            decode_json_transport(WeexHttpResponse(status=403, body=success))
        self.assertEqual(forbidden.exception.code, "http_403")
        self.assertEqual(forbidden.exception.http_status, 403)

        for payload, expected in (
            (b'{"code":0,"data":{"code":0,"success":false}}', "upstream_rejected"),
            (b'{"code":0,"data":{"code":-1022}}', "-1022"),
        ):
            with self.subTest(expected=expected):
                with self.assertRaises(WeexRestBusinessError) as rejected:
                    decode_json_transport(WeexHttpResponse(status=200, body=payload))
                self.assertEqual(rejected.exception.code, expected)


if __name__ == "__main__":
    unittest.main()
