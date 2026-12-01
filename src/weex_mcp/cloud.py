from __future__ import annotations

import importlib
import os
from collections.abc import Mapping
from typing import Any

from .asgi_app import build_asgi_app
from .service import build_default_service
from .settings import Settings, SettingsError
from .tool_registry import build_default_registry


def _cloud_settings(source: Mapping[str, str]) -> tuple[Settings, bool]:
    profile = source.get("WEEX_MCP_PROFILE", "default")
    if profile not in {"default", "broker_server"}:
        raise SettingsError("WEEX_MCP_PROFILE must be default or broker_server.")
    broker = profile == "broker_server"
    return Settings.from_environment(source, require_cloud=not broker), broker


def build_cloud_app(
    environ: Mapping[str, str] | None = None,
) -> Any:
    """Build the stateless cloud ASGI application from validated environment settings."""

    source = os.environ if environ is None else environ
    settings, broker = _cloud_settings(source)
    if broker:
        from .broker import build_broker_oauth_service

        return build_asgi_app(service=build_broker_oauth_service(settings=settings))

    registry = build_default_registry(
        enabled_modules={"market"},
    )
    service = build_default_service(
        settings=settings,
        runtime_profile="default",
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
    _cloud_settings(os.environ)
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
