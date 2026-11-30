from __future__ import annotations

from datetime import date
from typing import Any

from .response import jsonrpc_error

LEGACY_PROTOCOL_VERSIONS = ("2025-06-18", "2025-11-25")


def validate_jsonrpc_envelope(request: Any) -> dict[str, Any] | None:
    if not isinstance(request, dict):
        return jsonrpc_error(None, -32600, "Invalid JSON-RPC request.")
    request_id = request.get("id")
    if "id" in request and (isinstance(request_id, bool) or not isinstance(request_id, (str, int))):
        return jsonrpc_error(None, -32600, "Invalid JSON-RPC request.")
    method = request.get("method")
    if request.get("jsonrpc") != "2.0" or not isinstance(method, str) or not method.strip():
        return jsonrpc_error(request_id, -32600, "Invalid JSON-RPC request.")
    return None


def legacy_initialize_version(request: Any, *, modern_version: str) -> str | None:
    """Choose an initialize-capable version for a legacy startup request."""
    if validate_jsonrpc_envelope(request) is not None or "id" not in request or request["method"] != "initialize":
        return None
    params = request.get("params")
    if not isinstance(params, dict):
        return None
    version = params.get("protocolVersion")
    metadata = params.get("_meta")
    if not isinstance(version, str) or (
        isinstance(metadata, dict) and "io.modelcontextprotocol/protocolVersion" in metadata
    ):
        return None
    if version == modern_version and version not in LEGACY_PROTOCOL_VERSIONS:
        return None
    client_info = params.get("clientInfo")
    if not isinstance(params.get("capabilities"), dict) or not isinstance(client_info, dict):
        return None
    if any(not isinstance(client_info.get(key), str) or not client_info[key].strip() for key in ("name", "version")):
        return None
    if version in LEGACY_PROTOCOL_VERSIONS:
        return version
    try:
        if date.fromisoformat(version).isoformat() != version:
            return None
    except ValueError:
        return None
    return LEGACY_PROTOCOL_VERSIONS[-1]


def validate_modern_request_metadata(
    request: Any,
    *,
    modern_version: str,
    mismatch_is_header_error: bool = False,
) -> dict[str, Any] | None:
    """Validate transport-independent metadata required by modern MCP requests."""

    if not isinstance(request, dict):
        return None
    request_id = request.get("id")
    params = request.get("params")
    if not isinstance(params, dict):
        return jsonrpc_error(
            request_id,
            -32602,
            "protocol_version_missing: Request params must contain modern protocol metadata.",
        )
    metadata = params.get("_meta")
    if not isinstance(metadata, dict):
        return jsonrpc_error(
            request_id,
            -32602,
            "protocol_version_missing: Request metadata must declare "
            "io.modelcontextprotocol/protocolVersion.",
        )
    body_version = metadata.get("io.modelcontextprotocol/protocolVersion")
    if not isinstance(body_version, str):
        return jsonrpc_error(
            request_id,
            -32602,
            "protocol_version_missing: Request metadata must declare "
            "io.modelcontextprotocol/protocolVersion.",
        )
    if body_version != modern_version:
        if mismatch_is_header_error:
            return jsonrpc_error(
                request_id,
                -32020,
                "header_mismatch: MCP-Protocol-Version header does not match request metadata.",
                data={"header": modern_version},
            )
        return jsonrpc_error(
            request_id,
            -32022,
            "unsupported_protocol_version: Unsupported MCP protocol version.",
            data={"supported": [modern_version], "requested": body_version},
        )
    client_capabilities = metadata.get("io.modelcontextprotocol/clientCapabilities")
    if not isinstance(client_capabilities, dict):
        return jsonrpc_error(
            request_id,
            -32602,
            "client_capabilities_missing: Request metadata must declare "
            "io.modelcontextprotocol/clientCapabilities.",
        )
    return None
