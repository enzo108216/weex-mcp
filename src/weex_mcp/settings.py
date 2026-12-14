from __future__ import annotations

import math
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from . import __version__
from .adapters.market import FUTURES_BASE_URL, FUTURES_STANDARD_DEMO_ORIGINS, SPOT_BASE_URL


class SettingsError(ValueError):
    """Raised when runtime environment configuration is invalid."""


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the MCP service core.

    Settings remain deliberately minimal for an embeddable, stateless MCP core.
    Production gateway, TLS, and secret-backend wiring remain responsibilities
    of the hosting layer.
    """

    trade_enabled: bool = False
    server_name: str = "weex-mcp"
    server_version: str = __version__
    protocol_version: str = "2026-07-28"
    max_request_bytes: int = 1_048_576
    market_timeout_seconds: float = 5.0
    market_max_attempts: int = 3
    market_retry_base_delay_seconds: float = 0.1
    account_timeout_seconds: float = 5.0
    partner_timeout_seconds: float = 30.0
    request_locale: str = "en-US"
    spot_base_url: str = SPOT_BASE_URL
    futures_base_url: str = FUTURES_BASE_URL
    service_auth_token: str = field(default="", repr=False)
    allowed_origins: tuple[str, ...] = ()
    audit_log_file: str = ""
    wallet_enabled: bool = False
    broker_management_enabled: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.trade_enabled, bool):
            raise SettingsError("trade_enabled must be a boolean.")
        if not isinstance(self.wallet_enabled, bool):
            raise SettingsError("wallet_enabled must be a boolean.")
        if not isinstance(self.broker_management_enabled, bool):
            raise SettingsError("broker_management_enabled must be a boolean.")
        object.__setattr__(self, "server_name", _normalize_non_empty_text(self.server_name, "server_name"))
        object.__setattr__(self, "server_version", _normalize_non_empty_text(self.server_version, "server_version"))
        object.__setattr__(
            self,
            "protocol_version",
            _normalize_non_empty_text(self.protocol_version, "protocol_version"),
        )
        _validate_positive_int(self.max_request_bytes, "max_request_bytes")
        _validate_positive_number(self.market_timeout_seconds, "market_timeout_seconds")
        _validate_positive_int(self.market_max_attempts, "market_max_attempts")
        _validate_non_negative_number(
            self.market_retry_base_delay_seconds,
            "market_retry_base_delay_seconds",
        )
        _validate_positive_number(self.account_timeout_seconds, "account_timeout_seconds")
        _validate_positive_number(self.partner_timeout_seconds, "partner_timeout_seconds")
        object.__setattr__(
            self,
            "request_locale",
            _normalize_non_empty_text(self.request_locale, "request_locale"),
        )
        if not isinstance(self.service_auth_token, str):
            raise SettingsError("service_auth_token must be a string.")
        if self.service_auth_token:
            _validate_service_auth_token(self.service_auth_token, "service_auth_token")
        object.__setattr__(
            self,
            "allowed_origins",
            _normalize_allowed_origins(self.allowed_origins, "allowed_origins"),
        )
        spot_origin = _normalize_https_origin(self.spot_base_url, "WEEX_SPOT_BASE_URL")
        if _uses_futures_demo_host(spot_origin):
            raise SettingsError("The futures simulation origin cannot be used as WEEX_SPOT_BASE_URL.")
        object.__setattr__(self, "spot_base_url", spot_origin)
        futures_origin = _normalize_https_origin(self.futures_base_url, "WEEX_FUTURES_BASE_URL")
        if _uses_futures_demo_host(futures_origin) and futures_origin not in FUTURES_STANDARD_DEMO_ORIGINS:
            raise SettingsError("Use a canonical futures simulation origin.")
        object.__setattr__(self, "futures_base_url", futures_origin)
        if not isinstance(self.audit_log_file, str):
            raise SettingsError("audit_log_file must be a string.")
        object.__setattr__(self, "audit_log_file", self.audit_log_file.strip())

    @classmethod
    def from_environment(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        require_cloud: bool = False,
    ) -> Settings:
        """Build settings from ``WEEX_*`` environment variables.

        Embedded callers may keep the dataclass defaults. Cloud callers use
        ``require_cloud=True`` so the service bearer secret fails closed before
        the server starts.
        """

        source = os.environ if environ is None else environ
        defaults = cls()
        service_auth_token = source.get("WEEX_SERVICE_AUTH_TOKEN", defaults.service_auth_token)

        if service_auth_token:
            _validate_service_auth_token(service_auth_token, "WEEX_SERVICE_AUTH_TOKEN")
        if require_cloud and not service_auth_token:
            raise SettingsError("WEEX_SERVICE_AUTH_TOKEN is required for cloud mode.")

        server_name = source.get("WEEX_SERVER_NAME", defaults.server_name).strip()
        if not server_name:
            raise SettingsError("WEEX_SERVER_NAME must not be empty.")

        return cls(
            trade_enabled=_parse_bool(source, "WEEX_TRADE_ENABLED", defaults.trade_enabled),
            wallet_enabled=_parse_bool(source, "WEEX_WALLET_ENABLED", defaults.wallet_enabled),
            broker_management_enabled=_parse_bool(
                source, "WEEX_BROKER_MANAGEMENT_ENABLED", defaults.broker_management_enabled,
            ),
            server_name=server_name,
            server_version=defaults.server_version,
            protocol_version=defaults.protocol_version,
            max_request_bytes=_parse_positive_int(source, "WEEX_MAX_REQUEST_BYTES", defaults.max_request_bytes),
            market_timeout_seconds=_parse_positive_float(
                source,
                "WEEX_MARKET_TIMEOUT_SECONDS",
                defaults.market_timeout_seconds,
            ),
            market_max_attempts=_parse_positive_int(
                source,
                "WEEX_MARKET_MAX_ATTEMPTS",
                defaults.market_max_attempts,
            ),
            market_retry_base_delay_seconds=_parse_non_negative_float(
                source,
                "WEEX_MARKET_RETRY_BASE_DELAY_SECONDS",
                defaults.market_retry_base_delay_seconds,
            ),
            account_timeout_seconds=_parse_positive_float(
                source,
                "WEEX_ACCOUNT_TIMEOUT_SECONDS",
                defaults.account_timeout_seconds,
            ),
            partner_timeout_seconds=_parse_positive_float(
                source,
                "WEEX_PARTNER_TIMEOUT_SECONDS",
                defaults.partner_timeout_seconds,
            ),
            request_locale=source.get("WEEX_LOCALE", "").strip() or defaults.request_locale,
            spot_base_url=_normalize_https_origin(
                source.get("WEEX_SPOT_BASE_URL", defaults.spot_base_url),
                "WEEX_SPOT_BASE_URL",
            ),
            futures_base_url=_normalize_https_origin(
                source.get("WEEX_FUTURES_BASE_URL", defaults.futures_base_url),
                "WEEX_FUTURES_BASE_URL",
            ),
            service_auth_token=service_auth_token,
            allowed_origins=_parse_allowed_origins(source.get("WEEX_ALLOWED_ORIGINS", "")),
            audit_log_file=source.get("WEEX_AUDIT_LOG_FILE", defaults.audit_log_file),
        )


def _parse_bool(source: Mapping[str, str], name: str, default: bool) -> bool:
    raw_value = source.get(name)
    if raw_value is None:
        return default
    normalized = raw_value.strip().lower()
    if normalized == "true":
        return True
    if normalized == "false":
        return False
    raise SettingsError(f"{name} must be either true or false.")


def _validate_service_auth_token(value: str, name: str) -> None:
    if any(ord(character) < 0x21 or ord(character) > 0x7E for character in value):
        raise SettingsError(f"{name} must contain only printable ASCII characters without whitespace.")
    if len(value) < 32:
        raise SettingsError(f"{name} must be at least 32 characters.")


def _normalize_non_empty_text(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SettingsError(f"{name} must be a non-empty string.")
    return value.strip()


def _validate_positive_int(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise SettingsError(f"{name} must be a positive integer.")


def _validate_positive_number(value: object, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
    ):
        raise SettingsError(f"{name} must be a positive finite number.")


def _validate_non_negative_number(value: object, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < 0
    ):
        raise SettingsError(f"{name} must be a non-negative finite number.")


def _parse_positive_int(source: Mapping[str, str], name: str, default: int) -> int:
    raw_value = source.get(name)
    if raw_value is None:
        return default
    try:
        value = int(raw_value, 10)
    except (TypeError, ValueError):
        raise SettingsError(f"{name} must be a positive integer.") from None
    if value <= 0:
        raise SettingsError(f"{name} must be a positive integer.")
    return value


def _parse_positive_float(source: Mapping[str, str], name: str, default: float) -> float:
    raw_value = source.get(name)
    if raw_value is None:
        return default
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        raise SettingsError(f"{name} must be a positive finite number.") from None
    if not math.isfinite(value) or value <= 0:
        raise SettingsError(f"{name} must be a positive finite number.")
    return value


def _parse_non_negative_float(source: Mapping[str, str], name: str, default: float) -> float:
    raw_value = source.get(name)
    if raw_value is None:
        return default
    try:
        value = float(raw_value)
    except (TypeError, ValueError):
        raise SettingsError(f"{name} must be a non-negative finite number.") from None
    if not math.isfinite(value) or value < 0:
        raise SettingsError(f"{name} must be a non-negative finite number.")
    return value


def _uses_futures_demo_host(origin: str) -> bool:
    hostname = urlsplit(origin).hostname
    if hostname is None:
        return False
    try:
        canonical = hostname.encode("idna").decode("ascii").rstrip(".")
    except UnicodeError:
        return False
    return canonical in {urlsplit(value).hostname for value in FUTURES_STANDARD_DEMO_ORIGINS}


def _normalize_https_origin(value: str, name: str) -> str:
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except (TypeError, ValueError):
        raise SettingsError(f"{name} must be a valid HTTPS origin.") from None
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or "?" in value
        or "#" in value
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise SettingsError(f"{name} must be a valid HTTPS origin.")
    return value[:-1] if value.endswith("/") else value


def _parse_allowed_origins(raw_value: str) -> tuple[str, ...]:
    return _normalize_allowed_origins(
        tuple(item.strip() for item in raw_value.split(",") if item.strip()),
        "WEEX_ALLOWED_ORIGINS",
    )


def _normalize_allowed_origins(values: object, name: str) -> tuple[str, ...]:
    if not isinstance(values, tuple):
        raise SettingsError(f"{name} must be a tuple of HTTP(S) origins.")
    origins: list[str] = []
    for origin in values:
        if not isinstance(origin, str):
            raise SettingsError(f"{name} contains an invalid origin.")
        origin = origin.strip()
        try:
            parsed = urlsplit(origin)
            port = parsed.port
        except (TypeError, ValueError):
            raise SettingsError(f"{name} contains an invalid origin.") from None
        if (
            origin == "*"
            or parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path not in {"", "/"}
            or "?" in origin
            or "#" in origin
            or (port is not None and not 1 <= port <= 65535)
        ):
            raise SettingsError(f"{name} contains an invalid origin.")
        normalized = origin[:-1] if origin.endswith("/") else origin
        if normalized not in origins:
            origins.append(normalized)
    return tuple(origins)
