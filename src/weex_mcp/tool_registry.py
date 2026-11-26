from __future__ import annotations

from collections.abc import Iterable
from copy import deepcopy
from dataclasses import dataclass
from typing import Any

_CANONICAL_NONNEGATIVE_INTEGER_PATTERN = r"^(?:0|[1-9][0-9]*)$"
_CANONICAL_POSITIVE_INTEGER_PATTERN = r"^[1-9][0-9]*$"
_LONG_MAX = 9_223_372_036_854_775_807
_INTEGER_MAX = 2_147_483_647
_DAY_MS = 24 * 60 * 60 * 1000
_FUTURES_ORDER_HISTORY_MAX_RANGE_MS = 90 * _DAY_MS
_FUTURES_INCOME_MAX_RANGE_MS = 100 * _DAY_MS
_FUTURES_TRADE_MAX_RANGE_MS = 7 * _DAY_MS
_DECIMAL_STRING_PATTERN = r"^\s*[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?\s*$"
_OAUTH_SAFE_STRING_PATTERN = r"^[A-Za-z0-9._~-]+$"
_MODULE_NAMES = frozenset({"broker", "market", "account", "partner", "trade"})
_DEFAULT_MODULE_NAMES = frozenset({"broker", "market", "account", "trade"})
_CREDENTIAL_MODE_ORDER = ("credential_ref", "encrypted_envelope", "plaintext")
_CREDENTIAL_MODES = frozenset(_CREDENTIAL_MODE_ORDER)


_MCP_TOOL_OUTPUT_SCHEMA: dict[str, Any] = {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "WEEX MCP tool result",
    "description": "Standard result envelope returned in structuredContent.",
    "type": "object",
    "required": ["ok"],
    "properties": {
        "ok": {"type": "boolean", "description": "Whether the tool completed successfully."},
        "data": {"description": "Tool-specific result data. The shape follows the selected endpoint."},
        "error": {
            "type": "object",
            "required": ["code", "message"],
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {},
            },
            "additionalProperties": True,
        },
        "audit": {"type": "object", "description": "Redacted request audit metadata, when applicable."},
        "request_id": {"type": "string"},
        "preview_id": {"type": "string"},
        "expires_at": {"type": "integer", "minimum": 0},
        "summary": {"type": "object"},
        "risk": {"type": "object"},
        "user_confirmation": {"type": "object"},
        "clarification_required": {"type": "boolean"},
        "clarification_prompt": {"type": "string"},
        "outcome": {
            "type": "object",
            "required": ["class", "write_attempted", "action"],
            "properties": {
                "class": {
                    "type": "string",
                    "enum": ["not_sent", "definitive_rejection", "accepted", "unknown", "partial"],
                },
                "write_attempted": {"type": "boolean"},
                "action": {"type": "string", "minLength": 1},
                "client_order_id": {"type": "string", "minLength": 1},
                "operation_reference": {"type": "string", "minLength": 1},
                "reconcile_identity": {"type": "string", "minLength": 1},
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "items": {
                        "type": "object",
                        "required": ["class", "write_attempted", "action"],
                        "properties": {
                            "class": {
                                "type": "string",
                                "enum": ["not_sent", "definitive_rejection", "accepted", "unknown"],
                            },
                            "write_attempted": {"type": "boolean"},
                            "action": {"type": "string", "minLength": 1},
                            "client_order_id": {"type": "string", "minLength": 1},
                            "operation_reference": {"type": "string", "minLength": 1},
                            "reconcile_identity": {"type": "string", "minLength": 1},
                            "error_code": {
                                "type": "string",
                                "pattern": r"^[A-Za-z0-9_.:-]{1,64}$",
                            },
                        },
                        "anyOf": [
                            {"required": ["client_order_id"]},
                            {"required": ["operation_reference"]},
                            {"required": ["reconcile_identity"]},
                        ],
                        "additionalProperties": False,
                    },
                },
            },
            "additionalProperties": False,
        },
    },
    "additionalProperties": True,
}


_TOOL_TITLES = {
    "broker_oauth_generate_authorization_url": "Generate Broker OAuth authorization URL",
    "broker_oauth_exchange_code_for_api_key": "Exchange Broker OAuth code for API key",
    "market_get_symbol_price": "Get symbol price",
    "market_get_server_time": "Get server time",
    "market_ping": "Test Spot connectivity",
    "market_get_depth": "Get order book depth",
    "market_get_klines": "Get candlestick data",
    "market_get_exchange_info": "Get exchange information",
    "market_get_ticker_24h": "Get 24-hour ticker statistics",
    "market_get_book_ticker": "Get best bid and ask quotes",
    "market_get_recent_trades": "Get recent public trades",
    "market_get_funding_rate": "Get futures funding rates",
    "market_get_open_interest": "Get futures open interest",
    "market_get_advanced_klines": "Get advanced futures K-lines",
    "market_get_catalog": "Get WEEX market catalogs",
    "account_get_balance": "Get account balance",
    "account_get_positions": "Get futures positions",
    "account_get_position": "Get one futures position",
    "account_get_orders": "Get account orders",
    "account_get_trades": "Get account trades",
    "account_get_bills": "Get account bills",
    "account_get_config": "Get account configuration",
    "account_get_commission_rate": "Get futures commission rate",
    "account_get_symbol_config": "Get futures symbol configuration",
    "account_get_conditional_orders": "Get futures conditional orders",
    "account_get_transfer_records": "Get Spot transfer records",
    "partner_get_affiliate_uids": "Get affiliate UIDs",
    "partner_get_channel_user_trade_and_asset": "Get channel user trade and asset data",
    "partner_get_affiliate_commission": "Get affiliate commission records",
    "partner_query_sub_channel_transactions": "Query sub-channel transactions",
    "partner_verify_referrals": "Verify referrals",
    "partner_get_referral_assets": "Get referral assets",
    "partner_get_referral_deal_data": "Get referral deal data",
    "trade_place_order": "Place order",
    "trade_cancel_order": "Cancel order",
    "trade_update_leverage": "Update leverage",
    "trade_set_margin_mode": "Set margin mode",
    "trade_place_batch_orders": "Place batch orders",
    "trade_cancel_batch_orders": "Cancel batch orders",
    "trade_cancel_open_orders": "Cancel open orders",
    "trade_place_conditional_order": "Place conditional order",
    "trade_cancel_conditional_order": "Cancel conditional order",
    "trade_place_tp_sl": "Place take-profit or stop-loss",
    "trade_modify_tp_sl": "Modify take-profit or stop-loss",
    "trade_close_positions": "Close positions",
    "trade_adjust_position_margin": "Adjust position margin",
    "trade_set_auto_append_margin": "Set auto-append margin",
}


_FIELD_DESCRIPTIONS = {
    "client_id": "WEEX Broker client identifier registered for the merchant.",
    "client_secret": "WEEX Broker client secret used only to sign the token exchange request.",
    "redirect_uri": "Registered OAuth callback URI; the token exchange must use the exact authorization value.",
    "oauth_security": "Complete caller-supplied OAuth state and PKCE group; omit the whole object for MCP generation.",
    "state": "Per-authorization anti-CSRF state value managed and later verified by the merchant.",
    "code_verifier": "PKCE verifier retained by the merchant and submitted during token exchange.",
    "code_challenge": "Base64URL-encoded SHA-256 digest of the PKCE code_verifier, without padding.",
    "code": "Authorization code returned to the merchant callback by WEEX.",
    "market": "WEEX market family: spot or futures.",
    "trading_mode": "Account or trading environment: live or demo.",
    "symbol": "Instrument symbol in the WEEX catalog, for example BTCUSDT.",
    "symbols": "Non-empty list of unique WEEX instrument symbols.",
    "symbol_status": "Spot symbol status filter: TRADING, HALT, or BREAK.",
    "price_type": "Futures price source: INDEX or MARK.",
    "interval": "K-line interval supported by the selected market.",
    "limit": "Maximum number of records requested, encoded as a decimal string.",
    "credential": (
        "Request-scoped WEEX credential. The default runtime path is plaintext; "
        "credential_ref and encrypted_envelope require a custom host resolver."
    ),
    "status": "Order query mode: open, history, or single.",
    "order_id": "WEEX order identifier.",
    "client_order_id": "Stable caller-supplied order identifier; maps to WEEX newClientOrderId for new orders.",
    "start_time": "Inclusive start timestamp in Unix milliseconds.",
    "end_time": "Inclusive end timestamp in Unix milliseconds.",
    "page": "Endpoint-specific page number, encoded as a decimal string.",
    "bill_type": "Bill endpoint family: account, funding, tax, or income.",
    "coin_id": "Spot bill coin identifier, encoded as a decimal string.",
    "asset": "Asset or coin filter used by the selected account endpoint.",
    "biz_type": "Spot bill business type filter.",
    "income_type": "Futures income type filter.",
    "month": "Spot tax month in YYYY-MM format.",
    "next_key_id": "Futures income pagination cursor identifier.",
    "next_key_time": "Futures income pagination cursor timestamp.",
    "from_type": "Source account type filter for Spot transfer records.",
    "after": "Return records created after this Unix millisecond timestamp.",
    "before": "Return records created before this Unix millisecond timestamp.",
    "mode": "Operation mode selected by this typed tool.",
    "kind": "Typed endpoint variant selected by this tool.",
    "catalog": "Catalog family to return: coins or API-tradable symbols.",
    "side": "Order side: BUY or SELL.",
    "order_type": "Order type: MARKET or LIMIT.",
    "quantity": "Positive order quantity as a decimal string.",
    "quantity_mode": "Quantity selection mode: exact or full_position.",
    "price": "Positive limit price as a decimal string.",
    "position_side": "Futures position side: LONG or SHORT; maps to WEEX positionSide.",
    "time_in_force": "Limit order execution policy supported by the selected market.",
    "tp_trigger_price": "Optional take-profit trigger price.",
    "sl_trigger_price": "Optional stop-loss trigger price.",
    "tp_working_type": "Take-profit trigger source: MARK_PRICE or CONTRACT_PRICE.",
    "sl_working_type": "Stop-loss trigger source: MARK_PRICE or CONTRACT_PRICE.",
    "preview_id": "Short-lived signed confirmation credential returned by the matching trade preview.",
    "approval_token": "Deprecated alias for preview_id accepted during client migration.",
    "confirmation": "Explicit confirmation object; accepted must be true.",
    "margin_mode": "Futures margin mode: cross or isolated.",
    "leverage": "Requested futures leverage as a positive decimal string.",
    "cross_leverage": "Explicit cross leverage as a positive decimal string.",
    "isolated_long_leverage": "Explicit isolated long leverage as a positive decimal string.",
    "isolated_short_leverage": "Explicit isolated short leverage as a positive decimal string.",
    "separated_type": "Futures margin mode API representation.",
    "orders": "Bound list of typed orders included in this batch request.",
    "order_ids": "Unique WEEX order IDs included in this batch cancellation.",
    "client_order_ids": "Unique caller order IDs included in this batch cancellation; maps to WEEX origClientOrderIds/origClientOrderIdList.",
    "order_kind": "Order family affected by a scoped cancellation: normal or conditional.",
    "scope": "Explicit mutation scope: one position/symbol or the whole account.",
    "acknowledge_all_symbols": "MCP-only acknowledgement required for an account-wide Futures cancellation.",
    "conditional_type": "Futures conditional order type.",
    "trigger_price": "Positive price that triggers the conditional or TP/SL action.",
    "client_algo_id": "Stable caller-supplied identifier for a new conditional or TP/SL order; maps to WEEX clientAlgoId.",
    "preset_take_profit_price": "Optional take-profit price attached to a conditional order.",
    "preset_stop_loss_price": "Optional stop-loss price attached to a conditional order.",
    "operation": "Typed operation performed by a combined preview/confirm tool.",
    "plan_type": "Standalone plan type: TAKE_PROFIT or STOP_LOSS.",
    "execute_price": "Execution price; zero or omission selects market execution where supported.",
    "trigger_price_type": "Trigger source: CONTRACT_PRICE or MARK_PRICE; maps to WEEX triggerPriceType.",
    "acknowledge_full_position": "Explicit acknowledgement required when TP/SL covers the full position.",
    "position_id": "WEEX futures position identifier.",
    "acknowledge_all_positions": "MCP-only acknowledgement required before closing all account positions.",
    "isolated_position_id": "WEEX isolated futures position identifier; maps to isolatedPositionId.",
    "amount": "Positive isolated-margin adjustment amount.",
    "adjustment": "Position-margin adjustment direction; maps to WEEX type=1 for increase and type=2 for decrease.",
    "enabled": "Whether isolated auto-append margin should be enabled; maps to WEEX autoAppendMargin.",
    "uid": "Optional invited-user UID as a canonical positive signed 64-bit decimal string.",
    "user_id": "Required direct-user UID as a canonical positive signed 64-bit decimal string.",
    "user_ids": "Non-empty list of canonical positive signed 64-bit UID strings.",
    "sub_uid": "Optional sub-affiliate UID as a canonical positive signed 64-bit decimal string.",
    "page_num": "Partner POST page number starting from 1, encoded as a decimal string.",
    "page_size": "Partner page size from 1 through 100, encoded as a decimal string.",
    "coin": "Partner commission coin filter: USDT or BTC.",
    "product_type": "Partner product family: SPOT or FUTURES.",
    "expected_environment": "Optional Partner environment binding: partner_production or partner_test.",
}


