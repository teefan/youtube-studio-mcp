"""Video listing, uploads (including Shorts), metadata updates, and deletion."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from googleapiclient.http import MediaFileUpload
from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.api.client import VIDEO_PARTS
from youtube_studio_mcp.errors import ToolInputError, YouTubeStudioError
from youtube_studio_mcp.formatting import (
    format_duration,
    format_number,
    table,
    truncate,
    utf16_len,
    video_url,
)
from youtube_studio_mcp.languages import normalize_language_code
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.media import (
    MediaInfo,
    describe_media,
    probe_media,
    validate_thumbnail_path,
    validate_video_path,
)
from youtube_studio_mcp.tools.common import DESTRUCTIVE_TOOL, READ_TOOL, WRITE_TOOL, guarded

ALLOWED_PRIVACY = {"private", "unlisted", "public"}
ALLOWED_LICENSES = {"youtube", "creativeCommon"}


def _validate_privacy(value: str) -> str:
    privacy = (value or "").strip().lower()
    if privacy not in ALLOWED_PRIVACY:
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
            if title_length > 100:
                raise ToolInputError(
                    f"localized title for {language!r} is {title_length} UTF-16 code "
                    "units; YouTube allows at most 100"
                )
            entry["title"] = title
        if "description" in fields:
            description = str(fields["description"])
            if utf16_len(description) > 5000:
                raise ToolInputError(
                    f"localized description for {language!r} exceeds YouTube's "
                    "5,000-character limit"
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


def thumbnail_readiness(video: dict) -> str | None:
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
    title = (title or "").strip()
    if not title:
        raise ToolInputError("title is required")
    title_length = utf16_len(title)
    if title_length > 100:
        raise ToolInputError(
            f"title is {title_length} UTF-16 code units; YouTube allows at most 100"
        )
    description = description or ""
    if utf16_len(description) > 5000:
        raise ToolInputError("description exceeds YouTube's 5,000-character limit")

    clean_tags = [str(tag).strip() for tag in (tags or []) if str(tag).strip()]
    if clean_tags and sum(utf16_len(tag) for tag in clean_tags) + len(clean_tags) - 1 > 500:
        raise ToolInputError("tags exceed YouTube's 500-character limit")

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


def _video_title(video: dict) -> str:
    return str(video.get("snippet", {}).get("title") or "(untitled)")


def _summary(video: dict, *, description_limit: int = 4000) -> str:
    snippet = video.get("snippet", {})
    stats = video.get("statistics", {})
    status = video.get("status", {})
    content = video.get("contentDetails", {})
    video_id = str(video.get("id", ""))
    lines = [
        f"# {_video_title(video)}",
        f"ID: {video_id}",
        f"URL: {video_url(video_id)}",
        f"Published: {snippet.get('publishedAt', '-')}",
        f"Privacy: {status.get('privacyStatus', '-')}"
        + (f" (scheduled {status['publishAt']})" if status.get("publishAt") else ""),
        f"Upload status: {status.get('uploadStatus', '-')}",
        f"Duration: {format_duration(content.get('duration'))}",
        f"Views: {format_number(stats.get('viewCount'))} | "
        f"Likes: {format_number(stats.get('likeCount'))} | "
        f"Comments: {format_number(stats.get('commentCount'))}",
        f"Category: {snippet.get('categoryId', '-')} | "
        f"Made for kids: {status.get('madeForKids', status.get('selfDeclaredMadeForKids', '-'))}",
    ]
    processing = video.get("processingDetails") or {}
    if processing.get("processingStatus"):
        lines.append(f"Processing: {processing['processingStatus']}")
    if processing.get("processingFailureReason"):
        lines.append(f"Processing failure: {processing['processingFailureReason']}")
    if status.get("failureReason"):
        lines.append(f"Upload failure: {status['failureReason']}")
    if status.get("rejectionReason"):
        lines.append(f"Rejection reason: {status['rejectionReason']}")
    recording = video.get("recordingDetails") or {}
    if recording.get("recordingDate"):
        lines.append(f"Recording date: {recording['recordingDate']}")
    if status.get("license"):
        lines.append(f"License: {status['license']}")
    if snippet.get("tags"):
        lines.append(f"Tags: {', '.join(snippet['tags'])}")
    if snippet.get("defaultLanguage"):
        lines.append(f"Default language: {snippet['defaultLanguage']}")
    if video.get("localizations"):
        lines.append(f"Localizations: {', '.join(sorted(video['localizations']))}")
    thumbnails = snippet.get("thumbnails") or {}
    best = thumbnails.get("maxres") or thumbnails.get("high") or thumbnails.get("default") or {}
    if best.get("url"):
        lines.append(f"Thumbnail: {best['url']}")

    description = snippet.get("description") or ""
    if description:
        if len(description) > description_limit:
            description = description[:description_limit].rstrip() + "\n… (truncated)"
        lines.extend(["", "## Description", description])
    return "\n".join(lines)


def format_upload_result(response: dict, info: MediaInfo, privacy: str) -> str:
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


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_list_videos(limit: int = 20, page_token: str = "") -> str:
        """List recent uploads in reverse-chronological order (newest first).

        Args:
            limit: Number of videos to return (1-200, default 20).
            page_token: Opaque token from a previous call to fetch the next page.

        Uses the channel's uploads playlist, not search.list, so it costs 1
        quota unit per 50 videos instead of the scarce search bucket.
        """
        limit = max(1, min(int(limit), 200))
        videos, next_token = ctx.api.fetch_uploads(limit, page_token or None)
        if not videos:
            return "No videos found on this channel."
        rows = []
        for video in videos:
            snippet = video.get("snippet", {})
            status = video.get("status", {})
            stats = video.get("statistics", {})
            rows.append(
                [
                    video.get("id", "-"),
                    str(snippet.get("publishedAt", ""))[:10] or "-",
                    status.get("privacyStatus", "-"),
                    format_duration(video.get("contentDetails", {}).get("duration")),
                    format_number(stats.get("viewCount")),
                    format_number(stats.get("likeCount")),
                    format_number(stats.get("commentCount")),
                    truncate(_video_title(video), 70),
                ]
            )
        lines = [
            f"# Recent uploads ({len(videos)} shown)",
            table(
                ["ID", "Published", "Privacy", "Duration", "Views", "Likes", "Comments", "Title"],
                rows,
            ),
        ]
        if next_token:
            lines.append(f"\nNext page token: `{next_token}`")
        lines.append("\nCall `youtube_get_video` with an ID for full metadata.")
        return "\n".join(lines)

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_get_video(video_id: str, description_limit: int = 4000) -> str:
        """Get full metadata and statistics for one video owned by the channel.

        Args:
            video_id: The 11-character YouTube video ID.
            description_limit: Truncate the description at this many characters.
        """
        video_id = (video_id or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        response = ctx.api.execute(
            "videos.list",
            ctx.api.youtube()
            .videos()
            .list(
                part=VIDEO_PARTS + ",localizations,processingDetails,recordingDetails",
                id=video_id,
            ),
            detail=video_id,
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no video found with ID {video_id!r}")
        return _summary(items[0], description_limit=max(0, min(int(description_limit), 20000)))

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_search_channel(query: str, limit: int = 10) -> str:
        """Search the authenticated channel's videos by title/description.

        Prefer `youtube_list_videos` for browsing. This uses search.list, which
        has a separate, small daily bucket (100 calls/day by default).

        Args:
            query: Words to find in the channel's videos.
            limit: Maximum results (1-50, default 10).
        """
        query = (query or "").strip()
        if not query:
            raise ToolInputError("query is required")
        limit = max(1, min(int(limit), 50))
        items = ctx.api.find_channel_videos(query, limit)
        if not items:
            return f"No channel videos matched {query!r}."
        rows = []
        for item in items:
            video_id = item.get("id", {}).get("videoId", "-")
            snippet = item.get("snippet", {})
            rows.append(
                [
                    video_id,
                    str(snippet.get("publishedAt", ""))[:10],
                    truncate(snippet.get("title"), 80),
                    f"https://www.youtube.com/watch?v={video_id}",
                ]
            )
        return (
            f"# Search results for {query!r}\n"
            + table(["ID", "Published", "Title", "URL"], rows)
            + "\n\nNote: search.list uses the separate 100/day search bucket."
        )

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_probe_media(file_path: str) -> str:
        """Inspect a local video file before uploading (duration, aspect, codecs).

        Uses ffprobe when available and adds a Shorts hint: square or vertical
        videos up to 3 minutes are treated as Shorts by YouTube. No API call.
        """
        path = validate_video_path(file_path, ctx.settings)
        info = probe_media(path)
        lines = [describe_media(info)]
        if info.likely_short is True:
            lines.append("Shorts hint: likely a Short (vertical/square and ≤ 3 minutes).")
        elif info.likely_short is False and (
            info.duration_seconds is not None and info.duration_seconds > 180
        ):
            lines.append("Shorts hint: longer than 3 minutes, so this will be a regular video.")
        elif info.likely_short is False:
            lines.append("Shorts hint: landscape video, so this will be a regular video.")
        else:
            lines.append("Shorts hint: unknown (install ffprobe for duration/aspect detection).")
        return "\n".join(lines)

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_upload_video(
        file_path: str,
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        privacy_status: str | None = None,
        publish_at: str = "",
        made_for_kids: bool | None = None,
        category_id: str = "",
        license: str = "",
        embeddable: bool = True,
        public_stats_viewable: bool = True,
        contains_synthetic_media: bool | None = None,
        default_language: str = "",
        default_audio_language: str = "",
        localizations: dict[str, dict[str, str]] | None = None,
        recording_date: str = "",
        background: bool = False,
        notify_subscribers: bool = True,
        confirm_public: bool = False,
    ) -> str:
        """Upload a video or Short with resumable upload.

        YouTube classifies Shorts automatically: upload a vertical/square file
        up to 3 minutes and it appears in the Shorts feed. The default privacy
        is `private`; pass confirm_public=True to publish immediately. For a
        scheduled release, set privacy_status="private" and publish_at.

        Common category IDs: 1 Film & Animation, 2 Autos & Vehicles, 10 Music,
        15 Pets & Animals, 17 Sports, 19 Travel & Events, 20 Gaming,
        22 People & Blogs (default), 23 Comedy, 24 Entertainment,
        25 News & Politics, 26 Howto & Style, 27 Education, 28 Science & Tech.

        Args:
            file_path: Local video file (mp4, mov, webm, etc.).
            title: Video title (max 100 characters).
            description: Description (max 5,000 characters).
            tags: Optional list of tags (total max 500 characters).
            privacy_status: private (default), unlisted, or public.
            publish_at: Optional ISO 8601 time with timezone, e.g. 2026-12-20T19:00:00+07:00.
            made_for_kids: Required legal audience declaration. Pass True if the
                video is made for kids, False otherwise. There is no default.
            category_id: Numeric category ID (default from settings, usually 22).
            license: youtube (standard) or creativeCommon.
            embeddable: Allow embedding (default True).
            public_stats_viewable: Show extended public stats (default True).
            contains_synthetic_media: Disclose realistic altered/synthetic content.
            default_language: BCP-47 language code, e.g. vi. Required when
                localizations are provided.
            default_audio_language: BCP-47 code for the original audio language.
            localizations: Optional map of language code to {"title": ...,
                "description": ...} for translated metadata, e.g.
                {"en": {"title": "...", "description": "..."}}.
            recording_date: Optional ISO 8601 shoot date/time, e.g. 2026-10-15
                or 2026-10-15T14:30:00+07:00.
            background: Run the upload in a background job and return a job ID.
                Use this for large 4K masters; poll with `youtube_upload_status`.
            notify_subscribers: Notify subscribers (default True).
            confirm_public: Required when privacy_status is public.
        """
        if made_for_kids is None:
            raise ToolInputError(
                "made_for_kids must be set explicitly to true or false. It is a legal "
                "audience declaration; decide it for this video before uploading."
            )
        path = validate_video_path(file_path, ctx.settings)
        privacy = _validate_privacy(privacy_status or ctx.settings.default_privacy)
        if privacy == "public" and not confirm_public:
            raise ToolInputError(
                "refusing to publish publicly without confirm_public=True. Upload as private "
                "first, or pass confirm_public=True after reviewing the metadata."
            )
        body = build_upload_body(
            title=title,
            description=description,
            tags=tags,
            category_id=category_id or ctx.settings.default_category_id,
            privacy_status=privacy,
            publish_at=publish_at,
            made_for_kids=made_for_kids,
            contains_synthetic_media=contains_synthetic_media,
            license=license or None,
            embeddable=embeddable,
            public_stats_viewable=public_stats_viewable,
            default_language=default_language or None,
            default_audio_language=default_audio_language or None,
            localizations=localizations,
            recording_date=recording_date or None,
        )
        info = probe_media(path)
        if background:
            job_id = ctx.uploads.start(
                label=f"{path.name} — {body['snippet']['title']}",
                work=lambda progress: format_upload_result(
                    ctx.api.upload_video(
                        body,
                        info,
                        notify_subscribers=notify_subscribers,
                        progress_callback=progress,
                    ),
                    info,
                    privacy,
                ),
            )
            return (
                "# Upload started\n"
                f"Job: `{job_id}`\n"
                f"File: {path} ({info.size_bytes / 1024**2:.1f} MiB)\n"
                f"Privacy: {privacy}\n"
                "The upload is running in the background; poll "
                f"`youtube_upload_status` with job_id={job_id!r}. "
                "The server process must stay running."
            )
        response = ctx.api.upload_video(body, info, notify_subscribers=notify_subscribers)
        return format_upload_result(response, info, privacy)

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_upload_status(job_id: str = "") -> str:
        """Check a background upload job started with background=True.

        Args:
            job_id: Job ID returned by `youtube_upload_video`; omit to list
                recent jobs in this server process.

        Jobs are process-local. Transient network failures are handled by the
        resumable upload, but restarting the MCP server loses the job. The
        completed result includes the video ID and next publishing steps.
        """
        job_id = (job_id or "").strip()
        if job_id:
            job = ctx.uploads.get(job_id)
            if job is None:
                raise ToolInputError(f"no background upload job with ID {job_id!r}")
            lines = [
                f"# Upload job `{job.id}`",
                f"Status: {job.status}",
                f"Progress: {job.progress}%",
                f"File: {job.label}",
                f"Started: {job.created_at:%Y-%m-%d %H:%M UTC}",
            ]
            if job.finished_at:
                lines.append(f"Finished: {job.finished_at:%Y-%m-%d %H:%M UTC}")
            if job.status == "succeeded":
                lines.extend(["", job.result])
            elif job.status == "failed":
                lines.append(f"\nERROR: {job.error}")
            else:
                lines.append("\nUpload is still running; poll again in a few seconds.")
            return "\n".join(lines)

        jobs = ctx.uploads.list_recent()
        if not jobs:
            return "No background upload jobs in this server process."
        rows = [
            [
                job.id,
                job.status,
                f"{job.progress}%",
                truncate(job.label, 55),
                f"{job.created_at:%Y-%m-%d %H:%M}",
            ]
            for job in jobs
        ]
        return (
            "# Background upload jobs\n"
            + table(["Job", "Status", "Progress", "File", "Created"], rows)
            + "\n\nPoll one with `youtube_upload_status(job_id=...)`."
        )

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_update_video(
        video_id: str,
        title: str | None = None,
        description: str | None = None,
        tags: list[str] | None = None,
        category_id: str | None = None,
        default_language: str | None = None,
        default_audio_language: str | None = None,
        recording_date: str | None = None,
        privacy_status: str | None = None,
        publish_at: str | None = None,
        made_for_kids: bool | None = None,
        license: str | None = None,
        embeddable: bool | None = None,
        public_stats_viewable: bool | None = None,
        contains_synthetic_media: bool | None = None,
        confirm_public: bool = False,
    ) -> str:
        """Update metadata on an existing video without clearing other fields.

        Only the arguments you provide are changed; the tool reads the current
        snippet/status and preserves the rest. Changing privacy to public needs
        confirm_public=True. To clear tags or the description, pass an empty
        list/string. Scheduling requires privacy_status="private".

        Use default_language to set the primary metadata language before adding
        translations with `youtube_set_localizations`. Use recording_date to set
        the shoot date (ISO 8601; date-only values become UTC midnight).

        Note: YouTube's containsSyntheticMedia is write-only and is not returned
        by videos.list. Whenever you change any status field, you must pass
        contains_synthetic_media explicitly (True or False); otherwise the tool
        refuses the update so the disclosure decision is always visible.
        """
        video_id = (video_id or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")

        requested = {
            "title": title,
            "description": description,
            "tags": tags,
            "category_id": category_id,
            "default_language": default_language,
            "default_audio_language": default_audio_language,
            "recording_date": recording_date,
            "privacy_status": privacy_status,
            "publish_at": publish_at,
            "made_for_kids": made_for_kids,
            "license": license,
            "embeddable": embeddable,
            "public_stats_viewable": public_stats_viewable,
            "contains_synthetic_media": contains_synthetic_media,
        }
        if not any(value is not None for value in requested.values()):
            raise ToolInputError("provide at least one field to update")
        normalized_recording = None
        if recording_date is not None:
            normalized_recording = _normalize_recording_date(recording_date)
            if not normalized_recording:
                raise ToolInputError(
                    "recording_date cannot be empty; omit it to leave the existing value"
                )

        current_response = ctx.api.execute(
            "videos.list",
            ctx.api.youtube().videos().list(part="snippet,status", id=video_id),
            detail=video_id,
        )
        items = current_response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no video found with ID {video_id!r}")
        current = items[0]
        current_snippet = current.get("snippet", {})
        current_status = current.get("status", {})

        snippet = {
            key: current_snippet[key]
            for key in (
                "title",
                "description",
                "tags",
                "categoryId",
                "defaultLanguage",
                "defaultAudioLanguage",
            )
            if key in current_snippet
        }
        if title is not None:
            if not title.strip():
                raise ToolInputError("title cannot be empty")
            title_length = utf16_len(title)
            if title_length > 100:
                raise ToolInputError(
                    f"title is {title_length} UTF-16 code units; YouTube allows at most 100"
                )
            snippet["title"] = title.strip()
        if description is not None:
            if utf16_len(description) > 5000:
                raise ToolInputError("description exceeds 5,000 characters")
            snippet["description"] = description
        if tags is not None:
            clean_tags = [str(tag).strip() for tag in tags if str(tag).strip()]
            if clean_tags and sum(utf16_len(tag) for tag in clean_tags) + len(clean_tags) - 1 > 500:
                raise ToolInputError("tags exceed YouTube's 500-character limit")
            snippet["tags"] = clean_tags
        if category_id is not None:
            if not str(category_id).isdigit():
                raise ToolInputError("category_id must be numeric")
            snippet["categoryId"] = str(category_id)
        if default_language is not None:
            snippet["defaultLanguage"] = normalize_language_code(default_language)
        if default_audio_language is not None:
            snippet["defaultAudioLanguage"] = normalize_language_code(default_audio_language)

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
        status: dict[str, Any] = {}
        if status_changes:
            status = {
                key: current_status[key]
                for key in (
                    "privacyStatus",
                    "selfDeclaredMadeForKids",
                    "license",
                    "embeddable",
                    "publicStatsViewable",
                    "publishAt",
                )
                if key in current_status
            }
            if privacy_status is not None:
                status["privacyStatus"] = _validate_privacy(privacy_status)
            effective_privacy = status.get("privacyStatus", "private")
            if effective_privacy == "public" and not confirm_public:
                raise ToolInputError(
                    "refusing to make the video public without confirm_public=True"
                )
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

        parts = "snippet,status" if status_changes else "snippet"
        body: dict[str, Any] = {"id": video_id, "snippet": snippet}
        if status_changes:
            body["status"] = status
        if normalized_recording:
            body["recordingDetails"] = {"recordingDate": normalized_recording}
            parts += ",recordingDetails"
        response = ctx.api.execute(
            "videos.update",
            ctx.api.youtube().videos().update(part=parts, body=body),
            detail=video_id,
        )

        changed = [name for name, value in requested.items() if value is not None]
        lines = [
            "# Video updated",
            f"ID: {video_id}",
            f"URL: {video_url(video_id)}",
            f"Changed: {', '.join(changed)}",
            f"Privacy: {response.get('status', {}).get('privacyStatus', '-')}",
        ]
        if response.get("status", {}).get("publishAt"):
            lines.append(f"Scheduled for: {response['status']['publishAt']}")
        return "\n".join(lines)

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_set_localizations(
        video_id: str,
        localizations: dict[str, dict[str, str]],
    ) -> str:
        """Add or update translated titles/descriptions for a video.

        Keys are BCP-47 language codes such as "en", "vi", or "zh-Hant". Each
        value may contain a "title", a "description", or both. This tool reads
        the existing translations, merges the provided fields, and sends the
        complete map so other languages are not dropped.

        The video must already have a default language. Set it first with
        `youtube_update_video(default_language=...)` if needed.

        Args:
            video_id: The YouTube video ID.
            localizations: Map of language code to {"title": ..., "description": ...}.
        """
        video_id = (video_id or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        updates = normalize_localizations(localizations)
        if not updates:
            raise ToolInputError("localizations must contain at least one language")

        response = ctx.api.execute(
            "videos.list",
            ctx.api.youtube().videos().list(part="snippet,localizations", id=video_id),
            detail=video_id,
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no video found with ID {video_id!r}")
        video = items[0]
        default_language = str(video.get("snippet", {}).get("defaultLanguage") or "")
        if not default_language:
            raise ToolInputError(
                "this video has no default language. Set it first with "
                "youtube_update_video(default_language='vi') before adding localizations."
            )

        merged = merge_localizations(video.get("localizations"), updates)
        updated = ctx.api.execute(
            "videos.update",
            ctx.api.youtube()
            .videos()
            .update(
                part="localizations",
                body={"id": video_id, "localizations": merged},
            ),
            detail=video_id,
        )
        result = updated.get("localizations") or merged
        rows = [
            [language, truncate(value.get("title", "(no localized title)"), 60)]
            for language, value in sorted(result.items())
        ]
        lines = [
            f"# Localizations updated for {video_id}",
            f"Default language: {default_language}",
            table(["Language", "Title"], rows),
            "Other languages were preserved. Use `youtube_get_video` to verify.",
        ]
        return "\n".join(lines)

    @mcp.tool(annotations=DESTRUCTIVE_TOOL)
    @guarded
    def youtube_delete_video(video_id: str, confirm: bool = False) -> str:
        """Permanently delete a video. Requires confirm=True.

        The first call without confirm returns a preview so a human/agent can
        verify the title. YouTube Data API deletion is permanent (there is no
        Studio trash equivalent through this API).
        """
        video_id = (video_id or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        response = ctx.api.execute(
            "videos.list",
            ctx.api.youtube().videos().list(part="snippet,status", id=video_id),
            detail=video_id,
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no video found with ID {video_id!r}")
        video = items[0]
        if not confirm:
            return (
                f"Preview: would permanently delete {video_id} — {_video_title(video)!r} "
                f"(privacy: {video.get('status', {}).get('privacyStatus', '-')}).\n"
                "Call again with confirm=True to delete. This cannot be undone."
            )
        ctx.api.execute(
            "videos.delete",
            ctx.api.youtube().videos().delete(id=video_id),
            detail=video_id,
        )
        return f"Deleted video {video_id} — {_video_title(video)!r}. This is permanent."

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_set_thumbnail(video_id: str, image_path: str) -> str:
        """Set a custom thumbnail (JPG/PNG, max 2 MiB, 1280x720 recommended).

        The video must finish processing first; for Shorts, YouTube may silently
        ignore a thumbnail set before processing succeeds. The tool refuses while
        processing is still in progress. The channel must be verified for custom
        thumbnails, and changes can take a few minutes to appear.
        """
        video_id = (video_id or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        path = validate_thumbnail_path(image_path, ctx.settings)
        video_response = ctx.api.execute(
            "videos.list",
            ctx.api.youtube().videos().list(part="processingDetails,status", id=video_id),
            detail=video_id,
        )
        items = video_response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no video found with ID {video_id!r}")
        blocking = thumbnail_readiness(items[0])
        if blocking:
            raise YouTubeStudioError(blocking)
        media = MediaFileUpload(
            str(path), mimetype="image/jpeg" if path.suffix.lower() != ".png" else "image/png"
        )
        response = ctx.api.execute(
            "thumbnails.set",
            ctx.api.youtube().thumbnails().set(videoId=video_id, media_body=media),
            detail=video_id,
        )
        items = response.get("items") or []
        lines = [
            f"Thumbnail set for {video_id} — {video_url(video_id)}",
            f"Source: {path} ({path.stat().st_size / 1024:.0f} KiB)",
        ]
        if items:
            lines.append(f"Default thumbnail URL: {items[0].get('url', '-')}")
        lines.append("Propagation can take a few minutes.")
        return "\n".join(lines)
