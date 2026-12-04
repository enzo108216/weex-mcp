from __future__ import annotations

from weex_mcp.invocation_context import (
    AccountBinding,
    AuthenticatedInvocationContext,
    CorrelationContext,
    CredentialBinding,
    VerifiedPrincipal,
)

_HOST_CAPABILITIES = frozenset(
    {
        *{
            f"account.{market}.{action}"
            for market in ("spot", "futures")
            for action in (
                "get_balance",
                "get_position",
                "get_positions",
                "get_orders",
                "get_trades",
                "get_bills",
                "get_config",
                "get_commission_rate",
                "get_symbol_config",
                "get_conditional_orders",
                "get_transfer_records",
            )
        },
        "partner.read.get_affiliate_commission",
        "partner.read.get_affiliate_uids",
        "partner.read.get_channel_user_trade_and_asset",
        "partner.read.get_referral_assets",
        "partner.read.get_referral_deal_data",
        "partner.read.query_sub_channel_transactions",
        "partner.read.verify_referrals",
        *{
            f"trade.{market}.{action}"
            for market in ("spot", "futures")
            for action in (
                "place_order",
                "cancel_order",
                "update_leverage",
                "set_margin_mode",
                "place_batch_orders",
                "cancel_batch_orders",
                "cancel_open_orders",
                "place_conditional_order",
                "cancel_conditional_order",
                "place_tp_sl",
                "modify_tp_sl",
                "close_positions",
                "adjust_position_margin",
                "set_auto_append_margin",
            )
        },
    }
)


def authenticated_context(
    *,
    tenant_id: str = "tenant_a",
    user_id: str = "user_a",
    session_id: str = "session_a",
    request_id: str = "request_a",
    binding_id: str = "credref_a",
    credential_fingerprint: str = "fp_credential",
    allowed_markets: frozenset[str] = frozenset({"spot", "futures"}),
    host_policy_capabilities: frozenset[str] = _HOST_CAPABILITIES,
    upstream_permission_evidence: dict[str, str] | None = None,
    valid_until: int | None = 4_000_000_000_000,
    execution_grant=None,
) -> AuthenticatedInvocationContext:
    return AuthenticatedInvocationContext(
        principal=VerifiedPrincipal(
            principal_id=user_id,
            tenant_id=tenant_id,
            authn_method="test_host",
            authenticated_at=1_800_000_000_000,
            trust_level="local_process",
        ),
        account_binding=AccountBinding(
            account_binding_id="account_a",
            profile_id=binding_id,
            allowed_markets=allowed_markets,
            route_fingerprint="sha256:" + "a" * 64,
        ),
        credential_binding=CredentialBinding(
            binding_id=binding_id,
            credential_fingerprint=credential_fingerprint,
            host_policy_capabilities=host_policy_capabilities,
            upstream_permission_evidence=upstream_permission_evidence
            or {
                "accountDetails": "verified",
                "spotTrading": "verified",
                "futuresTrading": "verified",
            },
            valid_until=valid_until,
        ),
        execution_grant=execution_grant,
        correlation=CorrelationContext(
            request_id=request_id,
            session_id=session_id,
        ),
    )


def credential_fingerprint(
    *,
    key_id: str,
    api_key: str,
    api_secret: str,
    api_passphrase: str,
) -> str:
    from weex_mcp.secret_provider import _credential_version_fingerprint

    return _credential_version_fingerprint(
        key_id=key_id,
        api_key=api_key,
        api_secret=api_secret,
        api_passphrase=api_passphrase,
    )
