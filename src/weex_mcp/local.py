from __future__ import annotations

from .adapters.account import AccountAdapter
from .adapters.market import MarketPriceAdapter
from .adapters.partner import PartnerAdapter
from .adapters.trade_guard import TradeGuardAdapter
from .audit import AuditSink
from .execution_authorization import GrantConsumer
from .request_description import RequestDescriptionError, describe_request
from .secret_provider import SecretProvider
from .service import McpService, build_default_service
from .settings import Settings
from .tool_registry import build_default_registry


def build_embedded_service(
    *,
    settings: Settings,
    secret_provider: SecretProvider,
    market_adapter: MarketPriceAdapter | None = None,
    account_adapter: AccountAdapter | None = None,
    partner_adapter: PartnerAdapter | None = None,
    trade_adapter: TradeGuardAdapter | None = None,
    grant_consumer: GrantConsumer | None = None,
    audit_sink: AuditSink | None = None,
) -> McpService:
    """Build the private tool catalog for a trusted Python host."""
    return _build_host_service(
        runtime_profile="embedded",
        settings=settings,
        secret_provider=secret_provider,
        market_adapter=market_adapter,
        account_adapter=account_adapter,
        partner_adapter=partner_adapter,
        trade_adapter=trade_adapter,
        grant_consumer=grant_consumer,
        audit_sink=audit_sink,
    )


def build_local_user_service(
    *,
    settings: Settings,
    secret_provider: SecretProvider,
    market_adapter: MarketPriceAdapter | None = None,
    account_adapter: AccountAdapter | None = None,
    partner_adapter: PartnerAdapter | None = None,
    trade_adapter: TradeGuardAdapter | None = None,
    grant_consumer: GrantConsumer | None = None,
    audit_sink: AuditSink | None = None,
) -> McpService:
    """Build the embedded service with the existing Local User contract."""
    return _build_host_service(
        runtime_profile="local_user",
        settings=settings,
        secret_provider=secret_provider,
        market_adapter=market_adapter,
        account_adapter=account_adapter,
        partner_adapter=partner_adapter,
        trade_adapter=trade_adapter,
        grant_consumer=grant_consumer,
        audit_sink=audit_sink,
    )


def _build_host_service(
    *,
    runtime_profile: str,
    settings: Settings,
    secret_provider: SecretProvider,
    market_adapter: MarketPriceAdapter | None,
    account_adapter: AccountAdapter | None,
    partner_adapter: PartnerAdapter | None,
    trade_adapter: TradeGuardAdapter | None,
    grant_consumer: GrantConsumer | None,
    audit_sink: AuditSink | None,
) -> McpService:

    registry = build_default_registry(
        enabled_modules={"market", "account", "partner", "trade"},
        allow_dual_order_ids=runtime_profile == "embedded",
    )
    return build_default_service(
        settings=settings,
        runtime_profile=runtime_profile,
        registry=registry,
        market_adapter=market_adapter,
        account_adapter=account_adapter,
        partner_adapter=partner_adapter,
        secret_provider=secret_provider,
        trade_adapter=trade_adapter,
        grant_consumer=grant_consumer,
        audit_sink=audit_sink,
    )


__all__ = [
    "RequestDescriptionError",
    "build_embedded_service",
    "build_local_user_service",
    "describe_request",
]
