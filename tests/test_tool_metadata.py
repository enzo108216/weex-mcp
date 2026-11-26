import unittest


class ToolMetadataContractTests(unittest.TestCase):
    def test_every_tool_has_self_describing_metadata_and_output_schema(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = build_default_registry().list_tools()
        self.assertEqual(len(tools), 40)
        for tool in tools:
            with self.subTest(tool=tool["name"]):
                self.assertIsInstance(tool.get("title"), str)
                self.assertTrue(tool["title"])
                self.assertIsInstance(tool.get("outputSchema"), dict)
                self.assertEqual(tool["outputSchema"]["type"], "object")
                self.assertIn("ok", tool["outputSchema"]["required"])
                annotations = tool.get("annotations")
                self.assertIsInstance(annotations, dict)
                for field in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                    self.assertIsInstance(annotations.get(field), bool)

    def test_direct_trade_tools_publish_non_idempotent_write_annotations(self):
        from weex_mcp.tool_registry import build_default_registry

        tools = {tool["name"]: tool for tool in build_default_registry().list_tools()}
        for name in (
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
        ):
            self.assertTrue(tools[name]["annotations"]["destructiveHint"])
            self.assertFalse(tools[name]["annotations"]["readOnlyHint"])
            self.assertFalse(tools[name]["annotations"]["idempotentHint"])

    def test_top_level_fields_have_client_facing_descriptions(self):
        from weex_mcp.tool_registry import build_default_registry

        for tool in build_default_registry().list_tools():
            properties = tool["inputSchema"].get("properties", {})
            with self.subTest(tool=tool["name"]):
                self.assertNotEqual(tool["title"], tool["name"])
                for field in ("market", "trading_mode", "credential"):
                    if field in properties:
                        self.assertTrue(properties[field].get("description"))

                self.assertTrue(
                    all(isinstance(schema.get("description"), str) and schema["description"].strip() for schema in properties.values()),
                    "every top-level input field must be described for MCP clients",
                )

    def test_private_tools_do_not_describe_public_credentials(self):
        from weex_mcp.tool_registry import build_default_registry

        for tool in build_default_registry().list_tools():
            module = tool["_meta"]["com.weex/mcp"]["module"]
            if module in {"account", "partner", "trade"}:
                with self.subTest(tool=tool["name"]):
                    self.assertNotIn(
                        "credential",
                        tool["inputSchema"].get("properties", {}),
                    )

    def test_input_and_output_schemas_are_valid_draft_2020_12(self):
        from jsonschema import Draft202012Validator

        from weex_mcp.tool_registry import build_default_registry

        for tool in build_default_registry().list_tools():
            with self.subTest(tool=tool["name"]):
                Draft202012Validator.check_schema(tool["inputSchema"])
                Draft202012Validator.check_schema(tool["outputSchema"])
                validator = Draft202012Validator(tool["outputSchema"])
                if tool["name"].startswith("trade_"):
                    validator.validate(
                        {
                            "ok": False,
                            "action": tool["name"].removeprefix("trade_"),
                            "outcome": {
                                "class": "invocation_rejected",
                                "write_attempted": False,
                                "grant_disposition": "unchanged",
                            },
                            "error": {
                                "code": "execution_not_authorized",
                                "message": "A matching host execution grant is required.",
                                "category": "authorization",
                                "retryable": False,
                            },
                        }
                    )
                else:
                    validator.validate({"ok": True, "data": {}})
                    validator.validate({"ok": False, "error": {"code": "invalid_arguments", "message": "Invalid."}})

    def test_direct_trade_rejection_matches_advertised_output_schema(self):
        from jsonschema import Draft202012Validator
        from tests.context_helpers import authenticated_context

        from weex_mcp.adapters.trade_guard import FailClosedTradeAdapter
        from weex_mcp.service import build_default_service

        service = build_default_service(
            trade_enabled=True,
            trade_adapter=FailClosedTradeAdapter(),
        )
        response = service.handle_jsonrpc(
            {
                "jsonrpc": "2.0",
                "id": "direct-output-schema",
                "method": "tools/call",
                "params": {
                    "name": "trade_place_order",
                    "arguments": {
                        "market": "spot",
                        "trading_mode": "live",
                        "symbol": "BTCUSDT",
                        "side": "BUY",
                        "order_type": "MARKET",
                        "quantity": "1",
                        "client_order_id": "schema-preview-1",
                    },
                },
            },
            protocol_version="2025-11-25",
            context=authenticated_context(execution_grant=None),
        )
        tools = {tool["name"]: tool for tool in service.registry.list_tools()}

        Draft202012Validator(tools["trade_place_order"]["outputSchema"]).validate(
            response["result"]["structuredContent"]
        )


if __name__ == "__main__":
    unittest.main()
