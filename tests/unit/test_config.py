import pytest
from pydantic import ValidationError

from app.config import load_settings, resolve_token
from app.core.clock import FakeClock, utc_iso


def test_clock():
    clock = FakeClock()
    clock.advance(1.5)
    assert utc_iso(clock.now()) == "1970-01-01T00:00:01.500000Z"


def test_config(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("HUB_PORT=8888\nHUB_LOG_LEVEL=DEBUG\n")
    monkeypatch.setenv("HUB_PORT", "8123")
    monkeypatch.setenv("HUB_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("HUB_AUTH_TOKEN", "")
    monkeypatch.delenv("HUB_LOG_LEVEL", raising=False)
    monkeypatch.delenv("HUB_ALLOWED_ORIGINS", raising=False)
    settings = load_settings(env)
    assert settings.port == 8123 and settings.log_level == "DEBUG"
    assert "http://localhost:8123" in settings.allowed_origins
    token = resolve_token(settings)
    assert len(token.get_secret_value()) >= 43
    assert token == resolve_token(load_settings(env))
    assert token.get_secret_value() not in repr(token)
    monkeypatch.setenv("HUB_HOST", "0.0.0.0")
    with pytest.raises(ValidationError):
        load_settings(env)


def test_example_config(monkeypatch):
    from pathlib import Path

    for key in ("HUB_AUTH_TOKEN", "HUB_HOST", "HUB_ALLOWED_ORIGINS", "HUB_PORT"):
        monkeypatch.delenv(key, raising=False)
    settings = load_settings(Path(".env.example"))
    assert settings.auth_token.get_secret_value() == ""
    assert settings.allowed_origins == ("http://127.0.0.1:8000", "http://localhost:8000")
    monkeypatch.setenv("HUB_ALLOWED_ORIGINS", "*")
    with pytest.raises(ValidationError):
        load_settings(Path(".env.example"))
