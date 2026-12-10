"""Small formatting helpers shared by all MCP tools.

Tool output is deliberately Markdown/TSV text instead of deeply nested JSON:
it is compact in an LLM context window and easy for a human to audit.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

_DURATION_RE = re.compile(
    r"^P(?:(?P<days>\d+)D)?T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?"
    r"(?:(?P<seconds>\d+(?:\.\d+)?)S)?$"
)


def format_duration(iso_duration: str | None) -> str:
    """Format an ISO 8601 duration as H:MM:SS or M:SS."""
    if not iso_duration:
        return "-"
    match = _DURATION_RE.match(iso_duration)
    if not match:
        return iso_duration
    days = int(match.group("days") or 0)
    hours = int(match.group("hours") or 0) + days * 24
    minutes = int(match.group("minutes") or 0)
    seconds = float(match.group("seconds") or 0)
    total = int(hours * 3600 + minutes * 60 + seconds)
    if total >= 3600:
        return f"{total // 3600}:{total % 3600 // 60:02d}:{total % 60:02d}"
    return f"{total // 60}:{total % 60:02d}"


def format_number(value: Any) -> str:
    """Format an integer/float with thousands separators."""
    if value is None or value == "":
        return "-"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    if number.is_integer():
        return f"{int(number):,}"
    return f"{number:,.2f}"


def truncate(text: str | None, limit: int = 500) -> str:
    """Collapse whitespace and truncate text with an ellipsis."""
    if not text:
        return ""
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def utf16_len(text: str | None) -> int:
    """Length in UTF-16 code units, which is how YouTube counts title limits.

    Python's ``len()`` counts code points, so an emoji counts as one character
    locally but as two UTF-16 code units on YouTube.
    """
    if not text:
        return 0
    return len(str(text).encode("utf-16-le")) // 2


def format_date(value: str | None) -> str:
    """Format an ISO timestamp as YYYY-MM-DD HH:MM UTC."""
    if not value:
        return "-"
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return value
    return parsed.strftime("%Y-%m-%d %H:%M UTC")


def table(headers: Sequence[str], rows: Iterable[Sequence[Any]]) -> str:
    """Render a Markdown table, escaping pipes and newlines."""

    def clean(value: Any) -> str:
        text = "-" if value is None or value == "" else str(value)
        return text.replace("|", "\\|").replace("\n", " ")

    lines = [
        "| " + " | ".join(clean(h) for h in headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend("| " + " | ".join(clean(cell) for cell in row) + " |" for row in rows)
    return "\n".join(lines)


def video_url(video_id: str) -> str:
    """Return the canonical watch URL for a video ID."""
    return f"https://www.youtube.com/watch?v={video_id}"


def channel_url(channel_id: str, handle: str | None = None) -> str:
    """Return a channel URL, preferring the @handle when known."""
    if handle:
        return f"https://www.youtube.com/{handle.lstrip('/')}"
    return f"https://www.youtube.com/channel/{channel_id}"
