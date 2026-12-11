"""Provider selection from environment variables."""

from __future__ import annotations

import pytest

from app.config import load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in ("LLM_PROVIDER", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "GEMINI_MODEL"):
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_auto_without_keys_is_demo(clean_env):
    clean_env.setenv("LLM_PROVIDER", "auto")
    assert load_settings().provider == "demo"


def test_auto_ignores_example_placeholders(clean_env):
    clean_env.setenv("LLM_PROVIDER", "auto")
    clean_env.setenv("ANTHROPIC_API_KEY", "your-anthropic-api-key-here")
    clean_env.setenv("GEMINI_API_KEY", "your-gemini-api-key-here")
    assert load_settings().provider == "demo"


def test_auto_prefers_anthropic_then_gemini(clean_env):
    clean_env.setenv("LLM_PROVIDER", "auto")
    clean_env.setenv("GEMINI_API_KEY", "real-looking-key")
    assert load_settings().provider == "gemini"
    clean_env.setenv("ANTHROPIC_API_KEY", "real-looking-key")
    assert load_settings().provider == "anthropic"


def test_explicit_gemini_model(clean_env):
    clean_env.setenv("LLM_PROVIDER", "gemini")
    clean_env.setenv("GEMINI_MODEL", "gemini-3.6-flash")
    settings = load_settings()
    assert (settings.provider, settings.gemini_model) == ("gemini", "gemini-3.6-flash")


def test_unknown_provider_is_rejected(clean_env):
    clean_env.setenv("LLM_PROVIDER", "something-else")
    with pytest.raises(ValueError):
        load_settings()
