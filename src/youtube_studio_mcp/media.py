"""Local media inspection and path validation.

ffprobe is optional. When it is installed, uploads get duration/aspect-ratio
facts and a Shorts hint; when it is missing, validation still works from the
file extension and size alone.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.limits import (
    CAPTION_MAX_BYTES,
    SHORTS_MAX_SECONDS,
    THUMBNAIL_MAX_BYTES,
)

logger = logging.getLogger(__name__)

VIDEO_EXTENSIONS = {
    ".mp4",
    ".m4v",
    ".mov",
    ".avi",
    ".wmv",
    ".flv",
    ".webm",
    ".mpeg",
    ".mpg",
    ".3gp",
    ".3gpp",
}
CAPTION_EXTENSIONS = {".srt", ".vtt", ".sbv"}
THUMBNAIL_EXTENSIONS = {".jpg", ".jpeg", ".png"}


@dataclass(frozen=True)
class MediaInfo:
    """Facts from ffprobe about a local video or image file."""

    path: Path
    size_bytes: int
    mime_type: str
    duration_seconds: float | None = None
    width: int | None = None
    height: int | None = None
    rotation: int = 0
    video_codec: str | None = None
    audio_codec: str | None = None
    frame_rate: float | None = None
    probe_error: str | None = None

    @property
    def effective_width(self) -> int | None:
        if self.width is None or self.height is None:
            return None
        return self.height if self.rotation in {90, 270} else self.width

    @property
    def effective_height(self) -> int | None:
        if self.width is None or self.height is None:
            return None
        return self.width if self.rotation in {90, 270} else self.height

    @property
    def orientation(self) -> str | None:
        width, height = self.effective_width, self.effective_height
        if not width or not height:
            return None
        if abs(width - height) < max(width, height) * 0.03:
            return "square"
        return "vertical" if height > width else "horizontal"

    @property
    def likely_short(self) -> bool | None:
        if self.duration_seconds is None:
            return None
        if self.duration_seconds > SHORTS_MAX_SECONDS:
            return False
        if self.orientation is None:
            return None
        return self.orientation in {"square", "vertical"}


def _run_ffprobe(path: Path) -> dict:
    if shutil.which("ffprobe") is None:
        raise FileNotFoundError("ffprobe is not installed")
    proc = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            proc.stderr.strip().splitlines()[-1] if proc.stderr else "ffprobe failed"
        )
    return json.loads(proc.stdout or "{}")


def _parse_ratio(value: str | None) -> float | None:
    if not value or value == "0/0":
        return None
    if "/" in value:
        numerator, denominator = value.split("/", 1)
        try:
            denominator_f = float(denominator)
            return float(numerator) / denominator_f if denominator_f else None
        except ValueError:
            return None
    try:
        return float(value)
    except ValueError:
        return None


def _rotation(stream: dict) -> int:
    rotation = stream.get("tags", {}).get("rotate")
    if rotation is not None:
        try:
            return int(float(rotation)) % 360
        except (TypeError, ValueError):
            pass
    for side_data in stream.get("side_data_list", []) or []:
        if "rotation" in side_data:
            try:
                return int(float(side_data["rotation"])) % 360
            except (TypeError, ValueError):
                continue
    return 0


def probe_media(path: str | Path) -> MediaInfo:
    file_path = Path(path).expanduser()
    size = file_path.stat().st_size
    mime = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"

    try:
        data = _run_ffprobe(file_path)
    except (FileNotFoundError, RuntimeError, json.JSONDecodeError, OSError) as exc:
        logger.debug("ffprobe unavailable/failed for %s: %s", file_path, exc)
        return MediaInfo(
            path=file_path,
            size_bytes=size,
            mime_type=mime,
            probe_error=str(exc),
        )

    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), {})
    audio = next((s for s in streams if s.get("codec_type") == "audio"), {})
    fmt = data.get("format") or {}

    duration = None
    for raw in (fmt.get("duration"), video.get("duration")):
        try:
            duration = float(raw)
            break
        except (TypeError, ValueError):
            continue

    return MediaInfo(
        path=file_path,
        size_bytes=size,
        mime_type=mime,
        duration_seconds=duration,
        width=video.get("width"),
        height=video.get("height"),
        rotation=_rotation(video),
        video_codec=video.get("codec_name"),
        audio_codec=audio.get("codec_name"),
        frame_rate=_parse_ratio(video.get("avg_frame_rate")),
    )


def _ensure_allowed(path: Path, settings: Settings) -> None:
    if not settings.allowed_media_roots:
        return
    resolved = path.resolve()
    if not any(resolved.is_relative_to(root) for root in settings.allowed_media_roots):
        roots = ", ".join(str(root) for root in settings.allowed_media_roots)
        raise ToolInputError(f"path {resolved} is outside YTSTUDIO_ALLOWED_MEDIA_ROOTS ({roots})")


def validate_video_path(path: str, settings: Settings) -> Path:
    file_path = Path(path).expanduser()
    try:
        file_path = file_path.resolve(strict=True)
    except OSError as exc:
        raise ToolInputError(f"video file not found: {path}") from exc
    if not file_path.is_file():
        raise ToolInputError(f"not a regular file: {file_path}")
    _ensure_allowed(file_path, settings)

    extension = file_path.suffix.lower()
    if extension not in VIDEO_EXTENSIONS:
        raise ToolInputError(
            f"unsupported video extension {extension or '(none)'}; "
            f"use one of {', '.join(sorted(VIDEO_EXTENSIONS))}"
        )

    size = file_path.stat().st_size
    if size <= 0:
        raise ToolInputError("video file is empty")
    if size > settings.max_upload_bytes:
        raise ToolInputError(
            f"video is {size / 1024**3:.2f} GiB; the configured ceiling is "
            f"{settings.max_upload_bytes / 1024**3:.2f} GiB"
        )
    return file_path


def validate_caption_path(path: str, settings: Settings) -> Path:
    file_path = Path(path).expanduser()
    try:
        file_path = file_path.resolve(strict=True)
    except OSError as exc:
        raise ToolInputError(f"caption file not found: {path}") from exc
    if not file_path.is_file():
        raise ToolInputError(f"not a regular file: {file_path}")
    _ensure_allowed(file_path, settings)
    if file_path.suffix.lower() not in CAPTION_EXTENSIONS:
        raise ToolInputError(
            f"unsupported caption extension {file_path.suffix or '(none)'}; "
            f"use one of {', '.join(sorted(CAPTION_EXTENSIONS))}"
        )
    size = file_path.stat().st_size
    if size == 0:
        raise ToolInputError("caption file is empty")
    if size > CAPTION_MAX_BYTES:
        raise ToolInputError(f"caption file is {size / 1024**2:.1f} MiB; YouTube's limit is 20 MiB")
    return file_path


def validate_thumbnail_path(path: str, settings: Settings) -> Path:
    file_path = Path(path).expanduser()
    try:
        file_path = file_path.resolve(strict=True)
    except OSError as exc:
        raise ToolInputError(f"thumbnail file not found: {path}") from exc
    if not file_path.is_file():
        raise ToolInputError(f"not a regular file: {file_path}")
    _ensure_allowed(file_path, settings)
    if file_path.suffix.lower() not in THUMBNAIL_EXTENSIONS:
        raise ToolInputError("thumbnail must be a .jpg, .jpeg, or .png file")
    size = file_path.stat().st_size
    if size > THUMBNAIL_MAX_BYTES:
        raise ToolInputError(
            f"thumbnail is {size / 1024:.0f} KiB; YouTube's limit is 2 MiB "
            "(1280x720, 16:9 recommended)"
        )
    return file_path


def describe_media(info: MediaInfo) -> str:
    parts = [f"file: {info.path}", f"size: {info.size_bytes / 1024**2:.1f} MiB"]
    if info.duration_seconds is not None:
        minutes, seconds = divmod(round(info.duration_seconds), 60)
        parts.append(f"duration: {minutes}:{seconds:02d}")
    if info.effective_width and info.effective_height:
        orientation = info.orientation or "unknown"
        parts.append(
            f"dimensions: {info.effective_width}x{info.effective_height} ({orientation})"
            + (f", rotation {info.rotation}°" if info.rotation else "")
        )
    if info.video_codec:
        parts.append(f"video codec: {info.video_codec}")
    if info.audio_codec:
        parts.append(f"audio codec: {info.audio_codec}")
    if info.frame_rate:
        parts.append(f"frame rate: {info.frame_rate:.2f} fps")
    if info.probe_error:
        parts.append(f"probe: unavailable ({info.probe_error})")
    return "\n".join(parts)
