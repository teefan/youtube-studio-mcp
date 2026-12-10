"""Pure video metadata, localization, and upload-body helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from youtube_studio_mcp.config import PRIVACY_VALUES
from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.formatting import utf16_len, video_url
from youtube_studio_mcp.languages import normalize_language_code
from youtube_studio_mcp.limits import (
    VIDEO_DESCRIPTION_MAX_UTF16,
    VIDEO_TAGS_MAX_UTF16,
    VIDEO_TITLE_MAX_UTF16,
)
from youtube_studio_mcp.media import MediaInfo, describe_media

ALLOWED_LICENSES = {"youtube", "creativeCommon"}

_SNIPPET_KEYS = (
    "title",
    "description",
    "tags",
    "categoryId",
    "defaultLanguage",
    "defaultAudioLanguage",
)

_STATUS_KEYS = (
    "privacyStatus",
    "selfDeclaredMadeForKids",
    "license",
    "embeddable",
    "publicStatsViewable",
    "publishAt",
)


def _validate_privacy(value: str) -> str:
    privacy = (value or "").strip().lower()
    if privacy not in PRIVACY_VALUES:
        raise ToolInputError("privacy_status must be private, unlisted, or public")
    return privacy


def _normalize_publish_at(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolInputError(
            "publish_at must be an ISO 8601 date-time with a timezone, "
            "for example 2026-12-20T19:00:00+07:00"
        ) from exc
    if parsed.tzinfo is None:
        raise ToolInputError("publish_at must include a timezone offset")
    return parsed.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def _validate_title(title: str) -> str:
    title = (title or "").strip()
    if not title:
        raise ToolInputError("title is required")
    title_length = utf16_len(title)
    if title_length > VIDEO_TITLE_MAX_UTF16:
        raise ToolInputError(
            f"title is {title_length} UTF-16 code units; YouTube allows at most "
            f"{VIDEO_TITLE_MAX_UTF16}"
        )
    return title


def _validate_description(description: str) -> str:
    if utf16_len(description) > VIDEO_DESCRIPTION_MAX_UTF16:
        raise ToolInputError(
            f"description exceeds YouTube's {VIDEO_DESCRIPTION_MAX_UTF16:,}-character limit"
        )
    return description


def _clean_tags(tags: list[str] | None) -> list[str]:
    clean_tags = [str(tag).strip() for tag in (tags or []) if str(tag).strip()]
    tag_units = sum(utf16_len(tag) for tag in clean_tags) + len(clean_tags) - 1
    if clean_tags and tag_units > VIDEO_TAGS_MAX_UTF16:
        raise ToolInputError(f"tags exceed YouTube's {VIDEO_TAGS_MAX_UTF16}-character limit")
    return clean_tags


def _normalize_recording_date(value: str | None) -> str | None:
    """Normalize a recording date to YouTube's RFC 3339 UTC form."""
    value = (value or "").strip()
    if not value:
        return None
    try:
        if len(value) == 10:
            parsed = datetime.fromisoformat(value + "T00:00:00+00:00")
        else:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ToolInputError(
            "recording_date must be ISO 8601, for example 2026-10-15 or 2026-10-15T14:30:00+07:00"
        ) from exc
    if parsed.tzinfo is None:
        raise ToolInputError(
            "recording_date must include a timezone offset unless it is a date-only value"
        )
    return parsed.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def validate_status_update(status_changes: bool, contains_synthetic_media: bool | None) -> None:
    """Protect the write-only AI disclosure when any status field changes."""
    if status_changes and contains_synthetic_media is None:
        raise ToolInputError(
            "contains_synthetic_media cannot be read back from YouTube. Pass it "
            "explicitly as True or False whenever you change status fields, so the "
            "AI/synthetic-content disclosure is a deliberate choice rather than an "
            "invisible default."
        )


