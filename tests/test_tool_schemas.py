import unittest


class ToolSchemaTests(unittest.TestCase):
    def test_registry_projection_no_longer_changes_public_credential_contract(self):
        from weex_mcp.tool_registry import build_default_registry

        local_registry = build_default_registry(
            enabled_modules={"market", "account", "trade"},
        )
        local_tools = {tool["name"]: tool for tool in local_registry.list_tools()}
        self.assertEqual(len(local_tools), 38)
        self.assertNotIn(
            "credential",
            local_tools["account_get_balance"]["inputSchema"]["properties"],
        )
        self.assertFalse(
            any("delegated_authorization" in tool["inputSchema"].get("properties", {}) for tool in local_tools.values())
        )

        default_tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        self.assertEqual(len(default_tools), 38)
        self.assertEqual(
            default_tools["account_get_balance"]["inputSchema"],
            local_tools["account_get_balance"]["inputSchema"],
        )

    def test_tools_expose_strict_host_bound_input_schemas(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        market_schema = tools["market_get_symbol_price"]["inputSchema"]
        self.assertEqual(market_schema["required"], ["market"])
        self.assertFalse(market_schema["additionalProperties"])

        account_schema = tools["account_get_balance"]["inputSchema"]
        self.assertEqual(account_schema["required"], ["market", "trading_mode"])
        self.assertNotIn("credential", account_schema["properties"])

        direct_schema = tools["trade_place_order"]["inputSchema"]
        self.assertEqual(
            direct_schema["required"],
            [
                "market",
                "trading_mode",
                "symbol",
                "side",
                "order_type",
                "quantity",
                "client_order_id",
            ],
        )
        self.assertNotIn("credential", direct_schema["properties"])
        self.assertNotIn("confirmation", direct_schema["properties"])
        self.assertNotIn("preview_id", direct_schema["properties"])

    def test_registry_projection_rejects_empty_or_unknown_modules(self):
        from weex_mcp.tool_registry import build_default_registry

        invalid_cases = (
            ({"enabled_modules": set()}, "enabled_modules"),
            ({"enabled_modules": {"market", "unknown"}}, "enabled_modules"),
        )
        for kwargs, message in invalid_cases:
            with self.subTest(kwargs=kwargs):
                with self.assertRaisesRegex(ValueError, message):
                    build_default_registry(**kwargs)

    def test_tools_call_rejects_unknown_top_level_arguments_before_adapter(self):
        from tests.context_helpers import authenticated_context

        from weex_mcp.service import build_default_service

        service = build_default_service(trade_enabled=False)
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "schema_1",
                "method": "tools/call",
                "params": {
                    "name": "market_get_symbol_price",
                    "arguments": {"market": "spot", "symbol": "BTCUSDT", "api_key": "MUST_NOT_BE_ACCEPTED"},
                },
            },
            context=authenticated_context(tenant_id="tenant_a", user_id="user_a", session_id="session_a"),
        )

        self.assertFalse(response["result"]["ok"])
        self.assertEqual(response["result"]["error"]["code"], "invalid_arguments")
        self.assertNotIn("MUST_NOT_BE_ACCEPTED", str(response))

    def test_account_schemas_expose_endpoint_specific_pagination_and_bill_filters(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        orders = tools["account_get_orders"]["inputSchema"]["properties"]
        bills = tools["account_get_bills"]["inputSchema"]["properties"]

        self.assertIn("page", orders)
        for field in (
            "coin_id",
            "asset",
            "biz_type",
            "income_type",
            "month",
            "page",
            "next_key_id",
            "next_key_time",
        ):
            self.assertIn(field, bills)
        transfer = tools["account_get_transfer_records"]["inputSchema"]["properties"]
        self.assertEqual(bills["after"]["description"], "Inclusive start of Spot account-bill creation time in Unix milliseconds.")
        self.assertEqual(
            transfer["after"]["description"],
            "Inclusive lower bound in Unix milliseconds. Use whole-second boundaries (multiples of 1000).",
        )
        self.assertEqual(
            transfer["before"]["description"],
            "Inclusive upper bound in Unix milliseconds. Use whole-second boundaries (multiples of 1000).",
        )

    def test_kline_schema_excludes_unsupported_time_range_and_declares_market_variants(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        schema = tools["market_get_klines"]["inputSchema"]

        self.assertNotIn("start_time", schema["properties"])
        self.assertNotIn("end_time", schema["properties"])
        self.assertIn("limit", schema["properties"])
        self.assertEqual(len(schema["oneOf"]), 2)

    def test_kline_schema_describes_limit_as_futures_only(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        schema = tools["market_get_klines"]["inputSchema"]
        futures = next(variant for variant in schema["oneOf"] if variant["title"] == "Futures K-lines")
        for properties in (schema["properties"], futures["properties"]):
            with self.subTest(properties=properties):
                self.assertIn("Futures only", properties["limit"]["description"])
                self.assertIn("decimal string", properties["limit"]["description"])

    def test_market_schemas_express_depth_and_kline_catalog_ranges(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        depth = tools["market_get_depth"]["inputSchema"]
        self.assertEqual(depth["properties"]["limit"]["enum"], ["15", "200"])
        for limit in ("15", "200"):
            validate_tool_arguments({"market": "spot", "symbol": "BTCUSDT", "limit": limit}, depth)
        with self.assertRaises(SchemaValidationError):
            validate_tool_arguments({"market": "spot", "symbol": "BTCUSDT", "limit": "10"}, depth)

        klines = tools["market_get_klines"]["inputSchema"]
        validate_tool_arguments({"market": "spot", "symbol": "BTCUSDT", "interval": "2h"}, klines)
        validate_tool_arguments({"market": "futures", "symbol": "BTCUSDT", "interval": "12h", "limit": "1000"}, klines)
        invalid = (
            {"market": "spot", "symbol": "BTCUSDT", "interval": "3h"},
            {"market": "spot", "symbol": "BTCUSDT", "interval": "1m", "limit": "10"},
            {"market": "futures", "symbol": "BTCUSDT", "interval": "2h"},
            {"market": "futures", "symbol": "BTCUSDT", "interval": "1m", "limit": "0"},
            {"market": "futures", "symbol": "BTCUSDT", "interval": "1m", "limit": "1001"},
        )
        for arguments in invalid:
            with self.subTest(arguments=arguments):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, klines)

    def test_funding_history_schema_accepts_start_only_but_rejects_end_only(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        schema = {
            tool["name"]: tool for tool in build_default_registry().list_tools()
        }["market_get_funding_rate"]["inputSchema"]
        common = {"market": "futures", "mode": "history", "symbol": "BTCUSDT"}

        for arguments in (
            common,
            common | {"start_time": "0", "end_time": "0"},
            common | {"start_time": "1700000000000"},
            common | {
                "start_time": "1700000000000",
                "end_time": "1700000001000",
            },
        ):
            with self.subTest(arguments=arguments):
                validate_tool_arguments(arguments, schema)
        for arguments in (
            common | {"start_time": "0"},
            common | {"end_time": "0"},
            common | {"end_time": "1700000001000"},
            common | {"start_time": "1", "end_time": "2"},
        ):
            with self.subTest(arguments=arguments, expected="invalid"):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, schema)

    def test_account_schemas_reject_malformed_or_out_of_range_numeric_strings(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        invalid = (
            (
                "account_get_trades",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "end_time": "1",
                },
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "live", "status": "single", "order_id": "not-long"},
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "live", "status": "history", "start_time": "-1"},
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "live", "status": "history", "limit": "1001"},
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "live", "status": "open", "limit": "101"},
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "next_key_id": "9223372036854775808",
                },
            ),
            (
                "account_get_bills",
                {"market": "spot", "trading_mode": "live", "bill_type": "tax", "page": "0"},
            ),
        )
        for tool_name, arguments in invalid:
            with self.subTest(tool_name=tool_name, arguments=arguments):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, tools[tool_name]["inputSchema"])

    def test_account_schemas_enforce_catalog_time_windows_and_tax_month(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        ninety_days_ms = 90 * 24 * 60 * 60 * 1000
        one_hundred_days_ms = 100 * 24 * 60 * 60 * 1000
        valid = (
            (
                "account_get_orders",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "status": "history",
                    "start_time": "0",
                    "end_time": str(ninety_days_ms),
                },
            ),
            (
                "account_get_orders",
                {
                    "market": "futures",
                    "trading_mode": "demo",
                    "status": "history",
                    "start_time": "0",
                    "end_time": str(ninety_days_ms),
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "start_time": "0",
                    "end_time": str(one_hundred_days_ms),
                },
            ),
            (
                "account_get_bills",
                {"market": "spot", "trading_mode": "live", "bill_type": "tax", "month": "2026-08"},
            ),
        )
        invalid = (
            (
                "account_get_orders",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "status": "history",
                    "start_time": "0",
                    "end_time": str(ninety_days_ms + 1),
                },
            ),
            (
                "account_get_orders",
                {
                    "market": "futures",
                    "trading_mode": "demo",
                    "status": "history",
                    "start_time": "0",
                    "end_time": str(ninety_days_ms + 1),
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "start_time": "0",
                    "end_time": str(one_hundred_days_ms + 1),
                },
            ),
            (
                "account_get_bills",
                {"market": "spot", "trading_mode": "live", "bill_type": "tax", "month": "2026-13"},
            ),
        )

        for tool_name, arguments in valid:
            with self.subTest(tool_name=tool_name, arguments=arguments, expected="valid"):
                validate_tool_arguments(arguments, tools[tool_name]["inputSchema"])
        for tool_name, arguments in invalid:
            with self.subTest(tool_name=tool_name, arguments=arguments, expected="invalid"):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, tools[tool_name]["inputSchema"])

    def test_spot_bill_schema_describes_inclusive_after_and_exclusive_before(self):
        from weex_mcp.tool_registry import build_default_registry

        schemas = {
            tool["name"]: tool["inputSchema"]["properties"]
            for tool in build_default_registry().list_tools()
            if tool["name"] in {"account_get_bills", "account_get_transfer_records"}
        }
        bills = schemas["account_get_bills"]
        self.assertIn("inclusive", bills["after"]["description"].lower())
        self.assertIn("exclusive", bills["before"]["description"].lower())
        for field in ("after", "before"):
            self.assertIn("Unix milliseconds", bills[field]["description"])
        self.assertIn(
            "inclusive", schemas["account_get_transfer_records"]["before"]["description"].lower(),
        )

    def test_account_schemas_follow_openapi_cursor_enum_and_single_time_contracts(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        valid = (
            (
                "account_get_trades",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "start_time": "1700000000000",
                },
            ),
            (
                "account_get_trades",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "end_time": "1700000001000",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "bill_type": "account",
                    "after": "1700000000000",
                    "before": "1700000001000",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "income_type": "position_funding",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "start_time": "1700000000000",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "end_time": "1700000001000",
                },
            ),
        )
        invalid = (
            (
                "account_get_orders",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "status": "single",
                    "order_id": "1",
                    "client_order_id": "client-1",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "bill_type": "account",
                    "start_time": "100",
                    "end_time": "200",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "bill_type": "tax",
                    "month": "2020-12",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "income_type": "not_a_real_income_type",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "next_key_id": "1",
                },
            ),
            (
                "account_get_bills",
                {
                    "market": "futures",
                    "trading_mode": "live",
                    "bill_type": "income",
                    "next_key_time": "1",
                },
            ),
        )

        for tool_name, arguments in valid:
            with self.subTest(tool_name=tool_name, arguments=arguments, expected="valid"):
                validate_tool_arguments(arguments, tools[tool_name]["inputSchema"])
        for tool_name, arguments in invalid:
            with self.subTest(tool_name=tool_name, arguments=arguments, expected="invalid"):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, tools[tool_name]["inputSchema"])

    def test_account_schemas_enforce_endpoint_specific_limit_and_page_ranges(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        valid_and_invalid = (
            (
                "account_get_orders",
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "status": "history",
                    "order_id": "123",
                    "limit": "200",
                    "page": "1",
                },
                {"market": "spot", "trading_mode": "live", "status": "history", "symbol": "BTCUSDT", "page": "0"},
            ),
            (
                "account_get_orders",
                {"market": "spot", "trading_mode": "live", "status": "history"},
                {"market": "spot", "trading_mode": "live", "status": "history", "symbol": "BTCUSDT", "limit": "201"},
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "live", "status": "open", "limit": "100", "page": "0"},
                {"market": "futures", "trading_mode": "live", "status": "open", "limit": "101"},
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "live", "status": "history", "limit": "100", "page": "0"},
                {"market": "futures", "trading_mode": "live", "status": "history", "limit": "101"},
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "demo", "status": "history", "limit": "1000", "page": "0"},
                {"market": "futures", "trading_mode": "demo", "status": "history", "limit": "1001"},
            ),
            (
                "account_get_trades",
                {"market": "spot", "trading_mode": "live", "limit": "200"},
                {"market": "spot", "trading_mode": "live", "symbol": "BTCUSDT", "limit": "201"},
            ),
            (
                "account_get_trades",
                {"market": "futures", "trading_mode": "live", "limit": "100"},
                {"market": "futures", "trading_mode": "live", "limit": "101"},
            ),
            (
                "account_get_bills",
                {"market": "spot", "trading_mode": "live", "bill_type": "account", "limit": "100"},
                {"market": "spot", "trading_mode": "live", "bill_type": "account", "limit": "101"},
            ),
            (
                "account_get_bills",
                {"market": "spot", "trading_mode": "live", "bill_type": "funding", "limit": "100", "page": "1"},
                {"market": "spot", "trading_mode": "live", "bill_type": "funding", "page": "0"},
            ),
            (
                "account_get_bills",
                {"market": "spot", "trading_mode": "live", "bill_type": "tax", "limit": "200", "page": "1"},
                {"market": "spot", "trading_mode": "live", "bill_type": "tax", "limit": "201"},
            ),
            (
                "account_get_bills",
                {"market": "futures", "trading_mode": "live", "bill_type": "income", "limit": "100"},
                {"market": "futures", "trading_mode": "live", "bill_type": "income", "limit": "101"},
            ),
        )

        for tool_name, valid, invalid in valid_and_invalid:
            with self.subTest(tool_name=tool_name, valid=valid):
                validate_tool_arguments(valid, tools[tool_name]["inputSchema"])
            with self.subTest(tool_name=tool_name, invalid=invalid):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(invalid, tools[tool_name]["inputSchema"])

    def test_symbol_price_schema_restricts_price_type_by_market(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        schema = {tool["name"]: tool for tool in build_default_registry().list_tools()}["market_get_symbol_price"][
            "inputSchema"
        ]
        validate_tool_arguments({"market": "spot", "symbol": "BTCUSDT"}, schema)
        validate_tool_arguments({"market": "futures", "symbol": "BTCUSDT", "price_type": "MARK"}, schema)
        validate_tool_arguments({"market": "futures", "symbol": "BTCUSDT", "price_type": "INDEX"}, schema)
        with self.assertRaises(SchemaValidationError):
            validate_tool_arguments({"market": "spot", "symbol": "BTCUSDT", "price_type": "MARK"}, schema)
        with self.assertRaises(SchemaValidationError):
            validate_tool_arguments({"market": "futures", "symbol": "BTCUSDT", "price_type": "LAST"}, schema)

    def test_t3_account_and_market_schemas_encode_host_independent_contracts(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        self.assertTrue(
            {
                "account_get_position",
                "market_get_server_time",
                "market_ping",
            }.issubset(tools)
        )

        position = tools["account_get_position"]["inputSchema"]
        self.assertEqual(
            position["required"],
            ["market", "trading_mode", "symbol"],
        )
        self.assertEqual(position["properties"]["market"]["enum"], ["futures"])
        self.assertEqual(position["properties"]["trading_mode"]["enum"], ["live"])
        validate_tool_arguments(
            {
                "market": "futures",
                "trading_mode": "live",
                "symbol": "BTCUSDT",
            },
            position,
        )
        for arguments in (
            {"market": "spot", "trading_mode": "live", "symbol": "BTCUSDT"},
            {"market": "futures", "trading_mode": "demo", "symbol": "BTCUSDT"},
        ):
            with self.subTest(tool="account_get_position", arguments=arguments):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, position)

        server_time = tools["market_get_server_time"]["inputSchema"]
        self.assertEqual(server_time["required"], ["market"])
        for market in ("spot", "futures"):
            validate_tool_arguments({"market": market}, server_time)

        ping = tools["market_ping"]["inputSchema"]
        validate_tool_arguments({"market": "spot"}, ping)
        with self.assertRaises(SchemaValidationError):
            validate_tool_arguments({"market": "futures"}, ping)

        symbol_price = tools["market_get_symbol_price"]["inputSchema"]
        validate_tool_arguments({"market": "spot"}, symbol_price)
        validate_tool_arguments(
            {"market": "spot", "symbols": ["BTCUSDT", "ETHUSDT"]},
            symbol_price,
        )
        for arguments in (
            {"market": "spot", "symbol": "BTCUSDT", "symbols": ["ETHUSDT"]},
            {"market": "futures", "symbols": ["BTCUSDT"]},
            {"market": "spot", "symbols": []},
            {"market": "spot", "symbols": ["BTCUSDT", "BTCUSDT"]},
        ):
            with self.subTest(tool="market_get_symbol_price", arguments=arguments):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, symbol_price)

        exchange_info = tools["market_get_exchange_info"]["inputSchema"]
        validate_tool_arguments(
            {
                "market": "spot",
                "symbols": ["BTCUSDT", "ETHUSDT"],
                "symbol_status": "TRADING",
            },
            exchange_info,
        )
        for status in ("TRADING", "HALT", "BREAK"):
            validate_tool_arguments(
                {"market": "spot", "symbol_status": status},
                exchange_info,
            )
        for arguments in (
            {"market": "spot", "symbol": "BTCUSDT", "symbols": ["ETHUSDT"]},
            {"market": "spot", "symbol_status": "UNKNOWN"},
            {"market": "futures", "symbols": ["BTCUSDT"]},
            {"market": "futures", "symbol_status": "TRADING"},
        ):
            with self.subTest(tool="market_get_exchange_info", arguments=arguments):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, exchange_info)

    def test_private_tool_schemas_reject_runtime_unsupported_market_mode_combinations(self):
        from jsonschema import Draft202012Validator, ValidationError

        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        unsupported = (
            ("account_get_balance", {"market": "spot", "trading_mode": "demo"}),
            ("account_get_positions", {"market": "spot", "trading_mode": "live"}),
            ("account_get_orders", {"market": "futures", "trading_mode": "demo", "status": "open"}),
            ("account_get_trades", {"market": "futures", "trading_mode": "demo"}),
            ("account_get_bills", {"market": "futures", "trading_mode": "demo"}),
            (
                "trade_place_order",
                {
                    "market": "spot",
                    "trading_mode": "demo",
                    "symbol": "BTCUSDT",
                    "side": "BUY",
                    "order_type": "MARKET",
                    "quantity": "1",
                },
            ),
        )
        for tool_name, arguments in unsupported:
            with self.subTest(tool=tool_name):
                if tool_name.startswith("trade_"):
                    with self.assertRaises(ValidationError):
                        Draft202012Validator(tools[tool_name]["inputSchema"]).validate(arguments)
                else:
                    with self.assertRaises(SchemaValidationError):
                        validate_tool_arguments(arguments, tools[tool_name]["inputSchema"])

    def test_account_schemas_reject_endpoint_incompatible_filters_and_require_catalog_fields(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}

        invalid = (
            (
                "account_get_bills",
                {"market": "spot", "trading_mode": "live", "bill_type": "income"},
            ),
            (
                "account_get_bills",
                {"market": "futures", "trading_mode": "live", "bill_type": "funding"},
            ),
            (
                "account_get_orders",
                {"market": "futures", "trading_mode": "live", "status": "single", "client_order_id": "client-1"},
            ),
            (
                "account_get_orders",
                {"market": "spot", "trading_mode": "live", "status": "history", "client_order_id": "client-1"},
            ),
            (
                "account_get_trades",
                {"market": "spot", "trading_mode": "live", "page": "1"},
            ),
        )
        for tool_name, arguments in invalid:
            with self.subTest(tool=tool_name, arguments=arguments):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, tools[tool_name]["inputSchema"])

    def test_account_schemas_reject_fields_that_endpoint_builders_would_drop(self):
        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        with self.assertRaises(SchemaValidationError):
            validate_tool_arguments(
                {
                    "market": "spot",
                    "trading_mode": "live",
                    "status": "open",
                    "order_id": "1",
                },
                tools["account_get_orders"]["inputSchema"],
            )

    def test_partner_schemas_keep_typed_boundaries_without_public_context(self):
        from jsonschema import Draft202012Validator

        from weex_mcp.schema_validation import SchemaValidationError, validate_tool_arguments
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry(enabled_modules={"partner"}).list_tools()}
        self.assertEqual(len(tools), 7)
        for name, tool in tools.items():
            with self.subTest(name=name):
                schema = tool["inputSchema"]
                Draft202012Validator.check_schema(schema)
                self.assertFalse(schema["additionalProperties"])
                self.assertNotIn("credential", schema["properties"])
                self.assertNotIn("expected_environment", schema["properties"])

        common = tools["partner_get_affiliate_uids"]["inputSchema"]
        validate_tool_arguments(
            {
                "uid": "1",
                "start_time": "0",
                "end_time": "9223372036854775807",
                "page": "1",
                "page_size": "100",
            },
            common,
        )
        validate_tool_arguments({"page": "9223372036854775808"}, common)
        for arguments in (
            {"uid": "0"},
            {"uid": "01"},
            {"uid": "9223372036854775808"},
            {"start_time": "1"},
            {"page": "0"},
            {"page_size": "101"},
        ):
            with self.subTest(schema="common", arguments=arguments):
                with self.assertRaises(SchemaValidationError):
                    validate_tool_arguments(arguments, common)

        commission = tools["partner_get_affiliate_commission"]["inputSchema"]
        validate_tool_arguments(
            {"coin": "BTC", "product_type": "FUTURES"},
            commission,
        )
        for field, value in (("coin", "ETH"), ("product_type", "MARGIN")):
            with self.assertRaises(SchemaValidationError):
                validate_tool_arguments({field: value}, commission)

        sub_channel = tools["partner_query_sub_channel_transactions"]["inputSchema"]
        validate_tool_arguments(
            {
                "product_type": "SPOT",
                "start_time": "2026-01-01",
                "end_time": "2026-01-02",
            },
            sub_channel,
        )
        validate_tool_arguments(
            {
                "product_type": "FUTURES",
                "start_time": None,
                "end_time": None,
            },
            sub_channel,
        )
        for arguments in (
            {"product_type": "SPOT", "start_time": None, "end_time": "2026-01-02"},
            {"product_type": "SPOT", "start_time": "2026-01-01", "end_time": None},
            {"product_type": "SPOT", "start_time": "1735689600000", "end_time": "1735776000000"},
        ):
            with self.assertRaises(SchemaValidationError):
                validate_tool_arguments(arguments, sub_channel)

        verify = tools["partner_verify_referrals"]["inputSchema"]
        validate_tool_arguments(
            {"user_ids": [str(value) for value in range(1, 101)]},
            verify,
        )
        for user_ids in (
            [],
            ["1", "1"],
            ["0"],
            [str(value) for value in range(1, 102)],
        ):
            with self.assertRaises(SchemaValidationError):
                validate_tool_arguments({"user_ids": user_ids}, verify)

        assets = tools["partner_get_referral_assets"]["inputSchema"]
        self.assertEqual(assets["required"], ["user_id", "start_time", "end_time"])
        validate_tool_arguments(
            {
                "user_id": "1",
                "start_time": "2026-01-01",
                "end_time": "2026-01-31",
            },
            assets,
        )
        with self.assertRaises(SchemaValidationError):
            validate_tool_arguments(
                {
                    "user_id": "1",
                    "start_time": "2026-1-1",
                    "end_time": "2026-01-31",
                },
                assets,
            )

        deal = tools["partner_get_referral_deal_data"]["inputSchema"]
        self.assertEqual(deal["required"], ["start_time", "end_time"])
        self.assertNotIn("maxItems", deal["properties"]["user_ids"])
        validate_tool_arguments(
            {
                "user_ids": [str(value) for value in range(1, 102)],
                "start_time": "2026-01-01",
                "end_time": "2026-01-31",
            },
            deal,
        )

    def test_partner_referral_schemas_describe_required_calendar_date_pairs(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry(enabled_modules={"partner"}).list_tools()}
        for name in ("partner_get_referral_assets", "partner_get_referral_deal_data"):
            properties = tools[name]["inputSchema"]["properties"]
            with self.subTest(name=name, field="start_time"):
                self.assertEqual(
                    properties["start_time"]["description"],
                    "Required start date in YYYY-MM-DD format. Supply both start_time and end_time.",
                )
            with self.subTest(name=name, field="end_time"):
                self.assertEqual(
                    properties["end_time"]["description"],
                    "Required end date in YYYY-MM-DD format. Must be on or after start_time.",
                )

    def test_partner_referral_schemas_distinguish_required_uid_and_optional_uid_filter(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry(enabled_modules={"partner"}).list_tools()}
        asset_uid = tools["partner_get_referral_assets"]["inputSchema"]["properties"]["user_id"]
        deal_uids = tools["partner_get_referral_deal_data"]["inputSchema"]["properties"]["user_ids"]
        with self.subTest(field="user_id"):
            self.assertEqual(
                asset_uid["description"],
                "Required direct-user UID as a canonical positive signed 64-bit decimal string.",
            )
        with self.subTest(field="user_ids"):
            self.assertEqual(
                deal_uids["description"],
                "Optional filter: a non-empty list of referral UIDs as canonical positive signed 64-bit decimal strings.",
            )
        with self.subTest(field="user_ids items"):
            self.assertEqual(
                deal_uids["items"]["description"],
                "Referral UID as a canonical positive signed 64-bit decimal string.",
            )
