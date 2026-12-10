from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.languages import (
    infer_caption_language,
    normalize_language_code,
    validate_caption_name,
)
from youtube_studio_mcp.mcp_server import build_server
from youtube_studio_mcp.tools.analytics import (
    REPORT_TZ,
    format_comparison,
    format_report,
    format_totals,
    previous_period,
    resolve_period,
)
from youtube_studio_mcp.tools.comments import (
    _format_thread,
    _set_comment_moderation,
    build_top_level_comment_body,
    validate_list_moderation,
    validate_moderation,
)
from youtube_studio_mcp.tools.common import guarded
from youtube_studio_mcp.tools.playlists import (
    build_playlist_item_update,
    build_playlist_update,
)
from youtube_studio_mcp.tools.validation import (
    metadata_checks,
    parse_chapter_seconds,
    validate_chapters,
)
from youtube_studio_mcp.tools.video_metadata import (
    _build_snippet_patch,
    _build_status_patch,
    _normalize_publish_at,
    _normalize_recording_date,
    _validate_privacy,
    build_upload_body,
    merge_localizations,
    normalize_localizations,
    thumbnail_readiness,
    validate_status_update,
)
from youtube_studio_mcp.tools.videos import _summary


def _upload_body(**overrides):
    payload = {
        "title": "Test video",
        "description": "hello",
        "tags": ["one", "two"],
        "category_id": "22",
        "privacy_status": "private",
        "publish_at": None,
        "made_for_kids": False,
        "contains_synthetic_media": None,
        "license": None,
        "embeddable": True,
        "public_stats_viewable": True,
        "default_language": None,
        "default_audio_language": None,
        "localizations": None,
        "recording_date": None,
    }
    payload.update(overrides)
    return build_upload_body(**payload)


# --------------------------------------------------------- video metadata


def test_build_upload_body_safe_defaults() -> None:
    body = _upload_body()
    assert body["status"]["privacyStatus"] == "private"
    assert body["status"]["selfDeclaredMadeForKids"] is False
    assert body["status"]["embeddable"] is True
    assert body["status"]["publicStatsViewable"] is True
    assert "publishAt" not in body["status"]
    assert body["snippet"]["title"] == "Test video"


def test_build_upload_body_scheduled() -> None:
    body = _upload_body(publish_at="2026-12-20T19:00:00+07:00")
    assert body["status"]["publishAt"] == "2026-12-20T12:00:00Z"


def test_build_upload_body_rejects_public_schedule() -> None:
    with pytest.raises(ToolInputError, match="scheduled uploads must stay private"):
        _upload_body(privacy_status="public", publish_at="2026-12-20T19:00:00+07:00")


def test_build_upload_body_rejects_bad_input() -> None:
    with pytest.raises(ToolInputError, match="title is required"):
        _upload_body(title=" ")
    with pytest.raises(ToolInputError, match="at most 100"):
        _upload_body(title="x" * 101)
    with pytest.raises(ToolInputError, match="5,000"):
        _upload_body(description="x" * 5001)
    with pytest.raises(ToolInputError, match="500-character"):
        _upload_body(tags=["x" * 501])
    with pytest.raises(ToolInputError, match="privacy_status"):
        _validate_privacy("everyone")


def test_build_upload_body_requires_made_for_kids() -> None:
    with pytest.raises(ToolInputError, match="made_for_kids must be set explicitly"):
        _upload_body(made_for_kids=None)


def test_build_upload_body_localizations() -> None:
    body = _upload_body(
        default_language="vi",
        localizations={
            "en": {"title": "Hello", "description": "English description"},
            "zh-Hant": {"title": "你好"},
        },
    )
    assert body["snippet"]["defaultLanguage"] == "vi"
    assert body["localizations"]["en"]["title"] == "Hello"
    assert body["localizations"]["zh-Hant"]["title"] == "你好"
    assert "status" in body

    with pytest.raises(ToolInputError, match="default_language is required"):
        _upload_body(localizations={"en": {"title": "Hello"}})
    with pytest.raises(ToolInputError, match="UTF-16"):
        _upload_body(default_language="vi", localizations={"en": {"title": "😀" * 51}})
    with pytest.raises(ToolInputError, match="unsupported fields"):
        _upload_body(default_language="vi", localizations={"en": {"titel": "typo"}})


