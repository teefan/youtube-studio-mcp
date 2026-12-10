from __future__ import annotations

import json
import stat

import pytest
from google.oauth2.credentials import Credentials

from youtube_studio_mcp.auth import (
    _write_credentials,
    inspect_client_secrets,
    token_status,
)
from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.errors import ConfigurationError


def test_token_status_missing(settings: Settings) -> None:
    status = token_status(settings)
    assert status.exists is False
    assert status.valid is False
    assert status.scopes == ()


def test_inspect_client_secrets_installed(tmp_path) -> None:
    path = tmp_path / "client_secret.json"
    path.write_text(json.dumps({"installed": {"client_id": "x"}}), encoding="utf-8")
    assert inspect_client_secrets(path) == "installed"


def test_inspect_client_secrets_rejects_web(tmp_path) -> None:
    path = tmp_path / "client_secret.json"
    path.write_text(json.dumps({"web": {"client_id": "x"}}), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Desktop app"):
        inspect_client_secrets(path)


def test_inspect_client_secrets_missing(tmp_path) -> None:
    with pytest.raises(ConfigurationError, match="not found"):
        inspect_client_secrets(tmp_path / "nope.json")


def test_write_credentials_is_private_and_reloadable(settings: Settings) -> None:
    credentials = Credentials(
        token="access",
        refresh_token="refresh",
        token_uri="https://oauth2.googleapis.com/token",
        client_id="client-id",
        client_secret="client-secret",
        scopes=["https://www.googleapis.com/auth/youtube.readonly"],
    )
    path = settings.resolved_token_path
    _write_credentials(credentials, path)

    assert path.exists()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    status = token_status(settings)
    assert status.exists is True
    assert status.has_refresh_token is True
    assert status.scopes == ("https://www.googleapis.com/auth/youtube.readonly",)
