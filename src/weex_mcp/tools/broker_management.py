from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass
from typing import Any

from ..adapters.broker_management import WeexBrokerManagementRestAdapter
from ..adapters.rest_errors import WeexRestBusinessError
from ..audit import is_sensitive_key
from ..invocation_context import AuthenticatedInvocationContext
from ..response import error_response, ok_response
from ..secret_provider import SecretProviderError
from ..tool_registry import ToolDefinition

_MODULE = "broker_management"
_PREFIX = f"{_MODULE}_"
_ACCOUNT = "/api/v3/accountCenter"
_TRANSFER = "/api/v3/wallet/transfer"
_STRING = {"type": "string"}
_INTEGER = {"type": "integer"}
_LONG = {"type": "string", "pattern": "^[0-9]{1,19}$"}
_STRINGS = {"type": "array", "items": _STRING}
_FIELDS: dict[str, tuple[str, dict[str, Any]]] = {
    "locale": ("locale", _STRING),
    "vip_code": ("vipCode", _STRING),
    "user_infos": ("userInfos", {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {"email": _STRING, "password": _STRING},
            "required": ["email", "password"],
            "additionalProperties": False,
        },
    }),
    "sub_user_id": ("subUserId", _LONG),
    "action": ("action", _INTEGER),
    "status": ("status", _INTEGER),
    "receive_uid": ("receiveUid", _LONG),
    "coin": ("coin", _STRING),
    "amount": ("amount", _STRING),
    "account_list": ("accountList", _STRINGS),
    "network": ("network", _STRING),
    "client_withdraw_id": ("clientWithdrawId", _STRING),
    "start_time": ("startTime", _LONG),
    "end_time": ("endTime", _LONG),
    "page_no": ("pageNo", _INTEGER),
    "page_size": ("pageSize", _INTEGER),
    "passphrase": ("passphrase", _STRING),
    "api_key": ("apiKey", _STRING),
    "authorities": ("authorities", _STRINGS),
    "ip_white_list": ("ipWhiteList", _STRINGS),
    "remark": ("remark", _STRING),
}


@dataclass(frozen=True)
class _Operation:
    method: str
    path: str
    description: str
    required: tuple[str, ...] = ()
    optional: tuple[str, ...] = ()
    permission: str = "USER_DATA"


_OPERATIONS = {
    "register_user": _Operation(
        "POST", f"{_ACCOUNT}/registerUser", "Register Broker subaccounts.",
        ("user_infos",), ("locale", "vip_code"),
    ),
    "get_user_status": _Operation(
        "GET", f"{_ACCOUNT}/userStatus", "Get a Broker subaccount status.", ("sub_user_id", "action"),
    ),
    "update_user_status": _Operation(
        "POST", f"{_ACCOUNT}/userStatus", "Update a Broker subaccount status.", ("sub_user_id", "action", "status"),
    ),
    "transfer": _Operation(
        "POST", _TRANSFER, "Submit a Broker internal transfer to another UID.",
        ("receive_uid", "coin", "amount", "account_list"), ("network", "client_withdraw_id"), "WITHDRAW",
    ),
    "get_transfer_history": _Operation(
        "GET", f"{_TRANSFER}/history", "Get a page of Broker internal transfers.",
        optional=("coin", "client_withdraw_id", "status", "start_time", "end_time", "page_no", "page_size"),
    ),
    "create_api_key": _Operation(
        "POST", f"{_ACCOUNT}/apiKey", "Create an API key for a Broker subaccount.",
        ("sub_user_id", "passphrase"), ("authorities", "ip_white_list", "remark"),
    ),
    "update_api_key_permissions": _Operation(
        "POST", f"{_ACCOUNT}/apiKey/permissions", "Update a Broker subaccount API key's permissions.",
        ("sub_user_id", "api_key", "authorities"), ("ip_white_list", "remark"),
    ),
    "delete_api_key": _Operation(
        "DELETE", f"{_ACCOUNT}/apiKey", "Delete a specific Broker subaccount API key.", ("sub_user_id", "api_key"),
    ),
}
# Enum names and aliases accepted by the OpenAPI Account Center.
_AUTHORITY_ALIASES = {
    "account_details": "ACCOUNT_DETAILS",
    "accountdetails": "ACCOUNT_DETAILS",
    "spot_trading": "SPOT_TRADING",
    "spottrading": "SPOT_TRADING",
    "futures_trading": "FUTURES_TRADING",
    "futurestrading": "FUTURES_TRADING",
    "transfer": "TRANSFER",
    "withdraw": "WITHDRAW",
}
_IDENTIFIERS = frozenset({"subUserId", "receiveUid", "receiveAccount"})
_SENSITIVE_INPUTS = frozenset({"api_key", "passphrase", "password"})
_PROVIDER_ERROR_CODES = frozenset({
    "secret_provider_unconfigured", "credential_invalid", "credential_ref_not_found", "permission_denied",
})
_MAX_SAFE_JSON_INTEGER = 2**53 - 1