def test_normalize_and_merge_localizations() -> None:
    normalized = normalize_localizations(
        {"zh_TW": {"title": "你好"}, "en": {"description": "English"}}
    )
    assert normalized == {
        "zh-Hant": {"title": "你好"},
        "en": {"description": "English"},
    }

    merged = merge_localizations(
        {"en": {"title": "Old", "description": "Keep me"}},
        {"en": {"title": "New"}, "vi": {"title": "Xin chào"}},
    )
    assert merged["en"] == {"title": "New", "description": "Keep me"}
    assert merged["vi"] == {"title": "Xin chào"}


def test_language_helpers() -> None:
    assert normalize_language_code("vi") == "vi"
    assert normalize_language_code("zh_TW") == "zh-Hant"
    assert normalize_language_code("zh-tw") == "zh-Hant"
    assert infer_caption_language("Episode_4K.vi_VN.srt") == "vi"
    assert infer_caption_language("Episode_4K.en_US.srt") == "en"
    assert infer_caption_language("Episode_4K.zh_TW.srt") == "zh-Hant"
    assert infer_caption_language("Episode_4K.zh-Hant.srt") == "zh-Hant"
    assert infer_caption_language("Episode_4K.ja_JP.srt") == "ja-JP"
    with pytest.raises(ToolInputError, match="cannot infer"):
        infer_caption_language("Episode_4K.srt")
    with pytest.raises(ToolInputError, match="invalid language code"):
        normalize_language_code("not a language")

    assert validate_caption_name("", "vi") == "vi"
    assert validate_caption_name("Tiếng Việt", "vi") == "Tiếng Việt"
    with pytest.raises(ToolInputError, match="150"):
        validate_caption_name("x" * 151, "vi")


def test_summary_shows_processing_and_failure_reasons() -> None:
    text = _summary(
        {
            "id": "vid",
            "snippet": {"title": "Video"},
            "status": {
                "privacyStatus": "private",
                "uploadStatus": "failed",
                "failureReason": "codec",
                "rejectionReason": "copyright",
            },
            "processingDetails": {
                "processingStatus": "failed",
                "processingFailureReason": "unsupported codec",
            },
        }
    )
    assert "Processing: failed" in text
    assert "Processing failure: unsupported codec" in text
    assert "Upload failure: codec" in text
    assert "Rejection reason: copyright" in text


def test_build_upload_body_counts_utf16_units() -> None:
    _upload_body(title="😀" * 50)  # exactly 100 UTF-16 code units
    with pytest.raises(ToolInputError, match="UTF-16"):
        _upload_body(title="😀" * 51)
    with pytest.raises(ToolInputError, match="5,000"):
        _upload_body(description="😀" * 2501)  # 5,002 UTF-16 code units


def test_validate_status_update_requires_disclosure() -> None:
    validate_status_update(False, None)
    validate_status_update(True, True)
    validate_status_update(True, False)
    with pytest.raises(ToolInputError, match="contains_synthetic_media"):
        validate_status_update(True, None)


def test_normalize_recording_date() -> None:
    assert _normalize_recording_date("2026-10-15") == "2026-10-15T00:00:00Z"
    assert _normalize_recording_date("2026-10-15T14:30:00+07:00") == "2026-10-15T07:30:00Z"
    assert _normalize_recording_date(None) is None
    with pytest.raises(ToolInputError, match="timezone"):
        _normalize_recording_date("2026-10-15T14:30:00")
    with pytest.raises(ToolInputError, match="ISO 8601"):
        _normalize_recording_date("October 15")


