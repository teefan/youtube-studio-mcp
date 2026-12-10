from __future__ import annotations

from pathlib import Path

import pytest

from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.errors import YouTubeStudioError
from youtube_studio_mcp.quota import (
    QuotaLedger,
    format_usage_report,
    quota_bucket,
    quota_units,
)


def test_quota_bucket_and_units() -> None:
    assert quota_bucket("videos.insert") == "upload"
    assert quota_bucket("search.list") == "search"
    assert quota_bucket("videos.list") == "general"
    assert quota_units("videos.list") == 1
    assert quota_units("videos.update") == 50
    assert quota_units("comments.insert") == 50
    assert quota_units("commentThreads.insert") == 50
    assert quota_units("captions.insert") == 50
    assert quota_units("playlistImages.insert") == 50
    assert quota_units("playlistImages.update") == 50
    assert quota_units("videos.insert") == 1
    assert quota_units("search.list") == 1


def test_ledger_records_usage(tmp_path) -> None:
    ledger = QuotaLedger(tmp_path / "quota.db")
    ledger.record("general", "videos.list", 1)
    ledger.record("general", "videos.update", 50)
    ledger.record("search", "search.list", 1)
    usage = ledger.usage_today()
    assert usage["general"] == {"calls": 2, "units": 51}
    assert usage["search"] == {"calls": 1, "units": 1}
    assert usage["upload"] == {"calls": 0, "units": 0}
    assert ledger.available is True
    report = format_usage_report(usage, db_path=tmp_path / "quota.db")
    assert "10,000" in report
    assert "search" in report


def test_ledger_survives_unwritable_path(tmp_path) -> None:
    # A directory at the database path makes sqlite fail to open a file.
    bad_path = tmp_path / "quota.db"
    bad_path.mkdir()
    ledger = QuotaLedger(bad_path)
    assert ledger.available is False
    ledger.record("general", "videos.list", 1)  # must not raise
    assert ledger.usage_today()["general"]["calls"] == 0


def test_read_only_blocks_writes(monkeypatch, tmp_path) -> None:
    from youtube_studio_mcp.api.client import ApiClient

    settings = Settings(
        config_dir=tmp_path / "config",
        state_dir=tmp_path / "state",
        read_only=True,
    )
    client = ApiClient(settings, QuotaLedger(tmp_path / "quota.db"))
    with pytest.raises(YouTubeStudioError, match="read-only"):
        client._check_read_only("videos.update")
    with pytest.raises(YouTubeStudioError, match="read-only"):
        client._check_read_only("videos.insert")
    client._check_read_only("videos.list")  # no raise

    settings = Settings(
        config_dir=tmp_path / "config",
        state_dir=tmp_path / "state",
        read_only=False,
    )
    client = ApiClient(settings, QuotaLedger(tmp_path / "quota2.db"))
    client._check_read_only("videos.update")


def test_ledger_path_type(tmp_path) -> None:
    ledger = QuotaLedger(Path(tmp_path) / "nested" / "quota.db")
    assert ledger.path.parent.exists()
