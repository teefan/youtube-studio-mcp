from __future__ import annotations

import os

from youtube_studio_mcp.api.client import ApiClient
from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.quota import QuotaLedger


def test_token_replace_invalidates_cached_clients(settings: Settings) -> None:
    token_path = settings.resolved_token_path
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text('{"token": "old"}', encoding="utf-8")

    client = ApiClient(settings, QuotaLedger(settings.quota_db_path))
    client._token_signature = client._current_token_signature()
    client._youtube = object()
    client._analytics = object()
    client._channel_id = "old-channel"
    client._uploads_playlist_id = "old-playlist"

    old_mtime = token_path.stat().st_mtime_ns
    token_path.write_text('{"token": "new"}', encoding="utf-8")
    os.utime(token_path, ns=(old_mtime + 1_000_000, old_mtime + 1_000_000))

    client._ensure_fresh()

    assert client._youtube is None
    assert client._analytics is None
    assert client._channel_id is None
    assert client._uploads_playlist_id is None


def test_token_removal_invalidates_cached_clients(settings: Settings) -> None:
    token_path = settings.resolved_token_path
    token_path.parent.mkdir(parents=True, exist_ok=True)
    token_path.write_text('{"token": "old"}', encoding="utf-8")

    client = ApiClient(settings, QuotaLedger(settings.quota_db_path))
    client._token_signature = client._current_token_signature()
    client._youtube = object()

    token_path.unlink()
    client._ensure_fresh()

    assert client._youtube is None
    assert client._token_signature is None


class _FakeRequest:
    def __init__(self) -> None:
        self.num_retries: int | None = None

    def execute(self, num_retries: int) -> dict:
        self.num_retries = num_retries
        return {}


def test_non_idempotent_inserts_disable_retries(settings: Settings) -> None:
    client = ApiClient(settings, QuotaLedger(settings.quota_db_path))

    insert = _FakeRequest()
    client.execute("comments.insert", insert)
    assert insert.num_retries == 0

    read = _FakeRequest()
    client.execute("videos.list", read)
    assert read.num_retries == settings.http_retries

    forced = _FakeRequest()
    client.execute("comments.insert", forced, retries=2)
    assert forced.num_retries == 2
