from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from . import __version__
from .adapters.account import AccountAdapter, WeexAccountRestAdapter
from .adapters.broker_management import WeexBrokerManagementRestAdapter
from .adapters.market import MarketPriceAdapter, WeexMarketRestAdapter
from .adapters.partner import PartnerAdapter, PartnerAdapterError, WeexPartnerRestAdapter
from .adapters.trade_guard import FailClosedTradeAdapter, TradeGuardAdapter
from .adapters.trade_rest import WeexTradeRestAdapter
from .adapters.wallet import WeexWalletRestAdapter
from .audit import AuditSink, FileAuditSink, LoggingAuditSink
from .compatibility import (
    BOUND_ACCOUNT_RUNTIME_PROFILES,
    build_boundary_static_manifest,
    build_compatibility_manifest,
)
from .execution_authorization import (
    ExecutionGrant,
    FailClosedGrantConsumer,
    GrantConsumer,
    GrantRecovery,
)
from .invocation_context import AuthenticatedInvocationContext
from .protocol import validate_jsonrpc_envelope
from .reconciliation import ReconciliationResult, reconcile_prepared_mutation
from .response import (
    _normalize_account_ids,
    build_transport_meta,
    error_response,
    jsonrpc_error,
    jsonrpc_result,
    mcp_call_tool_result,
)
from .schema_validation import SchemaValidationError, validate_tool_arguments
from .secret_provider import SecretProvider, UnconfiguredSecretProvider
from .settings import Settings
from .tool_registry import ToolDefinition, ToolRegistry, _funding_balances_tool, build_default_registry
from .tools.account import (
    get_balance,
    get_bills,
    get_commission_rate,
    get_conditional_orders,
    get_config,
    get_funding_balances,
    get_orders,
    get_position,
    get_positions,
    get_symbol_config,
    get_trades,
    get_transfer_records,
)
from .tools.broker_management import broker_management_tools, call_broker_management
from .tools.market import (
    get_advanced_klines,
    get_book_ticker,
    get_catalog,
    get_depth,
    get_exchange_info,
    get_funding_rate,
    get_klines,
    get_open_interest,
    get_recent_trades,
    get_server_time,
    get_symbol_price,
    get_ticker_24h,
    ping,
)
from .tools.partner import (
    get_affiliate_commission,
    get_affiliate_uids,
    get_channel_user_trade_and_asset,
    get_referral_assets,
    get_referral_deal_data,
    query_sub_channel_transactions,
    verify_referrals,
)
from .tools.trade import (
    _DIRECT_PREPARE_SPECS,
    _execute_direct_mutation,
    _execute_pure_mutation,
)
from .tools.trade import (
    prepare_mutation as prepare_direct_mutation,
)
from .tools.wallet import (
    _WALLET_ACTION,
    _WALLET_TOOL,
    _execute_granted_transfer_self,
    _prepare_wallet_transfer,
    transfer_self,
    wallet_transfer_self_tool,
)
from .trade_execution import (
    PreparedMutation,
    execute_granted_mutation,
)

if TYPE_CHECKING:
    from .tools.broker_oauth import BrokerOAuthWorkflow

LEGACY_PROTOCOL_VERSIONS = ("2025-06-18", "2025-11-25")
_PROFILES_WITHOUT_TRADE_WORKFLOW = frozenset({"standalone", "broker_server"})
_NAMED_RUNTIME_PROFILES = BOUND_ACCOUNT_RUNTIME_PROFILES
_BOUND_MODULES = frozenset({"account", "partner", "trade", "wallet", "broker_management"})
_FUNDING_TOOL = "account_get_funding_balances"
_BROKER_STRUCTURED_ONLY = frozenset({
    "broker_oauth_generate_authorization_url",
    "broker_oauth_exchange_code_for_api_key",
    "broker_management_register_user",
    "broker_management_create_api_key",
})


def _validate_direct_account_extensions(
    registry: ToolRegistry,
    *,
    settings: Settings,
    wallet_adapter: WeexWalletRestAdapter | None,
    broker_management_adapter: WeexBrokerManagementRestAdapter | None,
) -> None:
    for tool in registry.list_tools():
        name, module = tool["name"], tool["_meta"]["com.weex/mcp"]["module"]
        if name == _FUNDING_TOOL:
            definitions = [_funding_balances_tool()]
        elif module == "wallet" or name.startswith("wallet_"):
            if not settings.wallet_enabled or wallet_adapter is None:
                raise ValueError("Wallet tools require an enabled, bound Wallet composition.")
            definitions = [wallet_transfer_self_tool()]
        elif module == "broker_management" or name.startswith("broker_management_"):
            if not settings.broker_management_enabled or broker_management_adapter is None:
                raise ValueError("Broker management tools require an enabled, bound Broker composition.")
            definitions = broker_management_tools()
        else:
            continue
        if not any(tool == definition.to_mcp_tool() for definition in definitions):
            raise ValueError(f"Invalid direct Account extension tool contract: {name}.")