def broker_management_tools() -> list[ToolDefinition]:
    return [
        ToolDefinition(
            name=f"{_PREFIX}{name}",
            module=_MODULE,
            permission=op.permission,
            description=op.description,
            input_schema={
                "type": "object",
                "properties": {key: _FIELDS[key][1] for key in (*op.required, *op.optional)},
                "required": list(op.required),
                "additionalProperties": False,
            },
            annotations={
                "readOnlyHint": op.method == "GET",
                "destructiveHint": op.method != "GET",
                "idempotentHint": op.method == "GET",
                "openWorldHint": True,
            },
        )
        for name, op in _OPERATIONS.items()
    ]


def _valid_arguments(op: _Operation, arguments: dict[str, Any]) -> bool:
    if any(field not in arguments for field in op.required):
        return False
    for field in (*op.required, *op.optional):
        if field not in arguments:
            continue
        schema = _FIELDS[field][1]
        value = arguments[field]
        if schema["type"] == "string":
            if not isinstance(value, str) or (schema is _LONG and re.fullmatch(_LONG["pattern"], value) is None):
                return False
        elif schema["type"] == "integer":
            if type(value) is not int:
                return False
        else:
            if not isinstance(value, list):
                return False
            if schema is _STRINGS and not all(isinstance(item, str) for item in value):
                return False
            if field == "user_infos" and any(
                not isinstance(item, dict)
                or set(item) != {"email", "password"}
                or not all(isinstance(part, str) for part in item.values())
                for item in value
            ):
                return False
    return True


def _secrets(arguments: dict[str, Any]) -> tuple[str, ...]:
    values = [
        value for key, value in arguments.items()
        if key in _SENSITIVE_INPUTS and isinstance(value, str) and value
    ]
    users = arguments.get("user_infos")
    if isinstance(users, list):
        values.extend(
            password for user in users
            if isinstance(user, dict) and isinstance(password := user.get("password"), str) and password
        )
    return tuple(sorted(set(values), key=len, reverse=True))


def _project(value: Any, secrets: tuple[str, ...]) -> Any:
    if isinstance(value, str):
        for secret in secrets:
            value = value.replace(secret, "[REDACTED]")
        return value
    if isinstance(value, list):
        return [_project(item, secrets) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            output_key = _project(key, secrets)
            if key in _IDENTIFIERS and type(item) is int and abs(item) > _MAX_SAFE_JSON_INTEGER:
                item = str(item)
            result[output_key] = (
                "[REDACTED]" if key.lower() == "password" or is_sensitive_key(key) else _project(item, secrets)
            )
        return result
    return value


def _nonempty_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _valid_uid(value: Any) -> bool:
    return (type(value) is int and value > 0) or (
        isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,18}", value) is not None
    )


def _matches_uid(data: dict[str, Any], arguments: dict[str, Any]) -> bool:
    value = data.get("subUserId")
    try:
        return _valid_uid(value) and str(value) == str(int(arguments["sub_user_id"]))
    except (KeyError, TypeError, ValueError):
        return False


def _invalid_receipt(*, write: bool) -> dict[str, Any]:
    if write:
        return error_response(
            "write_outcome_unknown", "The result of the Broker write is unknown; do not retry automatically.",
        )
    return error_response("upstream_error", "WEEX did not return the expected Broker result.")


def _upstream_error(
    exc: WeexRestBusinessError, *, write: bool, secrets: tuple[str, ...],
) -> dict[str, Any]:
    details: dict[str, str | int] = {}
    if (
        not any(secret in exc.code for secret in secrets)
        and re.fullmatch(r"-?[0-9]{1,10}|http_[1-5][0-9]{2}|upstream_rejected", exc.code)
    ):
        details["upstream_code"] = exc.code
    status = exc.http_status
    if type(status) is int and 100 <= status <= 599:
        details["http_status"] = status
    if write and (
        exc.code == "invalid_response"
        or status is not None and (300 <= status < 400 or status >= 500 or status in {408, 409, 425, 429})
    ):
        return error_response(
            "write_outcome_unknown", "The result of the Broker write is unknown; do not retry automatically.",
            details=details or None,
        )
    return error_response("upstream_error", "WEEX rejected the Broker request.", details=details or None)