def _add_field_descriptions(schema: dict[str, Any]) -> None:
    """Add stable client-facing descriptions without changing validation rules."""
    for name, property_schema in schema.get("properties", {}).items():
        if isinstance(property_schema, dict):
            description = _FIELD_DESCRIPTIONS.get(name)
            if description:
                property_schema.setdefault("description", description)
            _add_field_descriptions(property_schema)
    for keyword in ("oneOf", "anyOf", "allOf"):
        for option in schema.get(keyword, []):
            if isinstance(option, dict):
                _add_field_descriptions(option)


def _default_annotations(*, module: str, name: str) -> dict[str, bool]:
    del module, name
    return {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": True,
    }


def _integer_string(*, minimum: int, maximum: int) -> dict[str, Any]:
    return {
        "type": "string",
        "pattern": _CANONICAL_NONNEGATIVE_INTEGER_PATTERN if minimum == 0 else _CANONICAL_POSITIVE_INTEGER_PATTERN,
        "x-weex-stringIntegerRange": {"minimum": minimum, "maximum": maximum},
    }


def _positive_decimal_string() -> dict[str, Any]:
    return {
        "type": "string",
        "minLength": 1,
        "pattern": _DECIMAL_STRING_PATTERN,
        "x-weex-positiveDecimal": True,
    }


def _nonnegative_decimal_string() -> dict[str, Any]:
    return {
        "type": "string",
        "minLength": 1,
        "pattern": _DECIMAL_STRING_PATTERN,
        "x-weex-nonnegativeDecimal": True,
    }


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    module: str
    permission: str
    description: str
    input_schema: dict[str, Any]
    title: str = ""
    output_schema: dict[str, Any] | None = None
    annotations: dict[str, bool] | None = None
    allow_sensitive_success: bool = False

    def to_mcp_tool(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "title": self.title or _TOOL_TITLES.get(self.name, self.name),
            "description": self.description,
            "inputSchema": self.input_schema,
            "outputSchema": self.output_schema or _MCP_TOOL_OUTPUT_SCHEMA,
            "annotations": self.annotations or _default_annotations(module=self.module, name=self.name),
            "_meta": {"com.weex/mcp": {"module": self.module, "permission": self.permission}},
        }


class ToolRegistry:
    def __init__(self, tools: list[ToolDefinition]):
        self._tools = {tool.name: tool for tool in tools}

    def list_tools(self) -> list[dict[str, Any]]:
        return [self._tools[name].to_mcp_tool() for name in sorted(self._tools)]

    def has_tool(self, name: str) -> bool:
        return name in self._tools

    def get_tool(self, name: str) -> ToolDefinition | None:
        return self._tools.get(name)


def _projection_values(
    values: Iterable[str] | None,
    *,
    supported: frozenset[str],
    field: str,
) -> frozenset[str]:
    if values is None:
        return supported
    if isinstance(values, (str, bytes)):
        raise ValueError(f"{field} must be a non-empty iterable of strings.")
    try:
        selected = frozenset(values)
    except TypeError:
        raise ValueError(f"{field} must be a non-empty iterable of strings.") from None
    if not selected:
        raise ValueError(f"{field} must not be empty.")
    if any(not isinstance(value, str) for value in selected):
        raise ValueError(f"{field} must contain only strings.")
    unknown = sorted(selected - supported)
    if unknown:
        raise ValueError(f"{field} contains unsupported values: {', '.join(unknown)}.")
    return selected


def _direct_object_schema(properties: dict[str, Any], *, required: list[str] | None=None, **keywords: Any) -> dict[str, Any]:
    schema: dict[str, Any] = {'type': 'object', 'additionalProperties': False, 'properties': properties}
    if required:
        schema['required'] = required
    schema.update(keywords)
    return schema

def _direct_canonical_id_schema() -> dict[str, Any]:
    return {'type': 'string', 'pattern': '^(0|[1-9][0-9]*)$'}

def _direct_nonempty_string_schema() -> dict[str, Any]:
    return {'type': 'string', 'minLength': 1}

def _direct_decimal_schema(*, positive: bool=False) -> dict[str, Any]:
    pattern = '^(?:0\\.[0-9]*[1-9]|[1-9][0-9]*(?:\\.[0-9]*[1-9])?)$' if positive else '^(?:0|[1-9][0-9]*(?:\\.[0-9]*[1-9])?|0\\.[0-9]*[1-9])$'
    return {'type': 'string', 'pattern': pattern}

def _direct_compatibility_schema() -> dict[str, Any]:
    return _direct_object_schema({'exchange_code': {'type': 'string', 'maxLength': 256}, 'exchange_message': {'type': 'string', 'maxLength': 1024}, 'request_time': {'type': 'integer', 'minimum': 0}, 'transact_time': {'type': 'integer', 'minimum': 0}, 'upstream_error_code': {'type': 'string', 'maxLength': 256}, 'upstream_error_message': {'type': 'string', 'maxLength': 1024}})

def _direct_error_schema() -> dict[str, Any]:
    return _direct_object_schema({'code': {'type': 'string', 'minLength': 1, 'maxLength': 256}, 'message': {'type': 'string', 'minLength': 1, 'maxLength': 1024}, 'category': {'type': 'string', 'enum': ['validation', 'authorization', 'stale_precondition', 'upstream_rejection', 'transport', 'schema', 'internal']}, 'retryable': {'type': 'boolean'}}, required=['code', 'message', 'category', 'retryable'])

def _direct_warning_schema() -> dict[str, Any]:
    return _direct_object_schema({'code': {'const': 'internal_projection_error'}, 'message': {'const': 'Accepted, but the full result projection was unavailable.'}}, required=['code', 'message'])

def _direct_request_identity_schema(*, required: list[str] | None=None) -> dict[str, Any]:
    return _direct_object_schema({'client_order_id': _direct_nonempty_string_schema(), 'order_id': _direct_canonical_id_schema(), 'client_algo_id': _direct_nonempty_string_schema(), 'position_id': _direct_canonical_id_schema(), 'symbol': _direct_nonempty_string_schema(), 'scope': {'type': 'string', 'enum': ['position', 'symbol', 'all']}, 'order_kind': {'type': 'string', 'enum': ['normal', 'conditional']}}, required=required)

def _direct_outcome_schema() -> dict[str, Any]:
    branches = [('invocation_rejected', False, 'unchanged'), ('not_sent', False, 'not_sent_terminal'), ('definitive_rejection', True, 'definitive_rejection'), ('accepted', True, 'accepted'), ('unknown', True, 'review_required'), ('partial', True, 'review_required')]
    return {'oneOf': [_direct_object_schema({'class': {'const': outcome_class}, 'write_attempted': {'const': write_attempted}, 'grant_disposition': {'const': disposition}}, required=['class', 'write_attempted', 'grant_disposition']) for outcome_class, write_attempted, disposition in branches]}

def _direct_reconciliation_schema() -> dict[str, Any]:
    safe_state_properties = {'market': {'type': 'string', 'enum': ['spot', 'futures']}, 'trading_mode': {'type': 'string', 'enum': ['live', 'demo']}, 'symbol': _direct_nonempty_string_schema(), 'order_id': _direct_canonical_id_schema(), 'client_order_id': _direct_nonempty_string_schema(), 'client_algo_id': _direct_nonempty_string_schema(), 'position_id': _direct_canonical_id_schema(), 'scope': {'type': 'string', 'enum': ['position', 'symbol', 'all']}, 'order_kind': {'type': 'string', 'enum': ['normal', 'conditional']}, 'status': _direct_nonempty_string_schema(), 'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'position_side': {'type': 'string', 'enum': ['LONG', 'SHORT']}, 'plan_type': {'type': 'string', 'enum': ['TAKE_PROFIT', 'STOP_LOSS']}, 'quantity_mode': {'type': 'string', 'enum': ['exact', 'full_position']}, 'enabled': {'type': 'boolean'}, 'amount': _direct_decimal_schema(positive=True), 'trigger_price': _direct_decimal_schema(positive=True), 'target': _direct_object_schema({'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'separated_type': {'type': 'string', 'enum': ['COMBINED', 'SEPARATED']}, 'position_side': {'type': 'string', 'enum': ['LONG', 'SHORT']}, 'leverage': _direct_decimal_schema(positive=True), 'cross_leverage': _direct_decimal_schema(positive=True), 'isolated_long_leverage': _direct_decimal_schema(positive=True), 'isolated_short_leverage': _direct_decimal_schema(positive=True), 'enabled': {'type': 'boolean'}})}
    selector = _direct_object_schema({'market': {'type': 'string', 'enum': ['spot', 'futures']}, 'scope': {'type': 'string', 'enum': ['position', 'symbol', 'all']}, 'order_kind': {'type': 'string', 'enum': ['normal', 'conditional']}, 'symbol': _direct_nonempty_string_schema(), 'order_id': _direct_canonical_id_schema(), 'client_order_id': _direct_nonempty_string_schema(), 'client_algo_id': _direct_nonempty_string_schema(), 'position_id': _direct_canonical_id_schema(), 'adjustment': {'type': 'string', 'enum': ['increase', 'decrease']}, 'amount': _direct_decimal_schema(positive=True)})
    query = _direct_object_schema({'strategy': {'type': 'string', 'enum': ['query_exact_identity', 'query_state']}, 'read_tool': _direct_nonempty_string_schema(), 'arguments': _direct_object_schema(dict(safe_state_properties)), 'expected': _direct_object_schema(dict(safe_state_properties)), 'identity': {'$ref': '#/schema_components/request_identity'}, 'completeness': {'type': 'string', 'enum': ['deterministic', 'state_based', 'partial']}}, required=['strategy', 'read_tool', 'arguments', 'expected', 'identity', 'completeness'])
    manual = _direct_object_schema({'strategy': {'const': 'manual_review'}, 'reason': {'type': 'string', 'enum': ['dynamic_execution_set', 'concurrent_delta_causality', 'missing_unique_operation_identity', 'partial_unknown_items', 'post_send_state_ambiguous']}, 'selector': selector, 'identity': {'$ref': '#/schema_components/request_identity'}, 'completeness': {'const': 'unprovable'}}, required=['strategy', 'reason', 'selector', 'identity', 'completeness'])
    per_item = _direct_object_schema({'strategy': {'const': 'per_item'}, 'completeness': {'const': 'partial'}, 'items': {'type': 'array', 'minItems': 1, 'items': _direct_object_schema({'index': {'type': 'integer', 'minimum': 0}, 'identity': {'$ref': '#/schema_components/request_identity'}, 'reconciliation': {'oneOf': [{'$ref': '#/schema_components/reconciliation/$defs/query'}, {'$ref': '#/schema_components/reconciliation/$defs/manual'}]}}, required=['index', 'identity', 'reconciliation'])}}, required=['strategy', 'completeness', 'items'])
    return {'$defs': {'query': query, 'manual': manual, 'per_item': per_item}, 'oneOf': [{'$ref': '#/schema_components/reconciliation/$defs/query'}, {'$ref': '#/schema_components/reconciliation/$defs/manual'}, {'$ref': '#/schema_components/reconciliation/$defs/per_item'}]}

