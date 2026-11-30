from __future__ import annotations

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from threading import BoundedSemaphore, Event, Lock
from typing import Any, TextIO

from .protocol import (
    LEGACY_PROTOCOL_VERSIONS,
    legacy_initialize_version,
    validate_jsonrpc_envelope,
    validate_modern_request_metadata,
)
from .response import jsonrpc_error
from .service import McpService, build_default_service
from .settings import Settings
from .tenant_context import TenantContext

_MAX_IN_FLIGHT = 16


def run_stdio_server(
    *,
    service: McpService | None = None,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
) -> int:
    """Serve newline-delimited MCP JSON-RPC without storing business state."""

    active_service = service or build_default_service(settings=Settings.from_environment())
    input_stream = stdin or sys.stdin
    output_stream = stdout or sys.stdout
    protocol_version: str | None = None
    startup = True
    output_lock = Lock()
    output_failed = Event()
    slots = BoundedSemaphore(_MAX_IN_FLIGHT)

    def write_response(response: dict[str, Any] | None) -> None:
        if response is None:
            return
        line = json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n"
        with output_lock:
            if output_failed.is_set():
                return
            try:
                output_stream.write(line)
                output_stream.flush()
            except (OSError, ValueError):
                output_failed.set()

    def dispatch(request: dict[str, Any], version: str | None) -> dict[str, Any] | None:
        return active_service.handle_jsonrpc(
            request,
            context=TenantContext(tenant_id="mcp", user_id="anonymous", session_id="stdio"),
            protocol_version=version,
        )

    def run_queued(request: dict[str, Any], version: str | None) -> None:
        try:
            if output_failed.is_set():
                return
            response: dict[str, Any] | None
            if request["method"] == "initialize":
                response = jsonrpc_error(request["id"], -32601, "initialize is only available at legacy session startup.")
            else:
                try:
                    response = dispatch(request, version)
                except Exception:
                    response = jsonrpc_error(request["id"], -32603, "Internal error.")
            write_response(response)
        finally:
            slots.release()

    # Only the reader negotiates a version. The worker uses each admission's
    # version and serializes ordinary requests while ping stays responsive.
    with ThreadPoolExecutor(max_workers=1) as worker:
        for raw_line in input_stream:
            if output_failed.is_set():
                break
            if not raw_line.strip():
                continue
            try:
                request: Any = json.loads(raw_line)
            except json.JSONDecodeError:
                write_response(jsonrpc_error(None, -32700, "Parse error."))
                continue
            envelope_error = validate_jsonrpc_envelope(request)
            if envelope_error is not None:
                write_response(envelope_error)
                continue
            if "id" not in request:
                continue
            metadata_error = _modern_metadata_error(
                request,
                protocol_version=protocol_version,
                modern_version=active_service.settings.protocol_version,
            )
            if metadata_error is not None:
                write_response(metadata_error)
                continue
            if request["method"] == "initialize" and startup:
                response = dispatch(request, protocol_version)
                negotiated = _negotiated_protocol_version(request, response)
                if negotiated is not None:
                    protocol_version = negotiated
                    startup = False
                write_response(response)
            elif request["method"] == "ping":
                write_response(dispatch(request, protocol_version))
            elif slots.acquire(blocking=False):
                startup = False
                worker.submit(run_queued, request, protocol_version)
            else:
                write_response(jsonrpc_error(request["id"], -32000, "Too many pending stdio requests."))
    return 1 if output_failed.is_set() else 0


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
    if protocol_version in LEGACY_PROTOCOL_VERSIONS or legacy_initialize_version(request, modern_version=modern_version) is not None:
        return None
    return validate_modern_request_metadata(request, modern_version=modern_version)
