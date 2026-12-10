"""Error types and friendly translations of Google API failures."""

from __future__ import annotations

import json
from typing import Any

from googleapiclient.errors import HttpError


class YouTubeStudioError(Exception):
    """Base class for expected, user-actionable failures."""


class ConfigurationError(YouTubeStudioError):
    """Client secrets, scopes, or local paths are misconfigured."""


class NotAuthenticatedError(YouTubeStudioError):
    """No usable OAuth token exists."""


class ToolInputError(YouTubeStudioError):
    """A tool argument is invalid before any API call is made."""


_HINTS: dict[str, str] = {
    "quotaExceeded": (
        "The project's daily quota is exhausted. It resets at midnight Pacific Time. "
        "Prefer listing the uploads playlist over search.list, and avoid repeated polling."
    ),
    "uploadLimitExceeded": (
        "This channel has reached the daily upload limit. Try again after midnight Pacific Time."
    ),
    "forbidden": (
        "The authenticated account cannot perform this action. Check that it owns the video "
        "and that the token was authorized with the `manage` scope profile (`ytstudio auth`)."
    ),
    "insufficientPermissions": (
        "The token is missing a required scope. Re-run `ytstudio auth` with the `manage` profile."
    ),
    "invalidCredentials": "The OAuth token is invalid or revoked. Re-run `ytstudio auth`.",
    "authError": "The OAuth token is invalid or revoked. Re-run `ytstudio auth`.",
    "commentsDisabled": "Comments are disabled for this video.",
    "videoNotFound": "No video with that ID is visible to the authenticated account.",
    "channelNotFound": "No channel is associated with the authenticated account.",
    "processingFailure": (
        "YouTube could not process this video. Check the file codec and container."
    ),
    "publisherQuotaExceeded": "The upload quota for this project has been exhausted.",
    "rateLimitExceeded": (
        "Google rate-limited the request. Wait a few seconds and retry; the client already "
        "retries transient 5xx/rate-limit responses a few times."
    ),
    "backupError": "Google had a transient backend error. Retry the request.",
}


def _error_details(exc: HttpError) -> tuple[str, str, str]:
    status = getattr(exc.resp, "status", 0)
    reason = ""
    message = str(exc)
    try:
        payload: Any = json.loads(exc.content.decode("utf-8"))
        error = payload.get("error", {})
        message = error.get("message") or message
        errors = error.get("errors") or []
        if errors:
            reason = errors[0].get("reason") or ""
    except (ValueError, AttributeError, UnicodeDecodeError):
        pass
    return str(status), reason, message


def explain_http_error(exc: HttpError) -> str:
    status, reason, message = _error_details(exc)
    hint = _HINTS.get(reason)
    parts = [f"YouTube API error {status}"]
    if reason:
        parts.append(f"({reason})")
    parts.append(f": {message}")
    if hint:
        parts.append(f"\nHint: {hint}")
    return " ".join(parts)
