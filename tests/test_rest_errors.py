import unittest


class RestErrorTests(unittest.TestCase):
    def test_integer_zero_is_success_without_overriding_explicit_errors(self):
        from weex_mcp.adapters.rest_errors import WeexHttpResponse, WeexRestBusinessError, decode_json_transport

        success = b'{"code":0,"data":{"code":0,"items":[]}}'
        self.assertEqual(decode_json_transport(WeexHttpResponse(status=200, body=success)).payload["code"], 0)
        with self.assertRaises(WeexRestBusinessError) as http_error:
            decode_json_transport(WeexHttpResponse(status=403, body=success))
        self.assertEqual(http_error.exception.code, "http_403")
        with self.assertRaises(WeexRestBusinessError) as explicit_error:
            decode_json_transport(b'{"code":0,"data":{"code":0,"success":false}}')
        self.assertEqual(explicit_error.exception.code, "upstream_rejected")

    def test_resource_item_code_is_not_treated_as_envelope_error(self):
        from weex_mcp.adapters.rest_errors import raise_for_weex_business_error

        raise_for_weex_business_error({"code": "0", "data": [{"code": "BID", "price": "1"}]})


if __name__ == "__main__":
    unittest.main()