def test_build_upload_body_recording_date() -> None:
    body = _upload_body(recording_date="2026-10-15")
    assert body["recordingDetails"] == {"recordingDate": "2026-10-15T00:00:00Z"}
    with pytest.raises(ToolInputError, match="ISO 8601"):
        _upload_body(recording_date="not-a-date")


def test_build_snippet_patch_preserves_untouched_fields() -> None:
    current = {
        "title": "Old",
        "description": "Keep me",
        "tags": ["a"],
        "categoryId": "22",
        "defaultLanguage": "vi",
    }
    patch = _build_snippet_patch(current, title="New title")
    assert patch["title"] == "New title"
    assert patch["description"] == "Keep me"
    assert patch["tags"] == ["a"]
    assert patch["categoryId"] == "22"
    assert patch["defaultLanguage"] == "vi"


def test_build_status_patch_preserves_untouched_fields() -> None:
    current = {
        "privacyStatus": "private",
        "selfDeclaredMadeForKids": False,
        "license": "youtube",
        "embeddable": True,
        "publicStatsViewable": True,
    }
    changed, patch = _build_status_patch(current)
    assert changed is False
    assert patch == {}

    changed, patch = _build_status_patch(
        current,
        privacy_status="public",
        contains_synthetic_media=False,
        confirm_public=True,
    )
    assert changed is True
    assert patch["privacyStatus"] == "public"
    assert patch["embeddable"] is True
    assert patch["containsSyntheticMedia"] is False

    with pytest.raises(ToolInputError, match="confirm_public"):
        _build_status_patch(
            current,
            privacy_status="public",
            contains_synthetic_media=False,
        )


def test_chapter_validation() -> None:
    description = "00:00 Intro\n00:15 First chapter\n00:30 Second chapter"
    assert parse_chapter_seconds(description) == [0, 15, 30]
    errors, warnings = validate_chapters(description)
    assert errors == []
    assert warnings == []

    errors, warnings = validate_chapters("")
    assert errors == []
    assert warnings

    errors, _ = validate_chapters("00:00 A\n00:05 B")
    assert any("at least 3" in error for error in errors)
    assert any("shorter than 10" in error for error in errors)

    errors, _ = validate_chapters("00:05 A\n00:15 B\n00:25 C")
    assert any("00:00" in error for error in errors)

    errors, _ = validate_chapters("00:00 A\n00:20 B\n00:20 C")
    assert any("strictly increase" in error for error in errors)


def test_metadata_checks() -> None:
    checks = metadata_checks("Title", "Description", ["tag"], ["Alt"])
    assert all(status == "PASS" for _, status, _ in checks)

    checks = metadata_checks("😀" * 51, "", None, None)
    assert any("UTF-16" in detail for _, status, detail in checks if status == "FAIL")

    checks = metadata_checks("Title", "😀" * 2501, None, None)
    assert any("5,000" in detail for _, status, detail in checks if status == "FAIL")

    checks = metadata_checks("Title", "", ["x" * 501], None)
    assert any("500" in detail for _, status, detail in checks if status == "FAIL")

    checks = metadata_checks("Title", "", None, ["😀" * 51])
    assert any("Alt title" in check for check, status, _ in checks if status == "FAIL")


def test_thumbnail_readiness() -> None:
    assert thumbnail_readiness({}) is None
    assert thumbnail_readiness({"processingDetails": {"processingStatus": "succeeded"}}) is None
    processing = thumbnail_readiness({"processingDetails": {"processingStatus": "processing"}})
    assert processing is not None and "still processing" in processing
    failed = thumbnail_readiness(
        {
            "processingDetails": {
                "processingStatus": "failed",
                "processingFailureReason": "unsupported codec",
            }
        }
    )
    assert failed is not None and "failed" in failed and "unsupported codec" in failed


def test_normalize_publish_at_requires_timezone() -> None:
    with pytest.raises(ToolInputError, match="timezone"):
        _normalize_publish_at("2026-12-20T19:00:00")
    with pytest.raises(ToolInputError, match="ISO 8601"):
        _normalize_publish_at("bad")