def _validate_named_trade_registry(runtime_profile: str, registry: ToolRegistry) -> None:
    if runtime_profile not in _NAMED_RUNTIME_PROFILES:
        return
    registered = [
        tool for tool in registry.list_tools()
        if tool["name"] in _DIRECT_PREPARE_SPECS or tool["_meta"]["com.weex/mcp"]["module"] == "trade"
    ]
    if not registered:
        return
    expected = {
        tool["name"]: tool
        for tool in build_default_registry(
            enabled_modules={"trade"},
            pure_trade=runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW,
            allow_dual_order_ids=runtime_profile == "embedded",
        ).list_tools()
    }
    for tool in registered:
        canonical = expected.get(tool["name"])
        if canonical is None or any(
            tool[key] != canonical[key] for key in ("inputSchema", "outputSchema", "annotations", "_meta")
        ):
            raise ValueError(f"Trade tool contract does not match {runtime_profile}: {tool['name']}.")


class McpService:
    def __init__(
        self,
        *,
        settings: Settings,
        runtime_profile: str,
        registry: ToolRegistry,
        market_adapter: MarketPriceAdapter,
        account_adapter: AccountAdapter,
        partner_adapter: PartnerAdapter | None,
        trade_adapter: TradeGuardAdapter,
        grant_consumer: GrantConsumer,
        audit_sink: AuditSink,
        broker_workflow: BrokerOAuthWorkflow | None = None,
        wallet_adapter: WeexWalletRestAdapter | None = None,
        broker_management_adapter: WeexBrokerManagementRestAdapter | None = None,
    ):
        has_broker_tools = any(
            tool["name"].startswith("broker_oauth_")
            or tool["_meta"]["com.weex/mcp"]["module"] == "broker"
            for tool in registry.list_tools()
        )
        if runtime_profile == "broker_server":
            if broker_workflow is None:
                raise ValueError("The Broker OAuth runtime profile requires an explicit Broker workflow.")
        elif has_broker_tools or broker_workflow is not None:
            raise ValueError("Broker OAuth tools require the explicit Broker composition.")
        _validate_named_trade_registry(runtime_profile, registry)
        _validate_direct_account_extensions(
            registry, settings=settings,
            wallet_adapter=wallet_adapter, broker_management_adapter=broker_management_adapter,
        )
        self.settings = settings
        self.runtime_profile = runtime_profile
        self.registry = registry
        self.market_adapter = market_adapter
        self.account_adapter = account_adapter
        self.partner_adapter = partner_adapter
        self.trade_adapter = trade_adapter
        self.grant_consumer = grant_consumer
        self.audit_sink = audit_sink
        self._broker_workflow = broker_workflow
        self._wallet_adapter = wallet_adapter
        self._broker_management_adapter = broker_management_adapter
        self.compatibility_manifest = build_compatibility_manifest(
            package_version=__version__,
            runtime_profile=runtime_profile,
            tools=self._effective_tools(),
        )
        self.boundary_static_manifest = build_boundary_static_manifest(
            package_version=__version__,
            composition_kind=runtime_profile,
            tools=self._effective_tools(),
        )

    def _require_trade_workflow_profile(self) -> None:
        if self.runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW:
            raise ValueError("Trade workflow requires an embedded host.")

    def prepare_mutation(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        invocation_context: AuthenticatedInvocationContext,
        now_ms: int | None = None,
    ) -> PreparedMutation:
        self._require_trade_workflow_profile()
        active_now = int(time.time() * 1000) if now_ms is None else now_ms
        if tool_name == _WALLET_TOOL:
            if self.runtime_profile != "embedded" or self._wallet_adapter is None or not self.registry.has_tool(tool_name):
                raise ValueError("Wallet module is disabled.")
            return _prepare_wallet_transfer(
                arguments=arguments, context=invocation_context, adapter=self._wallet_adapter, now_ms=active_now,
            )[0]
        if not self.settings.trade_enabled:
            raise ValueError("Trade module is disabled.")
        return prepare_direct_mutation(
            tool_name=tool_name,
            arguments=arguments,
            context=invocation_context,
            adapter=self.trade_adapter,
            now_ms=active_now,
            allow_dual_cancel=self.runtime_profile == "embedded",
        )

    def execute_mutation(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        invocation_context: AuthenticatedInvocationContext,
        write: Callable[[PreparedMutation], dict[str, Any]],
        now: Callable[[], int] | None = None,
    ) -> dict[str, Any]:
        self._require_trade_workflow_profile()
        active_now = now if now is not None else (lambda: int(time.time() * 1000))
        return execute_granted_mutation(
            tool_name=tool_name,
            arguments=arguments,
            invocation_context=invocation_context,
            grant_consumer=self.grant_consumer,
            final_prepare=lambda: self.prepare_mutation(
                tool_name=tool_name,
                arguments=arguments,
                invocation_context=invocation_context,
                now_ms=active_now(),
            ),
            write=write,
            now=active_now,
        )

    def recover_mutation(
        self,
        *,
        tool_name: str,
        invocation_context: AuthenticatedInvocationContext,
        now_ms: int | None = None,
    ) -> GrantRecovery:
        self._require_trade_workflow_profile()
        if not isinstance(tool_name, str) or not tool_name:
            raise ValueError("tool_name must be a non-empty string.")
        if (
            not isinstance(invocation_context, AuthenticatedInvocationContext)
            or invocation_context.account_binding is None
            or invocation_context.credential_binding is None
            or not isinstance(invocation_context.execution_grant, ExecutionGrant)
        ):
            raise ValueError("A claimed authenticated invocation context is required.")
        grant = invocation_context.execution_grant
        if (
            grant.state != "CLAIMED"
            or grant.tool_name != tool_name
            or grant.principal_id != invocation_context.principal.principal_id
            or grant.account_binding_id
            != invocation_context.account_binding.account_binding_id
            or grant.credential_fingerprint
            != invocation_context.credential_binding.credential_fingerprint
        ):
            raise ValueError("The claimed execution grant does not match the invocation context.")
        active_now = int(time.time() * 1000) if now_ms is None else now_ms
        if (
            isinstance(active_now, bool)
            or not isinstance(active_now, int)
            or active_now < 0
        ):
            raise ValueError("now_ms must be a non-negative Unix millisecond value.")
        recovered = self.grant_consumer.recover(
            grant_id=grant.grant_id,
            principal_id=grant.principal_id,
            account_binding_id=grant.account_binding_id,
            tool_name=grant.tool_name,
            now=active_now,
        )
        if (
            not isinstance(recovered, GrantRecovery)
            or recovered.grant_id != grant.grant_id
            or recovered.recovered_at != active_now
        ):
            raise ValueError("Grant consumer returned an invalid recovery result.")
        return recovered

    def reconcile_mutation(
        self,
        *,
        prepared_mutation: PreparedMutation | Mapping[str, Any],
        invocation_context: AuthenticatedInvocationContext,
        now_ms: int | None = None,
    ) -> ReconciliationResult:
        self._require_trade_workflow_profile()
        active_now = int(time.time() * 1000) if now_ms is None else now_ms
        return reconcile_prepared_mutation(
            prepared_mutation=prepared_mutation,
            invocation_context=invocation_context,
            now_ms=active_now,
            account_adapter=self.account_adapter,
        )

    def _effective_tools(self) -> list[dict[str, Any]]:
        return [
            tool
            for tool in self.registry.list_tools()
            if self.settings.trade_enabled or tool["_meta"]["com.weex/mcp"]["module"] != "trade"
        ]

    def _instructions(self) -> str:
        modules = {
            tool["_meta"]["com.weex/mcp"]["module"]
            for tool in self._effective_tools()
        }
        capabilities = [
            description
            for module, description in (
                ("market", "public market data"),
                ("account", "read-only account queries"),
                ("partner", "read-only Partner queries"),
                ("broker", "Broker OAuth authorization and API key binding"),
                ("wallet", "grant-authorized same-account Wallet transfers" if self.runtime_profile == "embedded"
                 else "same-account Wallet transfers"),
                ("broker_management", "Broker subaccount and internal transfer operations"),
                (
                    "trade",
                    "account-authorized trading" if self.runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW
                    else "grant-authorized direct trading",
                ),
            )
            if module in modules
        ]
        prefix = "WEEX MCP tools"
        if not capabilities:
            return f"{prefix} with no enabled tool capabilities."
        if len(capabilities) == 1:
            summary = capabilities[0]
        elif len(capabilities) == 2:
            summary = " and ".join(capabilities)
        else:
            summary = f"{', '.join(capabilities[:-1])}, and {capabilities[-1]}"
        return f"{prefix} for {summary}."

    def _runtime_availability(self) -> dict[str, Any]:
        tools = self._effective_tools()
        modules = {
            tool["_meta"]["com.weex/mcp"]["module"]
            for tool in tools
        }
        trade_present = "trade" in modules
        pure_trade = self.runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW
        adapter_ready = (
            callable(getattr(self.trade_adapter, "_submit_pure_mutation", None)) if pure_trade
            else not isinstance(self.trade_adapter, FailClosedTradeAdapter)
        )
        grant_ready = pure_trade or not isinstance(self.grant_consumer, FailClosedGrantConsumer)
        wallet_needs_grant = self.runtime_profile == "embedded" and "wallet" in modules
        direct_extension_ready = any(
            tool["_meta"]["com.weex/mcp"]["module"] in {"wallet", "broker_management"}
            and not tool["annotations"]["readOnlyHint"]
            for tool in tools
        ) and not wallet_needs_grant
        mutation_ready = (trade_present and adapter_ready and grant_ready) or direct_extension_ready or (
            wallet_needs_grant and grant_ready
        )
        action_required = []
        if trade_present and not adapter_ready:
            action_required.append("configure_trade_adapter")
        if (trade_present or wallet_needs_grant) and not grant_ready:
            action_required.append("configure_execution_grant_consumer")
        return {
            "effective_tools": [tool["name"] for tool in tools],
            "private_read_ready": "account" in modules if pure_trade else bool(modules & {"account", "partner"}),
            "mutation_ready": mutation_ready,
            "action_required": action_required,
        }

    def handle_jsonrpc(
        self,
        request: Any,
        *,
        context: AuthenticatedInvocationContext | None = None,
        protocol_version: str | None = None,
    ) -> dict[str, Any] | None:
        envelope_error = validate_jsonrpc_envelope(request)
        if envelope_error is not None:
            return envelope_error

        request_id = request.get("id")
        is_notification = "id" not in request
        method = str(request["method"])
        raw_params = request.get("params", {})
        params = {} if raw_params is None else raw_params
        if not isinstance(params, dict):
            return None if is_notification else jsonrpc_error(request_id, -32602, "JSON-RPC params must be an object.")

        active_protocol_version = protocol_version or self.settings.protocol_version
        requested_protocol_version = params.get("protocolVersion") if method == "initialize" else None
        if isinstance(requested_protocol_version, str) and requested_protocol_version in LEGACY_PROTOCOL_VERSIONS:
            active_protocol_version = requested_protocol_version
        is_legacy = active_protocol_version in LEGACY_PROTOCOL_VERSIONS

        # MCP notifications never receive a JSON-RPC response. In particular,
        # tools/call notifications are not executed, preventing unacknowledged
        # trade side effects.
        if is_notification:
            return None

        private_catalog = self.runtime_profile == "broker_server" or (
            self.runtime_profile == "standalone" and "account" in self.compatibility_manifest["modules"]
        )
        catalog_cache = (
            {"cacheScope": "private", "ttlMs": 0}
            if private_catalog
            else {"cacheScope": "public", "ttlMs": 300_000}
        )
        if method == "server/discover":
            return self._jsonrpc_result(
                request_id,
                {
                    "supportedVersions": [self.settings.protocol_version],
                    "capabilities": {"tools": {"listChanged": False}},
                    "instructions": self._instructions(),
                    **catalog_cache,
                    "_meta": {
                        "io.modelcontextprotocol/serverInfo": {
                            "name": self.settings.server_name,
                            "version": self.settings.server_version,
                        },
                        "com.weex/mcp": {
                            "compatibility": self.compatibility_manifest,
                            "boundaryStaticManifest": self.boundary_static_manifest,
                            "runtimeAvailability": self._runtime_availability(),
                        },
                    },
                },
                protocol_version=active_protocol_version,
            )
        if method == "initialize":
            if is_legacy and requested_protocol_version == active_protocol_version:
                return self._jsonrpc_result(
                    request_id,
                    {
                        "protocolVersion": active_protocol_version,
                        "capabilities": {"tools": {"listChanged": False}},
                        "serverInfo": {
                            "name": self.settings.server_name,
                            "version": self.settings.server_version,
                        },
                        "instructions": self._instructions(),
                    },
                    protocol_version=active_protocol_version,
                )
            return jsonrpc_error(
                request_id,
                -32601,
                f"initialize is not supported; use server/discover with protocol version {self.settings.protocol_version}.",
            )
        if method in {"ping", "notifications/initialized"}:
            return self._jsonrpc_result(request_id, {}, protocol_version=active_protocol_version)
        if method == "tools/list":
            tools = self._effective_tools()
            result: dict[str, Any] = {"tools": tools}
            if not is_legacy:
                result.update(catalog_cache)
            return self._jsonrpc_result(
                request_id,
                result,
                protocol_version=active_protocol_version,
                redact=False,
            )
        if method == "tools/call":
            name = params.get("name")
            if not isinstance(name, str) or not self.registry.has_tool(name):
                return jsonrpc_error(request_id, -32602, "Unknown tool.")
            tool = self.registry.get_tool(name)
            payload = self._call_tool(params, context=context)
            transport_meta = (
                build_transport_meta(
                    request_id=context.correlation.request_id,
                    payload=payload,
                )
                if tool is not None
                and tool.module in _BOUND_MODULES
                and isinstance(context, AuthenticatedInvocationContext)
                else None
            )
            broker_success = (
                self.runtime_profile == "broker_server"
                and name in _BROKER_STRUCTURED_ONLY
                and payload.get("ok") is True
            )
            response = self._jsonrpc_result(
                request_id,
                mcp_call_tool_result(
                    {"ok": True} if broker_success else payload,
                    transport_meta=transport_meta,
                ),
                protocol_version=active_protocol_version,
            )
            if broker_success:
                # The Broker receives the workflow's closed projection only in
                # structuredContent. Keep it out of the duplicate text and data.
                response["result"]["structuredContent"] = payload
            return response
        return jsonrpc_error(request_id, -32601, f"Unsupported method: {method}")

    def _jsonrpc_result(
        self,
        request_id: Any,
        result: dict[str, Any],
        *,
        protocol_version: str,
        redact: bool = True,
    ) -> dict[str, Any]:
        response = jsonrpc_result(request_id, result, redact=redact)
        if protocol_version in LEGACY_PROTOCOL_VERSIONS:
            response["result"].pop("resultType", None)
        return response

    def _call_tool(
        self,
        params: dict[str, Any],
        *,
        context: AuthenticatedInvocationContext | None,
    ) -> dict[str, Any]:
        name = params.get("name")
        raw_arguments = params.get("arguments")
        if raw_arguments is None:
            arguments: dict[str, Any] = {}
        elif not isinstance(raw_arguments, dict):
            return self._with_direct_invocation_rejected(
                name,
                {},
                error_response("invalid_arguments", "Tool arguments must be an object."),
            )
        else:
            arguments = raw_arguments
        if not isinstance(name, str) or not self.registry.has_tool(name):
            return error_response("unknown_tool", "Unknown tool.")
        tool = self.registry.get_tool(name)
        if tool is None:
            return error_response("unknown_tool", "Unknown tool.")

        if tool.module in _BOUND_MODULES and (
            not isinstance(context, AuthenticatedInvocationContext)
            or context.account_binding is None
            or context.credential_binding is None
        ):
            return self._finish_tool(
                tool,
                arguments,
                context if isinstance(context, AuthenticatedInvocationContext) else None,
                self._with_direct_invocation_rejected(
                    name,
                    arguments,
                    error_response(
                        "unauthorized",
                        "Complete authenticated invocation context is required for this tool.",
                    ),
                ),
            )
        if tool.module == "trade" and not self.settings.trade_enabled:
            return self._finish_tool(
                tool,
                arguments,
                context,
                self._with_direct_invocation_rejected(
                    name,
                    arguments,
                    error_response(
                    "module_disabled",
                    "Trade module is disabled.",
                    audit=context.audit_dict() if context is not None else None,
                    ),
                ),
            )
        if tool.module in _BOUND_MODULES:
            assert isinstance(context, AuthenticatedInvocationContext)
            assert context.account_binding is not None
            market = str(arguments.get("market") or "").strip().lower()
            if market == "contract":
                market = "futures"
            if (
                market in {"spot", "futures"}
                and market not in context.account_binding.allowed_markets
            ):
                return self._finish_tool(
                    tool,
                    arguments,
                    context,
                    self._with_direct_invocation_rejected(
                        name,
                        arguments,
                        error_response(
                            "permission_denied",
                            "Account binding does not allow the requested market.",
                        ),
                    ),
                )

        try:
            validate_tool_arguments(arguments, tool.input_schema, defer_conditional=True)
        except SchemaValidationError as exc:
            if tool.module == "broker":
                return error_response("invalid_arguments", "The Broker OAuth request is invalid.")
            if tool.module == "broker_management":
                return self._finish_tool(
                    tool, arguments, context, error_response("invalid_arguments", "The Broker management request is invalid."),
                )
            return self._finish_tool(
                tool,
                arguments,
                context,
                self._with_direct_invocation_rejected(
                    name,
                    arguments,
                    error_response("invalid_arguments", str(exc), details=exc.details),
                ),
            )

        result = self._dispatch_tool(name, arguments, context)
        if (
            self.runtime_profile in _NAMED_RUNTIME_PROFILES
            and tool.module == "account" and result.get("ok") is True and "data" in result
        ):
            result = {**result, "data": _normalize_account_ids(
                result["data"], position_records=name in {"account_get_position", "account_get_positions"},
            )}
        return self._finish_tool(tool, arguments, context, result)

    def _with_direct_invocation_rejected(
        self,
        name: Any,
        arguments: dict[str, Any],
        result: dict[str, Any],
    ) -> dict[str, Any]:
        del arguments
        if self.runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW or not isinstance(name, str):
            return result
        if name == _WALLET_TOOL and self.runtime_profile == "embedded":
            action = _WALLET_ACTION
        elif name in _DIRECT_PREPARE_SPECS:
            action = _DIRECT_PREPARE_SPECS[name][0]
        else:
            return result
        original_error = result.get("error")
        code = "invocation_rejected"
        message = "The direct mutation invocation was rejected."
        if isinstance(original_error, dict):
            if isinstance(original_error.get("code"), str):
                code = original_error["code"]
            if isinstance(original_error.get("message"), str):
                message = original_error["message"]
        category = (
            "authorization"
            if code in {"unauthorized", "permission_denied"}
            else "validation"
        )
        return {
            "ok": False,
            "action": action,
            "outcome": {
                "class": "invocation_rejected",
                "write_attempted": False,
                "grant_disposition": "unchanged",
            },
            "error": {
                "code": code,
                "message": message,
                "category": category,
                "retryable": False,
            },
        }

    def _dispatch_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: AuthenticatedInvocationContext | None,
    ) -> dict[str, Any]:
        if name == "market_get_symbol_price":
            return get_symbol_price(arguments, adapter=self.market_adapter)
        if name == "market_get_depth":
            return get_depth(arguments, adapter=self.market_adapter)
        if name == "market_get_klines":
            return get_klines(arguments, adapter=self.market_adapter)
        if name == "market_get_exchange_info":
            return get_exchange_info(arguments, adapter=self.market_adapter)
        if name == "market_get_server_time":
            return get_server_time(arguments, adapter=self.market_adapter)
        if name == "market_ping":
            return ping(arguments, adapter=self.market_adapter)
        if name == "market_get_ticker_24h":
            return get_ticker_24h(arguments, adapter=self.market_adapter)
        if name == "market_get_book_ticker":
            return get_book_ticker(arguments, adapter=self.market_adapter)
        if name == "market_get_recent_trades":
            return get_recent_trades(arguments, adapter=self.market_adapter)
        if name == "market_get_funding_rate":
            return get_funding_rate(arguments, adapter=self.market_adapter)
        if name == "market_get_open_interest":
            return get_open_interest(arguments, adapter=self.market_adapter)
        if name == "market_get_advanced_klines":
            return get_advanced_klines(arguments, adapter=self.market_adapter)
        if name == "market_get_catalog":
            return get_catalog(arguments, adapter=self.market_adapter)

        if self._broker_workflow is not None:
            if name == "broker_oauth_generate_authorization_url":
                return self._broker_workflow.start(arguments)
            if name == "broker_oauth_exchange_code_for_api_key":
                return self._broker_workflow.exchange(arguments)

        if context is None:
            return error_response(
                "unauthorized",
                "Authenticated invocation context is required for this tool.",
            )

        if name == _WALLET_TOOL and self._wallet_adapter is not None:
            if self.runtime_profile == "embedded":
                return _execute_granted_transfer_self(
                    arguments, context, adapter=self._wallet_adapter, grant_consumer=self.grant_consumer,
                    now=lambda: int(time.time() * 1000),
                )
            return transfer_self(arguments, context, adapter=self._wallet_adapter)
        if name.startswith("broker_management_") and self._broker_management_adapter is not None:
            return call_broker_management(name, arguments, context, adapter=self._broker_management_adapter)
        if name == _FUNDING_TOOL:
            return get_funding_balances(arguments, context, adapter=self.account_adapter)
        if name == "account_get_balance":
            return get_balance(arguments, context, adapter=self.account_adapter)
        if name == "account_get_positions":
            return get_positions(arguments, context, adapter=self.account_adapter)
        if name == "account_get_position":
            return get_position(arguments, context, adapter=self.account_adapter)
        if name == "account_get_orders":
            return get_orders(arguments, context, adapter=self.account_adapter)
        if name == "account_get_trades":
            return get_trades(arguments, context, adapter=self.account_adapter)
        if name == "account_get_bills":
            return get_bills(arguments, context, adapter=self.account_adapter)
        if name == "account_get_config":
            return get_config(arguments, context, adapter=self.account_adapter)
        if name == "account_get_commission_rate":
            return get_commission_rate(arguments, context, adapter=self.account_adapter)
        if name == "account_get_symbol_config":
            return get_symbol_config(arguments, context, adapter=self.account_adapter)
        if name == "account_get_conditional_orders":
            return get_conditional_orders(arguments, context, adapter=self.account_adapter)
        if name == "account_get_transfer_records":
            return get_transfer_records(arguments, context, adapter=self.account_adapter)
        if name.startswith("partner_"):
            if self.partner_adapter is None:
                return error_response("adapter_not_configured", "Partner adapter is not configured.")
            if name == "partner_get_affiliate_uids":
                return get_affiliate_uids(arguments, context, adapter=self.partner_adapter)
            if name == "partner_get_channel_user_trade_and_asset":
                return get_channel_user_trade_and_asset(arguments, context, adapter=self.partner_adapter)
            if name == "partner_get_affiliate_commission":
                return get_affiliate_commission(arguments, context, adapter=self.partner_adapter)
            if name == "partner_query_sub_channel_transactions":
                return query_sub_channel_transactions(arguments, context, adapter=self.partner_adapter)
            if name == "partner_verify_referrals":
                return verify_referrals(arguments, context, adapter=self.partner_adapter)
            if name == "partner_get_referral_assets":
                return get_referral_assets(arguments, context, adapter=self.partner_adapter)
            if name == "partner_get_referral_deal_data":
                return get_referral_deal_data(arguments, context, adapter=self.partner_adapter)
        if name in _DIRECT_PREPARE_SPECS:
            if self.runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW:
                return _execute_pure_mutation(
                    tool_name=name, arguments=arguments, context=context, adapter=self.trade_adapter,
                )
            return _execute_direct_mutation(
                tool_name=name,
                arguments=arguments,
                context=context,
                adapter=self.trade_adapter,
                grant_consumer=self.grant_consumer,
                now=lambda: int(time.time() * 1000),
                allow_dual_cancel=self.runtime_profile == "embedded",
                report_batch_preflight_error=self.runtime_profile == "embedded",
            )
        return error_response("unknown_tool", "Unknown tool.")

    def _finish_tool(
        self,
        tool: ToolDefinition,
        arguments: dict[str, Any],
        context: AuthenticatedInvocationContext | None,
        result: dict[str, Any],
    ) -> dict[str, Any]:
        if tool.module not in _BOUND_MODULES:
            return result
        event: dict[str, Any] = {
            "tool_name": tool.name,
            "module": tool.module,
            "permission": tool.permission,
            "success": bool(result.get("ok")),
        }
        if context is not None:
            event.update(context.audit_dict())
        if not result.get("ok") and isinstance(result.get("error"), dict):
            event["error_code"] = result["error"].get("code")
        try:
            self.audit_sink.record(event)
        except Exception as exc:  # Audit plumbing must not leak secrets or alter tool results.
            logging.getLogger("weex_mcp.audit").warning("audit sink failed: %s", exc.__class__.__name__)
        return result

