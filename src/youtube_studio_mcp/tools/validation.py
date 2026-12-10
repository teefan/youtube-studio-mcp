"""Local validation of a vlog publish package before spending upload quota."""

from __future__ import annotations

import re
from pathlib import Path

from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.formatting import table, truncate, utf16_len
from youtube_studio_mcp.languages import infer_caption_language, normalize_language_code
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.media import (
    describe_media,
    probe_media,
    validate_caption_path,
    validate_thumbnail_path,
    validate_video_path,
)
from youtube_studio_mcp.tools.common import READ_TOOL, guarded
from youtube_studio_mcp.tools.videos import normalize_localizations

CHAPTER_RE = re.compile(r"^\s*(?:(\d{1,2}):)?(\d{1,2}):(\d{2})(?=\s|$)", re.MULTILINE)
MAX_VIDEO_SECONDS = 12 * 60 * 60


def parse_chapter_seconds(description: str) -> list[int]:
    """Return chapter start times in seconds from timestamp lines."""
    stamps: list[int] = []
    for match in CHAPTER_RE.finditer(description or ""):
        hour = int(match.group(1) or 0)
        minute = int(match.group(2))
        second = int(match.group(3))
        if minute >= 60 or second >= 60:
            continue
        stamps.append(hour * 3600 + minute * 60 + second)
    return stamps


def validate_chapters(description: str) -> tuple[list[str], list[str]]:
    """Validate YouTube chapter rules: first at 0:00, 3+, increasing, 10s+."""
    errors: list[str] = []
    warnings: list[str] = []
    stamps = parse_chapter_seconds(description)
    if not stamps:
        warnings.append("No chapter timestamps found; chapters are optional but recommended.")
        return errors, warnings
    if len(stamps) < 3:
        errors.append("YouTube chapters require at least 3 timestamps.")
    if stamps[0] != 0:
        errors.append("The first chapter must start at 00:00.")
    for previous, current in zip(stamps, stamps[1:], strict=False):
        if current <= previous:
            errors.append(
                f"Chapter timestamps must strictly increase ({previous}s then {current}s)."
            )
        elif current - previous < 10:
            errors.append(f"Chapter at {current}s is shorter than 10 seconds.")
    return errors, warnings


def validate_metadata(
    title: str,
    description: str,
    tags: list[str] | None,
    alt_titles: list[str] | None,
) -> list[str]:
    """Validate YouTube title/description/tag limits in UTF-16 units."""
    errors: list[str] = []
    title = (title or "").strip()
    title_units = utf16_len(title)
    if not title:
        errors.append("title is required")
    elif title_units > 100:
        errors.append(f"title is {title_units} UTF-16 units; limit is 100")
    description_units = utf16_len(description or "")
    if description_units > 5000:
        errors.append(f"description is {description_units} UTF-16 units; limit is 5,000")
    clean_tags = [str(tag).strip() for tag in (tags or []) if str(tag).strip()]
    if clean_tags:
        tag_units = sum(utf16_len(tag) for tag in clean_tags) + len(clean_tags) - 1
        if tag_units > 500:
            errors.append(f"tags are {tag_units} UTF-16 units; limit is 500")
    for index, alt in enumerate(alt_titles or [], 1):
        alt = str(alt).strip()
        if not alt:
            errors.append(f"alt title {index} is empty")
        elif utf16_len(alt) > 100:
            errors.append(f"alt title {index} is {utf16_len(alt)} UTF-16 units; limit is 100")
    return errors


def _aspect_ok(width: int, height: int) -> bool:
    ratio = width / height
    return abs(ratio - 16 / 9) <= 0.05 or abs(ratio - 9 / 16) <= 0.05


def _thumbnail_check(path: str, settings) -> tuple[str, str]:
    try:
        file_path = validate_thumbnail_path(path, settings)
        info = probe_media(file_path)
    except (ToolInputError, OSError) as exc:
        return "FAIL", str(exc)
    if not info.width or not info.height:
        return "WARN", "dimensions unavailable (install ffprobe to check aspect)"
    if not _aspect_ok(info.width, info.height):
        return "FAIL", f"{info.width}x{info.height} is not 16:9 or 9:16"
    if min(info.width, info.height) < 720:
        return "WARN", f"{info.width}x{info.height} is below 720px on the short side"
    return "PASS", f"{info.width}x{info.height}, {info.size_bytes / 1024:.0f} KiB"


