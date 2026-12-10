"""Configuration for the YouTube Studio MCP server.

All settings are environment-driven and read at process start. Credentials are
small JSON files on disk; tokens live in the XDG state directory with mode 600.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path

YOUTUBE_READONLY = "https://www.googleapis.com/auth/youtube.readonly"
YOUTUBE_MANAGE = "https://www.googleapis.com/auth/youtube.force-ssl"
YOUTUBE_UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
YT_ANALYTICS_READONLY = "https://www.googleapis.com/auth/yt-analytics.readonly"
YT_ANALYTICS_MONETARY = "https://www.googleapis.com/auth/yt-analytics-monetary.readonly"

# Scope profiles are deliberately coarse. Google consent screens are opaque to
# most users, so we ask for one clear bundle instead of per-tool scopes.
SCOPE_PROFILES: dict[str, tuple[str, ...]] = {
    "read": (YOUTUBE_READONLY, YT_ANALYTICS_READONLY),
    "upload": (YOUTUBE_UPLOAD, YOUTUBE_READONLY, YT_ANALYTICS_READONLY),
    "manage": (
        YOUTUBE_MANAGE,
        YT_ANALYTICS_READONLY,
        YT_ANALYTICS_MONETARY,
    ),
}

DEFAULT_SCOPES_PROFILE = "manage"
DEFAULT_PRIVACY = "private"
PRIVACY_VALUES = frozenset({"private", "unlisted", "public"})
MAX_UPLOAD_BYTES = 256 * 1024**3  # YouTube's per-file ceiling: 256 GB / 12 hours.

_APP_DIR = "youtube-studio-mcp"
ACCOUNT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")


def normalize_account(value: str | None) -> str | None:
    """Validate and lowercase an account alias, or return None for legacy mode."""
    if value is None:
        return None
    alias = value.strip().lower()
    if not alias:
        return None
    if not ACCOUNT_RE.fullmatch(alias):
        raise ValueError(
            "account alias must be 1-32 characters of lowercase letters, digits, "
            "underscores, or hyphens, and start with a letter or digit"
        )
    return alias


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off", ""}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default


def _xdg_dir(env_name: str, fallback: Path) -> Path:
    raw = os.environ.get(env_name)
    return Path(raw).expanduser() if raw else fallback


def _default_config_dir() -> Path:
    return _xdg_dir("XDG_CONFIG_HOME", Path.home() / ".config") / _APP_DIR


def _default_state_dir() -> Path:
    return _xdg_dir("XDG_STATE_HOME", Path.home() / ".local" / "state") / _APP_DIR


def _parse_roots(raw: str | None) -> tuple[Path, ...]:
    if not raw:
        return ()
    roots = []
    for chunk in raw.split(os.pathsep):
        chunk = chunk.strip()
        if chunk:
            roots.append(Path(chunk).expanduser().resolve())
    return tuple(roots)


@dataclass(frozen=True)
class Settings:
    """Environment-driven server configuration and XDG paths."""

    config_dir: Path = field(default_factory=_default_config_dir)
    state_dir: Path = field(default_factory=_default_state_dir)
    client_secrets_path: Path | None = None
    token_path: Path | None = None
    account: str | None = None
    scopes_profile: str = DEFAULT_SCOPES_PROFILE
    read_only: bool = False
    default_privacy: str = DEFAULT_PRIVACY
    default_category_id: str = "22"
    http_retries: int = 3
    max_upload_bytes: int = MAX_UPLOAD_BYTES
    allowed_media_roots: tuple[Path, ...] = ()
    log_level: str = "INFO"

    def __post_init__(self) -> None:
        object.__setattr__(self, "account", normalize_account(self.account))

    @property
    def account_label(self) -> str:
        return self.account or "default"

    @property
    def accounts_dir(self) -> Path:
        return self.state_dir / "accounts"

    @property
    def account_dir(self) -> Path:
        return self.accounts_dir / self.account if self.account else self.state_dir

    @property
    def resolved_client_secrets_path(self) -> Path:
        return self.client_secrets_path or self.config_dir / "client_secret.json"

    @property
    def resolved_token_path(self) -> Path:
        return self.token_path or self.account_dir / "token.json"

    @property
    def quota_db_path(self) -> Path:
        return self.account_dir / "quota.db"

    @property
    def export_dir(self) -> Path:
        return self.account_dir / "exports"

    @property
    def scopes(self) -> tuple[str, ...]:
        try:
            return SCOPE_PROFILES[self.scopes_profile]
        except KeyError as exc:
            raise ValueError(
                f"unknown scope profile {self.scopes_profile!r}; "
                f"choose one of {', '.join(sorted(SCOPE_PROFILES))}"
            ) from exc


def get_settings() -> Settings:
    scopes_profile = os.environ.get("YTSTUDIO_SCOPES", DEFAULT_SCOPES_PROFILE).strip().lower()
    if scopes_profile not in SCOPE_PROFILES:
        raise ValueError(
            f"YTSTUDIO_SCOPES={scopes_profile!r} is invalid; "
            f"choose one of {', '.join(sorted(SCOPE_PROFILES))}"
        )

    privacy = os.environ.get("YTSTUDIO_DEFAULT_PRIVACY", DEFAULT_PRIVACY).strip().lower()
    if privacy not in PRIVACY_VALUES:
        raise ValueError("YTSTUDIO_DEFAULT_PRIVACY must be private, unlisted, or public")

    config_dir = Path(os.environ.get("YTSTUDIO_CONFIG_DIR", _default_config_dir())).expanduser()
    state_dir = Path(os.environ.get("YTSTUDIO_STATE_DIR", _default_state_dir())).expanduser()

    secrets = os.environ.get("YTSTUDIO_CLIENT_SECRETS")
    token = os.environ.get("YTSTUDIO_TOKEN_FILE")
    account = normalize_account(os.environ.get("YTSTUDIO_ACCOUNT"))

    return Settings(
        config_dir=config_dir,
        state_dir=state_dir,
        client_secrets_path=Path(secrets).expanduser() if secrets else None,
        token_path=Path(token).expanduser() if token else None,
        account=account,
        scopes_profile=scopes_profile,
        read_only=_env_bool("YTSTUDIO_READ_ONLY", False),
        default_privacy=privacy,
        default_category_id=os.environ.get("YTSTUDIO_CATEGORY_ID", "22").strip() or "22",
        http_retries=max(0, _env_int("YTSTUDIO_HTTP_RETRIES", 3)),
        max_upload_bytes=max(1, _env_int("YTSTUDIO_MAX_UPLOAD_BYTES", MAX_UPLOAD_BYTES)),
        allowed_media_roots=_parse_roots(os.environ.get("YTSTUDIO_ALLOWED_MEDIA_ROOTS")),
        log_level=os.environ.get("YTSTUDIO_LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )
