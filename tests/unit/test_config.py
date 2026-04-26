from __future__ import annotations

from app.config import Settings, get_settings


def test_get_settings_is_cached() -> None:
    a = get_settings()
    b = get_settings()
    assert a is b
    assert isinstance(a, Settings)


def test_provider_lookup() -> None:
    s = Settings()
    p = s.provider("openrouter")
    assert p.base_url == "https://openrouter.ai/api/v1"
    assert p.api_key_env == "OPENROUTER_API_KEY"


def test_agent_role_lookup() -> None:
    s = Settings()
    role = s.agent("supervisor")
    assert role.provider in ("openai", "anthropic", "openrouter")
    assert role.model
