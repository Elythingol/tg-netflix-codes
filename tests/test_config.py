"""Tests for tg_netflix.config — Settings model, validators, and helpers."""

from __future__ import annotations

from pathlib import Path

import pytest
from pydantic import ValidationError

from tg_netflix.config import (
    GmailSmokeSettings,
    Settings,
    load_gmail_smoke_settings,
    load_settings,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _settings(**overrides: object) -> Settings:
    """Build Settings with required defaults + any overrides."""
    base = {
        "telegram_bot_token": "123456:ABC-DEF",
        "allowed_telegram_user_ids": "@admin",
    }
    base.update(overrides)
    return Settings(**base)  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Required fields
# ---------------------------------------------------------------------------

def test_missing_bot_token_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    # Change CWD so the relative env_file=".env" resolves inside tmp_path.
    monkeypatch.chdir(tmp_path)
    # Write an empty .env so there's nothing to read.
    (tmp_path / ".env").write_text("")
    with pytest.raises(ValidationError) as exc_info:
        Settings(allowed_telegram_user_ids="@admin")
    errors = exc_info.value.errors()
    assert any(e["loc"] == ("telegram_bot_token",) for e in errors)


# ---------------------------------------------------------------------------
# ALLOWED_TELEGRAM_USER_IDS — CSV split + normalisation
# ---------------------------------------------------------------------------

def test_allowed_ids_parses_single():
    s = _settings(allowed_telegram_user_ids="@Alice")
    assert s.allowed_telegram_user_ids == frozenset({"alice"})


def test_allowed_ids_parses_multiple():
    s = _settings(allowed_telegram_user_ids="@alice, @bob, @carol")
    assert s.allowed_telegram_user_ids == frozenset({"alice", "bob", "carol"})


def test_allowed_ids_strips_at_sign():
    s = _settings(allowed_telegram_user_ids="alice, @bob, charlie")
    assert s.allowed_telegram_user_ids == frozenset({"alice", "bob", "charlie"})


def test_allowed_ids_case_insensitive():
    s = _settings(allowed_telegram_user_ids="@Alice, @ALICE, @aLiCe")
    assert s.allowed_telegram_user_ids == frozenset({"alice"})


def test_allowed_ids_ignores_empty_parts():
    s = _settings(allowed_telegram_user_ids="@alice, ,  , @bob,")
    assert s.allowed_telegram_user_ids == frozenset({"alice", "bob"})


def test_allowed_ids_empty_string_yields_empty_set():
    s = _settings(allowed_telegram_user_ids="")
    assert s.allowed_telegram_user_ids == frozenset()


def test_allowed_ids_default_is_empty_frozenset():
    # No env var set — no default factory, so should be empty
    s = _settings(allowed_telegram_user_ids="")
    assert s.allowed_telegram_user_ids == frozenset()


# ---------------------------------------------------------------------------
# Path fields — defaults
# ---------------------------------------------------------------------------

def test_gmail_client_secret_default():
    s = _settings()
    assert s.gmail_client_secret_path == Path("credentials/client_secret.json")


def test_gmail_token_path_default():
    s = _settings()
    assert s.gmail_token_path == Path("credentials/token.json")


def test_gmail_client_secret_accepts_custom_path(tmp_path: Path):
    secret = tmp_path / "custom_secret.json"
    s = _settings(gmail_client_secret_path=secret)
    assert s.gmail_client_secret_path == secret


# ---------------------------------------------------------------------------
# Numeric bounds validation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("field", [
    "email_max_age_minutes",
    "browser_timeout_seconds",
])
def test_numeric_bounds(field: str):
    # Too low
    with pytest.raises(ValidationError):
        _settings(**{field: 0})
    # Too high (only applies to fields with an upper bound)
    limits: dict[str, int] = {
        "email_max_age_minutes": 720,
        "browser_timeout_seconds": 120,
    }
    limit = limits[field]
    with pytest.raises(ValidationError):
        _settings(**{field: limit + 1})


def test_email_max_age_minutes_accepts_boundary_values():
    # 1 is minimum valid
    s = _settings(email_max_age_minutes=1)
    assert s.email_max_age_minutes == 1
    # 720 is maximum (12h)
    s = _settings(email_max_age_minutes=720)
    assert s.email_max_age_minutes == 720


