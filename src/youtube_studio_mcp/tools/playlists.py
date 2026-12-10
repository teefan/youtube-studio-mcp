"""Playlist listing, creation, membership, updates, and cover images."""

from __future__ import annotations

from typing import Any

from googleapiclient.http import MediaFileUpload
from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.config import PRIVACY_VALUES
from youtube_studio_mcp.errors import ToolInputError, YouTubeStudioError
from youtube_studio_mcp.formatting import format_number, table, truncate, utf16_len
from youtube_studio_mcp.limits import (
    MAX_PLAYLIST_ITEMS,
    PLAYLIST_DESCRIPTION_MAX_UTF16,
    PLAYLIST_ITEM_NOTE_MAX_UTF16,
    PLAYLIST_TITLE_MAX_UTF16,
)
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.media import probe_media, validate_thumbnail_path
from youtube_studio_mcp.tools.common import READ_TOOL, WRITE_TOOL, guarded


def build_playlist_update(
    playlist: dict[str, Any],
    *,
    title: str | None = None,
    description: str | None = None,
    privacy_status: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a full playlist update that does not clear untouched fields."""
    if title is None and description is None and privacy_status is None:
        raise ToolInputError("provide at least one field to update")

    snippet = playlist.get("snippet") or {}
    body_snippet: dict[str, Any] = {}
    for key in ("title", "description", "defaultLanguage"):
        if key in snippet and snippet[key] is not None:
            body_snippet[key] = snippet[key]
    if not body_snippet.get("title"):
        raise YouTubeStudioError("playlist is missing its current title")

    if title is not None:
        title = title.strip()
        if not title:
            raise ToolInputError("title cannot be empty")
        title_length = utf16_len(title)
        if title_length > PLAYLIST_TITLE_MAX_UTF16:
            raise ToolInputError(
                f"playlist title is {title_length} UTF-16 code units; "
                f"YouTube allows at most {PLAYLIST_TITLE_MAX_UTF16}"
            )
        body_snippet["title"] = title
    if description is not None:
        if utf16_len(description) > PLAYLIST_DESCRIPTION_MAX_UTF16:
            raise ToolInputError(
                f"playlist description exceeds {PLAYLIST_DESCRIPTION_MAX_UTF16:,} characters"
            )
        body_snippet["description"] = description

    body: dict[str, Any] = {"id": _playlist_id(playlist), "snippet": body_snippet}
    parts = ["snippet"]
    if privacy_status is not None:
        privacy = privacy_status.strip().lower()
        if privacy not in PRIVACY_VALUES:
            raise ToolInputError("privacy_status must be private, unlisted, or public")
        body["status"] = {"privacyStatus": privacy}
        parts.append("status")
    localizations = playlist.get("localizations") or {}
    if localizations:
        body["localizations"] = localizations
        parts.append("localizations")
    return ",".join(parts), body


def build_playlist_item_update(
    item: dict[str, Any],
    *,
    position: int | None = None,
    note: str | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a playlist-item update that preserves position and note by default."""
    if position is None and note is None:
        raise ToolInputError("provide position or note to update")
    snippet = item.get("snippet") or {}
    resource = snippet.get("resourceId") or {}
    playlist_id = snippet.get("playlistId")
    video_id = resource.get("videoId")
    if not playlist_id or not video_id:
        raise YouTubeStudioError("playlist item is missing its playlist/video identifiers")
    if position is not None and int(position) < 0:
        raise ToolInputError("position must be zero or greater")
    if note is not None and utf16_len(note) > PLAYLIST_ITEM_NOTE_MAX_UTF16:
        raise ToolInputError(
            f"playlist item note exceeds YouTube's {PLAYLIST_ITEM_NOTE_MAX_UTF16}-character limit"
        )

    content = item.get("contentDetails") or {}
    current_position = snippet.get("position")
    item_id = str(item.get("id") or "").strip()
    if not item_id:
        raise YouTubeStudioError("playlist item is missing its ID")
    body: dict[str, Any] = {
        "id": item_id,
        "snippet": {
            "playlistId": playlist_id,
            "resourceId": resource,
            "position": (
                int(position)
                if position is not None
                else (0 if current_position is None else int(current_position))
            ),
        },
        "contentDetails": {
            "note": note if note is not None else str(content.get("note") or ""),
        },
    }
    return "snippet,contentDetails", body


def playlist_url(playlist_id: str) -> str:
    return f"https://www.youtube.com/playlist?list={playlist_id}"


def _playlist_id(playlist: dict[str, Any]) -> str:
    playlist_id = str(playlist.get("id") or "").strip()
    if not playlist_id:
        raise YouTubeStudioError("playlist is missing its ID")
    return playlist_id


def register(mcp: MCPServer, ctx: AppContext) -> None:
    # ------------------------------------------------------------------ reads

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_list_playlists(limit: int = 25, page_token: str = "") -> str:
        """List the channel's playlists with privacy status and item counts.

        Args:
            limit: Playlists to return (1-50, default 25).
            page_token: Opaque token from a previous call.
        """
        limit = max(1, min(int(limit), 50))
        response = ctx.api.list_my_playlists(limit, page_token or None)
        items = response.get("items") or []
        if not items:
            return "No playlists found on this channel."
        rows = []
        for playlist in items:
            snippet = playlist.get("snippet", {})
            status = playlist.get("status", {})
            details = playlist.get("contentDetails", {})
            rows.append(
                [
                    playlist.get("id", "-"),
                    truncate(snippet.get("title"), 60),
                    status.get("privacyStatus", "-"),
                    format_number(details.get("itemCount")),
                    str(snippet.get("publishedAt", ""))[:10],
                ]
            )
        lines = [
            f"# Playlists ({len(items)} shown)",
            table(["ID", "Title", "Privacy", "Items", "Created"], rows),
        ]
        if response.get("nextPageToken"):
            lines.append(f"\nNext page token: `{response['nextPageToken']}`")
        return "\n".join(lines)

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_list_playlist_items(
        playlist_id: str,
        limit: int = 50,
        page_token: str = "",
    ) -> str:
        """List the videos in a playlist in playlist order.

        Args:
            playlist_id: Playlist ID from `youtube_list_playlists`.
            limit: Items to return (1-50, default 50).
            page_token: Opaque token from a previous call.

        Shows position, video ID, title, privacy, published date, and the
        playlist item ID. Use the position with `youtube_update_playlist_item`.
        """
        playlist_id = (playlist_id or "").strip()
        if not playlist_id:
            raise ToolInputError("playlist_id is required")
        limit = max(1, min(int(limit), MAX_PLAYLIST_ITEMS))
        params: dict[str, Any] = {
            "part": "snippet,contentDetails,status",
            "playlistId": playlist_id,
            "maxResults": limit,
        }
        if page_token:
            params["pageToken"] = page_token
        response = ctx.api.execute(
            "playlistItems.list",
            ctx.api.youtube().playlistItems().list(**params),
            detail=playlist_id,
        )
        items = response.get("items") or []
        if not items:
            return f"No items found in playlist {playlist_id}."
        rows = []
        for item in items:
            snippet = item.get("snippet", {})
            content = item.get("contentDetails", {})
            status = item.get("status", {})
            video_id = content.get("videoId") or snippet.get("resourceId", {}).get("videoId", "-")
            rows.append(
                [
                    snippet.get("position", "-"),
                    video_id,
                    truncate(snippet.get("title"), 65),
                    status.get("privacyStatus", "-"),
                    str(content.get("videoPublishedAt", ""))[:10] or "-",
                    item.get("id", "-"),
                ]
            )
        lines = [
            f"# Playlist items ({len(items)} shown)",
            table(
                ["Pos", "Video ID", "Title", "Privacy", "Published", "Playlist item ID"],
                rows,
            ),
        ]
        if response.get("nextPageToken"):
            lines.append(f"\nNext page token: `{response['nextPageToken']}`")
        return "\n".join(lines)

    # ------------------------------------------------------- playlist metadata

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_create_playlist(
        title: str,
        description: str = "",
        privacy_status: str = "private",
    ) -> str:
        """Create an empty playlist.

        Args:
            title: Playlist title (max 150 characters).
            description: Optional description.
            privacy_status: private (default), unlisted, or public.
        """
        title = (title or "").strip()
        if not title:
            raise ToolInputError("title is required")
        if utf16_len(title) > PLAYLIST_TITLE_MAX_UTF16:
            raise ToolInputError(
                f"playlist title exceeds {PLAYLIST_TITLE_MAX_UTF16} UTF-16 code units"
            )
        privacy = (privacy_status or "private").strip().lower()
        if privacy not in PRIVACY_VALUES:
            raise ToolInputError("privacy_status must be private, unlisted, or public")
        body: dict[str, Any] = {
            "snippet": {"title": title, "description": description or ""},
            "status": {"privacyStatus": privacy},
        }
        response = ctx.api.execute(
            "playlists.insert",
            ctx.api.youtube().playlists().insert(part="snippet,status", body=body),
            detail=title[:80],
        )
        playlist_id = str(response.get("id", ""))
        created_title = response.get("snippet", {}).get("title", title)
        created_privacy = response.get("status", {}).get("privacyStatus", privacy)
        return (
            f"Created playlist `{playlist_id}` — {created_title}\n"
            f"Privacy: {created_privacy}\n"
            f"URL: {playlist_url(playlist_id)}"
        )

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_update_playlist(
        playlist_id: str,
        title: str | None = None,
        description: str | None = None,
        privacy_status: str | None = None,
    ) -> str:
        """Update a playlist's title, description, or privacy.

        Only the provided fields change; the tool reads the current playlist and
        preserves its description, default language, localizations, and other
        mutable fields. Pass an empty description to clear it.
        """
        playlist_id = (playlist_id or "").strip()
        if not playlist_id:
            raise ToolInputError("playlist_id is required")
        response = ctx.api.execute(
            "playlists.list",
            ctx.api.youtube().playlists().list(part="snippet,status,localizations", id=playlist_id),
            detail=playlist_id,
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no playlist found with ID {playlist_id!r}")
        part, body = build_playlist_update(
            items[0],
            title=title,
            description=description,
            privacy_status=privacy_status,
        )
        updated = ctx.api.execute(
            "playlists.update",
            ctx.api.youtube().playlists().update(part=part, body=body),
            detail=playlist_id,
        )
        return (
            f"Updated playlist `{playlist_id}` — "
            f"{updated.get('snippet', {}).get('title', body['snippet']['title'])}\n"
            f"Privacy: {updated.get('status', {}).get('privacyStatus', '-')}\n"
            f"URL: {playlist_url(playlist_id)}"
        )

    # -------------------------------------------------------- playlist items

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_add_to_playlist(
        playlist_id: str,
        video_id: str,
        position: int = -1,
        note: str = "",
    ) -> str:
        """Add a video to a playlist.

        Args:
            playlist_id: Destination playlist ID.
            video_id: Video to add.
            position: Zero-based position; -1 appends to the end (default).
            note: Optional note stored on the playlist item.
        """
        playlist_id = (playlist_id or "").strip()
        video_id = (video_id or "").strip()
        if not playlist_id or not video_id:
            raise ToolInputError("playlist_id and video_id are required")
        if note and utf16_len(note) > PLAYLIST_ITEM_NOTE_MAX_UTF16:
            raise ToolInputError(
                f"playlist item note exceeds YouTube's "
                f"{PLAYLIST_ITEM_NOTE_MAX_UTF16}-character limit"
            )
        snippet: dict[str, Any] = {
            "playlistId": playlist_id,
            "resourceId": {"kind": "youtube#video", "videoId": video_id},
        }
        if position is not None and int(position) >= 0:
            snippet["position"] = int(position)
        body: dict[str, Any] = {"snippet": snippet}
        if note:
            body["contentDetails"] = {"note": note}
        response = ctx.api.execute(
            "playlistItems.insert",
            ctx.api.youtube().playlistItems().insert(part="snippet,contentDetails", body=body),
            detail=f"{video_id} -> {playlist_id}",
        )
        return (
            f"Added {video_id} to playlist {playlist_id}.\n"
            f"Playlist item ID: `{response.get('id', '-')}`\n"
            f"URL: {playlist_url(playlist_id)}"
        )

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_update_playlist_item(
        playlist_id: str,
        video_id: str,
        position: int | None = None,
        note: str | None = None,
    ) -> str:
        """Reorder a playlist item or update its note.

        The tool reads the current item first, so changing only the note keeps
        the position, and changing only the position keeps the note. Pass an
        empty note to clear it. Position changes apply only to manually sorted
        playlists.
        """
        playlist_id = (playlist_id or "").strip()
        video_id = (video_id or "").strip()
        if not playlist_id or not video_id:
            raise ToolInputError("playlist_id and video_id are required")
        response = ctx.api.execute(
            "playlistItems.list",
            ctx.api.youtube()
            .playlistItems()
            .list(
                part="snippet,contentDetails",
                playlistId=playlist_id,
                videoId=video_id,
                maxResults=MAX_PLAYLIST_ITEMS,
            ),
            detail=f"{video_id} in {playlist_id}",
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"{video_id} is not in playlist {playlist_id}")
        part, body = build_playlist_item_update(
            items[0],
            position=position,
            note=note,
        )
        updated = ctx.api.execute(
            "playlistItems.update",
            ctx.api.youtube().playlistItems().update(part=part, body=body),
            detail=f"{video_id} in {playlist_id}",
        )
        snippet = updated.get("snippet", {})
        content = updated.get("contentDetails", {})
        return (
            f"Updated playlist item `{updated.get('id', body['id'])}` "
            f"in {playlist_id}.\n"
            f"Position: {snippet.get('position', body['snippet']['position'])}\n"
            f"Note: {content.get('note', body['contentDetails']['note']) or '(empty)'}"
        )

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_remove_from_playlist(playlist_id: str, video_id: str) -> str:
        """Remove every occurrence of a video from a playlist.

        YouTube allows duplicate items in a playlist, so all matching items are
        deleted. Each deletion costs 50 quota units.
        """
        playlist_id = (playlist_id or "").strip()
        video_id = (video_id or "").strip()
        if not playlist_id or not video_id:
            raise ToolInputError("playlist_id and video_id are required")
        response = ctx.api.execute(
            "playlistItems.list",
            ctx.api.youtube()
            .playlistItems()
            .list(
                part="id",
                playlistId=playlist_id,
                videoId=video_id,
                maxResults=MAX_PLAYLIST_ITEMS,
            ),
            detail=f"{video_id} in {playlist_id}",
        )
        items = response.get("items") or []
        if not items:
            return f"{video_id} is not in playlist {playlist_id}."
        deleted = 0
        for item in items:
            item_id = item.get("id")
            if not item_id:
                continue
            ctx.api.execute(
                "playlistItems.delete",
                ctx.api.youtube().playlistItems().delete(id=item_id),
                detail=item_id,
            )
            deleted += 1
        return (
            f"Removed {video_id} from playlist {playlist_id} ({deleted} playlist item(s) deleted)."
        )

    # ------------------------------------------------------------ cover image

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_set_playlist_cover(playlist_id: str, image_path: str) -> str:
        """Set a square custom cover image for a playlist.

        YouTube requires a 1:1 image, and the channel must be eligible for
        custom thumbnails. The tool updates the existing hero image when one is
        already present, otherwise it inserts a new one. ffprobe is used to
        check the aspect ratio when available.
        """
        playlist_id = (playlist_id or "").strip()
        if not playlist_id:
            raise ToolInputError("playlist_id is required")
        path = validate_thumbnail_path(image_path, ctx.settings)
        info = probe_media(path)
        if (
            info.width
            and info.height
            and abs(info.width - info.height) > max(info.width, info.height) * 0.05
        ):
            raise ToolInputError(
                f"playlist cover must be square (1:1); got {info.width}x{info.height}"
            )

        listing = ctx.api.execute(
            "playlistImages.list",
            ctx.api.youtube()
            .playlistImages()
            .list(part="snippet", parent=playlist_id, maxResults=50),
            detail=playlist_id,
        )
        images = listing.get("items") or []
        hero = next(
            (image for image in images if image.get("snippet", {}).get("type") == "hero"),
            None,
        )
        media = MediaFileUpload(
            str(path),
            mimetype="image/jpeg" if path.suffix.lower() != ".png" else "image/png",
        )
        if hero:
            response = ctx.api.execute(
                "playlistImages.update",
                ctx.api.youtube()
                .playlistImages()
                .update(media_body=media, body={"id": hero.get("id", "")}),
                detail=playlist_id,
            )
            action = "updated"
        else:
            response = ctx.api.execute(
                "playlistImages.insert",
                ctx.api.youtube()
                .playlistImages()
                .insert(
                    part="snippet",
                    body={"snippet": {"playlistId": playlist_id, "type": "hero"}},
                    media_body=media,
                ),
                detail=playlist_id,
            )
            action = "added"
        return (
            f"Playlist cover {action} for {playlist_id}.\n"
            f"Image ID: `{response.get('id', '-')}`\n"
            f"Source: {path}\n"
            f"URL: {playlist_url(playlist_id)}"
        )