def normalize_localizations(
    localizations: dict[str, dict[str, str]] | None,
) -> dict[str, dict[str, str]]:
    """Validate localized titles/descriptions for videos.update/insert."""
    if not localizations:
        return {}
    normalized: dict[str, dict[str, str]] = {}
    for raw_language, fields in localizations.items():
        language = normalize_language_code(str(raw_language))
        if language in normalized:
            raise ToolInputError(f"duplicate localization for language {language!r}")
        if not isinstance(fields, dict):
            raise ToolInputError(f"localization {language!r} must be an object")
        unknown = set(fields) - {"title", "description"}
        if unknown:
            raise ToolInputError(
                f"localization {language!r} has unsupported fields: "
                + ", ".join(sorted(str(key) for key in unknown))
            )
        entry: dict[str, str] = {}
        if "title" in fields:
            title = str(fields["title"])
            if not title.strip():
                raise ToolInputError(f"localized title for {language!r} cannot be empty")
            title_length = utf16_len(title)
            if title_length > VIDEO_TITLE_MAX_UTF16:
                raise ToolInputError(
                    f"localized title for {language!r} is {title_length} UTF-16 code "
                    f"units; YouTube allows at most {VIDEO_TITLE_MAX_UTF16}"
                )
            entry["title"] = title
        if "description" in fields:
            description = str(fields["description"])
            if utf16_len(description) > VIDEO_DESCRIPTION_MAX_UTF16:
                raise ToolInputError(
                    f"localized description for {language!r} exceeds YouTube's "
                    f"{VIDEO_DESCRIPTION_MAX_UTF16:,}-character limit"
                )
            entry["description"] = description
        if not entry:
            raise ToolInputError(f"localization {language!r} needs a title or a description")
        normalized[language] = entry
    return normalized


def merge_localizations(
    current: dict[str, dict[str, str]] | None,
    updates: dict[str, dict[str, str]],
) -> dict[str, dict[str, str]]:
    """Merge updates into existing localizations without dropping languages."""
    merged = {
        str(language): dict(fields)
        for language, fields in (current or {}).items()
        if isinstance(fields, dict)
    }
    for language, fields in updates.items():
        merged.setdefault(language, {}).update(fields)
    return merged


def thumbnail_readiness(video: dict[str, Any]) -> str | None:
    """Return a blocking message while YouTube is still processing a video."""
    details = video.get("processingDetails") or {}
    status = details.get("processingStatus")
    if not status or status == "succeeded":
        return None
    if status in {"failed", "terminated"}:
        reason = details.get("processingFailureReason") or "unknown reason"
        return (
            f"YouTube processing {status} ({reason}). Fix the source file and upload "
            "again before setting a thumbnail."
        )
    return (
        f"YouTube is still processing this video (processingStatus={status}). Wait "
        "until processing succeeds before setting a thumbnail; for Shorts, YouTube "
        "may silently ignore an early thumbnail."
    )


def build_upload_body(
    *,
    title: str,
    description: str,
    tags: list[str] | None,
    category_id: str,
    privacy_status: str,
    publish_at: str | None,
    made_for_kids: bool | None,
    contains_synthetic_media: bool | None,
    license: str | None,
    embeddable: bool,
    public_stats_viewable: bool,
    default_language: str | None,
    default_audio_language: str | None,
    localizations: dict[str, dict[str, str]] | None = None,
    recording_date: str | None = None,
) -> dict[str, Any]:
    """Build a videos.insert body with private-by-default safety checks."""
    title = _validate_title(title)
    description = _validate_description(description or "")
    clean_tags = _clean_tags(tags)

    if made_for_kids is None:
        raise ToolInputError(
            "made_for_kids must be set explicitly to true or false; it is a legal "
            "audience declaration, not something the server should guess."
        )
    if not str(category_id).isdigit():
        raise ToolInputError("category_id must be a numeric YouTube category ID")

    privacy = _validate_privacy(privacy_status)
    publish_at = _normalize_publish_at(publish_at)
    if publish_at and privacy != "private":
        raise ToolInputError("scheduled uploads must stay private until publish_at fires")

    if license and license not in ALLOWED_LICENSES:
        raise ToolInputError("license must be youtube or creativeCommon")

    snippet: dict[str, Any] = {
        "title": title,
        "description": description or "",
        "categoryId": str(category_id),
    }
    if clean_tags:
        snippet["tags"] = clean_tags
    if default_language:
        snippet["defaultLanguage"] = normalize_language_code(default_language)
    if default_audio_language:
        snippet["defaultAudioLanguage"] = normalize_language_code(default_audio_language)
    clean_localizations = normalize_localizations(localizations)
    if clean_localizations and not default_language:
        raise ToolInputError(
            "default_language is required when localizations are provided; YouTube "
            "needs the primary language before it can attach translations"
        )

    status: dict[str, Any] = {
        "privacyStatus": privacy,
        "selfDeclaredMadeForKids": bool(made_for_kids),
        "embeddable": bool(embeddable),
        "publicStatsViewable": bool(public_stats_viewable),
    }
    if publish_at:
        status["publishAt"] = publish_at
    if license:
        status["license"] = license
    if contains_synthetic_media is not None:
        status["containsSyntheticMedia"] = bool(contains_synthetic_media)

    body: dict[str, Any] = {"snippet": snippet, "status": status}
    if clean_localizations:
        body["localizations"] = clean_localizations
    normalized_recording = _normalize_recording_date(recording_date)
    if normalized_recording:
        body["recordingDetails"] = {"recordingDate": normalized_recording}
    return body


