"""Playlist listing, creation, and membership management."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.formatting import format_number, table, truncate
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.tools.common import READ_TOOL, WRITE_TOOL, guarded

PLAYLIST_PRIVACY = {"private", "unlisted", "public"}


def playlist_url(playlist_id: str) -> str:
    return f"https://www.youtube.com/playlist?list={playlist_id}"


def register(mcp: MCPServer, ctx: AppContext) -> None:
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
        if len(title) > 150:
            raise ToolInputError("playlist title exceeds 150 characters")
        privacy = (privacy_status or "private").strip().lower()
        if privacy not in PLAYLIST_PRIVACY:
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
        return (
            f"Created playlist `{playlist_id}` — {response.get('snippet', {}).get('title', title)}\n"
            f"Privacy: {response.get('status', {}).get('privacyStatus', privacy)}\n"
            f"URL: {playlist_url(playlist_id)}"
        )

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
            .list(part="id", playlistId=playlist_id, videoId=video_id, maxResults=50),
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
