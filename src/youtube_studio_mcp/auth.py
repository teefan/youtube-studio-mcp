"""OAuth 2.0 installed-app flow and token persistence.

The token file is a Google authorized-user JSON file. It contains a refresh
token, so it is written atomically with mode 600 and never logged.
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import tempfile
import threading
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow

from youtube_studio_mcp.config import Settings, get_settings
from youtube_studio_mcp.errors import ConfigurationError, NotAuthenticatedError

logger = logging.getLogger(__name__)

_TOKEN_LOCK = threading.Lock()

SCOPE_LABELS = {
    "https://www.googleapis.com/auth/youtube": "manage channel",
    "https://www.googleapis.com/auth/youtube.force-ssl": "manage videos, comments, captions",
    "https://www.googleapis.com/auth/youtube.readonly": "read channel",
    "https://www.googleapis.com/auth/youtube.upload": "upload videos",
    "https://www.googleapis.com/auth/yt-analytics.readonly": "read analytics",
    "https://www.googleapis.com/auth/yt-analytics-monetary.readonly": "read revenue analytics",
}


@dataclass(frozen=True)
class TokenStatus:
    """Snapshot of a local OAuth token file and its scopes."""

    path: Path
    exists: bool
    valid: bool
    expired: bool
    has_refresh_token: bool
    scopes: tuple[str, ...]
    expiry: datetime | None

    @property
    def scope_labels(self) -> tuple[str, ...]:
        return tuple(SCOPE_LABELS.get(scope, scope) for scope in self.scopes)


def _describe_scopes(scopes: tuple[str, ...] | list[str]) -> str:
    labels = [SCOPE_LABELS.get(scope, scope) for scope in scopes]
    return ", ".join(labels) if labels else "(none recorded)"


def inspect_client_secrets(path: Path) -> str:
    """Validate the OAuth client file and return its client type."""
    if not path.exists():
        raise ConfigurationError(
            f"OAuth client secrets not found at {path}. Create a Desktop app OAuth client "
            "in Google Cloud Console, download the JSON, and save it there "
            "(or set YTSTUDIO_CLIENT_SECRETS)."
        )
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigurationError(f"cannot parse OAuth client secrets at {path}: {exc}") from exc

    if "installed" in payload:
        return "installed"
    if "web" in payload:
        raise ConfigurationError(
            "the OAuth client is a Web application, not a Desktop app. Create a "
            "'Desktop app' client so the loopback OAuth flow works without a hosted redirect URI."
        )
    raise ConfigurationError(
        f"{path} does not look like a Google OAuth client secret file "
        "(expected a top-level 'installed' key)."
    )


def token_status(settings: Settings | None = None) -> TokenStatus:
    settings = settings or get_settings()
    path = settings.resolved_token_path
    if not path.exists():
        return TokenStatus(path, False, False, False, False, (), None)

    try:
        credentials = Credentials.from_authorized_user_file(str(path))
    except (OSError, ValueError):
        return TokenStatus(path, True, False, False, False, (), None)

    expiry = getattr(credentials, "expiry", None)
    return TokenStatus(
        path=path,
        exists=True,
        valid=bool(credentials.valid),
        expired=bool(credentials.expired),
        has_refresh_token=bool(credentials.refresh_token),
        scopes=tuple(credentials.scopes or ()),
        expiry=expiry,
    )


def _write_credentials(credentials: Credentials, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        os.chmod(path.parent, 0o700)

    payload = credentials.to_json()
    fd, tmp_name = tempfile.mkstemp(prefix=".token-", suffix=".json", dir=path.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def load_credentials(settings: Settings | None = None, *, refresh: bool = True) -> Credentials:
    """Load a usable token, refreshing it in place when needed."""
    settings = settings or get_settings()
    path = settings.resolved_token_path

    with _TOKEN_LOCK:
        if not path.exists():
            raise NotAuthenticatedError(
                f"no OAuth token at {path}. Run `ytstudio auth` once to authorize the channel."
            )
        try:
            credentials = Credentials.from_authorized_user_file(str(path))
        except (OSError, ValueError) as exc:
            raise NotAuthenticatedError(
                f"cannot read the OAuth token at {path}: {exc}. Re-run `ytstudio auth`."
            ) from exc

        if not credentials.valid:
            if not refresh:
                raise NotAuthenticatedError(
                    "the OAuth token is expired. Run `ytstudio auth` or `ytstudio doctor`."
                )
            if not credentials.refresh_token:
                raise NotAuthenticatedError(
                    "the OAuth token has expired and has no refresh token. Re-run `ytstudio auth`."
                )
            try:
                credentials.refresh(Request())
            except RefreshError as exc:
                raise NotAuthenticatedError(
                    "the OAuth token could not be refreshed (it may be revoked or the client "
                    f"secret may have changed): {exc}. Re-run `ytstudio auth`."
                ) from exc
            _write_credentials(credentials, path)
            logger.debug("refreshed OAuth token at %s", path)

        return credentials


def run_oauth_flow(
    settings: Settings | None = None,
    *,
    open_browser: bool = True,
    port: int = 0,
) -> Credentials:
    settings = settings or get_settings()
    secrets_path = settings.resolved_client_secrets_path
    inspect_client_secrets(secrets_path)

    flow = InstalledAppFlow.from_client_secrets_file(str(secrets_path), list(settings.scopes))
    credentials = flow.run_local_server(
        host="127.0.0.1",
        port=port,
        open_browser=open_browser,
        access_type="offline",
        prompt="consent",
        authorization_prompt_message=(
            "Open this URL in a browser on this machine to authorize YouTube access:\n{url}\n"
        ),
        success_message="Authorization complete. You can close this browser tab.",
    )

    if not credentials.refresh_token:
        logger.warning("Google did not return a refresh token; re-run auth if the token expires")

    _write_credentials(credentials, settings.resolved_token_path)
    return credentials


def describe_auth(settings: Settings | None = None) -> str:
    settings = settings or get_settings()
    status = token_status(settings)
    lines = [
        f"account: {settings.account_label}",
        f"client secrets: {settings.resolved_client_secrets_path} "
        f"({'found' if settings.resolved_client_secrets_path.exists() else 'missing'})",
        f"token: {status.path} ({'found' if status.exists else 'missing'})",
        f"scope profile: {settings.scopes_profile}",
    ]
    if status.exists:
        lines.append(f"token valid: {status.valid} (expired: {status.expired})")
        lines.append(f"refresh token: {status.has_refresh_token}")
        lines.append(f"expiry: {status.expiry.isoformat() if status.expiry else 'unknown'}")
        lines.append(f"granted scopes: {_describe_scopes(status.scopes)}")
    else:
        lines.append("run `ytstudio auth` to create a token")
    lines.append(f"read-only mode: {settings.read_only}")
    return "\n".join(lines)