# --------------------------------------------------------------- analytics


def test_resolve_period_defaults_and_explicit() -> None:
    start, end = resolve_period(days=7)
    assert end == datetime.now(ZoneInfo("America/Los_Angeles")).date() - timedelta(days=1)
    assert start == end - timedelta(days=6)
    assert end == datetime.now(REPORT_TZ).date() - timedelta(days=1)

    start, end = resolve_period("2026-01-01", "2026-01-31")
    assert (start, end) == (date(2026, 1, 1), date(2026, 1, 31))

    with pytest.raises(ToolInputError, match="both"):
        resolve_period("2026-01-01", "")
    with pytest.raises(ToolInputError, match="before"):
        resolve_period("2026-01-31", "2026-01-01")


def test_previous_period_and_comparison() -> None:
    start = date(2026, 11, 1)
    end = date(2026, 11, 28)
    assert previous_period(start, end) == (date(2026, 10, 4), date(2026, 10, 31))

    current = {
        "columnHeaders": [
            {"name": "views"},
            {"name": "estimatedMinutesWatched"},
        ],
        "rows": [[1200, 300.0]],
    }
    previous = {
        "columnHeaders": [
            {"name": "views"},
            {"name": "estimatedMinutesWatched"},
        ],
        "rows": [[1000, 200.0]],
    }
    rendered = format_comparison(current, previous, "Previous period")
    assert "1,200" in rendered
    assert "1,000" in rendered
    assert "+200" in rendered
    assert "+20.0%" in rendered
    assert "+100" in rendered
    assert "+50.0%" in rendered


def test_format_report_and_totals() -> None:
    response = {
        "columnHeaders": [
            {"name": "day", "columnType": "DIMENSION"},
            {"name": "views", "columnType": "METRIC"},
        ],
        "rows": [["2026-12-01", 1234], ["2026-12-02", 5.5]],
    }
    rendered = format_report(response, "Daily", max_rows=1)
    assert "| day | views |" in rendered
    assert "1,234" in rendered
    assert "Showing 1 of 2 rows" in rendered

    totals = format_totals(
        {"columnHeaders": [{"name": "views"}], "rows": [[1234]]},
        "Totals",
    )
    assert "views: 1,234" in totals


# ---------------------------------------------------------- error boundary


def test_guarded_turns_expected_errors_into_text() -> None:
    @guarded
    def explode() -> str:
        raise ToolInputError("bad input")

    assert explode() == "ERROR: bad input"


def test_guarded_turns_local_and_unexpected_errors_into_text() -> None:
    @guarded
    def bad_input() -> str:
        raise ValueError("not an integer")

    @guarded
    def boom() -> str:
        raise RuntimeError("secret internals")

    assert bad_input() == "ERROR: invalid input: not an integer"
    assert boom() == "ERROR: unexpected RuntimeError; see the server logs."


# ---------------------------------------------------------------- comments


def test_validate_moderation() -> None:
    assert validate_moderation("published", False, False) == "published"
    assert validate_moderation("heldForReview", False, False) == "heldForReview"
    with pytest.raises(ToolInputError, match="irreversible"):
        validate_moderation("rejected", False, False)
    assert validate_moderation("rejected", True, True) == "rejected"
    with pytest.raises(ToolInputError, match="only valid"):
        validate_moderation("published", True, False)
    with pytest.raises(ToolInputError, match="status must be"):
        validate_moderation("likelySpam", False, True)


def test_validate_list_moderation_rejects_unlistable_statuses() -> None:
    assert validate_list_moderation("") == ""
    assert validate_list_moderation("published") == "published"
    assert validate_list_moderation("heldForReview") == "heldForReview"
    for status in ("rejected", "likelySpam"):
        with pytest.raises(ToolInputError, match="published or heldForReview"):
            validate_list_moderation(status)


