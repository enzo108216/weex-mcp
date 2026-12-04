from __future__ import annotations

from typing import Any

from ..adapters.broker_oauth import BrokerOAuthAdapter, BrokerOAuthError
from ..response import error_response

_START_FIELDS = ("client_id", "redirect_uri")
_EXCHANGE_FIELDS = ("client_id", "client_secret", "redirect_uri", "code", "code_verifier")
_SECURITY_FIELDS = ("state", "code_verifier", "code_challenge")
_CREDENTIAL_FIELDS = ("api_key", "api_secret", "api_passphrase")

_EXCHANGE_ERRORS = {
    "token_exchange_failed": "WEEX Broker token exchange failed.",
    "api_key_creation_failed": "WEEX Broker API key creation was rejected.",
    "api_key_already_bound": "The WEEX user already has an API key bound to this Broker client.",
    "api_key_creation_result_unknown": "WEEX Broker API key creation could not be verified. Do not retry automatically.",
}


def _text_fields(value: Any, fields: tuple[str, ...]) -> dict[str, str] | None:
    if not isinstance(value, dict):
        return None
    result: dict[str, str] = {}
    for name in fields:
        item = value.get(name)
        if not isinstance(item, str) or not item.strip():
            return None
        result[name] = item
    return result


class BrokerOAuthWorkflow:
    """Stateless Broker adapter dispatch; the Host owns validation and storage."""

    def __init__(self, *, adapter: BrokerOAuthAdapter) -> None:
        self._adapter = adapter

    def start(self, arguments: dict[str, Any]) -> dict[str, Any]:
        parameters = _text_fields(arguments, _START_FIELDS)
        if parameters is None or set(arguments) - {*_START_FIELDS, "oauth_security"}:
            return error_response("invalid_arguments", "The Broker OAuth authorization request is invalid.")
        security = None
        if "oauth_security" in arguments:
            provided = arguments["oauth_security"]
            security = _text_fields(provided, _SECURITY_FIELDS)
            if security is None or set(provided) != set(_SECURITY_FIELDS):
                return error_response("invalid_arguments", "The Broker OAuth security group is invalid.")

        try:
            prepared = self._adapter.generate_authorization_url(
                client_id=parameters["client_id"],
                redirect_uri=parameters["redirect_uri"],
                oauth_security=security,
            )
        except ValueError:
            return error_response("invalid_arguments", "The Broker OAuth authorization request is invalid.")
        except Exception:
            return error_response("broker_oauth_start_failed", "The Broker OAuth flow could not be started.")

        data = _text_fields(prepared, ("authorization_url", *_START_FIELDS))
        prepared_security = _text_fields(
            prepared.get("oauth_security"), (*_SECURITY_FIELDS, "code_challenge_method"),
        ) if isinstance(prepared, dict) else None
        if data is None or prepared_security is None or prepared_security["code_challenge_method"] != "S256":
            return error_response("broker_oauth_start_failed", "The Broker OAuth flow could not be started.")
        return {"ok": True, "data": {**data, "oauth_security": prepared_security}}

    def exchange(self, arguments: dict[str, Any]) -> dict[str, Any]:
        parameters = _text_fields(arguments, _EXCHANGE_FIELDS)
        if parameters is None or set(arguments) != set(_EXCHANGE_FIELDS):
            return error_response("invalid_arguments", "The Broker OAuth exchange request is invalid.")

        try:
            credentials = self._adapter.exchange_code_for_api_key(**parameters)
            credential = _text_fields(credentials, _CREDENTIAL_FIELDS)
            if credential is None:
                raise ValueError("Broker OAuth credentials are incomplete.")
        except BrokerOAuthError as exc:
            code = exc.code if exc.code in _EXCHANGE_ERRORS else "api_key_creation_result_unknown"
            return error_response(code, _EXCHANGE_ERRORS[code])
        except Exception:
            return error_response("api_key_creation_result_unknown", _EXCHANGE_ERRORS["api_key_creation_result_unknown"])

        return {"ok": True, "data": {"credential": {"type": "plaintext", **credential}}}
