from __future__ import annotations

from youtube_studio_mcp.formatting import (
    format_date,
    format_duration,
    format_number,
    table,
    truncate,
    utf16_len,
)


def test_format_duration_iso8601() -> None:
    assert format_duration("PT1H2M3S") == "1:02:03"
    assert format_duration("PT45S") == "0:45"
    assert format_duration("P1DT1M") == "24:01:00"
    assert format_duration("bogus") == "bogus"
    assert format_duration(None) == "-"


def test_format_number() -> None:
    assert format_number(1234) == "1,234"
    assert format_number("1234.5") == "1,234.50"
    assert format_number(None) == "-"


def test_table_escapes_pipes_and_newlines() -> None:
    rendered = table(["A", "B"], [["x|y", "line\nbreak"]])
    assert "x\\|y" in rendered
    assert "line break" in rendered
    assert rendered.startswith("| A | B |")


def test_truncate_collapses_whitespace() -> None:
    assert truncate("  hello\n\nworld  ", 50) == "hello world"
    assert truncate("abcdef", 4).endswith("…")
    assert len(truncate("abcdef", 4)) == 4


def test_format_date() -> None:
    assert format_date("2026-12-10T11:22:33Z") == "2026-12-10 11:22 UTC"
    assert format_date("not-a-date") == "not-a-date"


def test_utf16_len_counts_surrogate_pairs() -> None:
    assert utf16_len("abc") == 3
    assert utf16_len("ế") == 1
    assert utf16_len("😀") == 2
    assert utf16_len("😀" * 50) == 100
    assert utf16_len(None) == 0
