from __future__ import annotations

from typing import Any

from .adapters.broker_oauth import BrokerOAuthAdapter, WeexBrokerOAuthAdapter
from .service import McpService, build_default_service
from .settings import Settings
from .tool_registry import ToolDefinition, ToolRegistry
from .tools.broker_oauth import BrokerOAuthWorkflow

__all__ = ["build_broker_oauth_service"]


def build_broker_oauth_service(
    *,
    settings: Settings,
    adapter: BrokerOAuthAdapter | None = None,
) -> McpService:
    """Build the stateless OAuth-only service for an explicit Broker Host."""
    workflow = BrokerOAuthWorkflow(
        adapter=adapter if adapter is not None else WeexBrokerOAuthAdapter(
            timeout_seconds=settings.account_timeout_seconds,
        ),
    )
    return build_default_service(
        settings=settings,
        trade_enabled=False,
        runtime_profile="broker_server",
        registry=_broker_oauth_registry(),
        broker_workflow=workflow,
    )


def _broker_oauth_registry() -> ToolRegistry:
    text = {"type": "string", "minLength": 1}
    pkce = {"type": "string", "minLength": 43, "maxLength": 128, "pattern": r"^[A-Za-z0-9._~-]+$"}
    security_fields = {
        "state": {**pkce, "minLength": 22},
        "code_verifier": pkce,
        "code_challenge": pkce,
    }
    client = {"client_id": text, "redirect_uri": text}
    credential = _broker_object({
        "type": {"const": "plaintext"},
        "api_key": text,
        "api_secret": text,
        "api_passphrase": text,
    })
    annotations = {
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    }
    return ToolRegistry([
        ToolDefinition(
            name="broker_oauth_generate_authorization_url",
            title="Generate Broker OAuth authorization URL",
            module="broker",
            permission="NONE",
            description="Generate a Broker OAuth authorization URL and PKCE group for this client.",
            input_schema=_broker_object(
                {**client, "oauth_security": _broker_object(security_fields)},
                required=list(client),
            ),
            output_schema=_broker_output({
                **client,
                "authorization_url": text,
                "oauth_security": _broker_object({**security_fields, "code_challenge_method": {"const": "S256"}}),
            }),
            annotations=annotations,
        ),
        ToolDefinition(
            name="broker_oauth_exchange_code_for_api_key",
            title="Exchange Broker OAuth code for API key",
            module="broker",
            permission="CREATE_API_KEY",
            description="Exchange a callback code verified by the Broker Host for API credentials.",
            input_schema=_broker_object({
                "client_id": text,
                "client_secret": text,
                "redirect_uri": text,
                "code": text,
                "code_verifier": pkce,
            }),
            output_schema=_broker_output({"credential": credential}),
            annotations={**annotations, "readOnlyHint": False, "destructiveHint": True},
        ),
    ])


def _broker_object(fields: dict[str, Any], *, required: list[str] | None = None) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields) if required is None else required,
        "additionalProperties": False,
    }


def _broker_output(fields: dict[str, Any]) -> dict[str, Any]:
    return {
        **_broker_object({
            "ok": {"type": "boolean"},
            "data": _broker_object(fields),
            "error": {"type": "object"},
        }, required=["ok"]),
        "oneOf": [
            {"properties": {"ok": {"const": True}}, "required": ["data"], "not": {"required": ["error"]}},
            {"properties": {"ok": {"const": False}}, "required": ["error"], "not": {"required": ["data"]}},
        ],
    }