class _FakeComments:
    def __init__(self) -> None:
        self.kwargs: dict | None = None

    def setModerationStatus(self, **kwargs):
        self.kwargs = kwargs
        return "request"


class _FakeYouTube:
    def __init__(self, comments: _FakeComments) -> None:
        self._comments = comments

    def comments(self) -> _FakeComments:
        return self._comments


class _FakeApi:
    def __init__(self) -> None:
        self.comments = _FakeComments()
        self._youtube = _FakeYouTube(self.comments)
        self.calls: list[tuple[str, str, str]] = []

    def youtube(self) -> _FakeYouTube:
        return self._youtube

    def execute(self, method: str, request, detail: str = "") -> dict:
        self.calls.append((method, request, detail))
        return {}


def test_comment_moderation_uses_id_keyword() -> None:
    api = _FakeApi()
    _set_comment_moderation(api, ["a", "b"], "heldForReview")
    assert api.comments.kwargs == {
        "id": ["a", "b"],
        "moderationStatus": "heldForReview",
        "banAuthor": False,
    }
    assert api.calls == [("comments.setModerationStatus", "request", "2 comments -> heldForReview")]


def test_build_top_level_comment_body() -> None:
    body = build_top_level_comment_body("UC123", "vid123", "Great video")
    assert body == {
        "snippet": {
            "channelId": "UC123",
            "videoId": "vid123",
            "topLevelComment": {"snippet": {"textOriginal": "Great video"}},
        }
    }


# --------------------------------------------------------------- playlists


def test_build_playlist_update_preserves_fields() -> None:
    playlist = {
        "id": "PL1",
        "snippet": {
            "title": "Old title",
            "description": "Old description",
            "defaultLanguage": "vi",
        },
        "status": {"privacyStatus": "private"},
        "localizations": {"en": {"title": "English"}},
    }
    part, body = build_playlist_update(playlist, title="New title", privacy_status="public")
    assert part == "snippet,status,localizations"
    assert body["snippet"] == {
        "title": "New title",
        "description": "Old description",
        "defaultLanguage": "vi",
    }
    assert body["status"] == {"privacyStatus": "public"}
    assert body["localizations"] == {"en": {"title": "English"}}

    part, body = build_playlist_update(playlist, description="")
    assert part == "snippet,localizations"
    assert body["snippet"]["description"] == ""

    with pytest.raises(ToolInputError, match="at least one field"):
        build_playlist_update(playlist)
    with pytest.raises(ToolInputError, match="at most 150"):
        build_playlist_update(playlist, title="x" * 151)


def test_build_playlist_item_update_preserves_position_and_note() -> None:
    item = {
        "id": "PLI1",
        "snippet": {
            "playlistId": "PL1",
            "position": 3,
            "resourceId": {"kind": "youtube#video", "videoId": "vid1"},
        },
        "contentDetails": {"note": "keep me"},
    }
    part, body = build_playlist_item_update(item, note="new note")
    assert part == "snippet,contentDetails"
    assert body["snippet"]["position"] == 3
    assert body["snippet"]["resourceId"] == {
        "kind": "youtube#video",
        "videoId": "vid1",
    }
    assert body["contentDetails"]["note"] == "new note"

    _, body = build_playlist_item_update(item, position=0)
    assert body["snippet"]["position"] == 0
    assert body["contentDetails"]["note"] == "keep me"

    with pytest.raises(ToolInputError, match="provide position or note"):
        build_playlist_item_update(item)
    with pytest.raises(ToolInputError, match="zero or greater"):
        build_playlist_item_update(item, position=-1)
    with pytest.raises(ToolInputError, match="280"):
        build_playlist_item_update(item, note="x" * 281)


