import unittest

MARKET_NEW = {
    "market_get_ticker_24h",
    "market_get_book_ticker",
    "market_get_recent_trades",
    "market_get_funding_rate",
    "market_get_open_interest",
    "market_get_advanced_klines",
    "market_get_catalog",
}
BROKER_NEW = {
    "broker_oauth_generate_authorization_url",
    "broker_oauth_exchange_code_for_api_key",
}
ACCOUNT_NEW = {
    "account_get_config",
    "account_get_commission_rate",
    "account_get_symbol_config",
    "account_get_conditional_orders",
    "account_get_transfer_records",
}
TRADE_NEW = {
    "trade_place_order",
    "trade_cancel_order",
    "trade_update_leverage",
    "trade_set_margin_mode",
    "trade_place_batch_orders",
    "trade_cancel_batch_orders",
    "trade_cancel_open_orders",
    "trade_place_conditional_order",
    "trade_cancel_conditional_order",
    "trade_place_tp_sl",
    "trade_modify_tp_sl",
    "trade_close_positions",
    "trade_adjust_position_margin",
    "trade_set_auto_append_margin",
}


class OmittedCapabilityRegistryTests(unittest.TestCase):
    def test_registry_has_expected_t7_catalog(self):
        tools = self._tools()
        self.assertEqual(len(tools), 40)
        self.assertTrue(BROKER_NEW | MARKET_NEW | ACCOUNT_NEW | TRADE_NEW <= set(tools))

    def _tools(self):
        from weex_mcp.tool_registry import build_default_registry

        return {tool["name"]: tool for tool in build_default_registry().list_tools()}

    def test_every_new_schema_is_valid_draft_2020_12_and_strict(self):
        from jsonschema import Draft202012Validator

        for name in BROKER_NEW | MARKET_NEW | ACCOUNT_NEW | TRADE_NEW:
            with self.subTest(name=name):
                schema = self._tools()[name]["inputSchema"]
                Draft202012Validator.check_schema(schema)
                self.assertFalse(schema["additionalProperties"])
                self.assertNotIn("path", schema.get("properties", {}))
                self.assertNotIn("method", schema.get("properties", {}))
                self.assertNotIn("base_url", schema.get("properties", {}))
                self.assertNotIn("body", schema.get("properties", {}))

    def test_new_read_schemas_accept_contract_examples(self):
        from weex_mcp.schema_validation import validate_tool_arguments

        examples = {
            "market_get_ticker_24h": {"market": "spot", "symbol": "BTCUSDT"},
            "market_get_book_ticker": {"market": "futures"},
            "market_get_recent_trades": {"market": "spot", "symbol": "BTCUSDT", "limit": "1000"},
            "market_get_funding_rate": {
                "market": "futures",
                "mode": "history",
                "symbol": "BTCUSDT",
                "start_time": "1000",
                "end_time": "2000",
                "limit": "100",
            },
            "market_get_open_interest": {"market": "futures", "symbol": "BTCUSDT"},
            "market_get_advanced_klines": {
                "market": "futures",
                "kind": "history",
                "symbol": "BTCUSDT",
                "interval": "1m",
                "price_type": "MARK",
                "limit": "100",
            },
            "market_get_catalog": {"market": "spot", "catalog": "coins"},
            "account_get_config": {"market": "spot", "trading_mode": "live"},
            "account_get_commission_rate": {
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
            },
            "account_get_symbol_config": {
                "market": "futures",
                "trading_mode": "live",
            },
            "account_get_conditional_orders": {
                "market": "futures",
                "trading_mode": "live",
                "status": "history",
                "start_time": "1000",
                "end_time": "2000",
                "limit": "1000",
            },
            "account_get_transfer_records": {
                "market": "spot",
                "trading_mode": "live",
                "coin_id": "1",
                "limit": "100",
            },
        }

        for name, arguments in examples.items():
            with self.subTest(name=name):
                validate_tool_arguments(arguments, self._tools()[name]["inputSchema"])

    def test_new_account_time_ranges_require_both_bounds(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments

        invalid = {
            "account_get_trades": {
                "market": "futures",
                "trading_mode": "live",
                "start_time": "1000",
            },
            "account_get_conditional_orders": {
                "market": "futures",
                "trading_mode": "live",
                "status": "history",
                "end_time": "2000",
            },
        }

        for name, arguments in invalid.items():
            with self.subTest(name=name):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, self._tools()[name]["inputSchema"])
