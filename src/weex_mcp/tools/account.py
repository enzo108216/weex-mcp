from __future__ import annotations

from typing import Any

from ..adapters.account import AccountAdapter
from ..adapters.rest_errors import WeexRestBusinessError
from ..invocation_context import AuthenticatedInvocationContext
from ..response import error_response, ok_response
from ..secret_provider import SecretProviderError


def get_balance(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode"),
        call=lambda: adapter.get_balance(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            context=context,
        ),
    )


def get_funding_balances(
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    *,
    adapter: AccountAdapter,
) -> dict[str, Any]:
    read_funding = getattr(adapter, "get_funding_balances", None)
    if not callable(read_funding):
        return error_response("capability_unavailable", "The configured Account adapter does not provide Funding balances.")
    return _call_account_adapter(
        arguments,
        context,
        required_fields=(),
        call=lambda: read_funding(coin=arguments.get("coin"), context=context),
    )


def get_positions(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode"),
        call=lambda: adapter.get_positions(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            context=context,
            symbol=arguments.get("symbol"),
        ),
    )


def get_position(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode", "symbol"),
        call=lambda: adapter.get_position(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            symbol=str(arguments["symbol"]),
            context=context,
        ),
    )


def get_orders(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode", "status"),
        call=lambda: adapter.get_orders(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            context=context,
            status=str(arguments["status"]),
            symbol=arguments.get("symbol"),
            order_id=arguments.get("order_id"),
            client_order_id=arguments.get("client_order_id"),
            start_time=arguments.get("start_time"),
            end_time=arguments.get("end_time"),
            limit=arguments.get("limit"),
            page=arguments.get("page"),
        ),
    )


def get_trades(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode"),
        call=lambda: adapter.get_trades(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            context=context,
            symbol=arguments.get("symbol"),
            order_id=arguments.get("order_id"),
            start_time=arguments.get("start_time"),
            end_time=arguments.get("end_time"),
            limit=arguments.get("limit"),
        ),
    )


def get_bills(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode"),
        call=lambda: adapter.get_bills(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            context=context,
            bill_type=arguments.get("bill_type"),
            coin_id=arguments.get("coin_id"),
            asset=arguments.get("asset"),
            biz_type=arguments.get("biz_type"),
            income_type=arguments.get("income_type"),
            symbol=arguments.get("symbol"),
            start_time=arguments.get("start_time"),
            end_time=arguments.get("end_time"),
            after=arguments.get("after"),
            before=arguments.get("before"),
            month=arguments.get("month"),
            limit=arguments.get("limit"),
            page=arguments.get("page"),
            next_key_id=arguments.get("next_key_id"),
            next_key_time=arguments.get("next_key_time"),
        ),
    )


def get_config(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode"),
        call=lambda: adapter.get_config(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            context=context,
        ),
    )


def get_commission_rate(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode", "symbol"),
        call=lambda: adapter.get_commission_rate(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            symbol=str(arguments["symbol"]),
            context=context,
        ),
    )


def get_symbol_config(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode"),
        call=lambda: adapter.get_symbol_config(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            symbol=arguments.get("symbol"),
            context=context,
        ),
    )


def get_conditional_orders(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode", "status"),
        call=lambda: adapter.get_conditional_orders(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            status=str(arguments["status"]),
            symbol=arguments.get("symbol"),
            start_time=arguments.get("start_time"),
            end_time=arguments.get("end_time"),
            page=arguments.get("page"),
            limit=arguments.get("limit"),
            context=context,
        ),
    )


def get_transfer_records(arguments: dict[str, Any], context: AuthenticatedInvocationContext, *, adapter: AccountAdapter) -> dict[str, Any]:
    return _call_account_adapter(
        arguments,
        context,
        required_fields=("market", "trading_mode"),
        call=lambda: adapter.get_transfer_records(
            market=str(arguments["market"]),
            trading_mode=str(arguments["trading_mode"]),
            coin_id=arguments.get("coin_id"),
            from_type=arguments.get("from_type"),
            after=arguments.get("after"),
            before=arguments.get("before"),
            limit=arguments.get("limit"),
            context=context,
        ),
    )


def _call_account_adapter(
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    *,
    required_fields: tuple[str, ...],
    call: Any,
) -> dict[str, Any]:
    missing = [field for field in required_fields if not arguments.get(field)]
    if missing:
        return error_response("missing_fields", "Account query is missing required fields.", details={"fields": missing})
    try:
        data = call()
    except SecretProviderError as exc:
        return error_response(exc.code, exc.safe_message())
    except ValueError as exc:
        return error_response("invalid_arguments", str(exc))
    except WeexRestBusinessError as exc:
        return error_response("upstream_error", "WEEX account API returned an error.", details=exc.safe_details())
    except Exception as exc:
        return error_response(
            "upstream_error",
            "Account adapter failed before returning a balance result.",
            details={"reason": exc.__class__.__name__},
        )
    return ok_response(data=data)