def _direct_batch_item_schema() -> dict[str, Any]:
    item_outcome = _direct_object_schema({'class': {'type': 'string', 'enum': ['accepted', 'definitive_rejection', 'unknown']}, 'write_attempted': {'const': True}}, required=['class', 'write_attempted'])
    schema = _direct_object_schema({'index': {'type': 'integer', 'minimum': 0}, 'request_identity': {'$ref': '#/schema_components/request_identity'}, 'outcome': item_outcome, 'status': {'type': 'string', 'enum': ['accepted', 'accepted_noop', 'definitive_rejection', 'unknown']}, 'upstream_order_id': _direct_canonical_id_schema(), 'final_order_status': _direct_nonempty_string_schema(), 'error': _direct_error_schema(), 'reconciliation': {'$ref': '#/schema_components/reconciliation'}, 'compatibility': _direct_compatibility_schema()}, required=['index', 'request_identity', 'outcome', 'status'])
    schema['oneOf'] = [{'properties': {'outcome': {'properties': {'class': {'const': 'accepted'}}}, 'status': {'enum': ['accepted', 'accepted_noop']}}, **_direct_forbidden_properties('error')}, {'properties': {'outcome': {'properties': {'class': {'const': 'definitive_rejection'}}}, 'status': {'const': 'definitive_rejection'}, 'error': {'properties': {'retryable': {'const': False}}, 'required': ['retryable']}}, 'required': ['error']}, {'properties': {'outcome': {'properties': {'class': {'const': 'unknown'}}}, 'status': {'const': 'unknown'}, 'error': {'properties': {'retryable': {'const': False}}, 'required': ['retryable']}}, 'required': ['error', 'reconciliation']}]
    return schema

def _direct_forbidden_properties(*names: str) -> dict[str, Any]:
    return {'not': {'anyOf': [{'required': [name]} for name in names]}}

def _direct_market_mode_properties(*, markets: list[str], modes: list[str]) -> dict[str, Any]:
    return {'market': {'type': 'string', 'enum': markets}, 'trading_mode': {'type': 'string', 'enum': modes}}

def _direct_place_order_fields(*, include_market_mode: bool) -> dict[str, Any]:
    properties: dict[str, Any] = {'symbol': _direct_nonempty_string_schema(), 'side': {'type': 'string', 'enum': ['BUY', 'SELL']}, 'order_type': {'type': 'string', 'enum': ['MARKET', 'LIMIT']}, 'quantity': _direct_decimal_schema(positive=True), 'client_order_id': _direct_nonempty_string_schema(), 'price': _direct_decimal_schema(positive=True), 'time_in_force': {'type': 'string', 'enum': ['GTC', 'IOC', 'FOK', 'POST_ONLY']}, 'position_side': {'type': 'string', 'enum': ['LONG', 'SHORT']}, 'tp_trigger_price': _direct_decimal_schema(positive=True), 'sl_trigger_price': _direct_decimal_schema(positive=True), 'tp_working_type': {'type': 'string', 'enum': ['MARK_PRICE', 'CONTRACT_PRICE']}, 'sl_working_type': {'type': 'string', 'enum': ['MARK_PRICE', 'CONTRACT_PRICE']}}
    if include_market_mode:
        properties = {**_direct_market_mode_properties(markets=['spot', 'futures'], modes=['live', 'demo']), **properties}
    return properties

def _direct_place_order_leg_schema(market: str) -> dict[str, Any]:
    properties = _direct_place_order_fields(include_market_mode=False)
    required = ['symbol', 'side', 'order_type', 'quantity', 'client_order_id']
    market_rules: list[dict[str, Any]] = []
    if market == 'spot':
        properties['time_in_force'] = {'type': 'string', 'enum': ['GTC', 'IOC', 'FOK']}
        market_rules.append(_direct_forbidden_properties('position_side', 'tp_trigger_price', 'sl_trigger_price', 'tp_working_type', 'sl_working_type'))
    else:
        required.append('position_side')
    order_type_rule = {'oneOf': [{'properties': {'order_type': {'const': 'MARKET'}}, 'required': ['order_type'], **_direct_forbidden_properties('price', 'time_in_force')}, {'properties': {'order_type': {'const': 'LIMIT'}}, 'required': ['order_type', 'price', 'time_in_force']}]}
    working_type_rules = [{'if': {'required': [working_type]}, 'then': {'required': [trigger]}} for working_type, trigger in (('tp_working_type', 'tp_trigger_price'), ('sl_working_type', 'sl_trigger_price'))]
    return _direct_object_schema(properties, required=required, allOf=[*market_rules, order_type_rule, *working_type_rules])

def _direct_input_schema(tool_name: str) -> dict[str, Any]:
    if tool_name == 'trade_place_order':
        properties = _direct_place_order_fields(include_market_mode=True)
        return _direct_object_schema(properties, required=['market', 'trading_mode', 'symbol', 'side', 'order_type', 'quantity', 'client_order_id'], allOf=[{'if': {'properties': {'market': {'const': 'spot'}}, 'required': ['market']}, 'then': {'properties': {'trading_mode': {'const': 'live'}, 'time_in_force': {'type': 'string', 'enum': ['GTC', 'IOC', 'FOK']}}, **_direct_forbidden_properties('position_side', 'tp_trigger_price', 'sl_trigger_price', 'tp_working_type', 'sl_working_type')}}, {'if': {'properties': {'market': {'const': 'futures'}}, 'required': ['market']}, 'then': {'required': ['position_side']}}, {'oneOf': [{'properties': {'order_type': {'const': 'MARKET'}}, 'required': ['order_type'], **_direct_forbidden_properties('price', 'time_in_force')}, {'properties': {'order_type': {'const': 'LIMIT'}}, 'required': ['order_type', 'price', 'time_in_force']}]}, {'if': {'required': ['tp_working_type']}, 'then': {'required': ['tp_trigger_price']}}, {'if': {'required': ['sl_working_type']}, 'then': {'required': ['sl_trigger_price']}}])
    if tool_name == 'trade_cancel_order':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['spot', 'futures'], modes=['live']), 'order_id': _direct_canonical_id_schema(), 'client_order_id': _direct_nonempty_string_schema()}, required=['market', 'trading_mode'], oneOf=[{'required': ['order_id'], **_direct_forbidden_properties('client_order_id')}, {'required': ['client_order_id'], **_direct_forbidden_properties('order_id')}])
    if tool_name == 'trade_update_leverage':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'symbol': _direct_nonempty_string_schema(), 'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'position_side': {'type': 'string', 'enum': ['LONG', 'SHORT']}, 'leverage': _direct_decimal_schema(positive=True), 'cross_leverage': _direct_decimal_schema(positive=True), 'isolated_long_leverage': _direct_decimal_schema(positive=True), 'isolated_short_leverage': _direct_decimal_schema(positive=True)}, required=['market', 'trading_mode', 'symbol'], oneOf=[{'properties': {'margin_mode': {'const': 'CROSS'}}, 'required': ['margin_mode', 'leverage'], **_direct_forbidden_properties('position_side', 'cross_leverage', 'isolated_long_leverage', 'isolated_short_leverage')}, {'properties': {'margin_mode': {'const': 'ISOLATED'}}, 'required': ['margin_mode', 'position_side', 'leverage'], **_direct_forbidden_properties('cross_leverage', 'isolated_long_leverage', 'isolated_short_leverage')}, {'anyOf': [{'required': ['cross_leverage']}, {'required': ['isolated_long_leverage']}, {'required': ['isolated_short_leverage']}], **_direct_forbidden_properties('position_side', 'leverage')}])
    if tool_name == 'trade_set_margin_mode':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'symbol': _direct_nonempty_string_schema(), 'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'separated_type': {'type': 'string', 'enum': ['COMBINED', 'SEPARATED']}}, required=['market', 'trading_mode', 'symbol', 'margin_mode'])
    if tool_name == 'trade_place_batch_orders':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['spot', 'futures'], modes=['live']), 'orders': {'type': 'array', 'minItems': 1, 'items': {'type': 'object'}}}, required=['market', 'trading_mode', 'orders'], allOf=[{'if': {'properties': {'market': {'const': 'spot'}}, 'required': ['market']}, 'then': {'properties': {'orders': {'type': 'array', 'minItems': 1, 'maxItems': 10, 'items': _direct_place_order_leg_schema('spot')}}}}, {'if': {'properties': {'market': {'const': 'futures'}}, 'required': ['market']}, 'then': {'properties': {'orders': {'type': 'array', 'minItems': 1, 'maxItems': 5, 'items': _direct_place_order_leg_schema('futures')}}}}])
    if tool_name == 'trade_cancel_batch_orders':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['spot', 'futures'], modes=['live']), 'order_ids': {'type': 'array', 'minItems': 1, 'maxItems': 10, 'uniqueItems': True, 'items': _direct_canonical_id_schema()}, 'client_order_ids': {'type': 'array', 'minItems': 1, 'maxItems': 10, 'uniqueItems': True, 'items': _direct_nonempty_string_schema()}}, required=['market', 'trading_mode'], oneOf=[{'required': ['order_ids'], **_direct_forbidden_properties('client_order_ids')}, {'required': ['client_order_ids'], **_direct_forbidden_properties('order_ids')}])
    if tool_name == 'trade_cancel_open_orders':
        properties = {**_direct_market_mode_properties(markets=['spot', 'futures'], modes=['live']), 'order_kind': {'type': 'string', 'enum': ['normal', 'conditional']}, 'scope': {'type': 'string', 'enum': ['symbol', 'all']}, 'symbol': _direct_nonempty_string_schema()}
        return _direct_object_schema(properties, required=['market', 'trading_mode', 'order_kind', 'scope'], oneOf=[{'properties': {'market': {'const': 'spot'}, 'order_kind': {'const': 'normal'}, 'scope': {'const': 'symbol'}}, 'required': ['symbol']}, {'properties': {'market': {'const': 'futures'}, 'scope': {'const': 'symbol'}}, 'required': ['symbol']}, {'properties': {'market': {'const': 'futures'}, 'scope': {'const': 'all'}}, **_direct_forbidden_properties('symbol')}])
    if tool_name == 'trade_place_conditional_order':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'symbol': _direct_nonempty_string_schema(), 'side': {'type': 'string', 'enum': ['BUY', 'SELL']}, 'position_side': {'type': 'string', 'enum': ['LONG', 'SHORT']}, 'conditional_type': {'type': 'string', 'enum': ['STOP', 'TAKE_PROFIT', 'STOP_MARKET', 'TAKE_PROFIT_MARKET']}, 'quantity': _direct_decimal_schema(positive=True), 'trigger_price': _direct_decimal_schema(positive=True), 'client_algo_id': _direct_nonempty_string_schema(), 'price': _direct_decimal_schema(positive=True), 'preset_take_profit_price': _direct_decimal_schema(positive=True), 'preset_stop_loss_price': _direct_decimal_schema(positive=True), 'tp_working_type': {'type': 'string', 'enum': ['MARK_PRICE', 'CONTRACT_PRICE']}, 'sl_working_type': {'type': 'string', 'enum': ['MARK_PRICE', 'CONTRACT_PRICE']}}, required=['market', 'trading_mode', 'symbol', 'side', 'position_side', 'conditional_type', 'quantity', 'trigger_price', 'client_algo_id'], allOf=[{'if': {'properties': {'conditional_type': {'enum': ['STOP', 'TAKE_PROFIT']}}}, 'then': {'required': ['price']}, 'else': _direct_forbidden_properties('price')}, {'if': {'required': ['tp_working_type']}, 'then': {'required': ['preset_take_profit_price']}}, {'if': {'required': ['sl_working_type']}, 'then': {'required': ['preset_stop_loss_price']}}])
    if tool_name == 'trade_cancel_conditional_order':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'order_id': _direct_canonical_id_schema()}, required=['market', 'trading_mode', 'order_id'])
    if tool_name == 'trade_place_tp_sl':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'symbol': _direct_nonempty_string_schema(), 'client_algo_id': _direct_nonempty_string_schema(), 'plan_type': {'type': 'string', 'enum': ['TAKE_PROFIT', 'STOP_LOSS']}, 'trigger_price': _direct_decimal_schema(positive=True), 'position_side': {'type': 'string', 'enum': ['LONG', 'SHORT']}, 'quantity_mode': {'type': 'string', 'enum': ['exact', 'full_position']}, 'quantity': _direct_decimal_schema(positive=True), 'execute_price': _direct_decimal_schema(), 'trigger_price_type': {'type': 'string', 'enum': ['MARK_PRICE', 'CONTRACT_PRICE']}}, required=['market', 'trading_mode', 'symbol', 'client_algo_id', 'plan_type', 'trigger_price', 'position_side', 'quantity_mode'], oneOf=[{'properties': {'quantity_mode': {'const': 'exact'}}, 'required': ['quantity']}, {'properties': {'quantity_mode': {'const': 'full_position'}, 'execute_price': {'const': '0'}}, **_direct_forbidden_properties('quantity')}])
    if tool_name == 'trade_modify_tp_sl':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'order_id': _direct_canonical_id_schema(), 'trigger_price': _direct_decimal_schema(positive=True), 'execute_price': _direct_decimal_schema(), 'trigger_price_type': {'type': 'string', 'enum': ['MARK_PRICE', 'CONTRACT_PRICE']}}, required=['market', 'trading_mode', 'order_id', 'trigger_price'])
    if tool_name == 'trade_close_positions':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'scope': {'type': 'string', 'enum': ['position', 'symbol', 'all']}, 'position_id': _direct_canonical_id_schema(), 'symbol': _direct_nonempty_string_schema()}, required=['market', 'trading_mode', 'scope'], oneOf=[{'properties': {'scope': {'const': 'position'}}, 'required': ['position_id']}, {'properties': {'scope': {'const': 'symbol'}}, 'required': ['symbol'], **_direct_forbidden_properties('position_id')}, {'properties': {'scope': {'const': 'all'}}, **_direct_forbidden_properties('position_id', 'symbol')}])
    if tool_name == 'trade_adjust_position_margin':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'isolated_position_id': _direct_canonical_id_schema(), 'amount': _direct_decimal_schema(positive=True), 'adjustment': {'type': 'string', 'enum': ['increase', 'decrease']}}, required=['market', 'trading_mode', 'isolated_position_id', 'amount', 'adjustment'])
    if tool_name == 'trade_set_auto_append_margin':
        return _direct_object_schema({**_direct_market_mode_properties(markets=['futures'], modes=['live']), 'position_id': _direct_canonical_id_schema(), 'enabled': {'type': 'boolean'}}, required=['market', 'trading_mode', 'position_id', 'enabled'])
    raise ValueError(f'unknown Direct tool: {tool_name}')