def _registration_result(data: dict[str, Any], arguments: dict[str, Any], secrets: tuple[str, ...]) -> dict[str, Any]:
    successes = data.get("successUserInfoList")
    failures = data.get("failUserInfoList")
    if not isinstance(successes, list) or not isinstance(failures, list):
        return _invalid_receipt(write=True)
    if any(not isinstance(item, dict) or not _nonempty_text(item.get("email")) or not _valid_uid(item.get("subUserId"))
           for item in successes) or any(not isinstance(item, dict) or not _nonempty_text(item.get("email"))
                                         for item in failures):
        return _invalid_receipt(write=True)
    if not successes and not failures:
        return _invalid_receipt(write=True)

    # Only the exact unique successful email authorizes returning its input
    # password. Never use position within the batch or echo upstream passwords.
    users = arguments["user_infos"]
    requested = Counter(item["email"] for item in users)
    successful = Counter(item["email"] for item in successes)
    failed = {item["email"] for item in failures}
    passwords = {item["email"]: item["password"] for item in users}
    projected_successes = []
    for row in successes:
        email = row["email"]
        item = _project({"email": email, "subUserId": row["subUserId"]}, secrets)
        if requested[email] == successful[email] == 1 and email not in failed:
            item["password"] = passwords[email]
        projected_successes.append(item)

    payload = {
        "successUserInfoList": projected_successes,
        "failUserInfoList": [
            _project({key: row[key] for key in ("email", "failCode", "msg") if key in row}, secrets)
            for row in failures
        ],
    }
    if not successes:
        return error_response(
            "upstream_error", "WEEX did not register any of the requested subaccounts.", details={"upstream_result": payload},
        )
    # The service attaches this closed projection only as structuredContent
    # for a verified Broker Host; do not pass it through the ordinary redactor.
    return {"ok": True, "data": payload}


def _created_key_result(data: dict[str, Any], arguments: dict[str, Any], secrets: tuple[str, ...]) -> dict[str, Any]:
    if not _matches_uid(data, arguments) or not all(_nonempty_text(data.get(key)) for key in ("apiKey", "secret")):
        return _invalid_receipt(write=True)
    key: str = data["apiKey"]
    secret: str = data["secret"]
    public_fields = {
        item: data[item] for item in ("subUserId", "authorities", "ipWhiteList") if item in data
    }
    safe = _project(public_fields, (*secrets, key, secret))
    return {"ok": True, "data": {
        **safe, "apiKey": key, "secret": secret, "passphrase": arguments["passphrase"],
    }}


def _authority_set(value: Any) -> set[str] | None:
    if not isinstance(value, list) or not value:
        return None
    authorities: set[str] = set()
    for item in value:
        if not isinstance(item, str):
            return None
        authority = _AUTHORITY_ALIASES.get(item.strip().lower())
        if authority is None:
            return None
        authorities.add(authority)
    return authorities


def _valid_result(name: str, data: dict[str, Any], arguments: dict[str, Any]) -> bool:
    if name == "transfer":
        return _nonempty_text(data.get("clientWithdrawId"))
    if name == "get_transfer_history":
        return isinstance(data.get("items"), list)
    if not _matches_uid(data, arguments):
        return False
    if name == "get_user_status":
        return (
            type(data.get("action")) is int
            and data["action"] == arguments["action"]
            and type(data.get("status")) is int
        )
    if name == "update_user_status":
        return type(data.get("status")) is int and data["status"] == arguments["status"]
    if name == "update_api_key_permissions":
        requested = _authority_set(arguments.get("authorities"))
        return requested is not None and requested == _authority_set(data.get("authorities"))
    return data.get("apiKey") == arguments.get("api_key")


def call_broker_management(
    name: str,
    arguments: dict[str, Any],
    context: AuthenticatedInvocationContext,
    *,
    adapter: WeexBrokerManagementRestAdapter,
) -> dict[str, Any]:
    operation = name.removeprefix(_PREFIX)
    spec = _OPERATIONS.get(operation) if name.startswith(_PREFIX) else None
    if spec is None:
        return error_response("unknown_tool", "Unknown Broker management tool.")
    if not _valid_arguments(spec, arguments):
        return error_response("invalid_arguments", "Invalid Broker request parameters.")
    write = spec.method != "GET"
    secrets = _secrets(arguments)
    try:
        wire = {
            _FIELDS[field][0]: int(arguments[field]) if field in {"sub_user_id", "receive_uid"} else arguments[field]
            for field in (*spec.required, *spec.optional)
            if field in arguments
        }
    except (TypeError, ValueError):
        return error_response("invalid_arguments", "Invalid Broker request parameters.")
    try:
        response = adapter.request(
            method=spec.method, path=spec.path, query={} if write else wire, body=wire if write else {}, context=context,
        )
    except SecretProviderError as exc:
        if isinstance(exc.code, str) and exc.code in _PROVIDER_ERROR_CODES:
            return error_response(exc.code, exc.safe_message())
        return error_response("credential_invalid", "Credential provider rejected the Broker request.")
    except WeexRestBusinessError as exc:
        return _upstream_error(exc, write=write, secrets=secrets)
    except Exception:
        return _invalid_receipt(write=write)
    if not isinstance(response, dict):
        return _invalid_receipt(write=write)
    data = response.get("data") if "code" in response and "data" in response else response
    if not isinstance(data, dict):
        return _invalid_receipt(write=write)

    if operation == "register_user":
        return _registration_result(data, arguments, secrets)
    if operation == "create_api_key":
        return _created_key_result(data, arguments, secrets)
    if not _valid_result(operation, data, arguments):
        return _invalid_receipt(write=write)
    return ok_response(data=_project(data, secrets))
