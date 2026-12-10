from __future__ import annotations

import pytest

from youtube_studio_mcp.config import (
    SCOPE_PROFILES,
    Settings,
    get_settings,
    normalize_account,
)


def test_scope_profiles_include_manage_writes() -> None:
    assert "https://www.googleapis.com/auth/youtube.force-ssl" in SCOPE_PROFILES["manage"]
    assert (
        "https://www.googleapis.com/auth/yt-analytics-monetary.readonly" in SCOPE_PROFILES["manage"]
    )
    assert "https://www.googleapis.com/auth/youtube.upload" in SCOPE_PROFILES["upload"]


def test_settings_scopes_unknown_profile() -> None:
    settings = Settings(scopes_profile="nope")
    with pytest.raises(ValueError, match="unknown scope profile"):
        _ = settings.scopes


def test_settings_env_overrides(monkeypatch, tmp_path) -> None:
    monkeypatch.setenv("YTSTUDIO_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("YTSTUDIO_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("YTSTUDIO_SCOPES", "read")
    monkeypatch.setenv("YTSTUDIO_READ_ONLY", "1")
    monkeypatch.setenv("YTSTUDIO_DEFAULT_PRIVACY", "unlisted")
    monkeypatch.setenv("YTSTUDIO_ACCOUNT", "Nhudidau")
    monkeypatch.setenv("YTSTUDIO_ALLOWED_MEDIA_ROOTS", f"{tmp_path / 'a'}:{tmp_path / 'b'}")

    settings = get_settings()
    assert settings.config_dir == tmp_path / "cfg"
    assert settings.state_dir == tmp_path / "state"
    assert settings.scopes_profile == "read"
    assert settings.read_only is True
    assert settings.default_privacy == "unlisted"
    assert settings.account == "nhudidau"
    assert len(settings.allowed_media_roots) == 2
    assert (
        settings.resolved_token_path == tmp_path / "state" / "accounts" / "nhudidau" / "token.json"
    )


def test_settings_rejects_invalid_privacy(monkeypatch) -> None:
    monkeypatch.setenv("YTSTUDIO_DEFAULT_PRIVACY", "everyone")
    with pytest.raises(ValueError, match="YTSTUDIO_DEFAULT_PRIVACY"):
        get_settings()


def test_settings_token_and_export_paths(settings) -> None:
    assert settings.resolved_token_path == settings.state_dir / "token.json"
    assert settings.quota_db_path == settings.state_dir / "quota.db"
    assert settings.export_dir == settings.state_dir / "exports"


def test_named_account_paths_and_validation(settings) -> None:
    named = Settings(
        config_dir=settings.config_dir,
        state_dir=settings.state_dir,
        account="Nhudidau",
    )
    assert named.account == "nhudidau"
    assert named.account_label == "nhudidau"
    assert named.account_dir == settings.state_dir / "accounts" / "nhudidau"
    assert named.resolved_token_path == named.account_dir / "token.json"
    assert named.quota_db_path == named.account_dir / "quota.db"
    assert named.export_dir == named.account_dir / "exports"

    assert normalize_account("  teefan  ") == "teefan"
    assert normalize_account("") is None
    with pytest.raises(ValueError, match="account alias"):
        normalize_account("bad alias")
    with pytest.raises(ValueError, match="account alias"):
        Settings(account="../escape")
