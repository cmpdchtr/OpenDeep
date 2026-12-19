"""Unit tests for opendeep.config and token normalization."""

from __future__ import annotations

import json

import pytest

from opendeep.config import (
    configure,
    get_config,
    normalize_token,
    reset_config,
    resolve_api_key,
)
from opendeep.exceptions import ConfigurationError


@pytest.fixture(autouse=True)
def _clean_config(monkeypatch: pytest.MonkeyPatch) -> None:
    reset_config()
    monkeypatch.delenv("DEEPSEEK_TOKEN", raising=False)
    monkeypatch.delenv("OPENDEEP_API_KEY", raising=False)


def test_normalize_token_variants() -> None:
    assert normalize_token(None) is None
    assert normalize_token("   ") is None
    assert normalize_token("abc123") == "abc123"
    assert normalize_token("  Bearer abc123  ") == "abc123"
    assert normalize_token("bearer xyz789") == "xyz789"
    assert normalize_token('"quoted_token"') == "quoted_token"
    assert (
        normalize_token(json.dumps({"value": "real_tok_42", "__version": "0"}))
        == "real_tok_42"
    )
    assert normalize_token('{"value": "Bearer inner_tok"}') == "inner_tok"


def test_configure_and_resolve_precedence(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ConfigurationError):
        resolve_api_key()

    monkeypatch.setenv("OPENDEEP_API_KEY", "from_opendeep_env")
    assert resolve_api_key() == "from_opendeep_env"

    monkeypatch.setenv("DEEPSEEK_TOKEN", "from_deepseek_env")
    assert resolve_api_key() == "from_deepseek_env"

    configure(api_key='{"value": "from_config", "__version": "0"}', timeout=45.0)
    assert get_config().timeout == 45.0
    assert resolve_api_key() == "from_config"

    assert resolve_api_key("from_override") == "from_override"


def test_configure_rejects_unknown_option() -> None:
    with pytest.raises(ConfigurationError, match="Unknown configuration option"):
        configure(not_a_real_option=True)


def test_configure_strips_trailing_slash_from_base_url() -> None:
    configure(base_url="https://example.com/api/v0/")
    assert get_config().base_url == "https://example.com/api/v0"
