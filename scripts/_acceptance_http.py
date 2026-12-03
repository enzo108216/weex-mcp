"""Shared HTTP client for the MCP acceptance drivers."""

from __future__ import annotations

import ipaddress
import json
import os
import re
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

_TOKEN_ENV = "WEEX_SERVICE_AUTH_TOKEN"
_TOKEN_LINE = re.compile(r"^\s*(?:export\s+)?WEEX_SERVICE_AUTH_TOKEN\s*=(.*)$")
_DEFAULT_MCP_URL = "http://127.0.0.1:8080/mcp"


def read_service_token() -> str:
    token = os.environ.get(_TOKEN_ENV)
    if token is not None:
        return _validate_token(token)

    env_path = Path(os.environ.get("WEEX_MCP_ENV_FILE") or ".env")
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        raise RuntimeError(f"Export {_TOKEN_ENV} or use a readable env file.") from None
    for line in lines:
        if match := _TOKEN_LINE.fullmatch(line):
            value = match[1].strip()
            if value.startswith(("'", '"')):
                end = value.find(value[0], 1)
                if end < 0 or (value[end + 1:].strip() and not value[end + 1:].lstrip().startswith("#")):
                    raise RuntimeError(f"Export {_TOKEN_ENV} or set it to a literal value in the env file.")
                token = value[1:end]
            else:
                token = re.split(r"\s+#", match[1], maxsplit=1)[0].strip()
            return _validate_token(token)
    raise RuntimeError(f"{_TOKEN_ENV} is missing.")


def _validate_token(token: str) -> str:
    if not token or any(not 0x21 <= ord(character) <= 0x7E for character in token):
        raise RuntimeError(f"{_TOKEN_ENV} must be non-empty printable ASCII without whitespace.")
    return token


def _validated_endpoint(url: str) -> tuple[str, bool]:
    invalid_endpoint = "WEEX_MCP_URL must be an HTTP(S) endpoint without user information or fragments."
    if not url or "\\" in url or "#" in url or any(ord(character) < 0x21 or ord(character) == 0x7F for character in url):
        raise RuntimeError(invalid_endpoint)
    try:
        parsed = urlsplit(url)
        port = parsed.port
        hostname = parsed.hostname
    except ValueError:
        raise RuntimeError(invalid_endpoint) from None
    if (
        parsed.scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.netloc.endswith(":")
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise RuntimeError(invalid_endpoint)

    loopback = hostname == "localhost"
    if not loopback:
        try:
            loopback = ipaddress.ip_address(hostname).is_loopback
        except ValueError:
            pass
    if parsed.scheme == "http":
        if not loopback:
            raise RuntimeError("WEEX_MCP_URL requires HTTPS outside loopback.")
        if hostname == "localhost":
            # Treat the local alias as a literal route even if a resolver is misconfigured.
            url = parsed._replace(netloc="127.0.0.1" if port is None else f"127.0.0.1:{port}").geturl()
    return url, loopback


class _NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        return None


def call_mcp_tool(
    token: str, name: str, arguments: dict[str, Any], request_id: int, *, timeout: int,
) -> dict[str, Any]:
    url, loopback = _validated_endpoint(os.environ.get("WEEX_MCP_URL", _DEFAULT_MCP_URL))
    payload = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    }
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {_validate_token(token)}",
            "MCP-Protocol-Version": "2025-06-18",
        },
        method="POST",
    )
    opener = build_opener(ProxyHandler({}), _NoRedirectHandler()) if loopback else build_opener(_NoRedirectHandler())
    try:
        with opener.open(request, timeout=timeout) as response:
            return json.load(response)["result"]
    except HTTPError as exc:
        status = exc.code
        exc.close()
        if 300 <= status < 400:
            raise RuntimeError("MCP endpoint redirect was refused.") from None
        raise RuntimeError(f"MCP endpoint returned HTTP {status}.") from None
