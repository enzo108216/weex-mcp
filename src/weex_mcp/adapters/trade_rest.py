from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import time
from collections.abc import Callable, Iterator
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from ..invocation_context import AuthenticatedInvocationContext
from ..secret_provider import (
    ResolvedWeexCredential,
    SecretProvider,
    SecretProviderError,
    resolve_bound_credential,
    validate_resolved_credential,
)
from ..trade_execution import (
    DIRECT_PRECONDITION_POLICIES,
    TradeExecution,
    canonical_object_digest,
    canonical_payload_hash,
)
from .market import FUTURES_STANDARD_DEMO_ORIGINS, MarketPriceAdapter, WeexMarketRestAdapter
from .rest_errors import SUCCESS_CODES, WeexRestBusinessError, raise_for_weex_business_error
from .trade_guard import TradeMutationError, _aggregate_item_class, _ProvenPrewriteRejection, mutation_outcome

SPOT_BASE_URL = "https://api-spot.weex.com"
FUTURES_BASE_URL = "https://api-contract.weex.com"
SPOT_ORDER_PATH = "/api/v3/order"
FUTURES_ORDER_PATH = "/capi/v3/order"
FUTURES_DEMO_ORDER_PATH = "/capi/v3/sim/order"
FUTURES_LEVERAGE_PATH = "/capi/v3/account/leverage"
FUTURES_MARGIN_MODE_PATH = "/capi/v3/account/marginType"
FUTURES_SYMBOL_CONFIG_PATH = "/capi/v3/account/symbolConfig"
SPOT_ACCOUNT_CONFIG_PATH = "/api/v3/account"
FUTURES_ACCOUNT_CONFIG_PATH = "/capi/v3/account/accountConfig"
SPOT_BATCH_ORDER_PATH = "/api/v3/order/batch"
FUTURES_BATCH_ORDER_PATH = "/capi/v3/batchOrders"
SPOT_CANCEL_SCOPE_PATH = "/api/v3/openOrders"
FUTURES_CANCEL_SCOPE_PATH = "/capi/v3/allOpenOrders"
FUTURES_ALGO_SCOPE_PATH = "/capi/v3/algoOpenOrders"
FUTURES_OPEN_ORDERS_PATH = "/capi/v3/openOrders"
FUTURES_OPEN_ALGO_ORDERS_PATH = "/capi/v3/openAlgoOrders"
FUTURES_ALGO_ORDER_PATH = "/capi/v3/algoOrder"
FUTURES_PLACE_TP_SL_PATH = "/capi/v3/placeTpSlOrder"
FUTURES_MODIFY_TP_SL_PATH = "/capi/v3/modifyTpSlOrder"
FUTURES_CLOSE_POSITIONS_PATH = "/capi/v3/closePositions"
FUTURES_POSITION_MARGIN_PATH = "/capi/v3/account/positionMargin"
FUTURES_AUTO_APPEND_MARGIN_PATH = "/capi/v3/account/modifyAutoAppendMargin"
_CANCEL_ACTIONS = {"cancel_order", "batch_cancel", "cancel_scope", "conditional_cancel"}
_CANCEL_UNKNOWN_CODES = {"UNKNOWN", "UNKNOWN_ORDER_CANCEL_RESULT", "FAILED_ORDER_UNKNOWN_STATUS", "UNRECOGNIZED"}
_FUTURES_CANCEL_ACCEPTED_CODES = {"SUCCESS_ORDER_CANCELING", "SUCCESS_ORDER_CANCELED"}
_FUTURES_CANCEL_REJECTED_CODES = {"FAILED_ORDER_NOT_FOUND", "FAILED_ORDER_FILLED"}
_FUTURES_CANCEL_RESULT_CODES = {"SUCCESS"} | _FUTURES_CANCEL_ACCEPTED_CODES | _FUTURES_CANCEL_REJECTED_CODES | _CANCEL_UNKNOWN_CODES
_PREWRITE_DENIAL_PLACEMENTS = frozenset({
    ("spot", "order", SPOT_ORDER_PATH),
    ("spot", "batch_order", SPOT_BATCH_ORDER_PATH),
    ("futures", "order", FUTURES_ORDER_PATH),
    ("futures", "batch_order", FUTURES_BATCH_ORDER_PATH),
    ("futures", "conditional_order", FUTURES_ALGO_ORDER_PATH),
    ("futures", "tp_sl", FUTURES_PLACE_TP_SL_PATH),
})
# OpenAPI V3 CommonErrorCode: these statuses originate in checks before the
# placement endpoint runs. Auth errors also mapped from gRPC are excluded.
_PREWRITE_DENIAL_HTTP_STATUS = {
    -1044: 401, -1046: 401, -1049: 401,
    -1052: 403, -1056: 403, -1060: 403,
}

_EXPLICIT_LEVERAGE_FIELD_MAP = (
    ("cross_leverage", "crossLeverage"),
    ("isolated_long_leverage", "isolatedLongLeverage"),
    ("isolated_short_leverage", "isolatedShortLeverage"),
)
FUTURES_POSITIONS_PATH = "/capi/v3/account/position/allPosition"
_FUTURES_OPEN_ORDER_PAGE_SIZE = 100
SPOT_USDT_MIN_ORDER_VALUE = Decimal("5")
FUTURES_HTTP_200_SUCCESS_PATHS = {
    FUTURES_MARGIN_MODE_PATH,
    FUTURES_POSITION_MARGIN_PATH,
    FUTURES_AUTO_APPEND_MARGIN_PATH,
}

PreparedTransport = Callable[[dict[str, Any], float], bytes]


