from __future__ import annotations

import json
import os
import sys
from typing import Any, TextIO

from .protocol import validate_jsonrpc_envelope, validate_modern_request_metadata
from .response import jsonrpc_error
from .service import LEGACY_PROTOCOL_VERSIONS, McpService
from .settings import Settings
from .standalone import build_standalone_service


def run_stdio_server(
    *,
    service: McpService | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Serve newline-delimited MCP JSON-RPC without storing business state."""

    context_factory = None
    if service is None:
        active_service, context_factory = build_standalone_service(
            settings=Settings.from_environment(),
            environ=os.environ,
            local_process=True,
        )
    else:
        active_service = service
    input_stream = stdin or sys.stdin
    output_stream = stdout or sys.stdout
    protocol_version: str | None = None

    for raw_line in input_stream:
        if not raw_line.strip():
            continue
        response: dict[str, Any] | None
        try:
            request: Any = json.loads(raw_line)
        except json.JSONDecodeError:
            response = jsonrpc_error(None, -32700, "Parse error.")
        else:
            response = validate_jsonrpc_envelope(request)
            if response is None:
                metadata_error = _modern_metadata_error(
                    request,
                    protocol_version=protocol_version,
                    modern_version=active_service.settings.protocol_version,
                )
                if metadata_error is not None:
                    response = None if "id" not in request else metadata_error
                else:
                    response = active_service.handle_jsonrpc(
                        request,
                        context=context_factory() if context_factory is not None else None,
                        protocol_version=protocol_version,
                    )
                negotiated = _negotiated_protocol_version(request, response)
                if negotiated is not None:
                    protocol_version = negotiated
        if response is not None:
            output_stream.write(json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n")
            output_stream.flush()
    return 0


def _negotiated_protocol_version(
    request: Any,
    response: dict[str, Any] | None,
) -> str | None:
    if not isinstance(request, dict) or request.get("method") != "initialize":
        return None
    if not isinstance(response, dict) or not isinstance(response.get("result"), dict):
        return None
    version = response["result"].get("protocolVersion")
    return version if version in LEGACY_PROTOCOL_VERSIONS else None


def _modern_metadata_error(
    request: Any,
    *,
    protocol_version: str | None,
    modern_version: str,
) -> dict[str, Any] | None:
    if protocol_version in LEGACY_PROTOCOL_VERSIONS or _is_legacy_initialize(request):
        return None
    return validate_modern_request_metadata(request, modern_version=modern_version)


def _is_legacy_initialize(request: Any) -> bool:
    if not isinstance(request, dict) or request.get("method") != "initialize":
        return False
    params = request.get("params")
    return isinstance(params, dict) and params.get("protocolVersion") in LEGACY_PROTOCOL_VERSIONS