# ---------------------------------------------------------------------------
# is_allowed()
# ---------------------------------------------------------------------------

def test_is_allowed_exact_match():
    s = _settings(allowed_telegram_user_ids="@alice, @bob")
    assert s.is_allowed("alice") is True
    assert s.is_allowed("bob") is True


def test_is_allowed_case_insensitive():
    s = _settings(allowed_telegram_user_ids="@Alice")
    assert s.is_allowed("alice") is True
    assert s.is_allowed("ALICE") is True
    assert s.is_allowed("AlIcE") is True


def test_is_allowed_not_on_list():
    s = _settings(allowed_telegram_user_ids="@alice")
    assert s.is_allowed("bob") is False


def test_is_allowed_none_username():
    s = _settings(allowed_telegram_user_ids="@alice")
    assert s.is_allowed(None) is False


def test_is_allowed_empty_allowlist():
    s = _settings(allowed_telegram_user_ids="")
    assert s.is_allowed("alice") is False


# ---------------------------------------------------------------------------
# is_admin()
# ---------------------------------------------------------------------------

def test_is_admin_exact_match():
    s = _settings(admin_telegram_username="@admin")
    assert s.is_admin("admin") is True


def test_is_admin_case_insensitive():
    s = _settings(admin_telegram_username="@Admin")
    assert s.is_admin("ADMIN") is True


def test_is_admin_not_configured():
    s = _settings(admin_telegram_username=None)
    assert s.is_admin("admin") is False


def test_is_admin_not_on_list():
    s = _settings(admin_telegram_username="@admin")
    assert s.is_admin("bob") is False


def test_is_admin_none_username():
    s = _settings(admin_telegram_username="@admin")
    assert s.is_admin(None) is False


# ---------------------------------------------------------------------------
# admin_telegram_username normalisation
# ---------------------------------------------------------------------------

def test_admin_normalises_at_sign():
    s = _settings(admin_telegram_username="@Admin")
    assert s.admin_telegram_username == "admin"


def test_admin_normalises_whitespace():
    s = _settings(admin_telegram_username="  @admin  ")
    assert s.admin_telegram_username == "admin"


def test_admin_empty_string_becomes_none():
    s = _settings(admin_telegram_username="")
    assert s.admin_telegram_username is None


# ---------------------------------------------------------------------------
# Netflix credentials — SecretStr passthrough
# ---------------------------------------------------------------------------

def test_netflix_password_stored_as_secret():
    s = _settings(netflix_password="supersecret")
    val = s.netflix_password
    assert val is not None
    assert val.get_secret_value() == "supersecret"


def test_netflix_password_none_allowed():
    s = _settings(netflix_password=None)
    assert s.netflix_password is None


# ---------------------------------------------------------------------------
# GmailSmokeSettings
# ---------------------------------------------------------------------------

def test_gmail_smoke_settings_defaults():
    s = GmailSmokeSettings()
    assert s.gmail_token_path == Path("credentials/token.json")
    assert s.email_max_age_minutes == 180


def test_gmail_smoke_settings_accepts_overrides(tmp_path: Path):
    token = tmp_path / "token.json"
    s = GmailSmokeSettings(gmail_token_path=token, email_max_age_minutes=30)
    assert s.gmail_token_path == token
    assert s.email_max_age_minutes == 30


# ---------------------------------------------------------------------------
# load_settings — env var integration
# ---------------------------------------------------------------------------

def test_load_settings_from_env_missing_required(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    monkeypatch.delenv("ALLOWED_TELEGRAM_USER_IDS", raising=False)
    with pytest.raises(ValidationError):
        load_settings()


def test_load_settings_from_env_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    # Change CWD so the relative env_file=".env" resolves inside tmp_path.
    monkeypatch.chdir(tmp_path)
    # Write a dedicated .env that won't pick up the project one.
    (tmp_path / ".env").write_text(
        "TELEGRAM_BOT_TOKEN=789_very_fake_token_XYZ_for_testing_only\n"
        "ALLOWED_TELEGRAM_USER_IDS=@alice, @bob\n"
    )
    s = load_settings()
    assert s.telegram_bot_token == "789_very_fake_token_XYZ_for_testing_only"
    assert s.allowed_telegram_user_ids == frozenset({"alice", "bob"})
