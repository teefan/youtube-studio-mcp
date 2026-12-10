"""Best-effort local ledger of YouTube API quota usage.

Google does not expose remaining quota through an API. This ledger counts the
calls made by this process on this machine so an LLM can avoid burning the
daily search/upload buckets. It is not account-wide and should be treated as an
estimate, not an authority.

Current quota model (YouTube Data API v3):
- reads: 1 unit
- writes: 50 units
- videos.insert: separate bucket, 100 calls/day
- search.list: separate bucket, 100 calls/day
- other calls: 10,000 units/day
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from youtube_studio_mcp.formatting import table
from youtube_studio_mcp.limits import (
    GENERAL_QUOTA_LIMIT,
    SEARCH_QUOTA_LIMIT,
    UPLOAD_QUOTA_LIMIT,
    WRITE_QUOTA_UNITS,
)

logger = logging.getLogger(__name__)

PACIFIC = ZoneInfo("America/Los_Angeles")

LIMITS: dict[str, int | None] = {
    "general": GENERAL_QUOTA_LIMIT,
    "search": SEARCH_QUOTA_LIMIT,
    "upload": UPLOAD_QUOTA_LIMIT,
    "analytics": None,
}

# Methods that create, update, or delete a resource cost 50 units. Reads cost 1.
_WRITE_METHODS = {
    "captions.delete",
    "captions.insert",
    "captions.update",
    "channelBanners.insert",
    "channels.update",
    "comments.delete",
    "comments.insert",
    "comments.markAsSpam",
    "comments.setModerationStatus",
    "comments.update",
    "commentThreads.insert",
    "liveBroadcasts.bind",
    "liveBroadcasts.delete",
    "liveBroadcasts.insert",
    "liveBroadcasts.transition",
    "liveBroadcasts.update",
    "liveStreams.delete",
    "liveStreams.insert",
    "liveStreams.update",
    "playlistImages.delete",
    "playlistImages.insert",
    "playlistImages.update",
    "playlistItems.delete",
    "playlistItems.insert",
    "playlistItems.update",
    "playlists.delete",
    "playlists.insert",
    "playlists.update",
    "thumbnails.set",
    "videos.delete",
    "videos.rate",
    "videos.update",
    "watermarks.set",
    "watermarks.unset",
}


def quota_bucket(method_name: str) -> str:
    """Return the quota bucket for a YouTube API method."""
    if method_name == "videos.insert":
        return "upload"
    if method_name == "search.list":
        return "search"
    return "general"


def quota_units(method_name: str) -> int:
    """Return the estimated quota units for a YouTube API method."""
    if method_name in {"videos.insert", "search.list"}:
        return 1
    return WRITE_QUOTA_UNITS if method_name in _WRITE_METHODS else 1


def format_usage_report(
    usage: dict[str, dict[str, int]],
    *,
    db_path: Path | None = None,
    available: bool = True,
) -> str:
    """Render today's local quota usage as a Markdown table."""
    now = datetime.now(PACIFIC)
    rows = []
    for bucket in ("general", "search", "upload", "analytics"):
        counts = usage.get(bucket, {"calls": 0, "units": 0})
        limit = LIMITS.get(bucket)
        limit_text = f"{limit:,}" if limit else "separate/unmetered"
        remaining_text = f"{max(0, limit - counts['units']):,}" if limit else "-"
        rows.append(
            [
                bucket,
                f"{counts['calls']:,}",
                f"{counts['units']:,}",
                limit_text,
                remaining_text,
            ]
        )
    lines = [
        f"# Local quota ledger — {now:%Y-%m-%d %H:%M} Pacific",
        table(["Bucket", "Calls", "Units", "Daily limit", "Remaining (est.)"], rows),
        "",
        f"Assumptions: reads cost 1 unit, writes cost {WRITE_QUOTA_UNITS} units, "
        f"search.list and videos.insert each have a separate {SEARCH_QUOTA_LIMIT}/day "
        f"bucket, and other calls share {GENERAL_QUOTA_LIMIT:,} units/day. "
        "The daily quota resets at midnight Pacific Time.",
    ]
    if db_path:
        lines.append(f"Ledger: {db_path} (this machine only; not account-wide).")
    if not available:
        lines.append("WARNING: the ledger database could not be opened; usage is not recorded.")
    return "\n".join(lines)


class QuotaLedger:
    """SQLite-backed, best-effort ledger of API calls on this machine."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._available = True
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS api_calls (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        ts TEXT NOT NULL,
                        bucket TEXT NOT NULL,
                        method TEXT NOT NULL,
                        units INTEGER NOT NULL,
                        detail TEXT
                    )
                    """
                )
                conn.execute("CREATE INDEX IF NOT EXISTS idx_api_calls_ts ON api_calls(ts)")
        except (OSError, sqlite3.Error) as exc:
            self._available = False
            logger.warning("quota ledger disabled (%s): %s", path, exc)

    @property
    def available(self) -> bool:
        return self._available

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10)
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def record(
        self,
        bucket: str,
        method_name: str,
        units: int,
        detail: str = "",
    ) -> None:
        if not self._available:
            return
        timestamp = datetime.now(UTC).isoformat(timespec="seconds")
        try:
            with self._connect() as conn:
                conn.execute(
                    "INSERT INTO api_calls (ts, bucket, method, units, detail) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (timestamp, bucket, method_name, units, detail[:300]),
                )
        except (OSError, sqlite3.Error) as exc:
            logger.debug("could not record quota call: %s", exc)

    def usage_today(self) -> dict[str, dict[str, int]]:
        usage = {bucket: {"calls": 0, "units": 0} for bucket in LIMITS}
        if not self._available:
            return usage
        now_pacific = datetime.now(PACIFIC)
        start_pacific = now_pacific.replace(hour=0, minute=0, second=0, microsecond=0)
        start_utc = start_pacific.astimezone(UTC).isoformat(timespec="seconds")
        try:
            with self._connect() as conn:
                rows = conn.execute(
                    """
                    SELECT bucket, COUNT(*), COALESCE(SUM(units), 0)
                    FROM api_calls WHERE ts >= ? GROUP BY bucket
                    """,
                    (start_utc,),
                ).fetchall()
        except (OSError, sqlite3.Error) as exc:
            logger.debug("could not read quota usage: %s", exc)
            return usage
        for bucket, calls, units in rows:
            usage.setdefault(bucket, {"calls": 0, "units": 0})
            usage[bucket] = {"calls": int(calls), "units": int(units)}
        return usage