def _video_check(path: str, settings) -> str:
    try:
        file_path = validate_video_path(path, settings)
        info = probe_media(file_path)
    except (ToolInputError, OSError) as exc:
        return f"FAIL: {exc}"
    if info.duration_seconds is not None and info.duration_seconds > MAX_VIDEO_SECONDS:
        return "FAIL: longer than YouTube's 12-hour limit"
    return f"PASS: {describe_media(info)}"


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_validate_publish_package(
        title: str,
        description: str = "",
        tags: list[str] | None = None,
        alt_titles: list[str] | None = None,
        video_path: str = "",
        thumbnail_paths: list[str] | None = None,
        caption_paths: list[str] | None = None,
        localizations: dict[str, dict[str, str]] | None = None,
        default_language: str = "",
    ) -> str:
        """Check a vlog publish package against YouTube limits before uploading.

        Validates title variants (UTF-16), description/tag limits, chapters in
        the description, video duration/size, thumbnail aspect ratios, caption
        filenames/languages, and localization metadata. This is a local tool and
        makes no YouTube API calls, so it costs no quota.

        Args:
            title: Primary title.
            description: Description containing the chapter timestamps.
            tags: Optional tag list.
            alt_titles: Optional 2-3 A/B title variants.
            video_path: Optional final video path.
            thumbnail_paths: Optional 16:9 or 9:16 thumbnail files.
            caption_paths: Optional .vi_VN / .en_US / .zh_TW subtitle files.
            localizations: Optional translated titles/descriptions.
            default_language: Primary metadata language (required with localizations).
        """
        checks: list[list[str]] = []

        def add(check: str, status: str, detail: str) -> None:
            checks.append([check, status, truncate(detail, 320)])

        title_units = utf16_len((title or "").strip())
        add(
            "Title",
            "PASS" if 0 < title_units <= 100 else "FAIL",
            f"{title_units}/100 UTF-16 units",
        )
        description_units = utf16_len(description or "")
        add(
            "Description",
            "PASS" if description_units <= 5000 else "FAIL",
            f"{description_units}/5,000 UTF-16 units",
        )
        clean_tags = [str(tag).strip() for tag in (tags or []) if str(tag).strip()]
        tag_units = (
            sum(utf16_len(tag) for tag in clean_tags) + len(clean_tags) - 1 if clean_tags else 0
        )
        add(
            "Tags",
            "PASS" if tag_units <= 500 else "FAIL",
            f"{tag_units}/500 UTF-16 units",
        )
        for index, alt in enumerate(alt_titles or [], 1):
            alt_units = utf16_len(str(alt).strip())
            add(
                f"Alt title {index}",
                "PASS" if 0 < alt_units <= 100 else "FAIL",
                f"{alt_units}/100 UTF-16 units",
            )

        chapter_errors, chapter_warnings = validate_chapters(description)
        for message in chapter_errors:
            add("Chapters", "FAIL", message)
        for message in chapter_warnings:
            add("Chapters", "WARN", message)
        if not chapter_errors and not chapter_warnings:
            add("Chapters", "PASS", f"{len(parse_chapter_seconds(description))} chapters")

        if video_path:
            video_result = _video_check(video_path, ctx.settings)
            status, _, detail = video_result.partition(": ")
            add("Video", status, detail)
        else:
            add("Video", "WARN", "no video_path supplied")

        thumbnails = thumbnail_paths or []
        if not thumbnails:
            add("Thumbnails", "WARN", "no thumbnail_paths supplied")
        for raw in thumbnails:
            status, detail = _thumbnail_check(str(raw), ctx.settings)
            add(f"Thumbnail {Path(str(raw)).name}", status, detail)

        captions = caption_paths or []
        if not captions:
            add("Captions", "WARN", "no caption_paths supplied")
        seen_languages: set[str] = set()
        for raw in captions:
            try:
                file_path = validate_caption_path(str(raw), ctx.settings)
                language = infer_caption_language(file_path.name)
            except (ToolInputError, OSError) as exc:
                add(f"Caption {Path(str(raw)).name}", "FAIL", str(exc))
                continue
            if language in seen_languages:
                add(f"Caption {file_path.name}", "FAIL", f"duplicate language {language}")
            else:
                seen_languages.add(language)
                add(f"Caption {file_path.name}", "PASS", language)

        if localizations:
            try:
                clean_localizations = normalize_localizations(localizations)
            except ToolInputError as exc:
                add("Localizations", "FAIL", str(exc))
            else:
                if not default_language:
                    add(
                        "Localizations",
                        "FAIL",
                        "default_language is required when localizations are provided",
                    )
                else:
                    try:
                        normalized_default = normalize_language_code(default_language)
                    except ToolInputError as exc:
                        add("Localizations", "FAIL", str(exc))
                    else:
                        add(
                            "Localizations",
                            "PASS",
                            f"{len(clean_localizations)} languages (default "
                            f"{normalized_default}): " + ", ".join(sorted(clean_localizations)),
                        )
        elif default_language:
            try:
                normalize_language_code(default_language)
            except ToolInputError as exc:
                add("Default language", "FAIL", str(exc))
            else:
                add("Default language", "PASS", default_language)

        statuses = [row[1] for row in checks]
        verdict = "FAIL" if "FAIL" in statuses else ("WARN" if "WARN" in statuses else "PASS")
        counts = {status: statuses.count(status) for status in ("PASS", "WARN", "FAIL")}
        return (
            f"# Publish package validation — {verdict}\n"
            + table(["Check", "Status", "Detail"], checks)
            + f"\n\nSummary: {counts['PASS']} pass, {counts['WARN']} warn, "
            f"{counts['FAIL']} fail. No YouTube API calls were made."
        )