def test_format_thread_includes_ids_and_replies() -> None:
    thread = {
        "id": "thread-1",
        "snippet": {
            "totalReplyCount": 1,
            "topLevelComment": {
                "id": "comment-1",
                "snippet": {
                    "authorDisplayName": "Alice",
                    "publishedAt": "2026-12-01T10:00:00Z",
                    "likeCount": 3,
                    "textDisplay": "Nice video",
                },
            },
        },
        "replies": {
            "comments": [
                {
                    "id": "reply-1",
                    "snippet": {
                        "authorDisplayName": "Bob",
                        "publishedAt": "2026-12-01T11:00:00Z",
                        "likeCount": 0,
                        "textDisplay": "Thanks!",
                    },
                }
            ]
        },
    }
    rendered = _format_thread(1, thread, include_replies=True)
    assert "comment-1" in rendered
    assert "reply-1" in rendered
    assert "Alice" in rendered
    assert "Bob" in rendered


# ---------------------------------------------------------------- registry


EXPECTED_TOOLS = {
    "youtube_account_summary",
    "youtube_add_to_playlist",
    "youtube_analytics_query",
    "youtube_auth_status",
    "youtube_channel_report",
    "youtube_create_playlist",
    "youtube_delete_comment",
    "youtube_delete_video",
    "youtube_download_caption",
    "youtube_get_video",
    "youtube_list_captions",
    "youtube_list_comments",
    "youtube_list_playlist_items",
    "youtube_list_playlists",
    "youtube_list_videos",
    "youtube_moderate_comments",
    "youtube_post_comment",
    "youtube_probe_media",
    "youtube_quota_usage",
    "youtube_remove_from_playlist",
    "youtube_reply_to_comment",
    "youtube_search_channel",
    "youtube_set_localizations",
    "youtube_set_playlist_cover",
    "youtube_set_thumbnail",
    "youtube_upload_caption",
    "youtube_upload_captions",
    "youtube_upload_status",
    "youtube_upload_video",
    "youtube_update_playlist",
    "youtube_update_playlist_item",
    "youtube_update_video",
    "youtube_validate_publish_package",
    "youtube_video_report",
}


def test_build_server_registers_expected_tools(settings: Settings) -> None:
    server = build_server(settings)

    async def list_tools():
        return await server.list_tools()

    tools = {tool.name: tool for tool in asyncio.run(list_tools())}
    assert set(tools) == EXPECTED_TOOLS
    assert tools["youtube_delete_video"].annotations.destructive_hint is True
    assert tools["youtube_moderate_comments"].annotations.destructive_hint is True
    assert tools["youtube_list_videos"].annotations.read_only_hint is True
    assert "made_for_kids" in tools["youtube_upload_video"].input_schema["required"]
    assert "background" in tools["youtube_upload_video"].input_schema["properties"]
    assert "limit" in tools["youtube_list_comments"].input_schema["properties"]
    assert "max_results" not in tools["youtube_list_comments"].input_schema["properties"]
    assert "limit" in tools["youtube_analytics_query"].input_schema["properties"]
    assert tools["youtube_upload_status"].annotations.read_only_hint is True
    assert tools["youtube_validate_publish_package"].annotations.read_only_hint is True
    assert tools["youtube_upload_status"].annotations.open_world_hint is False
    assert tools["youtube_validate_publish_package"].annotations.open_world_hint is False
    assert tools["youtube_list_videos"].annotations.open_world_hint is True
    assert tools["youtube_download_caption"].annotations.read_only_hint is False


def test_readme_design_and_handoff_track_tool_surface() -> None:
    root = Path(__file__).resolve().parents[1]
    readme = (root / "README.md").read_text(encoding="utf-8")
    design = (root / "docs/DESIGN.md").read_text(encoding="utf-8")
    handoff = (root / "docs/HANDOFF.md").read_text(encoding="utf-8")
    count = len(EXPECTED_TOOLS)

    assert f"{count} MCP tools" in readme
    assert f"registers {count} tools" in design
    assert not [name for name in EXPECTED_TOOLS if f"`{name}`" not in readme]
    assert not [name for name in EXPECTED_TOOLS if f"`{name}`" not in handoff]
