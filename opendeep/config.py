"""Global and per-client configuration for OpenDeep."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any

from .exceptions import ConfigurationError

DEFAULT_BASE_URL = "https://chat.deepseek.com/api/v0"
DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
DEFAULT_IMPERSONATE = "chrome"
DEFAULT_APP_VERSION = "20241129.1"

ENV_TOKEN_VARS = ("DEEPSEEK_TOKEN", "OPENDEEP_API_KEY")


def _default_timezone_offset() -> str:
    """Return the local UTC offset in seconds (matching browser timezone offset conventions)."""
    offset_seconds = -time.timezone if time.daylight == 0 else -time.altzone
    return str(offset_seconds)


def normalize_token(raw_token: str | None) -> str | None:
    """Normalize a DeepSeek ``userToken`` from any common copy-paste format.

    Handles:
    - Raw token strings
    - ``Bearer <token>`` headers
    - JSON objects copied directly from ``localStorage.getItem("userToken")``,
      such as ``{"value": "...", "__version": "0"}``
    - JSON-quoted strings such as ``"..."``
    """
    if raw_token is None:
        return None

    token = raw_token.strip()
    if not token:
        return None

    if (token.startswith("{") and token.endswith("}")) or (
        token.startswith('"') and token.endswith('"')
    ):
        try:
            parsed = json.loads(token)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            value = parsed.get("value")
            if isinstance(value, str):
                token = value.strip()
        elif isinstance(parsed, str):
            token = parsed.strip()

    if token.lower().startswith("bearer "):
        token = token[7:].strip()

    return token or None


@dataclass
class Configuration:
    """Global configuration settings for the OpenDeep client."""

    api_key: str | None = None
    base_url: str = DEFAULT_BASE_URL
    user_agent: str = DEFAULT_USER_AGENT
    impersonate: str = DEFAULT_IMPERSONATE
    timeout: float = 120.0
    max_retries: int = 2
    retry_delay: float = 1.0
    proxy: str | None = None
    app_version: str = DEFAULT_APP_VERSION
    client_locale: str = "en_US"
    timezone_offset: str = ""

    def __post_init__(self) -> None:
        self.api_key = normalize_token(self.api_key)
        self.base_url = self.base_url.rstrip("/")
        if not self.timezone_offset:
            self.timezone_offset = _default_timezone_offset()


config = Configuration()


def get_config() -> Configuration:
    """Return the active global :class:`Configuration` instance."""
    return config


def resolve_api_key(override: str | None = None) -> str:
    """Resolve the active API token from an explicit override, global config, or env vars.

    Raises:
        ConfigurationError: If no valid token can be found.
    """
    candidates: list[str | None] = [override, config.api_key]
    for env_name in ENV_TOKEN_VARS:
        candidates.append(os.environ.get(env_name))

    for candidate in candidates:
        normalized = normalize_token(candidate)
        if normalized:
            return normalized

    raise ConfigurationError(
        "DeepSeek token is not configured. Call opendeep.configure(api_key='your_token'), "
        "pass api_key=... to GenerativeModel, or set the DEEPSEEK_TOKEN environment variable."
    )


def configure(api_key: str | None = None, **kwargs: Any) -> Configuration:
    """Configure global parameters for the OpenDeep client.

    Args:
        api_key: The ``userToken`` from ``chat.deepseek.com`` localStorage
            (raw token or JSON object ``{"value": "..."}``).
        **kwargs: Any field of :class:`Configuration` (e.g. ``base_url``,
            ``user_agent``, ``impersonate``, ``timeout``, ``max_retries``,
            ``retry_delay``, ``proxy``, ``app_version``, ``client_locale``,
            ``timezone_offset``).

    Returns:
        The updated global :class:`Configuration` instance.

    Raises:
        ConfigurationError: If an unknown configuration key is provided.
    """
    if api_key is not None:
        config.api_key = normalize_token(api_key)

    for key, value in kwargs.items():
        if not hasattr(config, key):
            raise ConfigurationError(f"Unknown configuration option: {key!r}")
        if key == "base_url" and isinstance(value, str):
            value = value.rstrip("/")
        setattr(config, key, value)

    return config


def reset_config() -> Configuration:
    """Reset global configuration back to default values (useful in tests)."""
    defaults = Configuration()
    for field_name in Configuration.__dataclass_fields__:
        setattr(config, field_name, getattr(defaults, field_name))
    return config