def _build_snippet_patch(
    current_snippet: dict[str, Any],
    *,
    title: str | None = None,
    description: str | None = None,
    tags: list[str] | None = None,
    category_id: str | None = None,
    default_language: str | None = None,
    default_audio_language: str | None = None,
) -> dict[str, Any]:
    """Build a snippet part without clearing untouched fields."""
    snippet = {key: current_snippet[key] for key in _SNIPPET_KEYS if key in current_snippet}
    if title is not None:
        snippet["title"] = _validate_title(title)
    if description is not None:
        snippet["description"] = _validate_description(description)
    if tags is not None:
        snippet["tags"] = _clean_tags(tags)
    if category_id is not None:
        if not str(category_id).isdigit():
            raise ToolInputError("category_id must be numeric")
        snippet["categoryId"] = str(category_id)
    if default_language is not None:
        snippet["defaultLanguage"] = normalize_language_code(default_language)
    if default_audio_language is not None:
        snippet["defaultAudioLanguage"] = normalize_language_code(default_audio_language)
    return snippet


def _build_status_patch(
    current_status: dict[str, Any],
    *,
    privacy_status: str | None = None,
    publish_at: str | None = None,
    made_for_kids: bool | None = None,
    license: str | None = None,
    embeddable: bool | None = None,
    public_stats_viewable: bool | None = None,
    contains_synthetic_media: bool | None = None,
    confirm_public: bool = False,
) -> tuple[bool, dict[str, Any]]:
    """Build a status part without clearing untouched fields."""
    status_changes = any(
        value is not None
        for value in (
            privacy_status,
            publish_at,
            made_for_kids,
            license,
            embeddable,
            public_stats_viewable,
            contains_synthetic_media,
        )
    )
    validate_status_update(status_changes, contains_synthetic_media)
    if not status_changes:
        return False, {}

    status = {key: current_status[key] for key in _STATUS_KEYS if key in current_status}
    if privacy_status is not None:
        status["privacyStatus"] = _validate_privacy(privacy_status)
    effective_privacy = status.get("privacyStatus", "private")
    if effective_privacy == "public" and not confirm_public:
        raise ToolInputError("refusing to make the video public without confirm_public=True")
    if publish_at is not None:
        normalized = _normalize_publish_at(publish_at)
        if normalized:
            if effective_privacy != "private":
                raise ToolInputError("scheduled videos must have privacy_status=private")
            status["publishAt"] = normalized
        else:
            status.pop("publishAt", None)
    if status.get("publishAt") and status.get("privacyStatus") != "private":
        raise ToolInputError(
            "this video has a scheduled publish time; keep privacy_status=private "
            "or pass publish_at='' to clear the schedule first"
        )
    if made_for_kids is not None:
        status["selfDeclaredMadeForKids"] = bool(made_for_kids)
    if license is not None:
        if license not in ALLOWED_LICENSES:
            raise ToolInputError("license must be youtube or creativeCommon")
        status["license"] = license
    if embeddable is not None:
        status["embeddable"] = bool(embeddable)
    if public_stats_viewable is not None:
        status["publicStatsViewable"] = bool(public_stats_viewable)
    if contains_synthetic_media is not None:
        status["containsSyntheticMedia"] = bool(contains_synthetic_media)
    return True, status


def format_upload_result(
    response: dict[str, Any],
    info: MediaInfo,
    privacy: str,
) -> str:
    """Render the upload response used by both sync and background jobs."""
    video_id = str(response.get("id", ""))
    status = response.get("status", {})
    lines = [
        "# Upload complete",
        f"ID: {video_id}",
        f"URL: {video_url(video_id)}",
        f"Privacy: {status.get('privacyStatus', privacy)}",
        f"Upload status: {status.get('uploadStatus', 'unknown')}",
    ]
    if status.get("publishAt"):
        lines.append(f"Scheduled for: {status['publishAt']}")
    if status.get("failureReason"):
        lines.append(f"Upload failure: {status['failureReason']}")
    if status.get("rejectionReason"):
        lines.append(f"Rejection reason: {status['rejectionReason']}")
    lines.extend(["", describe_media(info)])
    if info.likely_short is True:
        lines.append(
            "Shorts hint: vertical/square and ≤ 3 minutes — YouTube should treat this as a Short."
        )
    lines.append(
        "\nProcessing can take a few minutes; use `youtube_get_video` to check processing "
        "status. Use `youtube_set_thumbnail` and `youtube_upload_captions` to finish the "
        "publish."
    )
    return "\n".join(lines)