def _direct_tool_reconciliation_schema(tool_name: str) -> dict[str, Any]:
    fields = {'market': {'type': 'string', 'enum': ['spot', 'futures']}, 'trading_mode': {'type': 'string', 'enum': ['live', 'demo']}, 'symbol': _direct_nonempty_string_schema(), 'order_id': _direct_canonical_id_schema(), 'client_order_id': _direct_nonempty_string_schema(), 'client_algo_id': _direct_nonempty_string_schema(), 'position_id': _direct_canonical_id_schema(), 'scope': {'type': 'string', 'enum': ['position', 'symbol', 'all']}, 'order_kind': {'type': 'string', 'enum': ['normal', 'conditional']}, 'status': _direct_nonempty_string_schema(), 'trigger_price': _direct_decimal_schema(positive=True), 'enabled': {'type': 'boolean'}, 'adjustment': {'type': 'string', 'enum': ['increase', 'decrease']}, 'amount': _direct_decimal_schema(positive=True)}

    def exact_id_schema() -> dict[str, Any]:
        schema = _direct_object_schema({'order_id': fields['order_id'], 'client_order_id': fields['client_order_id']})
        schema['oneOf'] = [{'required': ['order_id'], **_direct_forbidden_properties('client_order_id')}, {'required': ['client_order_id'], **_direct_forbidden_properties('order_id')}]
        return schema

    def closed(names: list[str], required: list[str]) -> dict[str, Any]:
        return _direct_object_schema({name: fields[name] for name in names}, required=required)

    def identity(*names: str) -> dict[str, Any]:
        return _direct_object_schema({name: fields[name] for name in names}, required=list(names))

    def query(strategy: str, read_tool: str, completeness: str, arguments: dict[str, Any], expected: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
        return {'allOf': [{'$ref': '#/schema_components/reconciliation/$defs/query'}, {'properties': {'strategy': {'const': strategy}, 'read_tool': {'const': read_tool}, 'completeness': {'const': completeness}, 'arguments': arguments, 'expected': expected, 'identity': identity}}]}

    def manual(reasons: list[str], selector: dict[str, Any], identity: dict[str, Any]) -> dict[str, Any]:
        return {'allOf': [{'$ref': '#/schema_components/reconciliation/$defs/manual'}, {'properties': {'reason': {'enum': reasons}, 'selector': selector, 'identity': identity}}]}
    place_query = query('query_exact_identity', 'account_get_orders', 'deterministic', closed(['market', 'trading_mode', 'symbol', 'client_order_id'], ['market', 'trading_mode', 'symbol', 'client_order_id']), closed(['symbol', 'client_order_id'], ['symbol', 'client_order_id']), identity('client_order_id'))
    cancel_identity = exact_id_schema()
    cancel_query = query('query_exact_identity', 'account_get_orders', 'state_based', _direct_object_schema({'market': fields['market'], 'trading_mode': fields['trading_mode'], 'order_id': fields['order_id'], 'client_order_id': fields['client_order_id']}, required=['market', 'trading_mode'], oneOf=cancel_identity['oneOf']), _direct_object_schema({'order_id': fields['order_id'], 'client_order_id': fields['client_order_id'], 'status': fields['status']}, required=['status'], oneOf=cancel_identity['oneOf']), cancel_identity)

    def per_item(identity: dict[str, Any], reconciliation: dict[str, Any]) -> dict[str, Any]:
        return {'allOf': [{'$ref': '#/schema_components/reconciliation/$defs/per_item'}, {'properties': {'items': {'items': {'properties': {'identity': identity, 'reconciliation': reconciliation}}}}}]}
    schemas = {'trade_place_order': place_query, 'trade_cancel_order': cancel_query, 'trade_update_leverage': query('query_state', 'account_get_symbol_config', 'partial', closed(['market', 'trading_mode', 'symbol'], ['market', 'trading_mode', 'symbol']), _direct_object_schema({'target': _direct_leverage_target_schema()}, required=['target']), identity('symbol')), 'trade_set_margin_mode': query('query_state', 'account_get_symbol_config', 'partial', closed(['market', 'trading_mode', 'symbol'], ['market', 'trading_mode', 'symbol']), _direct_object_schema({'target': _direct_margin_mode_target_schema()}, required=['target']), identity('symbol')), 'trade_place_batch_orders': per_item(identity('client_order_id'), place_query), 'trade_cancel_batch_orders': per_item(cancel_identity, cancel_query), 'trade_cancel_open_orders': manual(['dynamic_execution_set', 'post_send_state_ambiguous'], closed(['market', 'scope', 'order_kind', 'symbol'], ['market', 'scope', 'order_kind']), identity('scope', 'order_kind')), 'trade_place_conditional_order': query('query_exact_identity', 'account_get_conditional_orders', 'deterministic', closed(['market', 'trading_mode', 'symbol', 'client_algo_id'], ['market', 'trading_mode', 'symbol', 'client_algo_id']), closed(['symbol', 'client_algo_id'], ['symbol', 'client_algo_id']), identity('client_algo_id')), 'trade_cancel_conditional_order': query('query_exact_identity', 'account_get_conditional_orders', 'state_based', closed(['market', 'trading_mode', 'order_id'], ['market', 'trading_mode', 'order_id']), closed(['order_id', 'status'], ['order_id', 'status']), identity('order_id')), 'trade_place_tp_sl': per_item(identity('client_algo_id'), query('query_exact_identity', 'account_get_conditional_orders', 'deterministic', closed(['market', 'trading_mode', 'symbol', 'client_algo_id'], ['market', 'trading_mode', 'symbol', 'client_algo_id']), closed(['symbol', 'client_algo_id'], ['symbol', 'client_algo_id']), identity('client_algo_id'))), 'trade_modify_tp_sl': query('query_state', 'account_get_conditional_orders', 'state_based', closed(['market', 'trading_mode', 'order_id'], ['market', 'trading_mode', 'order_id']), closed(['order_id', 'trigger_price'], ['order_id', 'trigger_price']), identity('order_id')), 'trade_close_positions': {'oneOf': [query('query_state', 'account_get_positions', 'partial', closed(['market', 'trading_mode', 'scope', 'position_id', 'symbol'], ['market', 'trading_mode', 'scope', 'position_id']), closed(['position_id', 'status'], ['position_id', 'status']), identity('position_id')), manual(['dynamic_execution_set', 'post_send_state_ambiguous'], closed(['market', 'scope', 'symbol'], ['market', 'scope']), _direct_object_schema({'scope': fields['scope'], 'symbol': fields['symbol']}, required=['scope']))]}, 'trade_adjust_position_margin': manual(['concurrent_delta_causality', 'post_send_state_ambiguous'], closed(['market', 'position_id', 'adjustment', 'amount'], ['market', 'position_id', 'adjustment', 'amount']), identity('position_id')), 'trade_set_auto_append_margin': query('query_state', 'account_get_position', 'partial', closed(['market', 'trading_mode', 'position_id'], ['market', 'trading_mode', 'position_id']), closed(['position_id', 'enabled'], ['position_id', 'enabled']), identity('position_id'))}
    return schemas[tool_name]

def _direct_counts_schema() -> dict[str, Any]:
    return _direct_object_schema({'accepted': {'type': 'integer', 'minimum': 0}, 'rejected': {'type': 'integer', 'minimum': 0}, 'unknown': {'type': 'integer', 'minimum': 0}}, required=['accepted', 'rejected', 'unknown'], **{'x-invariant': 'accepted + rejected + unknown equals the number of result items.'})

def _direct_leverage_target_schema(*, observed: bool=False) -> dict[str, Any]:
    properties: dict[str, Any] = {'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'position_side': {'type': 'string', 'enum': ['LONG', 'SHORT']}, 'leverage': _direct_decimal_schema(positive=True), 'cross_leverage': _direct_decimal_schema(positive=True), 'isolated_long_leverage': _direct_decimal_schema(positive=True), 'isolated_short_leverage': _direct_decimal_schema(positive=True)}
    if observed:
        properties['observed_at'] = {'type': 'integer', 'minimum': 0}
    schema = _direct_object_schema(properties, required=['observed_at'] if observed else None, anyOf=[{'required': ['leverage']}, {'required': ['cross_leverage']}, {'required': ['isolated_long_leverage']}, {'required': ['isolated_short_leverage']}])
    return schema

def _direct_margin_mode_target_schema(*, observed: bool=False) -> dict[str, Any]:
    properties: dict[str, Any] = {'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'separated_type': {'type': 'string', 'enum': ['COMBINED', 'SEPARATED']}}
    required = ['margin_mode']
    if observed:
        properties['observed_at'] = {'type': 'integer', 'minimum': 0}
        required.append('observed_at')
    return _direct_object_schema(properties, required=required)

def _direct_specialized_batch_item_schema(tool_name: str) -> dict[str, Any]:
    if tool_name == 'trade_place_batch_orders':
        identity = _direct_request_identity_schema(required=['client_order_id'])
    elif tool_name == 'trade_cancel_batch_orders':
        identity = _direct_request_identity_schema()
        identity['oneOf'] = [{'required': ['order_id'], **_direct_forbidden_properties('client_order_id')}, {'required': ['client_order_id'], **_direct_forbidden_properties('order_id')}]
    elif tool_name == 'trade_place_tp_sl':
        identity = _direct_request_identity_schema(required=['client_algo_id'])
    else:
        identity = _direct_request_identity_schema()
    return {'allOf': [{'$ref': '#/schema_components/batch_item'}, {'properties': {'request_identity': identity}, 'required': ['request_identity']}]}

def _direct_result_schema(tool_name: str) -> dict[str, Any]:
    status_values = ['accepted', 'accepted_noop'] if tool_name in {'trade_cancel_open_orders', 'trade_close_positions'} else ['accepted']
    common = {'status': {'type': 'string', 'enum': status_values}, 'compatibility': _direct_compatibility_schema()}
    if tool_name == 'trade_place_order':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['client_order_id']), 'symbol': _direct_nonempty_string_schema(), 'market': {'type': 'string', 'enum': ['spot', 'futures']}, 'upstream_order_id': _direct_canonical_id_schema()}, required=['request_identity', 'symbol', 'market'])
    if tool_name == 'trade_cancel_order':
        identity = _direct_request_identity_schema()
        identity['oneOf'] = [{'required': ['order_id'], **_direct_forbidden_properties('client_order_id')}, {'required': ['client_order_id'], **_direct_forbidden_properties('order_id')}]
        return _direct_object_schema({**common, 'request_identity': identity, 'market': {'type': 'string', 'enum': ['spot', 'futures']}, 'upstream_order_id': _direct_canonical_id_schema(), 'final_order_status': _direct_nonempty_string_schema()}, required=['request_identity', 'market'])
    if tool_name == 'trade_update_leverage':
        return _direct_object_schema({**common, 'symbol': _direct_nonempty_string_schema(), 'target': _direct_leverage_target_schema(), 'observed_after': _direct_leverage_target_schema(observed=True)}, required=['symbol', 'target'])
    if tool_name == 'trade_set_margin_mode':
        return _direct_object_schema({**common, 'symbol': _direct_nonempty_string_schema(), 'target': _direct_margin_mode_target_schema(), 'observed_after': _direct_margin_mode_target_schema(observed=True)}, required=['symbol', 'target'])
    if tool_name in {'trade_place_batch_orders', 'trade_cancel_batch_orders'}:
        return _direct_object_schema({**common, 'items': {'type': 'array', 'minItems': 1, 'items': _direct_specialized_batch_item_schema(tool_name)}, 'counts': _direct_counts_schema()}, required=['items', 'counts'])
    if tool_name == 'trade_cancel_open_orders':
        identity = _direct_request_identity_schema(required=['scope', 'order_kind'])
        return _direct_object_schema({**common, 'request_identity': identity, 'scope': {'type': 'string', 'enum': ['symbol', 'all']}, 'order_kind': {'type': 'string', 'enum': ['normal', 'conditional']}, 'symbol': _direct_nonempty_string_schema(), 'noop': {'type': 'boolean'}, 'affected_count': {'type': 'integer', 'minimum': 0}, 'items': {'type': 'array', 'items': {'$ref': '#/schema_components/batch_item'}}}, required=['request_identity', 'scope', 'order_kind', 'noop'], allOf=[{'if': {'properties': {'scope': {'const': 'symbol'}}}, 'then': {'properties': {'request_identity': {'required': ['symbol']}}, 'required': ['symbol']}}, {'if': {'properties': {'status': {'const': 'accepted_noop'}}, 'required': ['status']}, 'then': {'properties': {'noop': {'const': True}, 'affected_count': {'const': 0}}, 'required': ['affected_count']}}])
    if tool_name == 'trade_place_conditional_order':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['client_algo_id']), 'symbol': _direct_nonempty_string_schema(), 'upstream_order_id': _direct_canonical_id_schema()}, required=['request_identity', 'symbol'])
    if tool_name == 'trade_cancel_conditional_order':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['order_id']), 'final_order_status': _direct_nonempty_string_schema()}, required=['request_identity'])
    if tool_name == 'trade_place_tp_sl':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['client_algo_id']), 'symbol': _direct_nonempty_string_schema(), 'plan_type': {'type': 'string', 'enum': ['TAKE_PROFIT', 'STOP_LOSS']}, 'quantity_mode': {'type': 'string', 'enum': ['exact', 'full_position']}, 'quantity': _direct_decimal_schema(positive=True), 'upstream_order_id': _direct_canonical_id_schema(), 'items': {'type': 'array', 'minItems': 1, 'items': _direct_specialized_batch_item_schema(tool_name)}, 'counts': _direct_counts_schema()}, required=['request_identity', 'symbol', 'plan_type', 'quantity_mode', 'items', 'counts'])
    if tool_name == 'trade_modify_tp_sl':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['order_id']), 'trigger_price': _direct_decimal_schema(positive=True), 'execute_price': _direct_decimal_schema(), 'trigger_price_type': {'type': 'string', 'enum': ['MARK_PRICE', 'CONTRACT_PRICE']}}, required=['request_identity', 'trigger_price'])
    if tool_name == 'trade_close_positions':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['scope']), 'scope': {'type': 'string', 'enum': ['position', 'symbol', 'all']}, 'symbol': _direct_nonempty_string_schema(), 'noop': {'type': 'boolean'}, 'affected_count': {'type': 'integer', 'minimum': 0}, 'items': {'type': 'array', 'items': {'$ref': '#/schema_components/batch_item'}}}, required=['request_identity', 'scope', 'noop'], allOf=[{'if': {'properties': {'scope': {'const': 'position'}}}, 'then': {'properties': {'request_identity': {'required': ['position_id']}}}}, {'if': {'properties': {'scope': {'const': 'symbol'}}}, 'then': {'properties': {'request_identity': {'required': ['symbol']}}, 'required': ['symbol']}}, {'if': {'properties': {'status': {'const': 'accepted_noop'}}, 'required': ['status']}, 'then': {'properties': {'noop': {'const': True}, 'affected_count': {'const': 0}}, 'required': ['affected_count']}}])
    if tool_name == 'trade_adjust_position_margin':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['position_id']), 'adjustment': {'type': 'string', 'enum': ['increase', 'decrease']}, 'amount': _direct_decimal_schema(positive=True), 'observed_after': _direct_object_schema({'margin': _direct_decimal_schema(), 'size': _direct_decimal_schema(), 'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'observed_at': {'type': 'integer', 'minimum': 0}}, required=['margin', 'size', 'margin_mode', 'observed_at'])}, required=['request_identity', 'adjustment', 'amount'])
    if tool_name == 'trade_set_auto_append_margin':
        return _direct_object_schema({**common, 'request_identity': _direct_request_identity_schema(required=['position_id']), 'enabled': {'type': 'boolean'}, 'observed_after': _direct_object_schema({'enabled': {'type': 'boolean'}, 'size': _direct_decimal_schema(), 'margin_mode': {'type': 'string', 'enum': ['CROSS', 'ISOLATED']}, 'observed_at': {'type': 'integer', 'minimum': 0}}, required=['enabled', 'size', 'margin_mode', 'observed_at'])}, required=['request_identity', 'enabled'])
    raise ValueError(f'unknown Direct tool: {tool_name}')

def _direct_outcome_branch(outcome_class: str, *, ok: bool, required: list[str], forbidden: list[str], require_result_status: bool=False, forbid_result_status: bool=False, error_code: str | None=None) -> dict[str, Any]:
    branch: dict[str, Any] = {'properties': {'ok': {'const': ok}, 'outcome': {'properties': {'class': {'const': outcome_class}}, 'required': ['class']}}, 'required': required}
    if require_result_status:
        branch['properties']['result'] = {'required': ['status']}
    if forbid_result_status:
        branch['properties']['result'] = {'not': {'required': ['status']}}
    if 'error' in required or error_code is not None:
        error_properties: dict[str, Any] = {'retryable': {'const': False}}
        error_required = ['retryable']
        if error_code is not None:
            error_properties['code'] = {'const': error_code}
            error_required.append('code')
        branch['properties']['error'] = {'properties': error_properties, 'required': error_required}
    if forbidden:
        branch.update(_direct_forbidden_properties(*forbidden))
    return branch

def _direct_output_schema(tool_name: str) -> dict[str, Any]:
    action = tool_name.removeprefix('trade_')
    properties = {'ok': {'type': 'boolean'}, 'action': {'const': action}, 'outcome': {'$ref': '#/schema_components/outcome'}, 'result': _direct_result_schema(tool_name), 'error': _direct_error_schema(), 'reconciliation': _direct_tool_reconciliation_schema(tool_name), 'warning': _direct_warning_schema()}
    return _direct_object_schema(properties, required=['ok', 'action', 'outcome'], oneOf=[_direct_outcome_branch('invocation_rejected', ok=False, required=['error'], forbidden=['result', 'reconciliation', 'warning']), _direct_outcome_branch('not_sent', ok=False, required=['error'], forbidden=['result', 'reconciliation', 'warning']), _direct_outcome_branch('definitive_rejection', ok=False, required=['error', 'result'] if tool_name in {'trade_place_batch_orders', 'trade_cancel_batch_orders', 'trade_place_tp_sl'} else ['error'], forbidden=['reconciliation', 'warning'], forbid_result_status=True), _direct_outcome_branch('accepted', ok=True, required=['result'], forbidden=['error', 'reconciliation'], require_result_status=True), _direct_outcome_branch('unknown', ok=False, required=['error', 'reconciliation'], forbidden=['warning'], forbid_result_status=True, error_code='write_outcome_unknown'), _direct_outcome_branch('partial', ok=False, required=['error', 'result', 'reconciliation'], forbidden=['warning'], forbid_result_status=True, error_code='partial_write')])


_DIRECT_TOOL_NAMES = (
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
)

_DIRECT_TOOL_DESCRIPTIONS = {
    "trade_place_order": "Place a Spot or Futures order.",
    "trade_cancel_order": "Cancel one Spot or Futures order.",
    "trade_update_leverage": "Update Futures leverage.",
    "trade_set_margin_mode": "Set the Futures margin mode.",
    "trade_place_batch_orders": "Place a batch of Spot or Futures orders.",
    "trade_cancel_batch_orders": "Cancel a batch of Spot or Futures orders.",
    "trade_cancel_open_orders": "Cancel open orders within an explicit scope.",
    "trade_place_conditional_order": "Place a Futures conditional order.",
    "trade_cancel_conditional_order": "Cancel a Futures conditional order.",
    "trade_place_tp_sl": "Place a standalone Futures take-profit or stop-loss order.",
    "trade_modify_tp_sl": "Modify a Futures take-profit or stop-loss order.",
    "trade_close_positions": "Close Futures positions within an explicit scope.",
    "trade_adjust_position_margin": "Adjust isolated Futures position margin.",
    "trade_set_auto_append_margin": "Set isolated Futures auto-append margin.",
}

_DIRECT_SCHEMA_ROOT = {
    "schema_components": {
        "outcome": _direct_outcome_schema(),
        "request_identity": _direct_request_identity_schema(),
        "reconciliation": _direct_reconciliation_schema(),
        "batch_item": _direct_batch_item_schema(),
    }
}


def _resolve_direct_schema(value: Any) -> Any:
    if isinstance(value, list):
        return [_resolve_direct_schema(item) for item in value]
    if not isinstance(value, dict):
        return value
    reference = value.get("$ref")
    if isinstance(reference, str):
        if set(value) != {"$ref"} or not reference.startswith("#/"):
            raise ValueError("Direct tool schema contains an unsupported reference.")
        target: Any = _DIRECT_SCHEMA_ROOT
        for raw_part in reference[2:].split("/"):
            part = raw_part.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, dict) or part not in target:
                raise ValueError("Direct tool schema reference is unresolved.")
            target = target[part]
        return _resolve_direct_schema(deepcopy(target))
    return {
        key: _resolve_direct_schema(item)
        for key, item in value.items()
    }


def _direct_tool_definitions() -> list[ToolDefinition]:
    definitions: list[ToolDefinition] = []
    annotations = {
        "readOnlyHint": False,
        "destructiveHint": True,
        "idempotentHint": False,
        "openWorldHint": True,
    }
    for name in _DIRECT_TOOL_NAMES:
        input_schema = _direct_input_schema(name)
        output_schema = _resolve_direct_schema(_direct_output_schema(name))
        _add_field_descriptions(input_schema)
        _add_field_descriptions(output_schema)
        _set_schema_field_description(
            output_schema,
            "status",
            "Mutation result status: accepted, accepted_noop, definitive_rejection, or unknown.",
        )
        for schema in (input_schema, output_schema):
            _set_schema_field_description(
                schema,
                "margin_mode",
                "Futures margin mode: CROSS or ISOLATED.",
            )
        definitions.append(
            ToolDefinition(
                name=name,
                module="trade",
                permission="TRADE",
                description=(
                    f"{_DIRECT_TOOL_DESCRIPTIONS[name]} "
                    "Requires host-provided execution authorization."
                ),
                input_schema=input_schema,
                output_schema=output_schema,
                annotations=dict(annotations),
            )
        )
    return definitions


def _set_schema_field_description(value: Any, field: str, description: str) -> None:
    if isinstance(value, list):
        for item in value:
            _set_schema_field_description(item, field, description)
        return
    if not isinstance(value, dict):
        return
    properties = value.get("properties")
    if isinstance(properties, dict) and isinstance(properties.get(field), dict):
        properties[field]["description"] = description
    for item in value.values():
        _set_schema_field_description(item, field, description)


def _remove_public_schema_field(value: Any, field: str) -> None:
    if isinstance(value, list):
        for item in value:
            _remove_public_schema_field(item, field)
        return
    if not isinstance(value, dict):
        return
    properties = value.get("properties")
    if isinstance(properties, dict):
        properties.pop(field, None)
    required = value.get("required")
    if isinstance(required, list):
        value["required"] = [item for item in required if item != field]
    for item in value.values():
        _remove_public_schema_field(item, field)


def build_default_registry(
    *,
    enabled_modules: Iterable[str] | None = None,
    credential_modes: Iterable[str] | None = None,
    allow_delegated_authorization: bool = False,
) -> ToolRegistry:
    if not isinstance(allow_delegated_authorization, bool):
        raise ValueError("allow_delegated_authorization must be a boolean.")
    active_modules = (
        _DEFAULT_MODULE_NAMES
        if enabled_modules is None
        else _projection_values(enabled_modules, supported=_MODULE_NAMES, field="enabled_modules")
    )
    active_credential_modes = _projection_values(
        credential_modes,
        supported=_CREDENTIAL_MODES,
        field="credential_modes",
    )
    oauth_security_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["state", "code_verifier", "code_challenge"],
        "properties": {
            "state": {
                "type": "string",
                "minLength": 22,
                "maxLength": 128,
                "pattern": _OAUTH_SAFE_STRING_PATTERN,
            },
            "code_verifier": {
                "type": "string",
                "minLength": 43,
                "maxLength": 128,
                "pattern": _OAUTH_SAFE_STRING_PATTERN,
            },
            "code_challenge": {
                "type": "string",
                "minLength": 43,
                "maxLength": 128,
                "pattern": _OAUTH_SAFE_STRING_PATTERN,
            },
        },
    }
    broker_oauth_authorization_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["client_id", "redirect_uri"],
        "properties": {
            "client_id": {"type": "string", "minLength": 1},
            "redirect_uri": {"type": "string", "minLength": 1},
            "oauth_security": oauth_security_schema,
        },
    }
    broker_oauth_exchange_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["client_id", "client_secret", "redirect_uri", "code", "code_verifier"],
        "properties": {
            "client_id": {"type": "string", "minLength": 1},
            "client_secret": {"type": "string", "minLength": 1},
            "redirect_uri": {"type": "string", "minLength": 1},
            "code": {"type": "string", "minLength": 1},
            "code_verifier": {
                "type": "string",
                "minLength": 43,
                "maxLength": 128,
                "pattern": _OAUTH_SAFE_STRING_PATTERN,
            },
        },
    }
    market_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "symbol": {"type": "string", "minLength": 1},
            "symbols": {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1},
            },
            "price_type": {"type": "string", "minLength": 1},
        },
    }
    market_schema["oneOf"] = [
        {
            "type": "object",
            "required": ["market"],
            "properties": {"market": {"const": "spot"}},
            "allOf": [
                {"not": {"required": ["price_type"]}},
                {"not": {"required": ["symbol", "symbols"]}},
            ],
        },
        {
            "type": "object",
            "required": ["market", "symbol"],
            "properties": {
                "market": {"const": "futures"},
                "price_type": {"enum": ["INDEX", "MARK"]},
            },
            "allOf": [{"not": {"required": ["symbols"]}}],
        },
    ]
    market_depth_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "symbol"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "symbol": {"type": "string", "minLength": 1},
            "limit": {"type": "string", "enum": ["15", "200"]},
        },
    }
    market_klines_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "symbol", "interval"],
        "oneOf": [
            {
                "title": "Spot K-lines",
                "properties": {
                    "market": {"const": "spot"},
                    "interval": {"enum": ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "1w"]},
                },
                "required": ["market"],
                "not": {"required": ["limit"]},
            },
            {
                "title": "Futures K-lines",
                "properties": {
                    "market": {"const": "futures"},
                    "interval": {"enum": ["1m", "5m", "15m", "30m", "1h", "4h", "12h", "1d", "1w"]},
                    "limit": _integer_string(minimum=1, maximum=1000),
                },
                "required": ["market"],
            },
        ],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "symbol": {"type": "string", "minLength": 1},
            "interval": {"type": "string", "enum": ["1m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "1w"]},
            "limit": _integer_string(minimum=1, maximum=1000),
        },
    }
    market_exchange_info_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "symbol": {"type": "string", "minLength": 1},
            "symbols": {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1},
            },
            "symbol_status": {"type": "string", "enum": ["TRADING", "HALT", "BREAK"]},
        },
        "oneOf": [
            {
                "required": ["market"],
                "properties": {"market": {"const": "spot"}},
                "allOf": [{"not": {"required": ["symbol", "symbols"]}}],
            },
            {
                "required": ["market"],
                "properties": {"market": {"const": "futures"}},
                "allOf": [
                    {"not": {"required": ["symbols"]}},
                    {"not": {"required": ["symbol_status"]}},
                ],
            },
        ],
    }
    market_server_time_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market"],
        "properties": {"market": {"type": "string", "enum": ["spot", "futures"]}},
    }
    market_ping_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market"],
        "properties": {"market": {"type": "string", "enum": ["spot"]}},
    }
    market_optional_symbol_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "symbol": {"type": "string", "minLength": 1},
            "symbols": {
                "type": "array",
                "minItems": 1,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1},
            },
        },
        "oneOf": [
            {
                "properties": {"market": {"const": "spot"}},
                "required": ["market"],
                "allOf": [{"not": {"required": ["symbol", "symbols"]}}],
            },
            {
                "properties": {"market": {"const": "futures"}},
                "required": ["market"],
                "allOf": [{"not": {"required": ["symbols"]}}],
            },
        ],
    }
    market_recent_trades_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "symbol"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "symbol": {"type": "string", "minLength": 1},
            "limit": _integer_string(minimum=1, maximum=1000),
        },
    }
    market_funding_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "mode"],
        "properties": {
            "market": {"type": "string", "enum": ["futures"]},
            "mode": {"type": "string", "enum": ["current", "history"]},
            "symbol": {"type": "string", "minLength": 1},
            "start_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "end_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "limit": _integer_string(minimum=1, maximum=1000),
        },
        "oneOf": [
            {
                "required": ["mode"],
                "properties": {"mode": {"const": "current"}},
                "allOf": [{"not": {"required": [field]}} for field in ("start_time", "end_time", "limit")],
            },
            {
                "required": ["mode", "symbol"],
                "properties": {"mode": {"const": "history"}},
                "allOf": [
                    {"oneOf": [{"required": ["start_time", "end_time"]}, {"allOf": [{"not": {"required": ["start_time"]}}, {"not": {"required": ["end_time"]}}]}]},
                ],
                "x-weex-maxTimeRangeMs": 7 * _DAY_MS,
            },
        ],
    }
    market_open_interest_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "symbol"],
        "properties": {
            "market": {"type": "string", "enum": ["futures"]},
            "symbol": {"type": "string", "minLength": 1},
        },
    }
    market_advanced_klines_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "kind", "symbol", "interval"],
        "properties": {
            "market": {"type": "string", "enum": ["futures"]},
            "kind": {"type": "string", "enum": ["history", "index", "mark"]},
            "symbol": {"type": "string", "minLength": 1},
            "interval": {"type": "string", "enum": ["1m", "5m", "15m", "30m", "1h", "4h", "12h", "1d", "1w"]},
            "start_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "end_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "limit": _integer_string(minimum=1, maximum=1000),
            "price_type": {"type": "string", "enum": ["LAST", "INDEX", "MARK"]},
        },
        "oneOf": [
            {
                "required": ["kind"],
                "properties": {
                    "kind": {"const": "history"},
                    "limit": _integer_string(minimum=1, maximum=100),
                },
                "allOf": [
                    {"oneOf": [{"required": ["start_time", "end_time"]}, {"allOf": [{"not": {"required": ["start_time"]}}, {"not": {"required": ["end_time"]}}]}]},
                ],
            },
            {
                "required": ["kind"],
                "properties": {"kind": {"enum": ["index", "mark"]}},
                "allOf": [{"not": {"required": [field]}} for field in ("start_time", "end_time", "price_type")],
            },
        ],
    }
    market_catalog_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "catalog"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "catalog": {"type": "string", "enum": ["coins", "symbols"]},
        },
        "oneOf": [
            {"properties": {"market": {"const": "spot"}, "catalog": {"enum": ["coins", "symbols"]}}, "required": ["market", "catalog"]},
            {"properties": {"market": {"const": "futures"}, "catalog": {"const": "symbols"}}, "required": ["market", "catalog"]},
        ],
    }
    credential_variants: dict[str, dict[str, Any]] = {
        "credential_ref": {
            "type": "object",
            "additionalProperties": False,
            "required": ["type", "key_id", "ref"],
            "properties": {
                "type": {"const": "credential_ref"},
                "key_id": {"type": "string", "minLength": 1},
                "ref": {"type": "string", "minLength": 1},
                "permissions": {"type": "array"},
            },
        },
        "encrypted_envelope": {
            "type": "object",
            "additionalProperties": False,
            "required": ["type", "key_id", "ciphertext", "nonce", "alg"],
            "properties": {
                "type": {"const": "encrypted_envelope"},
                "key_id": {"type": "string", "minLength": 1},
                "ciphertext": {"type": "string", "minLength": 1},
                "nonce": {"type": "string", "minLength": 1},
                "alg": {"type": "string", "minLength": 1},
                "permissions": {"type": "array"},
            },
        },
        "plaintext": {
            "type": "object",
            "additionalProperties": False,
            "required": ["type", "api_key", "api_secret", "api_passphrase"],
            "properties": {
                "type": {"const": "plaintext"},
                "api_key": {"type": "string", "minLength": 1},
                "api_secret": {"type": "string", "minLength": 1},
                "api_passphrase": {"type": "string", "minLength": 1},
                "permissions": {"type": "array"},
            },
        },
    }
    credential_properties: dict[str, dict[str, Any]] = {
        "type": {"type": "string"},
        "key_id": {"type": "string", "minLength": 1},
        "ref": {"type": "string", "minLength": 1},
        "ciphertext": {"type": "string", "minLength": 1},
        "nonce": {"type": "string", "minLength": 1},
        "alg": {"type": "string", "minLength": 1},
        "api_key": {"type": "string", "minLength": 1},
        "api_secret": {"type": "string", "minLength": 1},
        "api_passphrase": {"type": "string", "minLength": 1},
        "permissions": {"type": "array"},
    }
    selected_property_names = {"type", "permissions"}
    for mode in _CREDENTIAL_MODE_ORDER:
        if mode in active_credential_modes:
            selected_property_names.update(credential_variants[mode]["properties"])
    credential_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "oneOf": [
            credential_variants[mode]
            for mode in _CREDENTIAL_MODE_ORDER
            if mode in active_credential_modes
        ],
        "properties": {
            name: schema
            for name, schema in credential_properties.items()
            if name in selected_property_names
        },
    }
    partner_uid_schema = _integer_string(minimum=1, maximum=_LONG_MAX)
    partner_millisecond_schema = _integer_string(minimum=0, maximum=_LONG_MAX)
    partner_page_schema = {
        "type": "string",
        "pattern": _CANONICAL_POSITIVE_INTEGER_PATTERN,
        "x-weex-stringIntegerRange": {"minimum": 1},
    }
    partner_page_size_schema = _integer_string(minimum=1, maximum=100)
    partner_date_schema = {"type": "string", "pattern": r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"}
    partner_environment_schema = {
        "type": "string",
        "enum": ["partner_production", "partner_test"],
    }
    partner_common_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["credential"],
        "properties": {
            "credential": credential_schema,
            "uid": partner_uid_schema,
            "start_time": partner_millisecond_schema,
            "end_time": partner_millisecond_schema,
            "page": partner_page_schema,
            "page_size": partner_page_size_schema,
            "expected_environment": partner_environment_schema,
        },
        "allOf": [_optional_time_pair_constraint()],
    }
    partner_affiliate_uids_schema = deepcopy(partner_common_schema)
    partner_channel_trade_asset_schema = deepcopy(partner_common_schema)
    partner_affiliate_commission_schema = deepcopy(partner_common_schema)
    partner_affiliate_commission_schema["properties"].update(
        {
            "coin": {"type": "string", "enum": ["USDT", "BTC"]},
            "product_type": {"type": "string", "enum": ["SPOT", "FUTURES"]},
        }
    )
    nullable_partner_millisecond_schema = {
        "oneOf": [partner_millisecond_schema, {"enum": [None]}],
    }
    partner_sub_channel_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["credential", "product_type", "start_time", "end_time"],
        "properties": {
            "credential": credential_schema,
            "sub_uid": partner_uid_schema,
            "start_time": nullable_partner_millisecond_schema,
            "end_time": nullable_partner_millisecond_schema,
            "product_type": {"type": "string", "enum": ["SPOT", "FUTURES"]},
            "page_num": partner_page_schema,
            "page_size": partner_page_size_schema,
            "expected_environment": partner_environment_schema,
        },
        "oneOf": [
            {
                "required": ["product_type", "start_time", "end_time"],
                "properties": {
                    "product_type": {"enum": ["SPOT", "FUTURES"]},
                    "start_time": partner_millisecond_schema,
                    "end_time": partner_millisecond_schema,
                },
            },
            {
                "required": ["product_type", "start_time", "end_time", "expected_environment"],
                "properties": {
                    "product_type": {"enum": ["SPOT", "FUTURES"]},
                    "start_time": {"enum": [None]},
                    "end_time": {"enum": [None]},
                    "expected_environment": {"const": "partner_test"},
                },
            },
        ],
    }
    partner_verify_referrals_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["credential", "user_ids"],
        "properties": {
            "credential": credential_schema,
            "user_ids": {
                "type": "array",
                "minItems": 1,
                "maxItems": 100,
                "uniqueItems": True,
                "items": partner_uid_schema,
            },
            "expected_environment": partner_environment_schema,
        },
    }
    partner_referral_assets_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["credential", "user_id", "start_time", "end_time"],
        "properties": {
            "credential": credential_schema,
            "user_id": partner_uid_schema,
            "start_time": partner_date_schema,
            "end_time": partner_date_schema,
            "expected_environment": partner_environment_schema,
        },
    }
    partner_referral_deal_data_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["credential", "start_time", "end_time"],
        "properties": {
            "credential": credential_schema,
            "user_ids": {
                "type": "array",
                "minItems": 1,
                "items": partner_uid_schema,
            },
            "start_time": partner_date_schema,
            "end_time": partner_date_schema,
            "expected_environment": partner_environment_schema,
        },
    }
    account_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "trading_mode": {"type": "string", "enum": ["live", "demo"]},
            "credential": credential_schema,
        },
    }
    account_positions_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "trading_mode": {"type": "string", "enum": ["live", "demo"]},
            "symbol": {"type": "string", "minLength": 1},
            "credential": credential_schema,
        },
    }
    account_position_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "symbol", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["futures"]},
            "trading_mode": {"type": "string", "enum": ["live"]},
            "symbol": {"type": "string", "minLength": 1},
            "credential": credential_schema,
        },
    }
    account_orders_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "status", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "trading_mode": {"type": "string", "enum": ["live", "demo"]},
            "status": {"type": "string", "enum": ["open", "history", "single"]},
            "symbol": {"type": "string", "minLength": 1},
            "order_id": _integer_string(minimum=1, maximum=_LONG_MAX),
            "client_order_id": {"type": "string", "minLength": 1},
            "start_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "end_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "limit": _integer_string(minimum=1, maximum=1000),
            "page": _integer_string(minimum=0, maximum=_INTEGER_MAX),
            "credential": credential_schema,
        },
    }
    account_trades_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "trading_mode": {"type": "string", "enum": ["live", "demo"]},
            "symbol": {"type": "string", "minLength": 1},
            "order_id": _integer_string(minimum=1, maximum=_LONG_MAX),
            "start_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "end_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "limit": _integer_string(minimum=1, maximum=_INTEGER_MAX),
            "credential": credential_schema,
        },
    }
    account_bills_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "trading_mode": {"type": "string", "enum": ["live", "demo"]},
            "bill_type": {"type": "string", "enum": ["account", "funding", "tax", "income"]},
            "coin_id": _integer_string(minimum=0, maximum=_INTEGER_MAX),
            "asset": {"type": "string", "minLength": 1},
            "biz_type": {"type": "string", "minLength": 1},
            "income_type": {"type": "string", "minLength": 1},
            "symbol": {"type": "string", "minLength": 1},
            "start_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "end_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "month": {"type": "string", "pattern": r"^[0-9]{4}-(?:0[1-9]|1[0-2])$"},
            "limit": _integer_string(minimum=1, maximum=200),
            "page": _integer_string(minimum=0, maximum=_INTEGER_MAX),
            "next_key_id": _integer_string(minimum=0, maximum=_LONG_MAX),
            "next_key_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "credential": credential_schema,
        },
    }
    account_config_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["spot", "futures"]},
            "trading_mode": {"type": "string", "enum": ["live"]},
            "credential": credential_schema,
        },
    }
    account_commission_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "symbol", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["futures"]},
            "trading_mode": {"type": "string", "enum": ["live"]},
            "symbol": {"type": "string", "minLength": 1},
            "credential": credential_schema,
        },
    }
    account_symbol_config_schema = deepcopy(account_commission_schema)
    account_symbol_config_schema["required"] = ["market", "trading_mode", "credential"]
    account_conditional_orders_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "status", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["futures"]},
            "trading_mode": {"type": "string", "enum": ["live"]},
            "status": {"type": "string", "enum": ["open", "history"]},
            "symbol": {"type": "string", "minLength": 1},
            "start_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "end_time": _integer_string(minimum=0, maximum=_LONG_MAX),
            "page": _integer_string(minimum=1, maximum=_INTEGER_MAX),
            "limit": _integer_string(minimum=1, maximum=1000),
            "credential": credential_schema,
        },
        "oneOf": [
            {
                "properties": {"status": {"const": "open"}, "limit": _integer_string(minimum=1, maximum=100)},
                "required": ["status"],
            },
            {
                "properties": {"status": {"const": "history"}, "limit": _integer_string(minimum=1, maximum=1000)},
                "required": ["status"],
                "allOf": [{"not": {"required": ["page"]}}],
                "x-weex-maxTimeRangeMs": _FUTURES_ORDER_HISTORY_MAX_RANGE_MS,
            },
        ],
    }
    account_conditional_orders_schema["oneOf"][1].setdefault("allOf", []).append(
        _optional_time_pair_constraint()
    )
    account_transfer_records_schema: dict[str, Any] = {
        "type": "object",
        "additionalProperties": False,
        "required": ["market", "trading_mode", "credential"],
        "properties": {
            "market": {"type": "string", "enum": ["spot"]},
            "trading_mode": {"type": "string", "enum": ["live"]},
            "coin_id": _integer_string(minimum=0, maximum=_INTEGER_MAX),
            "from_type": {"type": "string", "minLength": 1},
            "after": _integer_string(minimum=0, maximum=_LONG_MAX),
            "before": _integer_string(minimum=0, maximum=_LONG_MAX),
            "limit": _integer_string(minimum=1, maximum=_INTEGER_MAX),
            "credential": credential_schema,
        },
    }
    account_schema["oneOf"] = [
        _mode_variant(market="spot", trading_mode="live"),
        _mode_variant(market="futures", trading_mode=("live", "demo")),
    ]
    account_positions_schema["properties"]["market"]["enum"] = ["futures"]
    account_orders_schema["oneOf"] = [
        _account_endpoint_variant(
            market="spot", trading_mode="live", status="open",
            allowed=("symbol",),
        ),
        _account_endpoint_variant(
            market="spot", trading_mode="live", status="history",
            required=("symbol",),
            allowed=("symbol", "start_time", "end_time", "limit", "page"),
            property_overrides={
                "limit": _integer_string(minimum=1, maximum=1000),
                "page": _integer_string(minimum=1, maximum=_INTEGER_MAX),
            },
        ),
        _account_endpoint_variant(
            market="spot", trading_mode="live", status="single",
            allowed=("order_id", "client_order_id"),
            any_of_required=(("order_id", "client_order_id"),),
        ),
        _account_endpoint_variant(
            market="futures", trading_mode="live", status="open",
            allowed=("symbol", "order_id", "start_time", "end_time", "limit", "page"),
            property_overrides={
                "limit": _integer_string(minimum=1, maximum=100),
                "page": _integer_string(minimum=0, maximum=_INTEGER_MAX),
            },
        ),
        _account_endpoint_variant(
            market="futures", trading_mode="live", status="history",
            allowed=("symbol", "start_time", "end_time", "limit", "page"),
            maximum_time_range_ms=_FUTURES_ORDER_HISTORY_MAX_RANGE_MS,
            property_overrides={
                "limit": _integer_string(minimum=1, maximum=1000),
                "page": _integer_string(minimum=0, maximum=_INTEGER_MAX),
            },
        ),
        _account_endpoint_variant(
            market="futures", trading_mode="live", status="single",
            required=("order_id",),
            allowed=("order_id",),
        ),
        _account_endpoint_variant(
            market="futures", trading_mode="demo", status="history",
            allowed=("symbol", "start_time", "end_time", "limit", "page"),
            maximum_time_range_ms=_FUTURES_ORDER_HISTORY_MAX_RANGE_MS,
            property_overrides={
                "limit": _integer_string(minimum=1, maximum=1000),
                "page": _integer_string(minimum=0, maximum=_INTEGER_MAX),
            },
        ),
    ]
    account_trades_schema["oneOf"] = [
        _account_endpoint_variant(
            market="spot", trading_mode="live", required=("symbol",),
            allowed=("symbol", "order_id", "start_time", "end_time", "limit"),
            property_overrides={"limit": _integer_string(minimum=1, maximum=_INTEGER_MAX)},
        ),
        _account_endpoint_variant(
            market="futures", trading_mode="live",
            allowed=("symbol", "order_id", "start_time", "end_time", "limit"),
            property_overrides={"limit": _integer_string(minimum=1, maximum=100)},
            maximum_time_range_ms=_FUTURES_TRADE_MAX_RANGE_MS,
        ),
    ]
    account_trades_schema["oneOf"][1].setdefault("allOf", []).append(
        _optional_time_pair_constraint()
    )
    spot_bills_variant = _mode_variant(market="spot", trading_mode="live")
    spot_bills_variant["allOf"] = [{
        "oneOf": [
            _account_endpoint_variant(
                market="spot", trading_mode="live", allowed=("coin_id", "biz_type", "start_time", "end_time", "limit"),
                forbidden=("bill_type", "asset", "income_type", "symbol", "month", "page", "next_key_id", "next_key_time"),
                property_overrides={"limit": _integer_string(minimum=1, maximum=100)},
            ),
            _account_endpoint_variant(
                market="spot", trading_mode="live", bill_type="account",
                allowed=("coin_id", "biz_type", "start_time", "end_time", "limit"),
                forbidden=("asset", "income_type", "symbol", "month", "page", "next_key_id", "next_key_time"),
                property_overrides={"limit": _integer_string(minimum=1, maximum=100)},
            ),
            _account_endpoint_variant(
                market="spot", trading_mode="live", bill_type="funding",
                allowed=("coin_id", "biz_type", "start_time", "end_time", "limit", "page"),
                forbidden=("asset", "income_type", "symbol", "month", "next_key_id", "next_key_time"),
                property_overrides={
                    "limit": _integer_string(minimum=1, maximum=100),
                    "page": _integer_string(minimum=1, maximum=_INTEGER_MAX),
                },
            ),
            _account_endpoint_variant(
                market="spot", trading_mode="live", bill_type="tax",
                allowed=("asset", "biz_type", "month", "limit", "page"),
                forbidden=("coin_id", "income_type", "symbol", "start_time", "end_time", "next_key_id", "next_key_time"),
                property_overrides={
                    "limit": _integer_string(minimum=1, maximum=200),
                    "page": _integer_string(minimum=1, maximum=_INTEGER_MAX),
                },
            ),
        ]
    }]
    futures_bills_variant = _mode_variant(market="futures", trading_mode="live")
    futures_bills_variant["allOf"] = [{
        "oneOf": [
            _account_endpoint_variant(
                market="futures", trading_mode="live", allowed=("asset", "symbol", "income_type", "start_time", "end_time", "limit", "next_key_id", "next_key_time"),
                forbidden=("bill_type", "coin_id", "biz_type", "month", "page"),
                maximum_time_range_ms=_FUTURES_INCOME_MAX_RANGE_MS,
                property_overrides={"limit": _integer_string(minimum=1, maximum=100)},
            ),
            _account_endpoint_variant(
                market="futures", trading_mode="live", bill_type="income",
                allowed=("asset", "symbol", "income_type", "start_time", "end_time", "limit", "next_key_id", "next_key_time"),
                forbidden=("coin_id", "biz_type", "month", "page"),
                maximum_time_range_ms=_FUTURES_INCOME_MAX_RANGE_MS,
                property_overrides={"limit": _integer_string(minimum=1, maximum=100)},
            ),
        ]
    }]
    account_bills_schema["oneOf"] = [spot_bills_variant, futures_bills_variant]
    partner_schemas = (
        partner_affiliate_uids_schema,
        partner_channel_trade_asset_schema,
        partner_affiliate_commission_schema,
        partner_sub_channel_schema,
        partner_verify_referrals_schema,
        partner_referral_assets_schema,
        partner_referral_deal_data_schema,
    )
    account_schemas = (
        account_schema,
        account_positions_schema,
        account_position_schema,
        account_orders_schema,
        account_trades_schema,
        account_bills_schema,
        account_config_schema,
        account_commission_schema,
        account_symbol_config_schema,
        account_conditional_orders_schema,
        account_transfer_records_schema,
    )
    for schema in (*partner_schemas, *account_schemas):
        _remove_public_schema_field(schema, "credential")
    for schema in partner_schemas:
        _remove_public_schema_field(schema, "expected_environment")
    for schema in (
        broker_oauth_authorization_schema,
        broker_oauth_exchange_schema,
        market_schema,
        market_depth_schema,
        market_klines_schema,
        market_exchange_info_schema,
        market_server_time_schema,
        market_ping_schema,
        market_optional_symbol_schema,
        market_recent_trades_schema,
        market_funding_schema,
        market_open_interest_schema,
        market_advanced_klines_schema,
        market_catalog_schema,
        partner_affiliate_uids_schema,
        partner_channel_trade_asset_schema,
        partner_affiliate_commission_schema,
        partner_sub_channel_schema,
        partner_verify_referrals_schema,
        partner_referral_assets_schema,
        partner_referral_deal_data_schema,
        account_schema,
        account_positions_schema,
        account_position_schema,
        account_orders_schema,
        account_trades_schema,
        account_bills_schema,
        account_config_schema,
        account_commission_schema,
        account_symbol_config_schema,
        account_conditional_orders_schema,
        account_transfer_records_schema,
    ):
        _add_field_descriptions(schema)
    tool_definitions = [
            ToolDefinition(
                name="broker_oauth_generate_authorization_url",
                module="broker",
                permission="NONE",
                description="Generate a stateless WEEX Broker OAuth authorization URL and complete PKCE values.",
                input_schema=broker_oauth_authorization_schema,
                annotations={
                    "readOnlyHint": True,
                    "destructiveHint": False,
                    "idempotentHint": False,
                    "openWorldHint": True,
                },
                allow_sensitive_success=True,
            ),
            ToolDefinition(
                name="broker_oauth_exchange_code_for_api_key",
                module="broker",
                permission="CREATE_API_KEY",
                description="Exchange a WEEX Broker OAuth authorization code and create the user's API key.",
                input_schema=broker_oauth_exchange_schema,
                annotations={
                    "readOnlyHint": False,
                    "destructiveHint": True,
                    "idempotentHint": False,
                    "openWorldHint": True,
                },
                allow_sensitive_success=True,
            ),
            ToolDefinition(
                name="market_get_symbol_price",
                module="market",
                permission="NONE",
                description="Get a WEEX market symbol price. Public endpoint; no credential required.",
                input_schema=market_schema,
            ),
            ToolDefinition(
                name="market_get_depth",
                module="market",
                permission="NONE",
                description="Get WEEX order book depth. Public endpoint; no credential required.",
                input_schema=market_depth_schema,
            ),
            ToolDefinition(
                name="market_get_klines",
                module="market",
                permission="NONE",
                description="Get WEEX candlestick/K-line data. Public endpoint; no credential required.",
                input_schema=market_klines_schema,
            ),
            ToolDefinition(
                name="market_get_exchange_info",
                module="market",
                permission="NONE",
                description="Get WEEX trading rules/exchange info. Public endpoint; no credential required.",
                input_schema=market_exchange_info_schema,
            ),
            ToolDefinition(
                name="market_get_server_time",
                module="market",
                permission="NONE",
                description="Get the WEEX Spot or Futures server time. Public endpoint; no credential required.",
                input_schema=market_server_time_schema,
            ),
            ToolDefinition(
                name="market_ping",
                module="market",
                permission="NONE",
                description="Test WEEX Spot public API connectivity using the fixed ping endpoint.",
                input_schema=market_ping_schema,
            ),
            ToolDefinition(name="market_get_ticker_24h", module="market", permission="NONE", description="Get WEEX 24-hour ticker statistics.", input_schema=market_optional_symbol_schema),
            ToolDefinition(name="market_get_book_ticker", module="market", permission="NONE", description="Get WEEX best bid and ask quotes.", input_schema=market_optional_symbol_schema),
            ToolDefinition(name="market_get_recent_trades", module="market", permission="NONE", description="Get recent public WEEX trades.", input_schema=market_recent_trades_schema),
            ToolDefinition(name="market_get_funding_rate", module="market", permission="NONE", description="Get current or historical futures funding rates.", input_schema=market_funding_schema),
            ToolDefinition(name="market_get_open_interest", module="market", permission="NONE", description="Get current futures open interest.", input_schema=market_open_interest_schema),
            ToolDefinition(name="market_get_advanced_klines", module="market", permission="NONE", description="Get futures historical, index-price, or mark-price K-lines.", input_schema=market_advanced_klines_schema),
            ToolDefinition(name="market_get_catalog", module="market", permission="NONE", description="Get WEEX coin metadata or API-tradable symbol catalogs.", input_schema=market_catalog_schema),
            ToolDefinition(
                name="partner_get_affiliate_uids",
                module="partner",
                permission="USER_DATA",
                description="Get read-only WEEX Partner affiliate UID records.",
                input_schema=partner_affiliate_uids_schema,
            ),
            ToolDefinition(
                name="partner_get_channel_user_trade_and_asset",
                module="partner",
                permission="USER_DATA",
                description="Get read-only WEEX Partner channel-user trade and asset data.",
                input_schema=partner_channel_trade_asset_schema,
            ),
            ToolDefinition(
                name="partner_get_affiliate_commission",
                module="partner",
                permission="USER_DATA",
                description="Get read-only WEEX Partner affiliate commission records.",
                input_schema=partner_affiliate_commission_schema,
            ),
            ToolDefinition(
                name="partner_query_sub_channel_transactions",
                module="partner",
                permission="USER_DATA",
                description="Query read-only WEEX Partner sub-channel transaction statistics.",
                input_schema=partner_sub_channel_schema,
            ),
            ToolDefinition(
                name="partner_verify_referrals",
                module="partner",
                permission="USER_DATA",
                description="Verify read-only WEEX Partner referral relationships.",
                input_schema=partner_verify_referrals_schema,
            ),
            ToolDefinition(
                name="partner_get_referral_assets",
                module="partner",
                permission="USER_DATA",
                description="Get read-only WEEX Partner referral asset data.",
                input_schema=partner_referral_assets_schema,
            ),
            ToolDefinition(
                name="partner_get_referral_deal_data",
                module="partner",
                permission="USER_DATA",
                description="Get read-only WEEX Partner referral deal data.",
                input_schema=partner_referral_deal_data_schema,
            ),
            ToolDefinition(
                name="account_get_balance",
                module="account",
                permission="USER_DATA",
                description="Get account balances using a request-level credential context.",
                input_schema=account_schema,
            ),
            ToolDefinition(
                name="account_get_positions",
                module="account",
                permission="USER_DATA",
                description="Get futures positions using a request-level credential context.",
                input_schema=account_positions_schema,
            ),
            ToolDefinition(
                name="account_get_position",
                module="account",
                permission="USER_DATA",
                description="Get one live futures position using a request-level credential context.",
                input_schema=account_position_schema,
            ),
            ToolDefinition(
                name="account_get_orders",
                module="account",
                permission="USER_DATA",
                description="Get open, historical, or single order information using a request-level credential context.",
                input_schema=account_orders_schema,
            ),
            ToolDefinition(
                name="account_get_trades",
                module="account",
                permission="USER_DATA",
                description="Get user trade fills using a request-level credential context.",
                input_schema=account_trades_schema,
            ),
            ToolDefinition(
                name="account_get_bills",
                module="account",
                permission="USER_DATA",
                description="Get account bill/income records using a request-level credential context.",
                input_schema=account_bills_schema,
            ),
            ToolDefinition(name="account_get_config", module="account", permission="USER_DATA", description="Get read-only account configuration and capabilities.", input_schema=account_config_schema),
            ToolDefinition(name="account_get_commission_rate", module="account", permission="USER_DATA", description="Get futures maker and taker commission rates.", input_schema=account_commission_schema),
            ToolDefinition(name="account_get_symbol_config", module="account", permission="USER_DATA", description="Get futures account symbol configuration.", input_schema=account_symbol_config_schema),
            ToolDefinition(name="account_get_conditional_orders", module="account", permission="USER_DATA", description="Get open or historical futures conditional orders.", input_schema=account_conditional_orders_schema),
            ToolDefinition(name="account_get_transfer_records", module="account", permission="USER_DATA", description="Get read-only Spot account transfer history.", input_schema=account_transfer_records_schema),
            *_direct_tool_definitions(),
        ]
    return ToolRegistry([tool for tool in tool_definitions if tool.module in active_modules])


