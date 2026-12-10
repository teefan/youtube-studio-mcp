from __future__ import annotations

import asyncio
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.mcp_server import build_server
from youtube_studio_mcp.tools.analytics import (
    REPORT_TZ,
    format_report,
    format_totals,
    resolve_period,
)
from youtube_studio_mcp.tools.comments import _format_thread, validate_moderation
from youtube_studio_mcp.tools.common import guarded
from youtube_studio_mcp.tools.videos import (
    _normalize_publish_at,
    _validate_privacy,
    build_upload_body,
)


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
    }
    payload.update(overrides)
    return build_upload_body(**payload)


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


def test_normalize_publish_at_requires_timezone() -> None:
    with pytest.raises(ToolInputError, match="timezone"):
        _normalize_publish_at("2026-12-20T19:00:00")
    with pytest.raises(ToolInputError, match="ISO 8601"):
        _normalize_publish_at("bad")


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


def test_guarded_turns_expected_errors_into_text() -> None:
    @guarded
    def explode() -> str:
        raise ToolInputError("bad input")

    assert explode() == "ERROR: bad input"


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


def test_build_server_registers_tools(settings: Settings) -> None:
    server = build_server(settings)

    async def list_tools():
        return await server.list_tools()

    tools = {tool.name: tool for tool in asyncio.run(list_tools())}
    assert "youtube_upload_video" in tools
    assert "youtube_analytics_query" in tools
    assert "youtube_delete_video" in tools
    assert tools["youtube_delete_video"].annotations.destructive_hint is True
    assert tools["youtube_list_videos"].annotations.read_only_hint is True
