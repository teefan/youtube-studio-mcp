from __future__ import annotations

import pytest

from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.media import (
    MediaInfo,
    describe_media,
    probe_media,
    validate_caption_path,
    validate_thumbnail_path,
    validate_video_path,
)


def _make_file(tmp_path, name: str, content: bytes = b"data"):
    path = tmp_path / name
    path.write_bytes(content)
    return path


def test_validate_video_path_accepts_supported_extension(settings: Settings, tmp_path) -> None:
    path = _make_file(tmp_path, "clip.mp4")
    assert validate_video_path(str(path), settings) == path.resolve()


def test_validate_video_path_rejects_extension(settings: Settings, tmp_path) -> None:
    path = _make_file(tmp_path, "clip.txt")
    with pytest.raises(ToolInputError, match="unsupported video extension"):
        validate_video_path(str(path), settings)


def test_validate_video_path_rejects_empty(settings: Settings, tmp_path) -> None:
    path = _make_file(tmp_path, "clip.mp4", b"")
    with pytest.raises(ToolInputError, match="empty"):
        validate_video_path(str(path), settings)


def test_validate_video_path_enforces_allowed_roots(tmp_path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = _make_file(tmp_path, "outside.mp4")
    settings = Settings(
        config_dir=tmp_path / "config",
        state_dir=tmp_path / "state",
        allowed_media_roots=(allowed.resolve(),),
    )
    with pytest.raises(ToolInputError, match="outside YTSTUDIO_ALLOWED_MEDIA_ROOTS"):
        validate_video_path(str(outside), settings)


def test_probe_media_without_ffprobe(monkeypatch, settings: Settings, tmp_path) -> None:
    path = _make_file(tmp_path, "clip.mp4", b"x" * 1024)
    monkeypatch.setattr("youtube_studio_mcp.media.shutil.which", lambda _name: None)
    info = probe_media(path)
    assert info.size_bytes == 1024
    assert info.probe_error is not None
    assert "probe: unavailable" in describe_media(info)


def test_media_info_shorts_heuristics() -> None:
    vertical = MediaInfo(
        path=None,
        size_bytes=1,
        mime_type="video/mp4",
        duration_seconds=120,
        width=1080,
        height=1920,
    )
    assert vertical.orientation == "vertical"
    assert vertical.likely_short is True

    landscape = MediaInfo(
        path=None,
        size_bytes=1,
        mime_type="video/mp4",
        duration_seconds=120,
        width=1920,
        height=1080,
    )
    assert landscape.orientation == "horizontal"
    assert landscape.likely_short is False

    too_long = MediaInfo(
        path=None,
        size_bytes=1,
        mime_type="video/mp4",
        duration_seconds=181,
        width=1080,
        height=1920,
    )
    assert too_long.likely_short is False

    rotated = MediaInfo(
        path=None,
        size_bytes=1,
        mime_type="video/mp4",
        duration_seconds=60,
        width=1920,
        height=1080,
        rotation=90,
    )
    assert rotated.effective_width == 1080
    assert rotated.effective_height == 1920
    assert rotated.likely_short is True


def test_validate_thumbnail_and_caption(settings: Settings, tmp_path) -> None:
    thumb = _make_file(tmp_path, "thumb.jpg")
    assert validate_thumbnail_path(str(thumb), settings) == thumb.resolve()

    too_big = _make_file(tmp_path, "big.png", b"x" * (2 * 1024 * 1024 + 1))
    with pytest.raises(ToolInputError, match="2 MiB"):
        validate_thumbnail_path(str(too_big), settings)

    caption = _make_file(tmp_path, "subs.srt", b"1\n00:00:00,000 --> 00:00:01,000\nhi\n")
    assert validate_caption_path(str(caption), settings) == caption.resolve()

    bad_caption = _make_file(tmp_path, "subs.txt", b"hi")
    with pytest.raises(ToolInputError, match="unsupported caption extension"):
        validate_caption_path(str(bad_caption), settings)

    too_big_caption = tmp_path / "huge.srt"
    with too_big_caption.open("wb") as handle:
        handle.truncate(20 * 1024 * 1024 + 1)
    with pytest.raises(ToolInputError, match="20 MiB"):
        validate_caption_path(str(too_big_caption), settings)
