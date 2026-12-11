from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from typing import Any

from .asgi_app import build_asgi_app
from .service import build_default_service
from .settings import Settings, SettingsError
from .standalone import _read_standalone_credentials, build_standalone_service
from .tool_registry import build_default_registry


def _cloud_settings(source: Mapping[str, str]) -> tuple[Settings, str]:
    profile = source.get("WEEX_MCP_PROFILE", "default")
    if profile not in {"standalone", "broker_server", "default"}:
        raise SettingsError("WEEX_MCP_PROFILE for serve must be standalone, broker_server, or default.")
    return Settings.from_environment(source, require_cloud=profile != "broker_server"), profile


def build_cloud_app(
    environ: Mapping[str, str] | None = None,
) -> Any:
    """Build the stateless cloud ASGI application from validated environment settings."""

    source = os.environ if environ is None else environ
    settings, profile = _cloud_settings(source)
    if profile == "broker_server":
        from .broker import build_broker_service

        return build_asgi_app(service=build_broker_service(settings=settings))
    if profile == "standalone":
        service, context = build_standalone_service(settings=settings, environ=source, local_process=False)
        return build_asgi_app(service=service, context_factory=lambda _: context())

    registry = build_default_registry(
        enabled_modules={"market"},
    )
    service = build_default_service(
        settings=settings,
        trade_enabled=False,
        runtime_profile=profile,
        registry=registry,
    )
    return build_asgi_app(service=service)


def create_cloud_app() -> Any:
    """Uvicorn application factory using the current process environment."""

    return build_cloud_app()


def run_cloud_server(*, host: str = "127.0.0.1", port: int = 8080, workers: int = 1) -> None:
    """Validate cloud config and start Uvicorn via its import-string factory."""

    if not host:
        raise ValueError("host must not be empty.")
    if not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535.")
    if workers <= 0:
        raise ValueError("workers must be positive.")

    # Validate before importing or starting the server so invalid configuration
    # terminates immediately without creating workers with inconsistent secrets.
    _, profile = _cloud_settings(os.environ)
    if profile == "standalone":
        _read_standalone_credentials(os.environ)
    try:
        uvicorn = importlib.import_module("uvicorn")
    except ModuleNotFoundError:
        raise RuntimeError("Cloud serving requires the server extra: pip install 'weex-mcp[server]'.") from None
    uvicorn.run(
        "weex_mcp.cloud:create_cloud_app",
        factory=True,
        host=host,
        port=port,
        workers=workers,
    )


__all__ = ["build_cloud_app", "create_cloud_app", "run_cloud_server"]