def _mode_variant(*, market: str, trading_mode: str | tuple[str, ...], status: str | None = None) -> dict[str, Any]:
    mode_schema: dict[str, Any]
    if isinstance(trading_mode, tuple):
        mode_schema = {"enum": list(trading_mode)}
    else:
        mode_schema = {"const": trading_mode}
    properties: dict[str, Any] = {
        "market": {"const": market},
        "trading_mode": mode_schema,
    }
    required = ["market", "trading_mode"]
    if status is not None:
        properties["status"] = {"const": status}
        required.append("status")
    return {"type": "object", "required": required, "properties": properties}


def _account_endpoint_variant(
    *,
    market: str,
    trading_mode: str,
    status: str | None = None,
    bill_type: str | None = None,
    required: tuple[str, ...] = (),
    allowed: tuple[str, ...] = (),
    forbidden: tuple[str, ...] = (),
    any_of_required: tuple[tuple[str, ...], ...] = (),
    property_overrides: dict[str, dict[str, Any]] | None = None,
    maximum_time_range_ms: int | None = None,
) -> dict[str, Any]:
    all_filter_fields = {
        "symbol", "order_id", "client_order_id", "start_time", "end_time", "limit", "page",
        "bill_type", "coin_id", "asset", "biz_type", "income_type", "month", "next_key_id", "next_key_time",
    }
    if not forbidden:
        forbidden = tuple(sorted(all_filter_fields - set(allowed)))
    properties: dict[str, Any] = {
        "market": {"const": market},
        "trading_mode": {"const": trading_mode},
    }
    properties.update(property_overrides or {})
    required_fields = ["market", "trading_mode", *required]
    if status is not None:
        properties["status"] = {"const": status}
        required_fields.append("status")
    if bill_type is not None:
        properties["bill_type"] = {"const": bill_type}
        required_fields.append("bill_type")
    constraints: list[dict[str, Any]] = [
        {"not": {"required": [field]}}
        for field in forbidden
    ]
    for alternatives in any_of_required:
        constraints.append({"anyOf": [{"required": [field]} for field in alternatives]})
    variant: dict[str, Any] = {
        "type": "object",
        "required": required_fields,
        "properties": properties,
    }
    if maximum_time_range_ms is not None:
        variant["x-weex-maxTimeRangeMs"] = maximum_time_range_ms
    if constraints:
        variant["allOf"] = constraints
    return variant


def _optional_time_pair_constraint() -> dict[str, Any]:
    return {
        "oneOf": [
            {"required": ["start_time", "end_time"]},
            {
                "allOf": [
                    {"not": {"required": ["start_time"]}},
                    {"not": {"required": ["end_time"]}},
                ]
            },
        ]
    }