def build_default_service(
    *,
    settings: Settings | None = None,
    trade_enabled: bool | None = None,
    runtime_profile: str = "default",
    registry: ToolRegistry | None = None,
    market_adapter: MarketPriceAdapter | None = None,
    account_adapter: AccountAdapter | None = None,
    partner_adapter: PartnerAdapter | None = None,
    secret_provider: SecretProvider | None = None,
    trade_adapter: TradeGuardAdapter | None = None,
    grant_consumer: GrantConsumer | None = None,
    audit_sink: AuditSink | None = None,
    broker_workflow: BrokerOAuthWorkflow | None = None,
) -> McpService:
    if trade_enabled is not None and not isinstance(trade_enabled, bool):
        raise ValueError("trade_enabled must be a boolean.")
    if runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW and secret_provider is None:
        trade_enabled = False
    if settings is None:
        settings = Settings(trade_enabled=bool(trade_enabled))
    elif trade_enabled is not None and trade_enabled != settings.trade_enabled:
        settings = replace(settings, trade_enabled=trade_enabled)
    if registry is not None:
        active_registry = registry
    else:
        # Explicit adapter injection is a Python Host composition signal. A
        # service built without injected private adapters remains public-only.
        enabled_modules = {"market"}
        if account_adapter is not None:
            enabled_modules.add("account")
        if partner_adapter is not None:
            enabled_modules.add("partner")
        if trade_adapter is not None:
            enabled_modules.add("trade")
        active_registry = build_default_registry(
            enabled_modules=enabled_modules,
            pure_trade=runtime_profile in _PROFILES_WITHOUT_TRADE_WORKFLOW,
            allow_dual_order_ids=runtime_profile == "embedded",
        )
    active_secret_provider = secret_provider if secret_provider is not None else UnconfiguredSecretProvider()
    wallet_adapter = None
    broker_management_adapter = None
    direct_extensions = {
        tool["name"] for tool in active_registry.list_tools()
        if tool["name"] == _FUNDING_TOOL or tool["name"].startswith(("wallet_", "broker_management_"))
    }
    if direct_extensions and secret_provider is None:
        raise ValueError("Direct Account extensions require a configured SecretProvider.")
    if _WALLET_TOOL in direct_extensions and runtime_profile in _NAMED_RUNTIME_PROFILES and settings.wallet_enabled:
        wallet_capabilities = set()
        if runtime_profile in {"broker_server", "embedded"}:
            wallet_capabilities.add("wallet.spot.transfer_self")
        if runtime_profile == "embedded":
            wallet_capabilities.add("transfer")
        wallet_adapter = WeexWalletRestAdapter(
            secret_provider=active_secret_provider,
            spot_base_url=settings.spot_base_url,
            timeout_seconds=settings.account_timeout_seconds,
            locale=settings.request_locale,
            required_capabilities=frozenset(wallet_capabilities),
        )
    if (
        any(name.startswith("broker_management_") for name in direct_extensions)
        and runtime_profile == "broker_server"
        and settings.broker_management_enabled
    ):
        broker_management_adapter = WeexBrokerManagementRestAdapter(
            secret_provider=active_secret_provider,
            spot_base_url=settings.spot_base_url,
            timeout_seconds=settings.account_timeout_seconds,
            locale=settings.request_locale,
        )
    active_market_adapter: MarketPriceAdapter
    if market_adapter is not None:
        active_market_adapter = market_adapter
    else:
        active_market_adapter = WeexMarketRestAdapter(
            spot_base_url=settings.spot_base_url,
            futures_base_url=settings.futures_base_url,
            timeout_seconds=settings.market_timeout_seconds,
            locale=settings.request_locale,
            max_attempts=settings.market_max_attempts,
            retry_base_delay_seconds=settings.market_retry_base_delay_seconds,
        )
    active_trade_adapter = trade_adapter
    if active_trade_adapter is None:
        if settings.trade_enabled:
            active_trade_adapter = WeexTradeRestAdapter(
                secret_provider=active_secret_provider,
                spot_base_url=settings.spot_base_url,
                futures_base_url=settings.futures_base_url,
                timeout_seconds=settings.account_timeout_seconds,
                locale=settings.request_locale,
                market_adapter=active_market_adapter,
            )
        else:
            active_trade_adapter = FailClosedTradeAdapter()
    active_audit_sink = audit_sink
    if active_audit_sink is None:
        active_audit_sink = FileAuditSink(settings.audit_log_file) if settings.audit_log_file else LoggingAuditSink()
    active_partner_adapter = partner_adapter
    if active_partner_adapter is None and any(
        tool["_meta"]["com.weex/mcp"]["module"] == "partner"
        for tool in active_registry.list_tools()
    ):
        try:
            active_partner_adapter = WeexPartnerRestAdapter(
                secret_provider=active_secret_provider,
                base_url=settings.spot_base_url,
                timeout_seconds=settings.partner_timeout_seconds,
                locale=settings.request_locale,
                enforce_partner_capabilities=runtime_profile not in _PROFILES_WITHOUT_TRADE_WORKFLOW,
            )
        except PartnerAdapterError as exc:
            # A trusted host's Spot route need not be a Partner origin.
            if runtime_profile not in {"embedded", "local_user", *_PROFILES_WITHOUT_TRADE_WORKFLOW} or exc.code != "partner_origin_invalid":
                raise

    return McpService(
        settings=settings,
        runtime_profile=runtime_profile,
        registry=active_registry,
        market_adapter=active_market_adapter,
        account_adapter=account_adapter
        or WeexAccountRestAdapter(
            secret_provider=active_secret_provider,
            spot_base_url=settings.spot_base_url,
            futures_base_url=settings.futures_base_url,
            timeout_seconds=settings.account_timeout_seconds,
            locale=settings.request_locale,
            enforce_funding_capabilities=runtime_profile == "embedded",
        ),
        partner_adapter=active_partner_adapter,
        trade_adapter=active_trade_adapter,
        grant_consumer=grant_consumer or FailClosedGrantConsumer(),
        audit_sink=active_audit_sink,
        broker_workflow=broker_workflow,
        wallet_adapter=wallet_adapter,
        broker_management_adapter=broker_management_adapter,
    )