class TradeRequestBindingRequiresLiveState(ValueError):
    """Raised when a zero-network description cannot determine the final wire request."""


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(
        self,
        req: Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        return None


_NO_REDIRECT_OPENER = build_opener(_NoRedirectHandler())


class WeexTradeRestAdapter:
    """Signed WEEX trade adapter for spot and futures order operations.

    The adapter never stores resolved credentials. Preview resolves the injected
    provider only to validate the request and permission; confirmation resolves
    it again immediately before the signed exchange request.
    """

    def __init__(
        self,
        *,
        secret_provider: SecretProvider,
        spot_base_url: str = SPOT_BASE_URL,
        futures_base_url: str = FUTURES_BASE_URL,
        timeout_seconds: float = 5.0,
        locale: str = "en-US",
        transport: PreparedTransport | None = None,
        time_func: Callable[[], float] | None = None,
        market_adapter: MarketPriceAdapter | None = None,
    ):
        self.secret_provider = secret_provider
        self.spot_base_url = spot_base_url.rstrip("/")
        self.futures_base_url = futures_base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self.locale = locale
        self.transport = transport or _default_transport
        self.time_func = time_func or time.time
        self.market_adapter = market_adapter or WeexMarketRestAdapter(
            spot_base_url=self.spot_base_url,
            futures_base_url=self.futures_base_url,
            timeout_seconds=timeout_seconds,
            locale=locale,
        )

    def preview_order(
        self,
        *,
        arguments: dict[str, Any],
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        self._credential_for_request(credential, context)
        binding = build_trade_request_binding(
            "order", arguments, futures_base_url=self.futures_base_url,
        )
        market = str(binding["market"])
        trading_mode = str(binding["trading_mode"])
        body = dict(binding["body"])
        catalog_symbol = _normalize_catalog_symbol(
            arguments.get("symbol"),
            market=market,
            trading_mode=trading_mode,
            futures_base_url=self.futures_base_url,
        )
        symbol_rule = _find_symbol_rule(
            self.market_adapter.get_exchange_info(market=market, symbol=catalog_symbol),
            symbol=catalog_symbol,
            market=market,
        )
        _validate_order_rules(
            body, symbol_rule, market=market, apply_market_open_limit=binding["path"] == FUTURES_ORDER_PATH,
        )
        return _preview(
            action="order",
            market=market,
            trading_mode=trading_mode,
            endpoint=str(binding["path"]),
            body=body,
            risk_alerts=["live_order_requires_confirmation"]
            if trading_mode == "live"
            else ["demo_futures_order", "Demo futures orders are not submitted to the live market."],
        )

    def confirm_order(
        self,
        *,
        execution: TradeExecution,
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        body = dict(execution.summary.get("request_body") or {})
        endpoint = str(execution.summary.get("endpoint") or "")
        mutation_details = _mutation_identity_details(action="order", request_binding=body)
        try:
            if execution.summary.get("action") not in (None, "order"):
                raise ValueError("Execution action is not an order.")
            _validate_execution_order(
                execution.market, execution.trading_mode, endpoint, body,
                futures_base_url=self.futures_base_url,
            )
            credential = self._credential_for_request(credential, context)
        except Exception as exc:
            raise _pre_mutation_error(exc, details=mutation_details) from exc
        payload = self._request(
            market=execution.market,
            method="POST",
            path=endpoint,
            query={},
            body=body,
            credential=credential,
            mutation_action="order",
            mutation_details=mutation_details,
        )
        try:
            result = _normalize_order_confirm_result(
                market=execution.market,
                request_body=body,
                payload=payload,
            )
        except WeexRestBusinessError as exc:
            raise _post_mutation_error(
                exc,
                unknown_message="WEEX order result is unknown.",
                details=mutation_details,
            ) from exc
        result["_outcome"] = _accepted_mutation_outcome(
            action="order",
            result=result,
            request_binding=body,
        )
        return result

    def preview_cancel_order(
        self,
        *,
        arguments: dict[str, Any],
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        self._credential_for_request(credential, context)
        binding = build_trade_request_binding("cancel_order", arguments)
        return _preview(
            action="cancel_order",
            market=str(binding["market"]),
            trading_mode=str(binding["trading_mode"]),
            endpoint=str(binding["path"]),
            query=dict(binding["query"]),
            risk_alerts=["live_cancel_requires_confirmation"],
        )

    def confirm_cancel_order(
        self,
        *,
        execution: TradeExecution,
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        path = str(execution.summary.get("endpoint") or "")
        query = {str(k): str(v) for k, v in dict(execution.summary.get("request_query") or {}).items()}
        mutation_details = _mutation_identity_details(action="cancel_order", request_binding=query)
        try:
            if execution.summary.get("action") != "cancel_order":
                raise ValueError("Execution action is not a cancel_order.")
            if path not in {SPOT_ORDER_PATH, FUTURES_ORDER_PATH} or execution.trading_mode != "live":
                raise ValueError("Execution endpoint is not a supported live cancel endpoint.")
            credential = self._credential_for_request(credential, context)
        except Exception as exc:
            raise _pre_mutation_error(exc, details=mutation_details) from exc
        payload = self._request(
            market=execution.market,
            method="DELETE",
            path=path,
            query=query,
            body={},
            credential=credential,
            mutation_action="cancel_order",
            mutation_details=mutation_details,
        )
        try:
            result = _normalize_cancel_confirm_result(
                market=execution.market,
                request_query=query,
                payload=payload,
            )
        except WeexRestBusinessError as exc:
            raise _post_mutation_error(
                exc,
                unknown_message="WEEX cancellation result is unknown.",
                details=mutation_details,
            ) from exc
        result["_outcome"] = _accepted_mutation_outcome(
            action="cancel_order",
            result=result,
            request_binding=query,
        )
        return result

    def preview_leverage(
        self,
        *,
        arguments: dict[str, Any],
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        resolved_credential = self._credential_for_request(credential, context)
        market, trading_mode = _normalize_market_mode(arguments)
        if market != "futures" or trading_mode != "live":
            raise ValueError("Leverage endpoint only supports live futures.")
        symbol = _normalize_symbol(arguments.get("symbol"))
        explicit_fields = [
            (source, target)
            for source, target in _EXPLICIT_LEVERAGE_FIELD_MAP
            if source in arguments
        ]
        if explicit_fields:
            binding = build_trade_request_binding("update_leverage", arguments)
            explicit_body = dict(binding["body"])
            symbol_rule = _find_symbol_rule(
                self.market_adapter.get_exchange_info(market="futures", symbol=symbol),
                symbol=symbol,
                market="futures",
            )
            for _source, target in explicit_fields:
                _validate_leverage_rule(str(explicit_body[target]), symbol_rule)
            preview = _preview(
                action="update_leverage",
                market=market,
                trading_mode=trading_mode,
                endpoint=str(binding["path"]),
                body=explicit_body,
                risk_alerts=["leverage_change_requires_confirmation"],
            )
            preview["summary"]["leverage_mode"] = "explicit_atomic"
            return preview

        leverage = _positive_decimal(arguments.get("leverage"), "leverage")
        symbol_rule = _find_symbol_rule(
            self.market_adapter.get_exchange_info(market="futures", symbol=symbol),
            symbol=symbol,
            market="futures",
        )
        _validate_leverage_rule(leverage, symbol_rule)
        _normalize_margin_mode(arguments.get("margin_mode"))
        current_leverages = _extract_symbol_leverages(
            self._request(
                market="futures",
                method="GET",
                path=FUTURES_SYMBOL_CONFIG_PATH,
                query={"symbol": symbol},
                body={},
                credential=resolved_credential,
            ),
            symbol=symbol,
        )
        binding = build_trade_request_binding(
            "update_leverage",
            arguments,
            current_leverages=current_leverages,
        )
        return _preview(
            action="update_leverage",
            market=market,
            trading_mode=trading_mode,
            endpoint=str(binding["path"]),
            body=dict(binding["body"]),
            risk_alerts=["leverage_change_requires_confirmation"],
        )

    def confirm_leverage(self, *, execution: TradeExecution, credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        return self._confirm_mutation(execution=execution, expected_action="update_leverage", endpoint=FUTURES_LEVERAGE_PATH, credential=credential, context=context)

    def preview_margin_mode(
        self,
        *,
        arguments: dict[str, Any],
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        self._credential_for_request(credential, context)
        market, trading_mode = _normalize_market_mode(arguments)
        if market != "futures" or trading_mode != "live":
            raise ValueError("Margin mode endpoint only supports live futures.")
        symbol = _normalize_symbol(arguments.get("symbol"))
        _find_symbol_rule(
            self.market_adapter.get_exchange_info(market="futures", symbol=symbol),
            symbol=symbol,
            market="futures",
        )
        binding = build_trade_request_binding("change_margin_mode", arguments)
        body = dict(binding["body"])
        return _preview(
            action="change_margin_mode",
            market=market,
            trading_mode=trading_mode,
            endpoint=str(binding["path"]),
            body=body,
            risk_alerts=["margin_mode_change_requires_confirmation"],
        )

    def confirm_margin_mode(self, *, execution: TradeExecution, credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        return self._confirm_mutation(execution=execution, expected_action="change_margin_mode", endpoint=FUTURES_MARGIN_MODE_PATH, credential=credential, context=context)

    def preview_mutation(
        self,
        *,
        action: str,
        arguments: dict[str, Any],
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        resolved = self._credential_for_request(credential, context)
        market, trading_mode = _normalize_market_mode(arguments)
        if trading_mode != "live":
            raise ValueError("Extended trade mutations only support live trading_mode.")
        deferred_binding_actions = {
            "batch_order",
            "tp_sl",
            "position_margin",
            "auto_append_margin",
        }
        binding = (
            None
            if action in deferred_binding_actions
            else build_trade_request_binding(action, arguments)
        )
        builders: dict[str, Callable[..., dict[str, Any]]] = {
            "batch_order": self._preview_batch_order,
            "batch_cancel": self._preview_batch_cancel,
            "cancel_scope": self._preview_cancel_scope,
            "conditional_order": self._preview_conditional_order,
            "conditional_cancel": self._preview_conditional_cancel,
            "tp_sl": self._preview_tp_sl,
            "close_positions": self._preview_close_positions,
            "position_margin": self._preview_position_margin,
            "auto_append_margin": self._preview_auto_append_margin,
        }
        builder = builders.get(action)
        if builder is None:
            raise ValueError("Unsupported trade mutation action.")
        builder_arguments: dict[str, Any] = {
            "arguments": arguments,
            "binding": binding,
            "credential": resolved,
        }
        if binding is None:
            builder_arguments.update(
                {"market": market, "trading_mode": trading_mode}
            )
        return builder(**builder_arguments)

    def _preview_direct_close_positions(
        self,
        *,
        arguments: dict[str, Any],
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        resolved = self._credential_for_request(credential, context)
        market, trading_mode = _normalize_market_mode(arguments)
        if market != "futures" or trading_mode != "live":
            raise ValueError("Position close only supports live futures.")
        binding = build_trade_request_binding("close_positions", arguments)
        return self._preview_close_positions(
            arguments=arguments,
            binding=binding,
            credential=resolved,
            allow_empty_dynamic_scope=True,
        )

    def prepare_direct_facts(
        self,
        *,
        tool_name: str,
        arguments: dict[str, Any],
        legacy_arguments: dict[str, Any],
        execution: TradeExecution,
        credential: ResolvedWeexCredential,
        context: AuthenticatedInvocationContext,
        observed_at: int,
    ) -> dict[str, Any]:
        validate_resolved_credential(context, credential)
        return _build_direct_prepare_facts(
            adapter=self,
            tool_name=tool_name,
            arguments=arguments,
            legacy_arguments=legacy_arguments,
            execution=execution,
            credential=credential,
            observed_at=observed_at,
        )

    def confirm_mutation(
        self,
        *,
        execution: TradeExecution,
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        return self._confirm_extended_mutation(
            execution=execution,
            credential=credential,
            context=context,
            allow_empty_dynamic_scope=False,
        )

    def _confirm_direct_mutation(
        self,
        *,
        execution: TradeExecution,
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> dict[str, Any]:
        return self._confirm_extended_mutation(
            execution=execution,
            credential=credential,
            context=context,
            allow_empty_dynamic_scope=True,
        )

    def _confirm_extended_mutation(
        self,
        *,
        execution: TradeExecution,
        credential: Any,
        context: AuthenticatedInvocationContext,
        allow_empty_dynamic_scope: bool,
    ) -> dict[str, Any]:
        action = execution.action
        endpoint = str(execution.summary.get("endpoint") or "")
        binding = execution.summary.get("request_body")
        if not isinstance(binding, dict):
            binding = execution.summary.get("request_query")
        if not isinstance(binding, dict):
            binding = {}
        mutation_details = _mutation_identity_details(action=action, request_binding=binding)
        try:
            if execution.trading_mode != "live":
                raise ValueError("Extended trade mutations only support live trading_mode.")
            method, binding_field = _mutation_transport(
                action=action,
                market=execution.market,
                endpoint=endpoint,
            )
            if execution.summary.get("action") != action:
                raise ValueError("Execution action binding is invalid.")
            raw_binding = execution.summary.get(binding_field)
            if not isinstance(raw_binding, dict):
                raise ValueError("Execution request binding is invalid.")
            binding = (
                _normalize_json_long_binding(
                    action=action,
                    market=execution.market,
                    binding=raw_binding,
                )
                if binding_field == "request_body"
                else raw_binding
            )
            mutation_details = _mutation_identity_details(action=action, request_binding=binding)
            credential = self._credential_for_request(credential, context)
        except Exception as exc:
            raise _pre_mutation_error(exc, details=mutation_details) from exc
        position_before: dict[str, Any] | None = None
        margin_before: Decimal | None = None
        try:
            if action == "position_margin":
                position_id = _normalize_order_id(binding.get("isolatedPositionId"))
                position_before = _require_isolated_position(self._load_positions(credential), position_id)
                margin_before = _required_position_decimal(position_before, "isolatedMargin")
                _position_margin_target(binding=binding, margin_before=margin_before)
            elif action == "auto_append_margin":
                position_id = _normalize_order_id(binding.get("positionId"))
                position_before = _require_isolated_position(self._load_positions(credential), position_id)
                if not isinstance(binding.get("autoAppendMargin"), bool):
                    raise ValueError("Execution auto-append-margin binding is invalid.")
        except Exception as exc:
            raise _pre_mutation_error(exc, details=mutation_details) from exc
        payload = self._request(
            market=execution.market,
            method=method,
            path=endpoint,
            query={str(key): str(value) for key, value in binding.items()} if binding_field == "request_query" else {},
            body=dict(binding) if binding_field == "request_body" else {},
            credential=credential,
            mutation_action=action,
            mutation_details=mutation_details,
        )
        try:
            result = _normalize_mutation_result(
                action=action,
                market=execution.market,
                endpoint=endpoint,
                request_binding=binding,
                payload=payload,
                allow_empty_dynamic_scope=(
                    allow_empty_dynamic_scope
                    and (
                        action == "cancel_scope"
                        or (
                            action == "close_positions"
                            and "positionId" not in binding
                        )
                    )
                ),
            )
            if action == "position_margin":
                assert margin_before is not None
                position_id = str(binding["isolatedPositionId"])
                position_after = _require_isolated_position(self._load_positions(credential), position_id)
                margin_after = _required_position_decimal(position_after, "isolatedMargin")
                target_margin = _position_margin_target(binding=binding, margin_before=margin_before)
                if margin_after != target_margin:
                    raise WeexRestBusinessError(
                        code="invalid_response",
                        message="WEEX position-margin response was not confirmed by position read-back.",
                        payload={"positionId": position_id},
                    )
                result["verification"] = {
                    "position_id": position_id,
                    "isolated_margin_before": str(margin_before),
                    "isolated_margin_after": str(margin_after),
                }
            elif action == "auto_append_margin":
                position_id = str(binding["positionId"])
                position_after = _require_isolated_position(self._load_positions(credential), position_id)
                enabled_after = position_after.get("isAutoAppendIsolatedMargin")
                if not isinstance(enabled_after, bool) or enabled_after is not binding["autoAppendMargin"]:
                    raise WeexRestBusinessError(
                        code="invalid_response",
                        message="WEEX auto-append-margin response was not confirmed by position read-back.",
                        payload={"positionId": position_id},
                    )
                result["verification"] = {
                    "position_id": position_id,
                    "auto_append_margin_before": position_before.get("isAutoAppendIsolatedMargin") if position_before else None,
                    "auto_append_margin_after": enabled_after,
                }
        except TradeMutationError:
            raise
        except Exception as exc:
            safe_details = exc.safe_details() if isinstance(exc, WeexRestBusinessError) else {}
            raise _mutation_unknown_error(
                message="WEEX mutation result is unknown after submission.",
                details=_merge_safe_details(mutation_details, **safe_details),
            ) from exc
        if (
            allow_empty_dynamic_scope
            and action in {"cancel_scope", "close_positions"}
            and result.get("items") == []
        ):
            result["_outcome"] = mutation_outcome(
                outcome_class="accepted",
                write_attempted=True,
                action=action,
            )
        else:
            result["_outcome"] = _accepted_mutation_outcome(
                action=action,
                result=result,
                request_binding=binding,
            )
        return result

    def _preview_batch_order(
        self,
        *,
        arguments: dict[str, Any],
        binding: None,
        credential: Any,
        market: str,
        trading_mode: str,
    ) -> dict[str, Any]:
        del binding, credential
        raw_orders = arguments.get("orders")
        maximum = 10 if market == "spot" else 5
        if not isinstance(raw_orders, list) or not 1 <= len(raw_orders) <= maximum:
            raise ValueError(f"orders must contain between 1 and {maximum} items.")
        bodies: list[dict[str, Any]] = []
        client_ids: set[str] = set()
        spot_symbol: str | None = None
        for raw_order in raw_orders:
            if not isinstance(raw_order, dict):
                raise ValueError("Each batch order must be an object.")
            order_arguments = {
                **raw_order,
                "market": market,
                "trading_mode": trading_mode,
            }
            body = _build_order_body(
                order_arguments,
                market=market,
                trading_mode=trading_mode,
            )
            client_id = str(body["newClientOrderId"])
            if client_id in client_ids:
                raise ValueError(
                    "client_order_id values must be unique within a batch."
                )
            client_ids.add(client_id)
            symbol = str(body["symbol"])
            if market == "spot":
                if spot_symbol is None:
                    spot_symbol = symbol
                elif symbol != spot_symbol:
                    raise ValueError(
                        "All Spot batch orders must use the same symbol."
                    )
            rule = _find_symbol_rule(
                self.market_adapter.get_exchange_info(market=market, symbol=symbol),
                symbol=symbol,
                market=market,
            )
            _validate_order_rules(body, rule, market=market, apply_market_open_limit=market == "futures")
            bodies.append(body)
        if market == "spot":
            assert spot_symbol is not None
            request_body = {
                "symbol": spot_symbol,
                "orderList": [
                    {key: value for key, value in item.items() if key != "symbol"}
                    for item in bodies
                ],
            }
            endpoint = SPOT_BATCH_ORDER_PATH
        else:
            request_body = {"batchOrders": bodies}
            endpoint = FUTURES_BATCH_ORDER_PATH
        return _preview(
            action="batch_order",
            market=market,
            trading_mode=trading_mode,
            endpoint=endpoint,
            body=request_body,
            risk_alerts=["batch_order_requires_confirmation", f"batch_size:{len(bodies)}"],
        )

    def _preview_batch_cancel(self, *, arguments: dict[str, Any], binding: dict[str, Any], credential: Any) -> dict[str, Any]:
        del arguments, credential
        body = dict(binding["body"])
        normalized = next(iter(body.values()))
        return _preview(
            action="batch_cancel",
            market=str(binding["market"]),
            trading_mode=str(binding["trading_mode"]),
            endpoint=str(binding["path"]),
            body=body,
            risk_alerts=["batch_cancel_requires_confirmation", f"batch_size:{len(normalized)}"],
        )

    def _preview_cancel_scope(self, *, arguments: dict[str, Any], binding: dict[str, Any], credential: Any) -> dict[str, Any]:
        del credential
        order_kind = str(arguments.get("order_kind") or "").strip().lower()
        scope = str(arguments.get("scope") or "").strip().lower()
        return _preview(
            action="cancel_scope",
            market=str(binding["market"]),
            trading_mode=str(binding["trading_mode"]),
            endpoint=str(binding["path"]),
            query=dict(binding["query"]),
            risk_alerts=["scope_cancel_requires_confirmation", f"scope:{scope}", f"order_kind:{order_kind}"],
        )

    def _preview_conditional_order(self, *, arguments: dict[str, Any], binding: dict[str, Any], credential: Any) -> dict[str, Any]:
        del arguments, credential
        body = dict(binding["body"])
        rule = _find_symbol_rule(
            self.market_adapter.get_exchange_info(market="futures", symbol=body["symbol"]),
            symbol=body["symbol"],
            market="futures",
        )
        _validate_order_rules(
            {"type": "LIMIT" if "price" in body else "MARKET", "quantity": body["quantity"], **({"price": body["price"]} if "price" in body else {})},
            rule,
            market="futures",
        )
        _validate_trigger_price(body["triggerPrice"], "triggerPrice", rule)
        return _preview(
            action="conditional_order",
            market=str(binding["market"]),
            trading_mode=str(binding["trading_mode"]),
            endpoint=str(binding["path"]),
            body=body,
            risk_alerts=["conditional_order_requires_confirmation"],
        )

    def _preview_conditional_cancel(self, *, arguments: dict[str, Any], binding: dict[str, Any], credential: Any) -> dict[str, Any]:
        del arguments, credential
        return _preview(
            action="conditional_cancel",
            market=str(binding["market"]),
            trading_mode=str(binding["trading_mode"]),
            endpoint=str(binding["path"]),
            query=dict(binding["query"]),
            risk_alerts=["conditional_cancel_requires_confirmation"],
        )

    def _preview_tp_sl(
        self,
        *,
        arguments: dict[str, Any],
        binding: None,
        credential: Any,
        market: str,
        trading_mode: str,
    ) -> dict[str, Any]:
        del binding, credential
        if market != "futures":
            raise ValueError("Standalone TP/SL only supports futures.")
        operation = str(arguments.get("operation") or "").strip().lower()
        if operation == "place":
            body = _build_tp_sl_place_body(arguments)
            rule = _find_symbol_rule(
                self.market_adapter.get_exchange_info(market="futures", symbol=body["symbol"]),
                symbol=body["symbol"],
                market="futures",
            )
            _validate_trigger_price(body["triggerPrice"], "triggerPrice", rule)
            quantity = body.get("quantity")
            if quantity in (None, "0"):
                if arguments.get("acknowledge_full_position") is not True:
                    raise ValueError("Full-position TP/SL requires explicit acknowledgement.")
            else:
                _validate_order_rules({"type": "MARKET", "quantity": quantity}, rule, market="futures")
            endpoint = FUTURES_PLACE_TP_SL_PATH
        elif operation == "modify":
            body = _build_tp_sl_modify_body(arguments)
            endpoint = FUTURES_MODIFY_TP_SL_PATH
        else:
            raise ValueError("operation must be place or modify.")
        return _preview(
            action="tp_sl",
            market=market,
            trading_mode=trading_mode,
            endpoint=endpoint,
            body=body,
            risk_alerts=["tp_sl_mutation_requires_confirmation", f"operation:{operation}"],
        )

    def _preview_close_positions(
        self,
        *,
        arguments: dict[str, Any],
        binding: dict[str, Any],
        credential: Any,
        allow_empty_dynamic_scope: bool = False,
    ) -> dict[str, Any]:
        scope = str(arguments.get("scope") or "").strip().lower()
        body = dict(binding["body"])
        positions = self._load_positions(credential)
        _validate_position_scope(
            positions,
            scope=scope,
            body=body,
            allow_empty_dynamic_scope=allow_empty_dynamic_scope,
        )
        return _preview(
            action="close_positions",
            market=str(binding["market"]),
            trading_mode=str(binding["trading_mode"]),
            endpoint=str(binding["path"]),
            body=body,
            risk_alerts=["close_positions_requires_confirmation", f"scope:{scope}"],
        )

    def _preview_position_margin(
        self,
        *,
        arguments: dict[str, Any],
        binding: None,
        credential: Any,
        market: str,
        trading_mode: str,
    ) -> dict[str, Any]:
        del binding
        if market != "futures":
            raise ValueError("Position margin adjustment only supports futures.")
        position_id = _normalize_order_id(arguments.get("isolated_position_id"))
        position = _require_isolated_position(self._load_positions(credential), position_id)
        adjustment = str(arguments.get("adjustment") or "").strip().lower()
        if adjustment not in {"increase", "decrease"}:
            raise ValueError("adjustment must be increase or decrease.")
        body = {
            "isolatedPositionId": _normalize_json_long(position_id),
            "amount": _positive_decimal(arguments.get("amount"), "amount"),
            "type": 1 if adjustment == "increase" else 2,
        }
        _position_margin_target(
            binding=body,
            margin_before=_required_position_decimal(position, "isolatedMargin"),
        )
        return _preview(
            action="position_margin",
            market=market,
            trading_mode=trading_mode,
            endpoint=FUTURES_POSITION_MARGIN_PATH,
            body=body,
            risk_alerts=["position_margin_requires_confirmation", f"adjustment:{adjustment}"],
        )

    def _preview_auto_append_margin(
        self,
        *,
        arguments: dict[str, Any],
        binding: None,
        credential: Any,
        market: str,
        trading_mode: str,
    ) -> dict[str, Any]:
        del binding
        if market != "futures":
            raise ValueError("Auto-append margin only supports futures.")
        position_id = _normalize_order_id(arguments.get("position_id"))
        _require_isolated_position(self._load_positions(credential), position_id)
        enabled = arguments.get("enabled")
        if not isinstance(enabled, bool):
            raise ValueError("enabled must be a boolean.")
        return _preview(
            action="auto_append_margin",
            market=market,
            trading_mode=trading_mode,
            endpoint=FUTURES_AUTO_APPEND_MARGIN_PATH,
            body={"positionId": _normalize_json_long(position_id), "autoAppendMargin": enabled},
            risk_alerts=["auto_append_margin_requires_confirmation", f"enabled:{str(enabled).lower()}"],
        )

    def _load_positions(self, credential: Any) -> list[dict[str, Any]]:
        payload = self._request(
            market="futures",
            method="GET",
            path=FUTURES_POSITIONS_PATH,
            query={},
            body={},
            credential=credential,
        )
        data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise WeexRestBusinessError(code="invalid_response", message="WEEX positions response was invalid.", payload=payload)
        return data

    def _confirm_mutation(self, *, execution: TradeExecution, expected_action: str, endpoint: str, credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        request_body = dict(execution.summary.get("request_body") or {})
        mutation_details = _mutation_identity_details(action=expected_action, request_binding=request_body)
        try:
            if execution.summary.get("action") != expected_action or execution.summary.get("endpoint") != endpoint or execution.market != "futures" or execution.trading_mode != "live":
                raise ValueError("Execution does not match the requested trade mutation.")
            credential = self._credential_for_request(credential, context)
        except Exception as exc:
            raise _pre_mutation_error(exc, details=mutation_details) from exc
        payload = self._request(
            market="futures",
            method="POST",
            path=endpoint,
            query={},
            body=request_body,
            credential=credential,
            mutation_action=expected_action,
            mutation_details=mutation_details,
        )
        try:
            result_payload = _extract_mapping_payload(payload)
            _raise_if_trade_rejected(payload, result_payload)
            if endpoint == FUTURES_LEVERAGE_PATH:
                evidence = _leverage_response_matches_request(
                    request_body=request_body,
                    response_payload=result_payload,
                    explicit_atomic=execution.summary.get("leverage_mode") == "explicit_atomic",
                )
            else:
                evidence = _has_success_code(payload, endpoint=endpoint) or result_payload.get("success") is True
            if not evidence:
                raise WeexRestBusinessError(code="invalid_response", message="WEEX trade mutation response was malformed.", payload=payload)
        except WeexRestBusinessError as exc:
            raise _post_mutation_error(
                exc,
                unknown_message="WEEX account mutation result is unknown.",
                details=mutation_details,
            ) from exc
        if endpoint == FUTURES_MARGIN_MODE_PATH and "separatedType" in request_body:
            try:
                config = _read_symbol_config(self, credential=credential, symbol=request_body["symbol"])
                margin_type = _normalize_margin_mode(_normalized_margin_mode_from_config(config))
            except Exception as exc:
                raise _mutation_unknown_error(
                    message="WEEX margin mode could not be read back after submission.",
                    details=_merge_safe_details(mutation_details, reason=exc.__class__.__name__),
                ) from exc
            if (margin_type, config.get("separatedType")) != (request_body["marginType"], request_body["separatedType"]):
                raise _mutation_unknown_error(
                    message="WEEX margin mode read-back did not match the requested setting.",
                    details=mutation_details,
                )
        result = {"status": "accepted", "success": True}
        result["_outcome"] = _accepted_mutation_outcome(
            action=expected_action,
            result=result,
            request_binding=request_body,
        )
        return result

    def resolve_credential(
        self,
        *,
        context: AuthenticatedInvocationContext,
        required_capabilities: frozenset[str],
    ) -> ResolvedWeexCredential:
        return resolve_bound_credential(
            self.secret_provider,
            invocation_context=context,
            required_capabilities=required_capabilities,
        )

    def validate_trade_access(
        self,
        *,
        arguments: dict[str, Any],
        action: str,
        credential: ResolvedWeexCredential,
        context: AuthenticatedInvocationContext,
    ) -> ResolvedWeexCredential:
        """Authenticate the request key through a read-only endpoint before preview."""

        market, trading_mode = _normalize_market_mode(arguments)
        if market == "futures" and self.futures_base_url in FUTURES_STANDARD_DEMO_ORIGINS and (
            trading_mode != "demo" or action != "order"
        ):
            raise ValueError("The official Futures simulation origin only supports demo single-order placement here.")
        if action in {"order", "batch_order", "conditional_order"}:
            return credential
        path = SPOT_ACCOUNT_CONFIG_PATH if market == "spot" else FUTURES_ACCOUNT_CONFIG_PATH
        payload = self._request(
            market=market,
            method="GET",
            path=path,
            query={},
            body={},
            credential=credential,
        )
        account_config = _extract_mapping_payload(payload)
        can_trade = account_config.get("canTrade")
        if can_trade is False:
            raise SecretProviderError("permission_denied", "WEEX API key does not allow trading.")
        if can_trade is not True:
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX account configuration did not contain a boolean canTrade value.",
                payload=payload,
            )
        return credential

    def _credential_for_request(
        self,
        credential: Any,
        context: AuthenticatedInvocationContext,
    ) -> ResolvedWeexCredential:
        if isinstance(credential, ResolvedWeexCredential):
            validate_resolved_credential(context, credential)
            return credential
        raise SecretProviderError(
            "credential_invalid",
            "Trade request is missing a resolved credential.",
        )

    def _submit_pure_mutation(
        self,
        *,
        action: str,
        arguments: dict[str, Any],
        credential: ResolvedWeexCredential,
        context: AuthenticatedInvocationContext,
    ) -> tuple[Any, bool]:
        """Sign and submit the selected upstream request without running the preview workflow."""
        binding = build_trade_request_binding(
            action, arguments, futures_base_url=self.futures_base_url,
        )
        credential = self._credential_for_request(credential, context)
        query = {str(key): str(value) for key, value in binding["query"].items()}
        body = binding["body"]
        payload = self._request(
            market=binding["market"],
            method=binding["method"],
            path=binding["path"],
            query=query,
            body=body,
            credential=credential,
            mutation_action=action,
            mutation_details=_mutation_identity_details(action=action, request_binding=body or query),
            retain_batch_receipts=action in {"batch_order", "batch_cancel"},
            retain_futures_cancel_receipts=binding["market"] == "futures" and action in _CANCEL_ACTIONS,
        )
        try:
            rejected = _validate_pure_mutation_receipt(
                action=action, market=binding["market"], endpoint=binding["path"],
                request_binding=body or query, payload=payload,
            )
        except WeexRestBusinessError as exc:
            raise _mutation_unknown_error(message="WEEX trade receipt did not confirm the request.") from exc
        return payload, rejected

    def _request(
        self,
        *,
        market: str,
        method: str,
        path: str,
        query: dict[str, str],
        body: dict[str, Any],
        credential: Any,
        mutation_action: str | None = None,
        mutation_details: dict[str, Any] | None = None,
        retain_batch_receipts: bool = False,
        retain_futures_cancel_receipts: bool = False,
    ) -> Any:
        base_url = self.spot_base_url if market == "spot" else self.futures_base_url
        prepared = _prepare_signed_request(
            base_url=base_url,
            method=method,
            path=path,
            query=query,
            body=body,
            api_key=credential.api_key,
            api_secret=credential.api_secret,
            api_passphrase=credential.api_passphrase,
            timestamp_ms=str(int(self.time_func() * 1000)),
            locale=self.locale,
        )
        if mutation_action is not None:
            prepared["_mutation_action"] = mutation_action
            if credential.valid_until is not None and credential.valid_until <= int(self.time_func() * 1000):
                raise TradeMutationError(
                    code="credential_invalid",
                    message="Credential binding expired before the WEEX mutation was sent.",
                    outcome_class="not_sent",
                    write_attempted=False,
                    details=mutation_details,
                )
        transport = self.transport
        try:
            raw_bytes = transport(prepared, self.timeout_seconds)
        except HTTPError as exc:
            if mutation_action is None:
                raise
            official_origin = SPOT_BASE_URL if market == "spot" else FUTURES_BASE_URL
            error, error_payload = _mutation_http_error(
                exc,
                action=mutation_action,
                details=mutation_details,
                verify_prewrite_denial=(
                    transport is _default_transport
                    and method == "POST"
                    and (market, mutation_action, path) in _PREWRITE_DENIAL_PLACEMENTS
                    and base_url in (official_origin, f"{official_origin}:443")
                    and exc.geturl() == prepared["url"]
                ),
            )
            if (
                (retain_futures_cancel_receipts and _has_futures_cancel_receipts(error_payload))
                or (retain_batch_receipts and _has_batch_receipts(error_payload, market=market))
            ):
                message = (
                    "WEEX returned cancellation receipts with an HTTP error."
                    if retain_futures_cancel_receipts else "WEEX returned batch receipts with an HTTP error."
                )
                raise _mutation_unknown_error(
                    message=message,
                    details=error.details,
                ) from WeexRestBusinessError(
                    code="upstream_error",
                    message=message,
                    payload=error_payload,
                    http_status=exc.code,
                )
            raise error from exc
        except TradeMutationError:
            raise
        except Exception as exc:
            if mutation_action is None:
                raise
            raise _mutation_unknown_error(
                message="WEEX mutation transport result is unknown.",
                details=_merge_safe_details(mutation_details, reason=exc.__class__.__name__),
            ) from exc
        try:
            payload = json.loads(raw_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if mutation_action is not None:
                raise _mutation_unknown_error(
                    message="WEEX mutation response was malformed.",
                    details=mutation_details,
                ) from exc
            raise WeexRestBusinessError(code="invalid_response", message="WEEX returned malformed JSON.") from exc
        validation_payload = payload
        has_futures_cancel_receipts = retain_futures_cancel_receipts and _has_futures_cancel_receipts(payload)
        if has_futures_cancel_receipts and isinstance(payload, dict):
            # A Futures cancel row can use success=false even for a cancel
            # already in progress. Validate only the envelope here; the
            # receipt validator checks the row against the signed request.
            validation_payload = {key: value for key, value in payload.items() if key != "data"} if "data" in payload else None
        elif (
            path in FUTURES_HTTP_200_SUCCESS_PATHS
            and isinstance(payload, dict)
            and str(payload.get("code") or "") == "200"
        ):
            # This endpoint documents HTTP-style ``200`` as its business
            # success code. Normalize only the outer envelope so nested
            # ``success=false`` or error codes are still scanned fail-closed.
            validation_payload = dict(payload)
            validation_payload["code"] = "0"
        try:
            raise_for_weex_business_error(validation_payload)
        except WeexRestBusinessError as exc:
            if mutation_action is None:
                raise
            details = _merge_safe_details(mutation_details, **exc.safe_details())
            if has_futures_cancel_receipts:
                raise _mutation_unknown_error(
                    message="WEEX returned cancellation receipts with a business error.", details=details,
                ) from WeexRestBusinessError(code=exc.code, message=exc.message, payload=payload)
            if retain_batch_receipts and _has_batch_receipts(payload, market=market):
                raise _mutation_unknown_error(
                    message="WEEX returned batch receipts with a business error.", details=details,
                ) from exc
            if mutation_action == "batch_order" and not _is_confirmed_batch_order_rejection(payload):
                raise _mutation_unknown_error(
                    message="WEEX batch order response did not confirm a rejection.", details=details,
                ) from exc
            raise TradeMutationError(
                code="upstream_error",
                message="WEEX explicitly rejected the mutation.",
                outcome_class="definitive_rejection",
                write_attempted=True,
                details=details,
            ) from exc
        return payload


def _build_direct_prepare_facts(
    *,
    adapter: WeexTradeRestAdapter,
    tool_name: str,
    arguments: dict[str, Any],
    legacy_arguments: dict[str, Any],
    execution: TradeExecution,
    credential: ResolvedWeexCredential,
    observed_at: int,
) -> dict[str, Any]:
    policies = DIRECT_PRECONDITION_POLICIES.get(tool_name)
    if policies is None:
        raise ValueError("Unknown Direct mutation tool.")
    market, trading_mode = _normalize_market_mode(legacy_arguments)
    policy = next(iter(policies))
    if tool_name == "trade_close_positions":
        policy = (
            "POSITION_SNAPSHOT"
            if str(arguments.get("scope") or "").lower() == "position"
            else "DYNAMIC_EXECUTION_SET"
        )

    facts: dict[str, Any]
    risk: dict[str, Any]
    reconciliation: dict[str, Any]
    digest_input: dict[str, Any]

    if tool_name == "trade_place_order":
        symbol = _normalize_symbol(arguments.get("symbol"))
        facts = {
            "symbol": symbol,
            "trading_mode": trading_mode,
            "rules_version": _rule_version(
                adapter,
                market=market,
                trading_mode=trading_mode,
                symbol=symbol,
            ),
        }
        risk = _select_fields(
            arguments,
            (
                "market",
                "trading_mode",
                "symbol",
                "side",
                "position_side",
                "order_type",
                "quantity",
                "price",
            ),
        )
        identity = {"client_order_id": str(arguments["client_order_id"])}
        reconciliation = _query_reconciliation(
            strategy="query_exact_identity",
            read_tool="account_get_orders",
            arguments={
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
                **identity,
            },
            expected={"symbol": symbol, **identity},
            identity=identity,
            completeness="deterministic",
        )
        digest_input = facts
    elif tool_name == "trade_cancel_order":
        identity = _order_identity(arguments)
        status = _read_order_status(
            adapter,
            credential=credential,
            market=market,
            conditional=False,
            identity=identity,
        )
        facts = {
            "request_identity": identity,
            "current_status": status,
            "observed_at": observed_at,
        }
        risk = {"request_identity": identity}
        reconciliation = _query_reconciliation(
            strategy="query_exact_identity",
            read_tool="account_get_orders",
            arguments={"market": market, "trading_mode": trading_mode, **identity},
            expected={**identity, "status": "CANCELED"},
            identity=identity,
            completeness="state_based",
        )
        digest_input = facts
    elif tool_name in {"trade_update_leverage", "trade_set_margin_mode"}:
        symbol = _normalize_symbol(arguments.get("symbol"))
        config = _read_symbol_config(adapter, credential=credential, symbol=symbol)
        current_margin_mode = _normalized_margin_mode_from_config(config)
        if tool_name == "trade_update_leverage":
            current_leverage: dict[str, str] = {}
            for source, target_field in (
                ("crossLeverage", "cross_leverage"),
                ("isolatedLongLeverage", "isolated_long_leverage"),
                ("isolatedShortLeverage", "isolated_short_leverage"),
            ):
                raw_value = config.get(source)
                if raw_value in (None, ""):
                    continue
                try:
                    value = Decimal(str(raw_value))
                except (InvalidOperation, ValueError):
                    value = Decimal("NaN")
                if not value.is_finite() or value <= 0:
                    raise WeexRestBusinessError(
                        code="invalid_response",
                        message="WEEX symbol configuration contained invalid leverage state.",
                        payload=config,
                    )
                current_leverage[target_field] = _canonical_decimal_text(value)
            if not current_leverage:
                raise WeexRestBusinessError(
                    code="invalid_response",
                    message="WEEX symbol configuration lacked leverage state.",
                    payload=config,
                )
            target = _select_fields(
                arguments,
                (
                    "margin_mode",
                    "position_side",
                    "leverage",
                    "cross_leverage",
                    "isolated_long_leverage",
                    "isolated_short_leverage",
                ),
            )
            facts = {
                "symbol": symbol,
                "current_margin_mode": current_margin_mode,
                "current_leverage": current_leverage,
                "observed_at": observed_at,
            }
        else:
            target = _select_fields(arguments, ("margin_mode", "separated_type"))
            facts = {
                "symbol": symbol,
                "current_margin_mode": current_margin_mode,
                "observed_at": observed_at,
            }
        risk = {"symbol": symbol, "target": target}
        reconciliation = _query_reconciliation(
            strategy="query_state",
            read_tool="account_get_symbol_config",
            arguments={"market": market, "trading_mode": trading_mode, "symbol": symbol},
            expected={"target": target},
            identity={"symbol": symbol},
            completeness="partial",
        )
        digest_input = facts
    elif tool_name == "trade_place_batch_orders":
        items = []
        rule_versions = []
        reconciliation_items = []
        for index, order in enumerate(arguments["orders"]):
            symbol = _normalize_symbol(order.get("symbol"))
            identity = {"client_order_id": str(order["client_order_id"])}
            rule_versions.append(
                _rule_version(
                    adapter,
                    market=market,
                    trading_mode=trading_mode,
                    symbol=symbol,
                )
            )
            items.append(
                {
                    "request_identity": identity,
                    **_select_fields(
                        order,
                        (
                            "symbol",
                            "side",
                            "position_side",
                            "order_type",
                            "quantity",
                            "price",
                        ),
                    ),
                }
            )
            reconciliation_items.append(
                {
                    "index": index,
                    "identity": identity,
                    "reconciliation": _query_reconciliation(
                        strategy="query_exact_identity",
                        read_tool="account_get_orders",
                        arguments={
                            "market": market,
                            "trading_mode": trading_mode,
                            "symbol": symbol,
                            **identity,
                        },
                        expected={"symbol": symbol, **identity},
                        identity=identity,
                        completeness="deterministic",
                    ),
                }
            )
        facts = {
            "trading_mode": trading_mode,
            "rules_version": canonical_object_digest({"rules": rule_versions}),
        }
        risk = {"market": market, "trading_mode": trading_mode, "items": items}
        reconciliation = {
            "strategy": "per_item",
            "completeness": "partial",
            "items": reconciliation_items,
        }
        digest_input = facts
    elif tool_name == "trade_cancel_batch_orders":
        identities = _batch_identities(arguments)
        state_items = []
        risk_items = []
        reconciliation_items = []
        for index, identity in enumerate(identities):
            status = _read_order_status(
                adapter,
                credential=credential,
                market=market,
                conditional=False,
                identity=identity,
                batch_cancel=True,
            )
            state_items.append({"request_identity": identity, "status": status})
            risk_items.append({"request_identity": identity, "status": status})
            reconciliation_items.append(
                {
                    "index": index,
                    "identity": identity,
                    "reconciliation": _query_reconciliation(
                        strategy="query_exact_identity",
                        read_tool="account_get_orders",
                        arguments={"market": market, "trading_mode": trading_mode, **identity},
                        expected={**identity, "status": "CANCELED"},
                        identity=identity,
                        completeness="state_based",
                    ),
                }
            )
        facts = {"items": state_items, "observed_at": observed_at}
        risk = {"market": market, "items": risk_items}
        reconciliation = {
            "strategy": "per_item",
            "completeness": "partial",
            "items": reconciliation_items,
        }
        digest_input = facts
    elif tool_name == "trade_cancel_open_orders":
        order_kind = str(arguments["order_kind"]).lower()
        scope = str(arguments["scope"]).lower()
        scope_symbol = arguments.get("symbol")
        path = (
            SPOT_CANCEL_SCOPE_PATH
            if market == "spot"
            else FUTURES_OPEN_ORDERS_PATH
            if order_kind == "normal"
            else FUTURES_OPEN_ALGO_ORDERS_PATH
        )
        query = {"symbol": _normalize_symbol(scope_symbol)} if scope_symbol else {}
        if market == "spot":
            payload = adapter._request(
                market=market,
                method="GET",
                path=path,
                query=query,
                body={},
                credential=credential,
            )
            observed_count = len(
                _extract_list_payload(payload, keys=("orders", "data"))
            )
        else:
            page_start = 0 if order_kind == "normal" else 1
            observed_count = sum(
                len(items)
                for _payload, items in _iter_futures_open_order_pages(
                    adapter,
                    credential=credential,
                    path=path,
                    query=query,
                    page_start=page_start,
                )
            )
        selector = {
            "market": market,
            "scope": scope,
            "order_kind": order_kind,
            **({"symbol": _normalize_symbol(scope_symbol)} if scope_symbol else {}),
        }
        facts = {
            "observed_count": observed_count,
            "observed_at": observed_at,
            "selector_digest": canonical_object_digest(selector),
        }
        risk = {
            "scope": scope,
            "order_kind": order_kind,
            "observed_count": observed_count,
            "observed_at": observed_at,
            "dynamic_scope": True,
            **({"symbol": _normalize_symbol(scope_symbol)} if scope_symbol else {}),
        }
        reconciliation = {
            "strategy": "manual_review",
            "reason": "dynamic_execution_set",
            "selector": selector,
            "identity": {
                "scope": scope,
                "order_kind": order_kind,
            },
            "completeness": "unprovable",
        }
        digest_input = selector
    elif tool_name == "trade_place_conditional_order":
        symbol = _normalize_symbol(arguments.get("symbol"))
        facts = {
            "symbol": symbol,
            "rules_version": _rule_version(
                adapter,
                market="futures",
                trading_mode=trading_mode,
                symbol=symbol,
            ),
        }
        risk = _select_fields(
            arguments,
            ("symbol", "side", "position_side", "quantity", "trigger_price", "price"),
        )
        identity = {"client_algo_id": str(arguments["client_algo_id"])}
        reconciliation = _query_reconciliation(
            strategy="query_exact_identity",
            read_tool="account_get_conditional_orders",
            arguments={
                "market": market,
                "trading_mode": trading_mode,
                "symbol": symbol,
                **identity,
            },
            expected={"symbol": symbol, **identity},
            identity=identity,
            completeness="deterministic",
        )
        digest_input = facts
    elif tool_name in {"trade_cancel_conditional_order", "trade_modify_tp_sl"}:
        identity = {"order_id": str(arguments["order_id"])}
        status = _read_order_status(
            adapter,
            credential=credential,
            market="futures",
            conditional=True,
            identity=identity,
        )
        facts = {
            "request_identity": identity,
            "current_status": status,
            "observed_at": observed_at,
        }
        risk = {"request_identity": identity}
        if tool_name == "trade_modify_tp_sl":
            risk["trigger_price"] = str(arguments["trigger_price"])
        reconciliation = _query_reconciliation(
            strategy="query_state"
            if tool_name == "trade_modify_tp_sl"
            else "query_exact_identity",
            read_tool="account_get_conditional_orders",
            arguments={"market": "futures", "trading_mode": trading_mode, **identity},
            expected={
                **identity,
                **(
                    {"trigger_price": str(arguments["trigger_price"])}
                    if tool_name == "trade_modify_tp_sl"
                    else {"status": "CANCELED"}
                ),
            },
            identity=identity,
            completeness="state_based",
        )
        digest_input = facts
        if tool_name == "trade_modify_tp_sl":
            body = execution.summary["request_body"]
            digest_input = {
                **facts,
                "execute_price": body["executePrice"],
                "trigger_price_type": body["triggerPriceType"],
            }
    elif tool_name == "trade_place_tp_sl":
        positions = adapter._load_positions(credential)
        snapshot = _matching_position_snapshot(
            positions,
            symbol=_normalize_symbol(arguments.get("symbol")),
            position_side=str(arguments.get("position_side") or "").upper(),
            observed_at=observed_at,
        )
        facts = {
            "position_snapshot": snapshot,
            "rules_version": _rule_version(
                adapter,
                market="futures",
                trading_mode=trading_mode,
                symbol=snapshot["symbol"],
            ),
        }
        risk = _select_fields(
            arguments,
            (
                "symbol",
                "position_side",
                "trigger_price",
                "plan_type",
                "quantity_mode",
                "quantity",
            ),
        )
        identity = {"client_algo_id": str(arguments["client_algo_id"])}
        query = _query_reconciliation(
            strategy="query_exact_identity",
            read_tool="account_get_conditional_orders",
            arguments={
                "market": "futures",
                "trading_mode": trading_mode,
                "symbol": snapshot["symbol"],
                **identity,
            },
            expected={"symbol": snapshot["symbol"], **identity},
            identity=identity,
            completeness="deterministic",
        )
        reconciliation = {
            "strategy": "per_item",
            "completeness": "partial",
            "items": [{"index": 0, "identity": identity, "reconciliation": query}],
        }
        digest_input = facts
    elif tool_name == "trade_close_positions":
        positions = adapter._load_positions(credential)
        scope = str(arguments["scope"]).lower()
        selector = {
            "market": "futures",
            "scope": scope,
            **({"symbol": _normalize_symbol(arguments["symbol"])} if arguments.get("symbol") else {}),
        }
        if scope == "position":
            position = _require_position(positions, str(arguments["position_id"]))
            snapshot = _position_snapshot(position, observed_at=observed_at)
            facts = {
                "observed_at": observed_at,
                "selector_digest": canonical_object_digest(selector),
                "position_snapshot": snapshot,
            }
            risk = {
                "scope": scope,
                "observed_at": observed_at,
                "request_identity": {"position_id": snapshot["position_id"]},
            }
            reconciliation = _query_reconciliation(
                strategy="query_state",
                read_tool="account_get_positions",
                arguments={
                    "market": "futures",
                    "trading_mode": trading_mode,
                    "scope": scope,
                    "position_id": snapshot["position_id"],
                    **({"symbol": snapshot["symbol"]} if arguments.get("symbol") else {}),
                },
                expected={"position_id": snapshot["position_id"], "status": "closed"},
                identity={"position_id": snapshot["position_id"]},
                completeness="partial",
            )
            digest_input = facts
        else:
            open_positions = [position for position in positions if _position_is_open(position)]
            if scope == "symbol":
                open_positions = [
                    position
                    for position in open_positions
                    if _position_symbol(position) == selector["symbol"]
                ]
            facts = {
                "observed_at": observed_at,
                "observed_count": len(open_positions),
                "selector_digest": canonical_object_digest(selector),
            }
            risk = {
                "scope": scope,
                "observed_at": observed_at,
                "observed_count": len(open_positions),
                "dynamic_scope": True,
                **({"symbol": selector["symbol"]} if scope == "symbol" else {}),
            }
            reconciliation = {
                "strategy": "manual_review",
                "reason": "dynamic_execution_set",
                "selector": selector,
                "identity": {
                    "scope": scope,
                    **({"symbol": selector["symbol"]} if scope == "symbol" else {}),
                },
                "completeness": "unprovable",
            }
            digest_input = selector
    elif tool_name in {"trade_adjust_position_margin", "trade_set_auto_append_margin"}:
        position_id = str(
            arguments.get("isolated_position_id")
            or arguments.get("position_id")
            or ""
        )
        position = _require_position(adapter._load_positions(credential), position_id)
        snapshot = _position_snapshot(position, observed_at=observed_at)
        if tool_name == "trade_adjust_position_margin":
            current_margin = _canonical_decimal_text(
                _required_position_decimal(position, "isolatedMargin")
            )
            facts = {
                "position_snapshot": snapshot,
                "current_margin": current_margin,
                "observed_at": observed_at,
            }
            risk = {
                "request_identity": {"position_id": position_id},
                "adjustment": str(arguments["adjustment"]).lower(),
                "amount": str(arguments["amount"]),
            }
            reconciliation = {
                "strategy": "manual_review",
                "reason": "concurrent_delta_causality",
                "selector": {
                    "market": "futures",
                    "position_id": position_id,
                    "adjustment": str(arguments["adjustment"]).lower(),
                    "amount": str(arguments["amount"]),
                },
                "identity": {"position_id": position_id},
                "completeness": "unprovable",
            }
        else:
            current_enabled = position.get("isAutoAppendIsolatedMargin")
            if not isinstance(current_enabled, bool):
                raise WeexRestBusinessError(
                    code="invalid_response",
                    message="WEEX position lacked auto-append state.",
                    payload=position,
                )
            facts = {
                "position_snapshot": snapshot,
                "current_enabled": current_enabled,
                "observed_at": observed_at,
            }
            risk = {
                "request_identity": {"position_id": position_id},
                "target": {"enabled": bool(arguments["enabled"])},
            }
            reconciliation = _query_reconciliation(
                strategy="query_state",
                read_tool="account_get_position",
                arguments={
                    "market": "futures",
                    "trading_mode": trading_mode,
                    "position_id": position_id,
                },
                expected={"position_id": position_id, "enabled": bool(arguments["enabled"])},
                identity={"position_id": position_id},
                completeness="partial",
            )
        digest_input = facts
    else:
        raise ValueError("Direct mutation prepare facts are not implemented.")

    return {
        "policy": policy,
        "precondition_facts": facts,
        "risk_facts": risk,
        "reconciliation_template": reconciliation,
        "precondition_digest_input": _without_observed_at(digest_input),
    }


def _select_fields(arguments: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {
        field: arguments[field]
        for field in fields
        if field in arguments and arguments[field] is not None
    }


def _without_observed_at(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: _without_observed_at(item)
            for key, item in value.items()
            if key != "observed_at"
        }
    if isinstance(value, list):
        return [_without_observed_at(item) for item in value]
    return value


def _query_reconciliation(
    *,
    strategy: str,
    read_tool: str,
    arguments: dict[str, Any],
    expected: dict[str, Any],
    identity: dict[str, Any],
    completeness: str,
) -> dict[str, Any]:
    return {
        "strategy": strategy,
        "read_tool": read_tool,
        "arguments": arguments,
        "expected": expected,
        "identity": identity,
        "completeness": completeness,
    }


def _rule_version(
    adapter: WeexTradeRestAdapter,
    *,
    market: str,
    trading_mode: str,
    symbol: str,
) -> str:
    catalog_symbol = _normalize_catalog_symbol(
        symbol,
        market=market,
        trading_mode=trading_mode,
        futures_base_url=adapter.futures_base_url,
    )
    rule = _find_symbol_rule(
        adapter.market_adapter.get_exchange_info(
            market=market,
            symbol=catalog_symbol,
        ),
        symbol=catalog_symbol,
        market=market,
    )
    return f"sha256:{canonical_payload_hash(rule)}"


def _order_identity(arguments: dict[str, Any]) -> dict[str, str]:
    if arguments.get("order_id") not in (None, ""):
        return {"order_id": str(arguments["order_id"])}
    if arguments.get("client_order_id") not in (None, ""):
        return {"client_order_id": str(arguments["client_order_id"])}
    raise ValueError("order_id or client_order_id is required.")


def _batch_identities(arguments: dict[str, Any]) -> list[dict[str, str]]:
    if arguments.get("order_ids"):
        return [{"order_id": str(value)} for value in arguments["order_ids"]]
    if arguments.get("client_order_ids"):
        return [
            {"client_order_id": str(value)}
            for value in arguments["client_order_ids"]
        ]
    raise ValueError("order_ids or client_order_ids is required.")


def _read_order_status(
    adapter: WeexTradeRestAdapter,
    *,
    credential: ResolvedWeexCredential,
    market: str,
    conditional: bool,
    identity: dict[str, str],
    batch_cancel: bool = False,
) -> str:
    paginated_list = conditional or (
        market == "futures" and "client_order_id" in identity
    )
    if paginated_list:
        path = (
            FUTURES_OPEN_ALGO_ORDERS_PATH
            if conditional
            else FUTURES_OPEN_ORDERS_PATH
        )
        page_start = 1 if conditional else 0
        matches: list[dict[str, Any]] = []
        last_payload: Any = None
        for page_payload, items in _iter_futures_open_order_pages(
            adapter,
            credential=credential,
            path=path,
            query={},
            page_start=page_start,
        ):
            last_payload = page_payload
            if conditional:
                page_matches = [
                    item
                    for item in items
                    if str(item.get("algoId") or item.get("orderId") or "")
                    == identity["order_id"]
                ]
            else:
                page_matches = [
                    item
                    for item in items
                    if str(
                        item.get("clientOrderId")
                        or item.get("origClientOrderId")
                        or ""
                    )
                    == identity["client_order_id"]
                ]
            matches.extend(page_matches)
            if matches:
                break
        if not matches and batch_cancel:
            raise WeexRestBusinessError(
                code="stale_precondition",
                message="WEEX order is no longer in the open orders.",
                payload=last_payload,
            )
        if len(matches) != 1:
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX open order state identity was invalid.",
                payload=last_payload,
            )
        data = matches[0]
        payload = last_payload
    else:
        path = SPOT_ORDER_PATH if market == "spot" else FUTURES_ORDER_PATH
        query = {
            "orderId" if "order_id" in identity else "origClientOrderId": next(
                iter(identity.values())
            )
        }
        payload = adapter._request(
            market=market,
            method="GET",
            path=path,
            query=query,
            body={},
            credential=credential,
        )
        data = _extract_mapping_payload(payload)
        if "order_id" in identity:
            observed_identity = data.get("orderId")
            expected_identity = identity["order_id"]
        else:
            observed_identity = data.get("clientOrderId") or data.get(
                "origClientOrderId"
            )
            expected_identity = identity["client_order_id"]
        if (
            observed_identity in (None, "")
            or str(observed_identity) != expected_identity
        ):
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX order state identity did not match the request.",
                payload=payload,
            )
    status = str(
        data.get("status")
        or data.get("orderStatus")
        or data.get("algoStatus")
        or ""
    ).strip().upper()
    if not status and batch_cancel:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX order state did not contain a status.",
            payload=payload,
        )
    mutable_statuses = (
        {"NEW", "PENDING", "UNTRIGGERED"}
        if conditional
        else {"NEW", "OPEN", "PENDING", "PARTIALLY_FILLED"}
    )
    if status not in mutable_statuses:
        raise WeexRestBusinessError(
            code="stale_precondition",
            message="WEEX order is not in a mutable open state.",
            payload=payload,
        )
    return status


def _iter_futures_open_order_pages(
    adapter: WeexTradeRestAdapter,
    *,
    credential: ResolvedWeexCredential,
    path: str,
    query: dict[str, Any],
    page_start: int,
) -> Iterator[tuple[Any, list[dict[str, Any]]]]:
    page = page_start
    while True:
        page_query: dict[str, Any] = dict(query)
        page_query.update(
            {
                "page": page,
                "limit": _FUTURES_OPEN_ORDER_PAGE_SIZE,
            }
        )
        payload = adapter._request(
            market="futures",
            method="GET",
            path=path,
            query=page_query,
            body={},
            credential=credential,
        )
        items = _extract_list_payload(payload, keys=("orders", "data"))
        if len(items) > _FUTURES_OPEN_ORDER_PAGE_SIZE:
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX open-order page exceeded the requested limit.",
                payload=payload,
            )
        yield payload, items
        if len(items) < _FUTURES_OPEN_ORDER_PAGE_SIZE:
            return
        page += 1


def _read_symbol_config(
    adapter: WeexTradeRestAdapter,
    *,
    credential: ResolvedWeexCredential,
    symbol: str,
) -> dict[str, Any]:
    payload = adapter._request(
        market="futures",
        method="GET",
        path=FUTURES_SYMBOL_CONFIG_PATH,
        query={"symbol": symbol},
        body={},
        credential=credential,
    )
    data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
    items = data if isinstance(data, list) else [data]
    config = next(
        (
            item
            for item in items
            if isinstance(item, dict)
            and str(item.get("symbol") or "").upper() == symbol.upper()
        ),
        None,
    )
    if config is None:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX symbol configuration did not contain the requested symbol.",
            payload=payload,
        )
    return dict(config)


def _normalized_margin_mode_from_config(config: dict[str, Any]) -> str:
    value = str(config.get("marginType") or config.get("marginMode") or "").upper()
    if value in {"CROSS", "CROSSED"}:
        return "CROSS"
    if value == "ISOLATED":
        return "ISOLATED"
    raise WeexRestBusinessError(
        code="invalid_response",
        message="WEEX symbol configuration lacked margin mode.",
        payload=config,
    )


def _extract_list_payload(payload: Any, *, keys: tuple[str, ...]) -> list[dict[str, Any]]:
    data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
    if isinstance(data, dict):
        for key in keys:
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX list response was invalid.",
            payload=payload,
        )
    return [dict(item) for item in data]


def _require_position(
    positions: list[dict[str, Any]],
    position_id: str,
) -> dict[str, Any]:
    for position in positions:
        if _position_id(position) == position_id and _position_is_open(position):
            return position
    raise ValueError("position_id does not identify an open position.")


def _matching_position_snapshot(
    positions: list[dict[str, Any]],
    *,
    symbol: str,
    position_side: str,
    observed_at: int,
) -> dict[str, Any]:
    matches = [
        position
        for position in positions
        if _position_is_open(position)
        and _position_symbol(position) == symbol
        and _position_side(position) == position_side
    ]
    if len(matches) != 1:
        raise ValueError("Position snapshot is ambiguous or missing.")
    return _position_snapshot(matches[0], observed_at=observed_at)


def _position_snapshot(
    position: dict[str, Any],
    *,
    observed_at: int,
) -> dict[str, Any]:
    position_id = _position_id(position)
    symbol = _position_symbol(position)
    position_side = _position_side(position)
    size = _position_size(position)
    if not position_id or not symbol or not position_side or size is None:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX position snapshot was incomplete.",
            payload=position,
        )
    snapshot: dict[str, Any] = {
        "position_id": position_id,
        "symbol": symbol,
        "position_side": position_side,
        "size": size,
        "observed_at": observed_at,
    }
    if position.get("isolatedMargin") not in (None, ""):
        snapshot["margin"] = _canonical_decimal_text(
            _required_position_decimal(position, "isolatedMargin")
        )
    margin_mode = str(
        position.get("marginType") or position.get("marginMode") or ""
    ).upper()
    if margin_mode in {"CROSS", "CROSSED"}:
        snapshot["margin_mode"] = "CROSS"
    elif margin_mode == "ISOLATED":
        snapshot["margin_mode"] = "ISOLATED"
    if isinstance(position.get("isAutoAppendIsolatedMargin"), bool):
        snapshot["enabled"] = position["isAutoAppendIsolatedMargin"]
    return snapshot


def _position_side(position: dict[str, Any]) -> str | None:
    value = str(
        position.get("positionSide")
        or position.get("holdSide")
        or position.get("side")
        or ""
    ).upper()
    if value in {"LONG", "BUY"}:
        return "LONG"
    if value in {"SHORT", "SELL"}:
        return "SHORT"
    return None


def _position_size(position: dict[str, Any]) -> str | None:
    for field in ("positionAmt", "quantity", "size", "availableQty", "holdVol"):
        if position.get(field) in (None, ""):
            continue
        try:
            value = Decimal(str(position[field]))
        except (InvalidOperation, ValueError):
            return None
        if value.is_finite() and value != 0:
            return _canonical_decimal_text(value.copy_abs())
    return None


def _canonical_decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


class WeexFuturesTradeRestAdapter(WeexTradeRestAdapter):
    """Compatibility adapter limited to futures demo trading."""

    def preview_order(self, *, arguments: dict[str, Any], credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        if str(arguments.get("market") or "").lower() != "futures" or str(arguments.get("trading_mode") or "").lower() != "demo":
            raise ValueError("WeexFuturesTradeRestAdapter only supports demo futures orders.")
        return super().preview_order(arguments=arguments, credential=credential, context=context)

    def confirm_order(self, *, execution: TradeExecution, credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        if execution.market != "futures" or execution.trading_mode != "demo":
            raise ValueError("WeexFuturesTradeRestAdapter only supports demo futures orders.")
        return super().confirm_order(execution=execution, credential=credential, context=context)

    def preview_cancel_order(self, *, arguments: dict[str, Any], credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support cancel mutations.")

    def confirm_cancel_order(self, *, execution: TradeExecution, credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support cancel mutations.")

    def preview_leverage(self, *, arguments: dict[str, Any], credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support leverage mutations.")

    def confirm_leverage(self, *, execution: TradeExecution, credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support leverage mutations.")

    def preview_margin_mode(self, *, arguments: dict[str, Any], credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support margin-mode mutations.")

    def confirm_margin_mode(self, *, execution: TradeExecution, credential: Any, context: AuthenticatedInvocationContext) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support margin-mode mutations.")

    def preview_mutation(self, **_: Any) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support extended mutations.")

    def _preview_direct_close_positions(self, **_: Any) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support extended mutations.")

    def confirm_mutation(self, **_: Any) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support extended mutations.")

    def _confirm_direct_mutation(self, **_: Any) -> dict[str, Any]:
        raise ValueError("WeexFuturesTradeRestAdapter does not support extended mutations.")


def _preview(*, action: str, market: str, trading_mode: str, endpoint: str, body: dict[str, Any] | None = None, query: dict[str, str] | None = None, risk_alerts: list[str]) -> dict[str, Any]:
    summary: dict[str, Any] = {"action": action, "market": market, "trading_mode": trading_mode, "endpoint": endpoint}
    if body is not None:
        summary["request_body"] = body
        if "symbol" in body:
            summary["symbol"] = body["symbol"]
        for source, target in (
            ("side", "side"),
            ("positionSide", "position_side"),
            ("type", "order_type"),
            ("quantity", "quantity"),
            ("newClientOrderId", "client_order_id"),
        ):
            if source in body:
                summary[target] = body[source]
    if query is not None:
        summary["request_query"] = query
    signature_prefix = "demo_order" if action == "order" and trading_mode == "demo" else action
    signature = f"{signature_prefix}_" + canonical_payload_hash({"endpoint": endpoint, "body": body or {}, "query": query or {}})[:24]
    return {"risk_signature": signature, "summary": summary, "risk": {"status": "review_required", "alerts": risk_alerts}}


def _find_symbol_rule(exchange_info: dict[str, Any], *, symbol: str, market: str) -> dict[str, Any]:
    symbols = exchange_info.get("symbols") if isinstance(exchange_info, dict) else None
    if not isinstance(symbols, list):
        raise ValueError("Exchange information did not contain symbol rules.")
    for item in symbols:
        if isinstance(item, dict) and str(item.get("symbol") or "").strip().upper() == symbol:
            if market == "spot":
                status = item.get("status")
                if not isinstance(status, str) or not status.strip():
                    raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing symbol status.")
                if status.strip().upper() != "TRADING" or not isinstance(item.get("enableTrade"), bool):
                    if item.get("enableTrade") is not False:
                        raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing enableTrade.")
                    raise ValueError("Symbol is not currently tradable.")
                if item["enableTrade"] is False:
                    raise ValueError("Symbol is not currently tradable.")
            else:
                status = str(item.get("status") or "").strip().upper()
                if status and status != "TRADING":
                    raise ValueError("Symbol is not currently tradable.")
                if item.get("enableTrade") is False:
                    raise ValueError("Symbol is not currently tradable.")
            return item
    raise ValueError("Symbol is not listed in WEEX exchange information.")


def _validate_order_rules(
    body: dict[str, Any],
    rule: dict[str, Any],
    *,
    market: str,
    apply_market_open_limit: bool = False,
) -> None:
    _validate_symbol_rule_shape(rule, market=market, order_type=str(body.get("type") or "").upper())
    try:
        quantity = Decimal(str(body["quantity"]))
    except (InvalidOperation, KeyError, ValueError):
        raise ValueError("Order quantity is invalid.") from None

    minimum = rule.get("minTradeAmount")
    if minimum in (None, ""):
        minimum = rule.get("minOrderSize")
    if minimum in (None, ""):
        minimum_quantity = None
    else:
        try:
            minimum_quantity = Decimal(str(minimum))
        except (InvalidOperation, ValueError):
            raise ValueError("Exchange information contained an invalid minimum order quantity.") from None
    if minimum_quantity is not None and quantity < minimum_quantity:
        raise ValueError("quantity is below the WEEX minimum order size for this symbol.")

    limits = [("maxTradeAmount" if market == "spot" else "maxOrderSize", "order")]
    if (
        market == "futures" and apply_market_open_limit and body.get("type") == "MARKET"
        and (body.get("side"), body.get("positionSide")) in {("BUY", "LONG"), ("SELL", "SHORT")}
    ):
        limits.append(("marketOpenLimitSize", "market opening"))
    for field, size in limits:
        maximum = rule.get(field)
        if maximum in (None, ""):
            continue
        try:
            maximum_quantity = Decimal(str(maximum))
        except (InvalidOperation, ValueError):
            raise ValueError(f"Exchange information contained an invalid maximum {size} quantity.") from None
        if not maximum_quantity.is_finite() or maximum_quantity <= 0:
            raise ValueError(f"Exchange information contained an invalid maximum {size} quantity.")
        if quantity > maximum_quantity:
            raise ValueError(f"quantity exceeds the WEEX maximum {size} size for this symbol.")

    step_size = rule.get("stepSize")
    if step_size not in (None, ""):
        try:
            step = Decimal(str(step_size))
        except (InvalidOperation, ValueError):
            raise ValueError("Exchange information contained an invalid quantity step size.") from None
        if step > 0 and quantity % step != 0:
            raise ValueError("quantity does not align with the WEEX step size for this symbol.")

    quantity_precision = rule.get("quantityPrecision")
    if quantity_precision not in (None, ""):
        try:
            precision = int(quantity_precision)
            quantum = Decimal(1).scaleb(-precision)
        except (ValueError, TypeError):
            raise ValueError("Exchange information contained an invalid quantity precision.") from None
        if precision < 0 or quantity != quantity.quantize(quantum):
            raise ValueError("quantity exceeds the WEEX precision for this symbol.")

    price_value = body.get("price")
    if (
        market == "spot"
        and str(rule.get("quoteAsset") or "").upper() == "USDT"
        and price_value not in (None, "")
    ):
        try:
            order_value = quantity * Decimal(str(price_value))
        except (InvalidOperation, ValueError):
            raise ValueError("Order price is invalid.") from None
        if order_value < SPOT_USDT_MIN_ORDER_VALUE:
            raise ValueError("spot USDT order value must be at least 5 USDT.")
    tick_size = rule.get("tickSize")
    if price_value not in (None, "") and tick_size not in (None, ""):
        try:
            price = Decimal(str(price_value))
            tick = Decimal(str(tick_size))
        except (InvalidOperation, ValueError):
            raise ValueError("Exchange information contained an invalid price tick size.") from None
        if tick > 0 and price % tick != 0:
            raise ValueError("price does not align with the WEEX tick size for this symbol.")

    price_precision = rule.get("pricePrecision")
    if price_value not in (None, "") and price_precision not in (None, ""):
        try:
            price = Decimal(str(price_value))
            precision = int(price_precision)
            quantum = Decimal(1).scaleb(-precision)
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Exchange information contained an invalid price precision.") from None
        if precision < 0 or price != price.quantize(quantum):
            raise ValueError("price exceeds the WEEX precision for this symbol.")

    for field in ("tpTriggerPrice", "slTriggerPrice"):
        if field in body:
            _validate_trigger_price(body[field], field, rule)


def _validate_trigger_price(value: Any, field: str, rule: dict[str, Any]) -> None:
    """Apply the symbol's regular price precision to TP/SL trigger prices."""
    tick_size = rule.get("tickSize")
    price_precision = rule.get("pricePrecision")
    if tick_size in (None, "") and price_precision in (None, ""):
        raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing trigger-price rules.")
    try:
        price = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a positive number.") from None
    if not price.is_finite() or price <= 0:
        raise ValueError(f"{field} must be a positive number.")
    if tick_size not in (None, ""):
        try:
            tick = Decimal(str(tick_size))
        except (InvalidOperation, ValueError):
            raise ValueError("Exchange information contained an invalid price tick size.") from None
        if tick <= 0 or price % tick != 0:
            raise ValueError(f"{field} does not align with the WEEX tick size for this symbol.")
    if price_precision not in (None, ""):
        try:
            precision = int(price_precision)
            quantum = Decimal(1).scaleb(-precision)
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Exchange information contained an invalid price precision.") from None
        if precision < 0 or price != price.quantize(quantum):
            raise ValueError(f"{field} exceeds the WEEX precision for this symbol.")


def _validate_symbol_rule_shape(rule: dict[str, Any], *, market: str, order_type: str | None) -> None:
    """Reject incomplete exchange catalogs instead of validating fail-open."""
    if market == "spot":
        status = rule.get("status")
        if not isinstance(status, str) or not status.strip():
            raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing symbol status.")
        if not isinstance(rule.get("enableTrade"), bool):
            raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing enableTrade.")
    if rule.get("minTradeAmount") in (None, "") and rule.get("minOrderSize") in (None, ""):
        raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing minimum order quantity.")
    if rule.get("stepSize") in (None, "") and rule.get("quantityPrecision") in (None, ""):
        raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing quantity rules.")
    if order_type == "LIMIT" and rule.get("tickSize") in (None, "") and rule.get("pricePrecision") in (None, ""):
        raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing price rules.")


def _validate_leverage_rule(leverage_value: str, rule: dict[str, Any]) -> None:
    minimum_raw = rule.get("minLeverage")
    maximum_raw = rule.get("maxLeverage")
    if minimum_raw in (None, "") or maximum_raw in (None, ""):
        raise WeexRestBusinessError(code="invalid_response", message="Exchange information is missing leverage rules.")
    try:
        leverage = Decimal(leverage_value)
        minimum = Decimal(str(minimum_raw))
        maximum = Decimal(str(maximum_raw))
    except (InvalidOperation, ValueError):
        raise WeexRestBusinessError(code="invalid_response", message="Exchange information contained invalid leverage rules.") from None
    if not minimum.is_finite() or not maximum.is_finite() or minimum <= 0 or maximum < minimum:
        raise WeexRestBusinessError(code="invalid_response", message="Exchange information contained invalid leverage rules.")
    if leverage < minimum or leverage > maximum:
        raise ValueError(f"leverage must be between {minimum_raw} and {maximum_raw} for this symbol.")


def _build_order_body(
    arguments: dict[str, Any],
    *,
    market: str,
    trading_mode: str,
    futures_base_url: str = FUTURES_BASE_URL,
) -> dict[str, Any]:
    path = _order_path(market=market, trading_mode=trading_mode, futures_base_url=futures_base_url)
    symbol = (
        _normalize_demo_symbol(str(arguments.get("symbol") or ""))
        if path == FUTURES_DEMO_ORDER_PATH
        else _normalize_symbol(arguments.get("symbol"))
    )
    side = _normalize_enum(arguments.get("side"), {"BUY", "SELL"}, "side")
    order_type = _normalize_enum(arguments.get("order_type"), {"MARKET", "LIMIT"}, "order_type")
    body: dict[str, Any] = {"symbol": symbol, "side": side, "type": order_type, "quantity": _positive_decimal(arguments.get("quantity"), "quantity"), "newClientOrderId": _normalize_client_order_id(arguments.get("client_order_id"))}
    if market == "futures":
        body["positionSide"] = _normalize_enum(arguments.get("position_side"), {"LONG", "SHORT"}, "position_side")
    elif arguments.get("position_side") not in (None, ""):
        raise ValueError("position_side is only supported for futures orders.")
    if order_type == "LIMIT":
        body["price"] = _positive_decimal(arguments.get("price"), "price")
        body["timeInForce"] = _normalize_enum(arguments.get("time_in_force"), {"GTC", "IOC", "FOK", "POST_ONLY"}, "time_in_force")
    elif arguments.get("price") or arguments.get("time_in_force"):
        raise ValueError("price and time_in_force must be omitted when order_type=MARKET.")
    trigger_pairs = (
        ("tp_trigger_price", "tp_working_type", "tpTriggerPrice", "TpWorkingType"),
        ("sl_trigger_price", "sl_working_type", "slTriggerPrice", "SlWorkingType"),
    )
    for trigger_source, working_source, trigger_target, working_target in trigger_pairs:
        trigger = arguments.get(trigger_source)
        working_type = arguments.get(working_source)
        if trigger not in (None, "") or working_type not in (None, ""):
            if market != "futures":
                raise ValueError("TP/SL trigger fields are only supported for futures orders.")
            _require_opening_attached_tp_sl(body)
            if trigger in (None, ""):
                raise ValueError(f"{working_source} requires {trigger_source}.")
            body[trigger_target] = _positive_decimal(trigger, trigger_source)
            if working_type not in (None, ""):
                body[working_target] = _normalize_enum(working_type, {"MARK_PRICE", "CONTRACT_PRICE"}, working_source)
    return body


def build_trade_request_binding(
    action: str,
    arguments: dict[str, Any],
    *,
    current_leverages: dict[str, str] | None = None,
    futures_base_url: str = FUTURES_BASE_URL,
) -> dict[str, Any]:
    """Build one credential-free Trade wire binding without live facts or I/O."""

    market, trading_mode = _normalize_market_mode(arguments)
    if market == "futures" and futures_base_url in FUTURES_STANDARD_DEMO_ORIGINS and action != "order":
        raise ValueError("The official Futures simulation origin only supports demo single-order placement here.")
    query: dict[str, Any] = {}
    body: dict[str, Any] = {}

    if action == "order":
        if market == "spot" and trading_mode == "demo":
            raise ValueError("Spot demo orders are not supported by the WEEX API catalog.")
        body = _build_order_body(
            arguments, market=market, trading_mode=trading_mode, futures_base_url=futures_base_url,
        )
        method = "POST"
        path = _order_path(market=market, trading_mode=trading_mode, futures_base_url=futures_base_url)
    elif action == "cancel_order":
        if trading_mode != "live":
            raise ValueError("WEEX cancel endpoints only support live trading_mode.")
        if arguments.get("order_id") not in (None, ""):
            query["orderId"] = _normalize_order_id(arguments["order_id"])
        if arguments.get("client_order_id") not in (None, ""):
            query["origClientOrderId"] = _normalize_client_order_id(
                arguments["client_order_id"]
            )
        if not query:
            raise ValueError("order_id or client_order_id is required.")
        method = "DELETE"
        path = _order_path(market=market, trading_mode=trading_mode)
    elif action == "update_leverage":
        if market != "futures" or trading_mode != "live":
            raise ValueError("Leverage endpoint only supports live futures.")
        symbol = _normalize_symbol(arguments.get("symbol"))
        explicit_fields = [
            (source, target)
            for source, target in _EXPLICIT_LEVERAGE_FIELD_MAP
            if source in arguments
        ]
        if explicit_fields:
            if "leverage" in arguments or "position_side" in arguments:
                raise ValueError(
                    "Explicit leverage fields cannot be combined with leverage or position_side."
                )
            body = {"symbol": symbol}
            if "margin_mode" in arguments:
                body["marginType"] = _normalize_margin_mode(
                    arguments.get("margin_mode")
                )
            for source, target in explicit_fields:
                body[target] = _positive_decimal(arguments.get(source), source)
        else:
            if current_leverages is None:
                raise TradeRequestBindingRequiresLiveState(
                    "Simple leverage description requires current symbol leverage state."
                )
            leverage = _positive_decimal(arguments.get("leverage"), "leverage")
            margin_mode = _normalize_margin_mode(arguments.get("margin_mode"))
            body = {
                "symbol": symbol,
                "marginType": margin_mode,
                **current_leverages,
            }
            position_side = str(arguments.get("position_side") or "").strip().upper()
            if margin_mode == "CROSSED":
                for field in (
                    "crossLeverage",
                    "isolatedLongLeverage",
                    "isolatedShortLeverage",
                ):
                    body[field] = leverage
            elif position_side == "LONG":
                body["isolatedLongLeverage"] = leverage
            elif position_side == "SHORT":
                body["isolatedShortLeverage"] = leverage
            else:
                raise ValueError(
                    "position_side must be LONG or SHORT when margin_mode=isolated."
                )
        method = "POST"
        path = FUTURES_LEVERAGE_PATH
    elif action == "change_margin_mode":
        if market != "futures" or trading_mode != "live":
            raise ValueError("Margin mode endpoint only supports live futures.")
        body = {
            "symbol": _normalize_symbol(arguments.get("symbol")),
            "marginType": _normalize_margin_mode(arguments.get("margin_mode")),
        }
        if arguments.get("separated_type") not in (None, ""):
            separated = str(arguments["separated_type"]).strip().upper()
            if separated not in {"COMBINED", "SEPARATED"}:
                raise ValueError("separated_type must be COMBINED or SEPARATED.")
            body["separatedType"] = separated
        method = "POST"
        path = FUTURES_MARGIN_MODE_PATH
    else:
        if trading_mode != "live":
            raise ValueError("Extended trade mutations only support live trading_mode.")
        if action == "batch_order":
            raw_orders = arguments.get("orders")
            maximum = 10 if market == "spot" else 5
            if not isinstance(raw_orders, list) or not 1 <= len(raw_orders) <= maximum:
                raise ValueError(f"orders must contain between 1 and {maximum} items.")
            bodies: list[dict[str, Any]] = []
            seen_client_ids: set[str] = set()
            spot_symbol: str | None = None
            for raw_order in raw_orders:
                if not isinstance(raw_order, dict):
                    raise ValueError("Each batch order must be an object.")
                order_body = _build_order_body(
                    {**raw_order, "market": market, "trading_mode": trading_mode},
                    market=market,
                    trading_mode=trading_mode,
                )
                client_id = str(order_body["newClientOrderId"])
                if client_id in seen_client_ids:
                    raise ValueError(
                        "client_order_id values must be unique within a batch."
                    )
                seen_client_ids.add(client_id)
                if market == "spot":
                    symbol = str(order_body["symbol"])
                    if spot_symbol is None:
                        spot_symbol = symbol
                    elif symbol != spot_symbol:
                        raise ValueError(
                            "All Spot batch orders must use the same symbol."
                        )
                bodies.append(order_body)
            if market == "spot":
                assert spot_symbol is not None
                body = {
                    "symbol": spot_symbol,
                    "orderList": [
                        {key: value for key, value in item.items() if key != "symbol"}
                        for item in bodies
                    ],
                }
                path = SPOT_BATCH_ORDER_PATH
            else:
                body = {"batchOrders": bodies}
                path = FUTURES_BATCH_ORDER_PATH
        elif action == "batch_cancel":
            order_ids = arguments.get("order_ids")
            client_ids = arguments.get("client_order_ids")
            if (order_ids is None) == (client_ids is None):
                raise ValueError(
                    "Exactly one of order_ids or client_order_ids is required."
                )
            values = order_ids if order_ids is not None else client_ids
            if not isinstance(values, list) or not 1 <= len(values) <= 10:
                raise ValueError(
                    "Batch cancellation accepts between 1 and 10 identifiers."
                )
            normalized: list[int] | list[str]
            if order_ids is not None:
                normalized = [_normalize_json_long(value) for value in order_ids]
                field = "orderIds" if market == "spot" else "orderIdList"
            else:
                assert isinstance(client_ids, list)
                normalized = [
                    _normalize_client_order_id(value) for value in client_ids
                ]
                field = (
                    "origClientOrderIds"
                    if market == "spot"
                    else "origClientOrderIdList"
                )
            if len(set(normalized)) != len(normalized):
                raise ValueError(
                    "Batch cancellation identifiers must be unique."
                )
            body = {field: normalized}
            path = (
                SPOT_BATCH_ORDER_PATH
                if market == "spot"
                else FUTURES_BATCH_ORDER_PATH
            )
        elif action == "cancel_scope":
            order_kind = str(arguments.get("order_kind") or "").strip().lower()
            scope = str(arguments.get("scope") or "").strip().lower()
            if order_kind not in {"normal", "conditional"} or scope not in {
                "symbol",
                "all",
            }:
                raise ValueError("order_kind and scope are invalid.")
            if market == "spot" and (order_kind != "normal" or scope != "symbol"):
                raise ValueError(
                    "Spot scope cancellation only supports normal orders for one symbol."
                )
            if scope == "symbol":
                query["symbol"] = _normalize_symbol(arguments.get("symbol"))
                if arguments.get("acknowledge_all_symbols") not in (None, False):
                    raise ValueError(
                        "acknowledge_all_symbols is only valid for scope=all."
                    )
            elif (
                market != "futures"
                or arguments.get("acknowledge_all_symbols") is not True
                or arguments.get("symbol") not in (None, "")
            ):
                raise ValueError(
                    "scope=all requires explicit acknowledgement and no symbol."
                )
            path = (
                SPOT_CANCEL_SCOPE_PATH
                if market == "spot"
                else FUTURES_CANCEL_SCOPE_PATH
                if order_kind == "normal"
                else FUTURES_ALGO_SCOPE_PATH
            )
        elif action == "conditional_order":
            if market != "futures":
                raise ValueError("Conditional orders only support futures.")
            body = _build_conditional_order_body(arguments)
            path = FUTURES_ALGO_ORDER_PATH
        elif action == "conditional_cancel":
            if market != "futures":
                raise ValueError("Conditional cancellation only supports futures.")
            query = {"orderId": _normalize_order_id(arguments.get("order_id"))}
            path = FUTURES_ALGO_ORDER_PATH
        elif action == "tp_sl":
            if market != "futures":
                raise ValueError("Standalone TP/SL only supports futures.")
            operation = str(arguments.get("operation") or "").strip().lower()
            if operation == "place":
                body = _build_tp_sl_place_body(arguments)
                if body.get("quantity") in (None, "0") and arguments.get(
                    "acknowledge_full_position"
                ) is not True:
                    raise ValueError(
                        "Full-position TP/SL requires explicit acknowledgement."
                    )
                path = FUTURES_PLACE_TP_SL_PATH
            elif operation == "modify":
                body = _build_tp_sl_modify_body(arguments)
                path = FUTURES_MODIFY_TP_SL_PATH
            else:
                raise ValueError("operation must be place or modify.")
        elif action == "close_positions":
            if market != "futures":
                raise ValueError("Position close only supports futures.")
            scope = str(arguments.get("scope") or "").strip().lower()
            if scope == "position":
                body["positionId"] = _normalize_json_long(
                    arguments.get("position_id")
                )
                if arguments.get("symbol") not in (None, ""):
                    body["symbol"] = _normalize_symbol(arguments["symbol"])
            elif scope == "symbol":
                body["symbol"] = _normalize_symbol(arguments.get("symbol"))
                if arguments.get("position_id") not in (None, ""):
                    raise ValueError("scope=symbol does not accept position_id.")
            elif scope == "all":
                if arguments.get("acknowledge_all_positions") is not True or any(
                    arguments.get(field) not in (None, "")
                    for field in ("position_id", "symbol")
                ):
                    raise ValueError(
                        "scope=all requires explicit acknowledgement and no position selector."
                    )
            else:
                raise ValueError("scope must be position, symbol, or all.")
            path = FUTURES_CLOSE_POSITIONS_PATH
        elif action == "position_margin":
            if market != "futures":
                raise ValueError(
                    "Position margin adjustment only supports futures."
                )
            adjustment = str(arguments.get("adjustment") or "").strip().lower()
            if adjustment not in {"increase", "decrease"}:
                raise ValueError("adjustment must be increase or decrease.")
            body = {
                "isolatedPositionId": _normalize_json_long(
                    arguments.get("isolated_position_id")
                ),
                "amount": _positive_decimal(arguments.get("amount"), "amount"),
                "type": 1 if adjustment == "increase" else 2,
            }
            path = FUTURES_POSITION_MARGIN_PATH
        elif action == "auto_append_margin":
            if market != "futures":
                raise ValueError("Auto-append margin only supports futures.")
            enabled = arguments.get("enabled")
            if not isinstance(enabled, bool):
                raise ValueError("enabled must be a boolean.")
            body = {
                "positionId": _normalize_json_long(arguments.get("position_id")),
                "autoAppendMargin": enabled,
            }
            path = FUTURES_AUTO_APPEND_MARGIN_PATH
        else:
            raise ValueError("Unsupported trade mutation action.")
        method, binding_field = _mutation_transport(
            action=action,
            market=market,
            endpoint=path,
        )
        if binding_field == "request_query" and body:
            raise ValueError("Trade request binding is invalid.")
        if binding_field == "request_body" and query:
            raise ValueError("Trade request binding is invalid.")

    return {
        "action": action,
        "market": market,
        "trading_mode": trading_mode,
        "method": method,
        "path": path,
        "query": query,
        "body": body,
    }


def _validate_execution_order(
    market: str,
    trading_mode: str,
    endpoint: str,
    body: dict[str, Any],
    *,
    futures_base_url: str = FUTURES_BASE_URL,
) -> None:
    expected = _order_path(market=market, trading_mode=trading_mode, futures_base_url=futures_base_url)
    if endpoint != expected:
        raise ValueError("Preview endpoint is not a supported order endpoint.")
    _build_order_body(
        {
            "market": market,
            "trading_mode": trading_mode,
            "symbol": body.get("symbol"),
            "side": body.get("side"),
            "position_side": body.get("positionSide"),
            "order_type": body.get("type"),
            "quantity": body.get("quantity"),
            "price": body.get("price"),
            "time_in_force": body.get("timeInForce"),
            "client_order_id": body.get("newClientOrderId"),
            "tp_trigger_price": body.get("tpTriggerPrice"),
            "sl_trigger_price": body.get("slTriggerPrice"),
            "tp_working_type": body.get("TpWorkingType"),
            "sl_working_type": body.get("SlWorkingType"),
        },
        market=market,
        trading_mode=trading_mode,
        futures_base_url=futures_base_url,
    )


def _normalize_market_mode(arguments: dict[str, Any]) -> tuple[str, str]:
    market = str(arguments.get("market") or "").strip().lower()
    if market == "contract":
        market = "futures"
    mode = str(arguments.get("trading_mode") or "").strip().lower()
    if market not in {"spot", "futures"}:
        raise ValueError("Unsupported market.")
    if mode not in {"live", "demo"}:
        raise ValueError("Unsupported trading_mode.")
    return market, mode


def _order_path(
    *, market: str, trading_mode: str, futures_base_url: str = FUTURES_BASE_URL,
) -> str:
    if market == "spot":
        return SPOT_ORDER_PATH
    if futures_base_url in FUTURES_STANDARD_DEMO_ORIGINS:
        if trading_mode != "demo":
            raise ValueError("The official Futures simulation origin requires demo trading_mode.")
        return FUTURES_ORDER_PATH
    return FUTURES_DEMO_ORDER_PATH if trading_mode == "demo" else FUTURES_ORDER_PATH


def _normalize_symbol(value: Any) -> str:
    normalized = str(value or "").strip().upper().replace("-", "").replace("/", "").replace(" ", "").replace("_", "")
    if not normalized or not normalized.isalnum():
        raise ValueError("Unsupported symbol format.")
    return normalized


def _normalize_catalog_symbol(
    value: Any,
    *,
    market: str,
    trading_mode: str,
    futures_base_url: str = FUTURES_BASE_URL,
) -> str:
    normalized = _normalize_symbol(value)
    path = _order_path(market=market, trading_mode=trading_mode, futures_base_url=futures_base_url)
    if path == FUTURES_DEMO_ORDER_PATH and normalized.endswith("SUSDT") and len(normalized) > 5:
        return f"{normalized[:-5]}USDT"
    return normalized


def _normalize_demo_symbol(symbol: str) -> str:
    normalized = _normalize_symbol(symbol)
    if normalized.startswith("CMT") and normalized.endswith("USDT"):
        normalized = normalized[3:]
    if normalized.endswith("SUSDT") and len(normalized) > 5:
        return normalized
    if normalized.endswith("USDT") and len(normalized) > 4:
        return f"{normalized[:-4]}SUSDT"
    raise ValueError("Unsupported futures demo symbol format.")


def _normalize_enum(value: Any, allowed: set[str], field: str) -> str:
    normalized = str(value or "").strip().upper()
    if normalized not in allowed:
        raise ValueError(f"{field} must be one of {', '.join(sorted(allowed))}.")
    return normalized


def _normalize_margin_mode(value: Any) -> str:
    normalized = str(value or "").strip().upper()
    if normalized == "CROSS":
        normalized = "CROSSED"
    if normalized not in {"CROSSED", "ISOLATED"}:
        raise ValueError("margin_mode must be cross or isolated.")
    return normalized


_CLIENT_ORDER_ID_RE = re.compile(r"^[.A-Za-z0-9_:/-]{1,36}$")
_ORDER_ID_RE = re.compile(r"^[0-9]+$")


def _normalize_order_id(value: Any) -> str:
    if isinstance(value, bool):
        raise ValueError("order_id must be a numeric WEEX order ID.")
    if isinstance(value, int):
        normalized = str(value)
    elif isinstance(value, str):
        normalized = value
    else:
        raise ValueError("order_id must be a numeric WEEX order ID.")
    if (
        not normalized
        or normalized != normalized.strip()
        or not _ORDER_ID_RE.fullmatch(normalized)
        or normalized.startswith("0")
    ):
        raise ValueError("order_id must be a canonical positive WEEX order ID.")
    if int(normalized) > 9223372036854775807:
        raise ValueError("order_id is outside the WEEX Long range.")
    return normalized


def _normalize_json_long(value: Any) -> int:
    return int(_normalize_order_id(value))


def _normalize_json_long_binding(
    *,
    action: str,
    market: str,
    binding: dict[str, Any],
) -> dict[str, Any]:
    normalized = dict(binding)
    if action == "batch_cancel":
        field = "orderIds" if market == "spot" else "orderIdList"
        values = normalized.get(field)
        client_field = (
            "origClientOrderIds"
            if market == "spot"
            else "origClientOrderIdList"
        )
        if values is None and isinstance(normalized.get(client_field), list):
            return normalized
        if not isinstance(values, list):
            raise ValueError("Batch cancellation order IDs must be an array.")
        normalized[field] = [_normalize_json_long(value) for value in values]
    elif action == "tp_sl" and "orderId" in normalized:
        normalized["orderId"] = _normalize_json_long(normalized["orderId"])
    elif action == "close_positions" and "positionId" in normalized:
        normalized["positionId"] = _normalize_json_long(normalized["positionId"])
    elif action == "position_margin":
        normalized["isolatedPositionId"] = _normalize_json_long(
            normalized.get("isolatedPositionId")
        )
    elif action == "auto_append_margin":
        normalized["positionId"] = _normalize_json_long(
            normalized.get("positionId")
        )
    return normalized


def _normalize_client_order_id(value: Any) -> str:
    normalized = str(value or "").strip()
    if not normalized or not _CLIENT_ORDER_ID_RE.fullmatch(normalized):
        raise ValueError("client_order_id must match WEEX order ID format and be 36 characters or fewer.")
    return normalized


def _positive_decimal(value: Any, field: str) -> str:
    normalized = str(value or "").strip()
    try:
        number = Decimal(normalized)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a positive number.") from None
    if not number.is_finite() or number <= 0:
        raise ValueError(f"{field} must be a positive number.")
    return normalized


def _nonnegative_decimal(value: Any, field: str) -> str:
    normalized = str(value if value is not None else "").strip()
    try:
        number = Decimal(normalized)
    except (InvalidOperation, ValueError):
        raise ValueError(f"{field} must be a non-negative number.") from None
    if not number.is_finite() or number < 0:
        raise ValueError(f"{field} must be a non-negative number.")
    return normalized


def _require_opening_attached_tp_sl(body: dict[str, Any]) -> None:
    if (body["side"], body["positionSide"]) not in {("BUY", "LONG"), ("SELL", "SHORT")}:
        raise ValueError("Attached TP/SL requires a Futures opening order.")


def _build_conditional_order_body(arguments: dict[str, Any]) -> dict[str, Any]:
    conditional_type = _normalize_enum(
        arguments.get("conditional_type"),
        {"STOP", "TAKE_PROFIT", "STOP_MARKET", "TAKE_PROFIT_MARKET"},
        "conditional_type",
    )
    body: dict[str, Any] = {
        "symbol": _normalize_symbol(arguments.get("symbol")),
        "side": _normalize_enum(arguments.get("side"), {"BUY", "SELL"}, "side"),
        "positionSide": _normalize_enum(arguments.get("position_side"), {"LONG", "SHORT"}, "position_side"),
        "type": conditional_type,
        "quantity": _positive_decimal(arguments.get("quantity"), "quantity"),
        "triggerPrice": _positive_decimal(arguments.get("trigger_price"), "trigger_price"),
        "clientAlgoId": _normalize_client_order_id(arguments.get("client_algo_id")),
    }
    if conditional_type in {"STOP", "TAKE_PROFIT"}:
        body["price"] = _positive_decimal(arguments.get("price"), "price")
    elif arguments.get("price") not in (None, ""):
        raise ValueError("price must be omitted for market conditional orders.")
    for source, target in (
        ("preset_take_profit_price", "presetTakeProfitPrice"),
        ("preset_stop_loss_price", "presetStopLossPrice"),
    ):
        if arguments.get(source) not in (None, ""):
            body[target] = _positive_decimal(arguments[source], source)
    for source, target in (("tp_working_type", "TpWorkingType"), ("sl_working_type", "SlWorkingType")):
        if arguments.get(source) not in (None, ""):
            body[target] = _normalize_enum(arguments[source], {"CONTRACT_PRICE", "MARK_PRICE"}, source)
    if any(field in body for field in ("presetTakeProfitPrice", "presetStopLossPrice", "TpWorkingType", "SlWorkingType")):
        _require_opening_attached_tp_sl(body)
    return body


def _build_tp_sl_place_body(arguments: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "symbol": _normalize_symbol(arguments.get("symbol")),
        "clientAlgoId": _normalize_client_order_id(arguments.get("client_algo_id")),
        "planType": _normalize_enum(arguments.get("plan_type"), {"TAKE_PROFIT", "STOP_LOSS"}, "plan_type"),
        "triggerPrice": _positive_decimal(arguments.get("trigger_price"), "trigger_price"),
        "positionSide": _normalize_enum(arguments.get("position_side"), {"LONG", "SHORT"}, "position_side"),
    }
    if arguments.get("execute_price") not in (None, ""):
        body["executePrice"] = _nonnegative_decimal(arguments["execute_price"], "execute_price")
    if arguments.get("quantity") not in (None, ""):
        body["quantity"] = _nonnegative_decimal(arguments["quantity"], "quantity")
    if arguments.get("trigger_price_type") not in (None, ""):
        body["triggerPriceType"] = _normalize_enum(
            arguments["trigger_price_type"], {"CONTRACT_PRICE", "MARK_PRICE"}, "trigger_price_type"
        )
    return body


def _build_tp_sl_modify_body(arguments: dict[str, Any]) -> dict[str, Any]:
    # OpenAPI applies these values to the existing order even when omitted.
    execute_price = arguments.get("execute_price")
    trigger_price_type = arguments.get("trigger_price_type")
    body: dict[str, Any] = {
        "orderId": _normalize_json_long(arguments.get("order_id")),
        "triggerPrice": _positive_decimal(arguments.get("trigger_price"), "trigger_price"),
        "executePrice": _nonnegative_decimal(execute_price, "execute_price") if execute_price not in (None, "") else "0",
        "triggerPriceType": _normalize_enum(
            trigger_price_type if trigger_price_type not in (None, "") else "CONTRACT_PRICE",
            {"CONTRACT_PRICE", "MARK_PRICE"},
            "trigger_price_type",
        ),
    }
    forbidden = ("symbol", "client_algo_id", "plan_type", "quantity", "position_side", "acknowledge_full_position")
    if any(arguments.get(field) not in (None, "") for field in forbidden):
        raise ValueError("TP/SL modify contains place-only fields.")
    return body


def _position_id(item: dict[str, Any]) -> str | None:
    return _optional_str(item.get("positionId") or item.get("isolatedPositionId") or item.get("id"))


def _position_symbol(item: dict[str, Any]) -> str | None:
    value = item.get("symbol")
    if value in (None, ""):
        return None
    try:
        return _normalize_symbol(value)
    except ValueError:
        return None


def _position_is_open(item: dict[str, Any]) -> bool:
    for field in ("positionAmt", "quantity", "size", "availableQty", "holdVol"):
        if item.get(field) in (None, ""):
            continue
        try:
            value = Decimal(str(item[field]))
        except InvalidOperation:
            return False
        return value.is_finite() and value != 0
    return False


def _validate_position_scope(
    positions: list[dict[str, Any]],
    *,
    scope: str,
    body: dict[str, Any],
    allow_empty_dynamic_scope: bool = False,
) -> None:
    open_positions = [item for item in positions if _position_is_open(item)]
    if scope == "position":
        target_id = str(body["positionId"])
        matches = [item for item in open_positions if _position_id(item) == target_id]
        if not matches:
            raise ValueError("position_id does not identify an open position.")
        if "symbol" in body and any(_position_symbol(item) != body["symbol"] for item in matches):
            raise ValueError("position_id does not belong to the supplied symbol.")
    elif scope == "symbol":
        if not allow_empty_dynamic_scope and not any(
            _position_symbol(item) == body["symbol"] for item in open_positions
        ):
            raise ValueError("No open position matches the supplied symbol.")
    elif not allow_empty_dynamic_scope and not open_positions:
        raise ValueError("The account has no open positions to close.")


def _require_isolated_position(positions: list[dict[str, Any]], position_id: str) -> dict[str, Any]:
    for item in positions:
        if _position_id(item) != position_id:
            continue
        if not _position_is_open(item):
            raise ValueError("position_id does not identify an open position.")
        margin_type = str(item.get("marginType") or item.get("marginMode") or "").strip().upper()
        if margin_type != "ISOLATED":
            raise ValueError("position_id is not an isolated position.")
        return item
    raise ValueError("position_id does not identify an existing position.")


def _required_position_decimal(position: dict[str, Any], field: str) -> Decimal:
    raw = position.get(field)
    if raw in (None, ""):
        raise WeexRestBusinessError(
            code="invalid_response",
            message=f"WEEX position response lacked {field}.",
            payload=position,
        )
    try:
        value = Decimal(str(raw))
    except (InvalidOperation, ValueError):
        raise WeexRestBusinessError(
            code="invalid_response",
            message=f"WEEX position response contained invalid {field}.",
            payload=position,
        ) from None
    if not value.is_finite() or value < 0:
        raise WeexRestBusinessError(
            code="invalid_response",
            message=f"WEEX position response contained invalid {field}.",
            payload=position,
        )
    return value


def _position_margin_target(*, binding: dict[str, Any], margin_before: Decimal) -> Decimal:
    try:
        amount = Decimal(str(binding.get("amount") or ""))
    except (InvalidOperation, ValueError):
        raise ValueError("Execution position-margin amount is invalid.") from None
    if not amount.is_finite() or amount <= 0:
        raise ValueError("Execution position-margin amount is invalid.")
    adjustment_type = binding.get("type")
    if adjustment_type not in {1, 2} or isinstance(adjustment_type, bool):
        raise ValueError("Execution position-margin type is invalid.")
    target = margin_before + amount if adjustment_type == 1 else margin_before - amount
    if target < 0:
        raise ValueError("amount exceeds the position's current isolated margin.")
    return target


def _mutation_transport(*, action: str, market: str, endpoint: str) -> tuple[str, str]:
    market = str(market).strip().lower()
    body_bindings: dict[tuple[str, str], tuple[str, str]] = {
        ("batch_order", "spot"): ("POST", SPOT_BATCH_ORDER_PATH),
        ("batch_order", "futures"): ("POST", FUTURES_BATCH_ORDER_PATH),
        ("batch_cancel", "spot"): ("DELETE", SPOT_BATCH_ORDER_PATH),
        ("batch_cancel", "futures"): ("DELETE", FUTURES_BATCH_ORDER_PATH),
        ("conditional_order", "futures"): ("POST", FUTURES_ALGO_ORDER_PATH),
        ("tp_sl", "futures"): ("POST", endpoint),
        ("close_positions", "futures"): ("POST", FUTURES_CLOSE_POSITIONS_PATH),
        ("position_margin", "futures"): ("POST", FUTURES_POSITION_MARGIN_PATH),
        ("auto_append_margin", "futures"): ("POST", FUTURES_AUTO_APPEND_MARGIN_PATH),
    }
    query_bindings: dict[tuple[str, str], tuple[str, set[str]]] = {
        ("cancel_scope", "spot"): ("DELETE", {SPOT_CANCEL_SCOPE_PATH}),
        ("cancel_scope", "futures"): ("DELETE", {FUTURES_CANCEL_SCOPE_PATH, FUTURES_ALGO_SCOPE_PATH}),
        ("conditional_cancel", "futures"): ("DELETE", {FUTURES_ALGO_ORDER_PATH}),
    }
    key = (action, market)
    if key in body_bindings:
        method, expected_endpoint = body_bindings[key]
        allowed = {FUTURES_PLACE_TP_SL_PATH, FUTURES_MODIFY_TP_SL_PATH} if action == "tp_sl" else {expected_endpoint}
        if endpoint not in allowed:
            raise ValueError("Execution endpoint is not allowed for this trade action.")
        return method, "request_body"
    if key in query_bindings:
        method, allowed = query_bindings[key]
        if endpoint not in allowed:
            raise ValueError("Execution endpoint is not allowed for this trade action.")
        return method, "request_query"
    raise ValueError("Unsupported trade mutation action or market.")


def _payload_data(payload: Any) -> Any:
    return payload.get("data") if isinstance(payload, dict) and "data" in payload else payload


def _normalize_order_confirm_result(
    *,
    market: str,
    request_body: dict[str, Any],
    payload: Any,
) -> dict[str, Any]:
    result_payload = _extract_mapping_payload(payload)
    _raise_if_trade_rejected(payload, result_payload)
    if market == "futures" and not (
        (isinstance(payload, dict) and payload.get("success") is True)
        or result_payload.get("success") is True
    ):
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX futures order response did not explicitly confirm success.",
            payload=payload,
        )
    order_id = _optional_str(result_payload.get("orderId"))
    if not order_id:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX order response did not contain orderId.",
            payload=payload,
        )
    returned_client_order_id = _optional_str(result_payload.get("clientOrderId"))
    requested_client_order_id = _optional_str(request_body.get("newClientOrderId"))
    if returned_client_order_id and returned_client_order_id != requested_client_order_id:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX order response did not match the requested client order ID.",
            payload=payload,
        )
    transact_time = _spot_transact_time(result_payload) if market == "spot" else None
    return {
        "exchange_order_id": order_id,
        "client_order_id": returned_client_order_id or requested_client_order_id,
        "status": "accepted",
        "success": True,
        **({"transact_time": transact_time} if transact_time is not None else {}),
    }


def _spot_transact_time(item: dict[str, Any]) -> int | None:
    value = item.get("transactTime")
    return value if type(value) is int and 0 <= value <= 9_223_372_036_854_775_807 else None


def _normalize_cancel_confirm_result(
    *,
    market: str,
    request_query: dict[str, str],
    payload: Any,
) -> dict[str, Any]:
    result_payload = _extract_mapping_payload(payload)
    _raise_if_trade_rejected(payload, result_payload)
    status = str(result_payload.get("status") or "").upper()
    returned_order_id = _optional_str(result_payload.get("orderId"))
    returned_client_order_id = _optional_str(
        result_payload.get("origClientOrderId") or result_payload.get("clientOrderId")
    )
    if market == "futures":
        success = result_payload.get("success") is True
    else:
        success = status in {"CANCELED", "CANCELLED"} and bool(
            returned_order_id or returned_client_order_id
        )
    if not success:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX cancel response did not confirm cancellation.",
            payload=payload,
        )
    requested_order_id = _optional_str(request_query.get("orderId"))
    requested_client_order_id = _optional_str(request_query.get("origClientOrderId"))
    # OpenAPI uses the exchange order ID when both IDs are supplied.
    order_id_takes_precedence = requested_order_id is not None and requested_client_order_id is not None
    if requested_order_id and returned_order_id != requested_order_id:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX cancel response did not match the requested order ID.",
            payload=payload,
        )
    if not requested_order_id and not returned_order_id and not returned_client_order_id:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX cancel response did not contain a requested order identity.",
            payload=payload,
        )
    if not order_id_takes_precedence and returned_client_order_id and returned_client_order_id != requested_client_order_id:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX cancel response did not match the requested client order ID.",
            payload=payload,
        )
    if market == "futures" and not order_id_takes_precedence and requested_client_order_id and not returned_client_order_id:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX futures cancel response lacked the requested client order ID.",
            payload=payload,
        )
    return {
        "exchange_order_id": returned_order_id,
        "client_order_id": returned_client_order_id or (None if order_id_takes_precedence else requested_client_order_id),
        "status": "canceled",
        "success": True,
        **(
            {"final_order_status": status}
            if market == "spot" and (requested_order_id or returned_client_order_id)
            else {}
        ),
    }


def _mutation_identity_details(*, action: str, request_binding: dict[str, Any]) -> dict[str, Any]:
    details: dict[str, Any] = {}
    client_order_id = _optional_str(
        request_binding.get("newClientOrderId")
        or request_binding.get("origClientOrderId")
        or request_binding.get("clientAlgoId")
    )
    operation_reference = _optional_str(
        request_binding.get("orderId")
        or request_binding.get("positionId")
        or request_binding.get("isolatedPositionId")
    )
    if client_order_id:
        details["client_order_id"] = client_order_id
    if operation_reference:
        details["operation_reference"] = operation_reference
        details["reconcile_identity"] = operation_reference
    return details


def _accepted_mutation_outcome(
    *,
    action: str,
    result: dict[str, Any],
    request_binding: dict[str, Any],
) -> dict[str, Any]:
    items = result.get("items")
    if isinstance(items, list):
        item_outcomes = _mutation_item_outcomes(action=action, items=items)
        if item_outcomes is None:
            return mutation_outcome(outcome_class="unknown", write_attempted=True, action=action)
        outcome_class = _aggregate_item_class(item_outcomes, action=action) or "unknown"
        return mutation_outcome(
            outcome_class=outcome_class,
            write_attempted=True,
            action=action,
            items=item_outcomes,
        )
    identity = _mutation_identity_details(action=action, request_binding=request_binding)
    client_order_id = _optional_str(result.get("client_order_id")) or identity.get("client_order_id")
    operation_reference = _optional_str(
        result.get("exchange_order_id")
        or result.get("order_id")
        or result.get("position_id")
    ) or identity.get("operation_reference")
    reconcile_identity = _optional_str(result.get("reconcile_identity")) or identity.get("reconcile_identity")
    return mutation_outcome(
        outcome_class="accepted",
        write_attempted=True,
        action=action,
        client_order_id=client_order_id,
        operation_reference=operation_reference,
        reconcile_identity=reconcile_identity,
    )


def _mutation_item_outcomes(*, action: str, items: list[Any]) -> list[dict[str, Any]] | None:
    if not items:
        return None
    outcomes: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            return None
        client_order_id = _optional_str(item.get("client_order_id"))
        operation_reference = _optional_str(
            item.get("order_id")
            or item.get("position_id")
            or item.get("requested_order_id")
        )
        if not client_order_id and not operation_reference:
            return None
        if action == "batch_order" and item.get("status") == "unknown" and "ok" not in item:
            item_outcome = mutation_outcome(
                outcome_class="unknown", write_attempted=True, action=action, client_order_id=client_order_id,
            )
        elif item.get("ok") is True:
            item_outcome = mutation_outcome(
                outcome_class="accepted",
                write_attempted=True,
                action=action,
                client_order_id=client_order_id,
                operation_reference=operation_reference,
            )
        elif item.get("ok") is False and isinstance(item.get("error"), dict):
            error_code = _optional_str(item["error"].get("code"))
            if not error_code:
                return None
            item_outcome = mutation_outcome(
                outcome_class="definitive_rejection",
                write_attempted=True,
                action=action,
                client_order_id=client_order_id,
                operation_reference=operation_reference,
            )
            item_outcome["error_code"] = error_code
        else:
            return None
        outcomes.append(item_outcome)
    return outcomes


def _pre_mutation_error(exc: Exception, *, details: dict[str, Any]) -> TradeMutationError:
    if isinstance(exc, TradeMutationError):
        return exc
    if isinstance(exc, WeexRestBusinessError):
        code = "upstream_error"
        message = "WEEX pre-mutation read failed."
        safe_details = _merge_safe_details(details, **exc.safe_details())
    elif isinstance(exc, ValueError):
        code = "invalid_arguments"
        message = str(exc)
        safe_details = dict(details)
    else:
        code = "upstream_error"
        message = "WEEX pre-mutation read failed."
        safe_details = _merge_safe_details(details, reason=exc.__class__.__name__)
    return TradeMutationError(
        code=code,
        message=message,
        outcome_class="not_sent",
        write_attempted=False,
        details=safe_details,
    )


def _post_mutation_error(
    exc: Exception,
    *,
    unknown_message: str,
    details: dict[str, Any],
) -> TradeMutationError:
    if isinstance(exc, TradeMutationError):
        return exc
    if isinstance(exc, WeexRestBusinessError):
        safe_details = _merge_safe_details(details, **exc.safe_details())
    else:
        safe_details = _merge_safe_details(details, reason=exc.__class__.__name__)
    return _mutation_unknown_error(message=unknown_message, details=safe_details)


def _extract_result_items(payload: Any, *, container: str | None = None) -> list[dict[str, Any]]:
    data = _payload_data(payload)
    if container is not None and isinstance(data, dict):
        data = data.get(container)
    if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
        raise WeexRestBusinessError(code="invalid_response", message="WEEX mutation response was not a valid item list.", payload=payload)
    return data


def _has_batch_receipts(payload: Any, *, market: str) -> bool:
    try:
        return bool(_extract_result_items(payload, container="orderList" if market == "spot" else None))
    except WeexRestBusinessError:
        return False


def _has_futures_cancel_receipts(payload: Any) -> bool:
    data = _payload_data(payload)
    if isinstance(data, list):
        return any(isinstance(row, dict) and "success" in row for row in data)
    if not isinstance(data, dict) or "success" not in data:
        return False
    # An incomplete row still needs identity validation. A blank or mistyped
    # business code does not establish a request-level rejection.
    raw_code = data.get("code")
    code = str(raw_code) if type(raw_code) in (str, int) else ""
    return (
        not code.strip()
        or code in SUCCESS_CODES
        or any(field in data for field in ("orderId", "origClientOrderId", "clientOrderId", "errorCode"))
    )


def _futures_cancel_row_rejected(row: dict[str, Any]) -> bool | None:
    """Return False for accepted, True for rejected, and None for unknown."""
    success = row.get("success")
    code = row.get("errorCode")
    message = row.get("errorMessage")
    if "code" in row and (
        type(row["code"]) not in (str, int) or str(row["code"]) not in SUCCESS_CODES
    ):
        return None
    if success is True:
        return False if code in (None, "") and message in (None, "") else None
    if success is not False or not isinstance(code, str):
        return None
    if message is not None and not isinstance(message, str):
        return None
    if message in _FUTURES_CANCEL_RESULT_CODES and message != code:
        return None
    if code in _FUTURES_CANCEL_ACCEPTED_CODES:
        return False
    if code in _FUTURES_CANCEL_REJECTED_CODES:
        return True
    return None


def _validate_pure_mutation_receipt(
    *, action: str, market: str, endpoint: str, request_binding: dict[str, Any], payload: Any,
) -> bool:
    """Validate the one upstream receipt; return whether it contains a rejection."""
    invalid = WeexRestBusinessError(
        code="invalid_response", message="WEEX trade receipt did not confirm the request.", payload=payload,
    )
    list_actions = {"batch_order", "batch_cancel", "cancel_scope", "close_positions"}
    if action in list_actions or endpoint == FUTURES_PLACE_TP_SL_PATH:
        rows = _extract_result_items(
            payload, container="orderList" if market == "spot" and action.startswith("batch_") else None,
        )
        expected_position = request_binding.get("positionId")
        if action in {"batch_order", "batch_cancel"}:
            kind, requested = _batch_request_identifiers(
                action=action, market=market, request_binding=request_binding,
            )
            received = [_batch_response_identifier(row, identity_kind=kind) for row in rows]
            if len(received) != len(requested) or set(received) != set(requested):
                raise invalid
        elif endpoint == FUTURES_PLACE_TP_SL_PATH and len(rows) != 1:
            raise invalid
        elif action == "close_positions" and expected_position is not None and len(rows) != 1:
            raise invalid
    else:
        data = _payload_data(payload)
        if not isinstance(data, dict):
            raise invalid
        rows = [data]

    def matches(row: dict[str, Any], *fields: str) -> bool:
        return all(
            row.get(field) in (None, "") or str(row[field]) == str(request_binding[field])
            for field in fields if field in request_binding
        )

    def has_order_id(row: dict[str, Any], field: str = "orderId") -> bool:
        try:
            _normalize_order_id(row.get(field))
        except ValueError:
            return False
        return True

    rejected = False
    for row in rows:
        if action == "close_positions" and (not has_order_id(row, "positionId") or not matches(row, "positionId")):
            raise invalid
        cancel = action in _CANCEL_ACTIONS
        if action in {"cancel_order", "conditional_cancel"}:
            if "orderId" in request_binding:
                same_identity = has_order_id(row) and matches(row, "orderId")
            else:
                same_identity = _batch_response_identifier(
                    row, identity_kind="spot_client_order_id",
                ) == request_binding.get("origClientOrderId")
            if not same_identity:
                raise invalid
        if not matches(row, "symbol"):
            raise invalid

        if cancel and market == "futures":
            row_rejected = _futures_cancel_row_rejected(row)
            if row_rejected is None or action == "cancel_scope" and not has_order_id(row):
                raise invalid
            rejected = rejected or row_rejected
            continue

        codes = [str(row[field]).strip() for field in ("errorCode", "code") if row.get(field) is not None]
        failure_codes = {
            code for code in codes if code and code not in SUCCESS_CODES
            and not (code == "200" and endpoint in FUTURES_HTTP_200_SUCCESS_PATHS)
        }
        failure_message = next(
            (str(row[field]).strip() for field in ("errorMessage", "errorMsg") if row.get(field)), "",
        )
        status = str(row.get("status") or "").upper()
        reported_success = row.get("success")
        if reported_success is not None and type(reported_success) is not bool:
            raise invalid
        if cancel and market == "spot":
            positive = status in {"CANCELED", "CANCELLED", "CANCELING", "PENDING_CANCEL"}
            negative = status in {"FAILED", "EXPIRED"} and bool(failure_codes or failure_message)
            accepted_codes = {"SUCCESS_ORDER_CANCELED", "SUCCESS_ORDER_CANCELING"}
            if action == "cancel_scope":
                if not has_order_id(row):
                    raise invalid
                # The scope endpoint can return the upstream cancellation enum verbatim.
                positive = positive or status in accepted_codes
                negative = negative or status in {"FAILED_ORDER_NOT_FOUND", "FAILED_ORDER_FILLED"}
            elif action == "batch_cancel" and status == "FAILED" and failure_message.upper() in accepted_codes:
                # Batch cancellation can wrap the same enum in its per-item errorMsg.
                positive, negative = True, False
                failure_message = ""
            if not positive and not negative:
                raise invalid
        else:
            positive = reported_success is True
            negative = reported_success is False or bool(failure_codes or failure_message)
        if negative:
            if positive or any(code.upper() in _CANCEL_UNKNOWN_CODES for code in (*failure_codes, failure_message)):
                raise invalid
            rejected = True
            continue
        if failure_codes or failure_message or reported_success is False:
            raise invalid

        if action in {"order", "batch_order", "conditional_order"} or endpoint == FUTURES_PLACE_TP_SL_PATH:
            client_id = request_binding.get("newClientOrderId") or request_binding.get("clientAlgoId")
            if (
                not has_order_id(row)
                or (market == "futures" and not positive)
                or (client_id is not None and row.get("clientOrderId") not in (None, "", client_id))
            ):
                raise invalid
        elif cancel:
            if not positive or action == "cancel_scope" and not has_order_id(row):
                raise invalid
        elif action == "close_positions":
            if not positive or not has_order_id(row, "successOrderId"):
                raise invalid
        elif action == "update_leverage":
            if not _leverage_response_matches_request(
                request_body=request_binding, response_payload=row, explicit_atomic=True,
            ):
                raise invalid
        elif endpoint == FUTURES_MODIFY_TP_SL_PATH:
            if not positive or not matches(row, "orderId"):
                raise invalid
        elif not (
            matches(row, "marginType", "separatedType", "positionId", "isolatedPositionId", "autoAppendMargin")
            and (positive or _has_success_code(payload, endpoint=endpoint)
                 or (type(payload.get("code")) is int and payload["code"] == 0))
        ):
            raise invalid
    return rejected


def _normalized_item_result(
    item: dict[str, Any],
    *,
    success: bool,
    order_id_field: str = "orderId",
    client_id_field: str = "clientOrderId",
    allow_client_id_only_success: bool = False,
) -> dict[str, Any]:
    if success:
        order_id = _optional_str(item.get(order_id_field))
        client_id = _optional_str(item.get(client_id_field) or item.get("origClientOrderId"))
        if not order_id and not (allow_client_id_only_success and client_id):
            raise WeexRestBusinessError(code="invalid_response", message="WEEX mutation success item lacked an order ID.", payload=item)
        result: dict[str, Any] = {"ok": True}
        if order_id:
            result["order_id"] = order_id
        if client_id:
            result["client_order_id"] = client_id
        position_id = _optional_str(item.get("positionId"))
        if position_id:
            result["position_id"] = position_id
        return result
    error_code = _optional_str(item.get("errorCode") or item.get("code"))
    error_message = _optional_str(item.get("errorMessage") or item.get("errorMsg") or item.get("msg"))
    if not error_code and not error_message:
        raise WeexRestBusinessError(code="invalid_response", message="WEEX mutation failure item lacked error evidence.", payload=item)
    result = {
        "ok": False,
        "error": {
            "code": error_code or "upstream_rejected",
            "message": error_message or "WEEX rejected the mutation item.",
        },
    }
    client_id = _optional_str(item.get(client_id_field) or item.get("origClientOrderId"))
    if client_id:
        result["client_order_id"] = client_id
    order_id = _optional_str(item.get(order_id_field))
    if order_id:
        result["order_id"] = order_id
    position_id = _optional_str(item.get("positionId"))
    if position_id:
        result["position_id"] = position_id
    return result


def _normalized_batch_order_item(item: dict[str, Any], *, market: str) -> dict[str, Any] | None:
    raw_id = item.get("orderId")
    if raw_id is not None and (isinstance(raw_id, bool) or not isinstance(raw_id, (str, int))):
        return None
    order_id = _optional_str(raw_id)
    if order_id is not None and re.fullmatch(r"0|[1-9][0-9]*", order_id) is None:
        return None
    codes = set()
    for field in ("errorCode", "code"):
        value = item.get(field)
        if value in (None, ""):
            continue
        if isinstance(value, bool) or not isinstance(value, (str, int)):
            return None
        if (code := str(value).strip()):
            codes.add(code)
    if len(codes) > 1:
        return None
    for field in ("errorMessage", "errorMsg", "msg"):
        value = item.get(field)
        if value is not None and not isinstance(value, str):
            return None
    explicit_error = bool(codes - SUCCESS_CODES) or any(
        isinstance(value := item.get(field), str) and bool(value.strip())
        for field in ("errorMessage", "errorMsg")
    )
    reported_success = item.get("success")
    if "success" in item and type(reported_success) is not bool:
        return None
    if order_id and not explicit_error and (reported_success is True or market == "spot" and "success" not in item):
        return _normalized_item_result(item, success=True)
    if not order_id and not codes & SUCCESS_CODES and reported_success is not True:
        if market == "futures" and reported_success is not False:
            return None
        message = item.get("msg")
        if explicit_error or (reported_success is False and isinstance(message, str) and message.strip()):
            return _normalized_item_result(item, success=False)
    return None


def _aggregate_items(*, action: str, endpoint: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    succeeded = sum(item.get("ok") is True for item in items)
    failed = sum(item.get("ok") is False for item in items)
    unknown = len(items) - succeeded - failed
    return {
        "action": action,
        "endpoint": endpoint,
        "all_succeeded": succeeded == len(items),
        "succeeded_count": succeeded,
        "failed_count": failed,
        **({"unknown_count": unknown} if unknown else {}),
        "items": items,
        "status": "accepted" if succeeded == len(items) else "partially_accepted",
        "success": True,
    }


def _normalize_mutation_result(
    *,
    action: str,
    market: str,
    endpoint: str,
    request_binding: dict[str, Any],
    payload: Any,
    allow_empty_dynamic_scope: bool = False,
) -> dict[str, Any]:
    if action in {"batch_order", "batch_cancel"}:
        container = "orderList" if market == "spot" else None
        raw_items = _extract_result_items(payload, container=container)
        identity_kind, requested_identifiers = _batch_request_identifiers(
            action=action,
            market=market,
            request_binding=request_binding,
        )
        if (
            (action != "batch_order" and len(raw_items) != len(requested_identifiers))
            or not raw_items
            or len(set(requested_identifiers)) != len(requested_identifiers)
        ):
            raise WeexRestBusinessError(code="invalid_response", message="WEEX batch response count did not match the request.", payload=payload)
        requested_set = set(requested_identifiers)
        response_by_identifier: dict[str, dict[str, Any]] = {}
        for item in raw_items:
            returned_identifier = _batch_response_identifier(item, identity_kind=identity_kind)
            if action == "batch_order":
                identity_values = [item.get(field) for field in ("clientOrderId", "origClientOrderId")]
                if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in identity_values):
                    raise WeexRestBusinessError(
                        code="invalid_response", message="WEEX batch order response contained an invalid identity.",
                        payload=payload,
                    )
                original_id = _optional_str(item.get("origClientOrderId"))
                if original_id is not None and original_id != returned_identifier:
                    raise WeexRestBusinessError(
                        code="invalid_response", message="WEEX batch order response contained conflicting identities.",
                        payload=payload,
                    )
            if (
                returned_identifier is None
                or returned_identifier not in requested_set
                or returned_identifier in response_by_identifier
            ):
                raise WeexRestBusinessError(
                    code="invalid_response",
                    message="WEEX batch response identities did not uniquely match the request.",
                    payload=payload,
                )
            response_by_identifier[returned_identifier] = item
        if action != "batch_order" and set(response_by_identifier) != requested_set:
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX batch response identities did not cover the request.",
                payload=payload,
            )
        normalized: list[dict[str, Any]] = []
        for requested_identifier in requested_identifiers:
            item = response_by_identifier.get(requested_identifier, {})
            if action == "batch_order":
                if market == "spot" and item.get("symbol") not in (None, "", request_binding.get("symbol")):
                    projected = None
                else:
                    projected = _normalized_batch_order_item(item, market=market)
                if projected is None:
                    normalized.append({"client_order_id": requested_identifier, "status": "unknown"})
                    continue
                item_result = projected
            else:
                success = item.get("success") is True if market == "futures" else (
                    str(item.get("status") or "").upper() in {"CANCELED", "CANCELLED"}
                    and any(
                        item.get(field) not in (None, "")
                        for field in ("orderId", "origClientOrderId", "clientOrderId")
                    )
                )
                if market == "futures" and item.get("success") not in {True, False}:
                    raise WeexRestBusinessError(code="invalid_response", message="WEEX batch item lacked a success boolean.", payload=payload)
                item_result = _normalized_item_result(
                    item, success=success, allow_client_id_only_success=market == "spot",
                )
            item_result[
                "requested_order_id" if identity_kind == "order_id" else "client_order_id"
            ] = requested_identifier
            if market == "spot":
                if action == "batch_order":
                    symbol = item.get("symbol")
                    if isinstance(symbol, str) and symbol and symbol == request_binding.get("symbol"):
                        item_result["symbol"] = symbol
                    transact_time = _spot_transact_time(item)
                    if transact_time is not None:
                        item_result["transact_time"] = transact_time
                elif success:
                    item_result["final_order_status"] = str(item["status"]).upper()
            normalized.append(item_result)
        if not any("ok" in item for item in normalized):
            raise WeexRestBusinessError(
                code="invalid_response", message="WEEX batch order results could not be verified.", payload=payload,
            )
        return _aggregate_items(action=action, endpoint=endpoint, items=normalized)

    if action == "cancel_scope":
        raw_items = _extract_result_items(payload)
        if not raw_items and allow_empty_dynamic_scope:
            return _aggregate_items(
                action=action,
                endpoint=endpoint,
                items=[],
            )
        normalized = []
        for item in raw_items:
            success = item.get("success") is True if market == "futures" else (
                str(item.get("status") or "").upper() in {"CANCELED", "CANCELLED"} and item.get("orderId") not in (None, "")
            )
            if market == "futures" and item.get("success") not in {True, False}:
                raise WeexRestBusinessError(code="invalid_response", message="WEEX scope-cancel item lacked a success boolean.", payload=payload)
            item_result = _normalized_item_result(item, success=success)
            if market == "spot" and success:
                item_result["final_order_status"] = str(item["status"]).upper()
            normalized.append(item_result)
        return _aggregate_items(action=action, endpoint=endpoint, items=normalized)

    if action in {"conditional_order", "conditional_cancel"}:
        item = _extract_mapping_payload(payload)
        _raise_if_trade_rejected(payload, item)
        if item.get("success") is not True:
            raise WeexRestBusinessError(code="invalid_response", message="WEEX conditional mutation lacked success evidence.", payload=payload)
        if action == "conditional_cancel" and str(item.get("orderId") or "") != str(request_binding.get("orderId") or ""):
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX conditional cancellation response did not match the requested order.",
                payload=payload,
            )
        item_result = _normalized_item_result(item, success=True)
        return {"action": action, "endpoint": endpoint, **item_result, "status": "accepted", "success": True}

    if action == "tp_sl":
        if endpoint == FUTURES_PLACE_TP_SL_PATH:
            raw_items = _extract_result_items(payload)
            if len(raw_items) != 1:
                raise WeexRestBusinessError(
                    code="invalid_response",
                    message="WEEX TP/SL placement must return exactly one result.",
                    payload=payload,
                )
            normalized = []
            for item in raw_items:
                if item.get("success") not in {True, False}:
                    raise WeexRestBusinessError(code="invalid_response", message="WEEX TP/SL item lacked a success boolean.", payload=payload)
                normalized.append(_normalized_item_result(item, success=item["success"] is True))
            return _aggregate_items(action=action, endpoint=endpoint, items=normalized)
        item = _extract_mapping_payload(payload)
        if item.get("success") is not True:
            raise WeexRestBusinessError(code="invalid_response", message="WEEX TP/SL modification lacked success evidence.", payload=payload)
        return {"action": action, "endpoint": endpoint, "status": "accepted", "success": True}

    if action == "close_positions":
        raw_items = _extract_result_items(payload)
        if not raw_items and allow_empty_dynamic_scope:
            return _aggregate_items(
                action=action,
                endpoint=endpoint,
                items=[],
            )
        if not raw_items:
            raise WeexRestBusinessError(code="invalid_response", message="WEEX closePositions returned no result.", payload=payload)
        requested_position_id = _optional_str(request_binding.get("positionId"))
        if requested_position_id is not None and (
            len(raw_items) != 1 or _optional_str(raw_items[0].get("positionId")) != requested_position_id
        ):
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX closePositions response did not match the requested position.",
                payload=payload,
            )
        normalized = []
        for item in raw_items:
            success = item.get("success") is True
            if item.get("success") not in {True, False}:
                raise WeexRestBusinessError(code="invalid_response", message="WEEX closePositions item lacked success evidence.", payload=payload)
            normalized.append(_normalized_item_result(item, success=success, order_id_field="successOrderId"))
        return _aggregate_items(action=action, endpoint=endpoint, items=normalized)

    if action in {"position_margin", "auto_append_margin"}:
        item = _extract_mapping_payload(payload)
        if not _has_success_code(payload, endpoint=endpoint) and item.get("success") is not True:
            raise WeexRestBusinessError(code="invalid_response", message="WEEX account mutation lacked a known success code.", payload=payload)
        return {"action": action, "endpoint": endpoint, "status": "accepted", "success": True}

    raise ValueError("Unsupported mutation response action.")


def _batch_request_identifiers(
    *,
    action: str,
    market: str,
    request_binding: dict[str, Any],
) -> tuple[str, list[str]]:
    if action == "batch_order":
        field = "orderList" if market == "spot" else "batchOrders"
        request_items = request_binding.get(field)
        if not isinstance(request_items, list) or not all(isinstance(item, dict) for item in request_items):
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX batch-order request binding was invalid.",
                payload=request_binding,
            )
        identifiers = [_optional_str(item.get("newClientOrderId")) for item in request_items]
        if any(identifier in (None, "") for identifier in identifiers):
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX batch-order request lacked client order identifiers.",
                payload=request_binding,
            )
        return "client_order_id", [str(identifier) for identifier in identifiers]

    order_field = "orderIds" if market == "spot" else "orderIdList"
    client_field = "origClientOrderIds" if market == "spot" else "origClientOrderIdList"
    if isinstance(request_binding.get(order_field), list):
        return "order_id", [str(value) for value in request_binding[order_field]]
    if isinstance(request_binding.get(client_field), list):
        identity_kind = "spot_client_order_id" if market == "spot" else "client_order_id"
        return identity_kind, [str(value) for value in request_binding[client_field]]
    raise WeexRestBusinessError(
        code="invalid_response",
        message="WEEX batch-cancel request binding lacked an identifier list.",
        payload=request_binding,
    )


def _batch_response_identifier(item: dict[str, Any], *, identity_kind: str) -> str | None:
    if identity_kind == "order_id":
        return _optional_str(item.get("orderId"))
    if identity_kind == "spot_client_order_id":
        return _optional_str(item.get("origClientOrderId") or item.get("clientOrderId"))
    return _optional_str(item.get("clientOrderId") or item.get("origClientOrderId"))


def _prepare_signed_request(*, base_url: str, method: str, path: str, query: dict[str, str], body: dict[str, Any], api_key: str, api_secret: str, api_passphrase: str, timestamp_ms: str, locale: str) -> dict[str, Any]:
    query_string = urlencode(query)
    body_str = _compact_json(body)
    signature = _sign(api_secret=api_secret, timestamp_ms=timestamp_ms, method=method, path=path, query_string=query_string, body=body_str)
    url = f"{base_url}{path}" + (f"?{query_string}" if query_string else "")
    return {
        "method": method,
        "url": url,
        "headers": {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "locale": locale,
            "User-Agent": "weex-mcp/0.1 trade",
            "ACCESS-KEY": api_key,
            "ACCESS-PASSPHRASE": api_passphrase,
            "ACCESS-TIMESTAMP": timestamp_ms,
            "ACCESS-SIGN": signature,
        },
        "data": body_str.encode("utf-8") if body_str else None,
        "query": query,
        "body": body,
    }


def _sign(*, api_secret: str, timestamp_ms: str, method: str, path: str, query_string: str, body: str) -> str:
    message = f"{timestamp_ms}{method}{path}" + (f"?{query_string}" if query_string else "") + body
    digest = hmac.new(api_secret.encode("utf-8"), message.encode("utf-8"), hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def _default_transport(prepared: dict[str, Any], timeout_seconds: float) -> bytes:
    request = Request(url=prepared["url"], method=prepared["method"], data=prepared["data"], headers=prepared["headers"])
    try:
        with _NO_REDIRECT_OPENER.open(request, timeout=timeout_seconds) as response:
            return response.read()
    except HTTPError as exc:
        if prepared.get("_mutation_action"):
            raise
        error_body = exc.read()
        payload: Any | None = None
        if error_body:
            try:
                payload = json.loads(error_body.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                payload = None
        if payload is not None:
            try:
                raise_for_weex_business_error(payload)
            except WeexRestBusinessError as business_error:
                raise business_error from exc
        raise WeexRestBusinessError(
            code=f"http_{exc.code}",
            message="WEEX Trade API returned a non-success HTTP status.",
            payload=payload,
        ) from exc


def _is_confirmed_batch_order_rejection(payload: Any) -> bool:
    if not isinstance(payload, dict) or payload.get("success", False) is not False:
        return False
    code = payload.get("code")
    if type(code) not in (int, str):
        return False
    code = str(code).strip()
    # The V3 error envelope uses negative business codes. Unknown and system
    # errors do not establish that the write was rejected.
    if re.fullmatch(r"-[1-9][0-9]{3,9}", code) is None or code in {"-1000", "-1054"}:
        return False
    if any(payload.get(key) is not None and not isinstance(payload[key], str) for key in ("msg", "message")):
        return False
    # A body carrying order evidence cannot be used as a whole-request denial.
    return all(payload.get(key) is None for key in (
        "orderList", "orderId", "clientOrderId", "origClientOrderId",
        "data", "result", "response", "payload", "body",
    ))


def _mutation_http_error(
    exc: HTTPError, *, action: str, details: dict[str, Any] | None, verify_prewrite_denial: bool = False,
) -> tuple[TradeMutationError, Any]:
    error_body = exc.read()
    upstream_code = f"http_{exc.code}"
    explicit_rejection = False
    duplicate_field = False
    payload: Any = None

    def decode_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal duplicate_field
        result = dict(pairs)
        duplicate_field |= len(result) != len(pairs)
        return result

    if error_body:
        try:
            payload = json.loads(error_body.decode("utf-8"), object_pairs_hook=decode_object)
        except (UnicodeDecodeError, json.JSONDecodeError):
            payload = None
        if payload is not None:
            try:
                raise_for_weex_business_error(payload)
            except WeexRestBusinessError as business_error:
                upstream_code = business_error.safe_details()["upstream_code"]
                explicit_rejection = action != "batch_order" or _is_confirmed_batch_order_rejection(payload)
    conservative_unknown_statuses = {408, 409, 425, 429}
    outcome_class = (
        "definitive_rejection"
        if explicit_rejection and 400 <= exc.code < 500 and exc.code not in conservative_unknown_statuses
        else "unknown"
    )
    safe_details = _merge_safe_details(details, upstream_code=upstream_code, http_status=exc.code)
    if (
        outcome_class == "definitive_rejection"
        and verify_prewrite_denial
        and not duplicate_field
        and isinstance(payload, dict)
        and (payload.keys() == {"code", "msg"} or payload.keys() == {"code", "msg", "data"})
        and payload.get("data") is None
        and type(denial_code := payload["code"]) is int
        and _PREWRITE_DENIAL_HTTP_STATUS.get(denial_code) == exc.code
        and isinstance(payload["msg"], str)
        and payload["msg"].strip()
    ):
        return _ProvenPrewriteRejection(upstream_code=str(denial_code), details=safe_details), payload
    message = (
        "WEEX explicitly rejected the mutation."
        if outcome_class == "definitive_rejection"
        else "WEEX mutation HTTP result is unknown."
    )
    return TradeMutationError(
        code="upstream_error",
        message=message,
        outcome_class=outcome_class,
        write_attempted=True,
        details=safe_details,
    ), None if duplicate_field else payload


def _mutation_unknown_error(
    *,
    message: str,
    details: dict[str, Any] | None = None,
) -> TradeMutationError:
    return TradeMutationError(
        code="upstream_error",
        message=message,
        outcome_class="unknown",
        write_attempted=True,
        details=dict(details or {}),
    )


def _merge_safe_details(
    details: dict[str, Any] | None,
    **extra: Any,
) -> dict[str, Any]:
    merged = dict(details or {})
    merged.update({key: value for key, value in extra.items() if value not in (None, "")})
    return merged


def _compact_json(value: dict[str, Any]) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False) if value else ""


def _extract_mapping_payload(payload: Any) -> dict[str, Any]:
    if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
        return dict(payload["data"])
    if isinstance(payload, dict):
        return dict(payload)
    raise WeexRestBusinessError(code="invalid_response", message="WEEX response must be an object.", payload=payload)


def _extract_symbol_leverages(payload: Any, *, symbol: str) -> dict[str, str]:
    data = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
    items = data if isinstance(data, list) else [data]
    config = next(
        (
            item
            for item in items
            if isinstance(item, dict)
            and str(item.get("symbol") or "").upper() == symbol.upper()
        ),
        None,
    )
    if config is None:
        raise WeexRestBusinessError(
            code="invalid_response",
            message="WEEX symbol configuration did not contain the requested symbol.",
            payload=payload,
        )
    result: dict[str, str] = {}
    for field in ("crossLeverage", "isolatedLongLeverage", "isolatedShortLeverage"):
        raw_value = config.get(field)
        normalized = str(raw_value or "").strip()
        try:
            value = Decimal(normalized)
        except (InvalidOperation, ValueError):
            value = Decimal("NaN")
        if not value.is_finite() or value <= 0:
            raise WeexRestBusinessError(
                code="invalid_response",
                message="WEEX symbol configuration contained invalid leverage values.",
                payload=payload,
            )
        result[field] = normalized
    return result


def _raise_if_trade_rejected(outer: Any, inner: dict[str, Any]) -> None:
    for candidate in (outer, inner):
        if isinstance(candidate, dict) and candidate.get("success") is False:
            code = str(candidate.get("errorCode") or candidate.get("code") or "trade_rejected")
            message = str(candidate.get("errorMessage") or candidate.get("msg") or "WEEX rejected the trade request.")
            raise WeexRestBusinessError(code=code, message=message, payload=outer)


def _has_success_code(payload: Any, *, endpoint: str | None = None) -> bool:
    if not isinstance(payload, dict):
        return False
    code = str(payload.get("code") or "")
    return code in SUCCESS_CODES or (endpoint in FUTURES_HTTP_200_SUCCESS_PATHS and code == "200")


def _leverage_response_matches_request(
    *,
    request_body: dict[str, Any],
    response_payload: dict[str, Any],
    explicit_atomic: bool,
) -> bool:
    symbol = request_body.get("symbol")
    margin_type = request_body.get("marginType")
    if symbol in (None, ""):
        return False
    if str(response_payload.get("symbol") or "").upper() != str(symbol).upper():
        return False
    if margin_type not in (None, "") and str(response_payload.get("marginType") or "").upper() != str(margin_type).upper():
        return False
    leverage_fields = ("crossLeverage", "isolatedLongLeverage", "isolatedShortLeverage")
    expected = [(field, request_body.get(field)) for field in leverage_fields if request_body.get(field) not in (None, "")]
    if explicit_atomic:
        return bool(expected) and all(str(response_payload.get(field)) == str(value) for field, value in expected)
    if margin_type in (None, ""):
        return False
    if str(margin_type).upper() == "CROSSED":
        return str(response_payload.get("crossLeverage")) == str(request_body.get("crossLeverage"))
    return bool(expected) and all(str(response_payload.get(field)) == str(value) for field, value in expected)


def _optional_str(value: Any) -> str | None:
    return None if value is None else str(value)
