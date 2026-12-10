"""Caption track listing, uploads, and downloads.

Bilingual subtitles are just multiple caption tracks, one per language. Upload
SRT/VTT files with the appropriate BCP-47 language code.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from googleapiclient.http import MediaFileUpload
from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.formatting import table, truncate
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.media import validate_caption_path
from youtube_studio_mcp.tools.common import READ_TOOL, WRITE_TOOL, guarded

_CAPTION_FORMATS = {"srt", "vtt", "sbv"}
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")


def _safe(value: str) -> str:
    return _SAFE_NAME.sub("-", value).strip("-") or "caption"


def _unique_path(directory: Path, stem: str, extension: str) -> Path:
    candidate = directory / f"{stem}.{extension}"
    counter = 2
    while candidate.exists():
        candidate = directory / f"{stem}-{counter}.{extension}"
        counter += 1
    return candidate


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_list_captions(video_id: str) -> str:
        """List caption/subtitle tracks for a video owned by the channel."""
        video_id = (video_id or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        response = ctx.api.execute(
            "captions.list",
            ctx.api.youtube().captions().list(part="snippet", videoId=video_id),
            detail=video_id,
        )
        items = response.get("items") or []
        if not items:
            return f"No caption tracks found for {video_id}."
        rows = []
        for caption in items:
            snippet = caption.get("snippet", {})
            rows.append(
                [
                    caption.get("id", "-"),
                    snippet.get("language", "-"),
                    truncate(snippet.get("name"), 40),
                    snippet.get("trackKind", "-"),
                    "yes" if snippet.get("isDraft") else "no",
                    snippet.get("status", "-"),
                ]
            )
        return (
            f"# Caption tracks for {video_id}\n"
            + table(["ID", "Language", "Name", "Kind", "Draft", "Status"], rows)
            + "\n\nUpload with `youtube_upload_caption`, download with "
            "`youtube_download_caption`."
        )

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_upload_caption(
        video_id: str,
        file_path: str,
        language: str,
        name: str = "",
        is_draft: bool = False,
    ) -> str:
        """Upload an SRT/VTT/SBV subtitle track for a video.

        Args:
            video_id: Video that owns the caption track.
            file_path: Local .srt, .vtt, or .sbv file.
            language: BCP-47 language code, e.g. vi, en, en-US.
            name: Track name shown in Studio (default: language code).
            is_draft: Keep the track as a draft instead of publishing it.

        Uploading another track with the same language updates the existing
        track; use distinct language codes for bilingual subtitles.
        """
        video_id = (video_id or "").strip()
        language = (language or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        if not language:
            raise ToolInputError("language is required (BCP-47, e.g. vi or en-US)")
        path = validate_caption_path(file_path, ctx.settings)
        snippet: dict[str, Any] = {
            "videoId": video_id,
            "language": language,
            "name": name.strip() or language,
            "isDraft": bool(is_draft),
        }
        media = MediaFileUpload(str(path), mimetype="application/octet-stream", resumable=False)
        response = ctx.api.execute(
            "captions.insert",
            ctx.api.youtube()
            .captions()
            .insert(part="snippet", body={"snippet": snippet}, media_body=media),
            detail=f"{video_id} {language}",
        )
        result = response.get("snippet", {})
        return (
            f"Uploaded caption track `{response.get('id', '-')}` for {video_id}.\n"
            f"Language: {result.get('language', language)}\n"
            f"Name: {result.get('name', snippet['name'])}\n"
            f"Draft: {'yes' if result.get('isDraft', is_draft) else 'no'}\n"
            f"Source: {path}"
        )

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_download_caption(
        video_id: str,
        caption_id: str,
        output_format: str = "srt",
    ) -> str:
        """Download a caption track into the server's local exports directory.

        This writes a new file under the server's state directory, so it is
        annotated as a write tool even though it makes no YouTube write call.

        Args:
            video_id: Video that owns the caption.
            caption_id: Caption track ID from `youtube_list_captions`.
            output_format: srt (default), vtt, or sbv.

        Returns the local file path so another tool or the user can read it.
        The server writes only inside its XDG state exports directory.
        """
        video_id = (video_id or "").strip()
        caption_id = (caption_id or "").strip()
        output_format = (output_format or "srt").strip().lower()
        if not video_id or not caption_id:
            raise ToolInputError("video_id and caption_id are required")
        if output_format not in _CAPTION_FORMATS:
            raise ToolInputError("output_format must be srt, vtt, or sbv")

        payload = ctx.api.execute(
            "captions.download",
            ctx.api.youtube().captions().download(id=caption_id, tfmt=output_format),
            detail=f"{video_id}/{caption_id}",
        )
        if isinstance(payload, str):
            content = payload.encode("utf-8")
        else:
            content = bytes(payload)

        export_dir = ctx.settings.export_dir
        export_dir.mkdir(parents=True, exist_ok=True)
        try:
            export_dir.chmod(0o700)
        except OSError:
            pass
        path = _unique_path(export_dir, f"{_safe(video_id)}-{_safe(caption_id)}", output_format)
        path.write_bytes(content)
        return (
            f"Downloaded caption track {caption_id} for {video_id}.\n"
            f"Format: {output_format}\n"
            f"Size: {len(content):,} bytes\n"
            f"Path: {path}"
        )
