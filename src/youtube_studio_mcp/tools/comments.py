"""Comment threads, replies, moderation, and deletion."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.errors import ToolInputError, YouTubeStudioError
from youtube_studio_mcp.formatting import format_number, truncate, utf16_len
from youtube_studio_mcp.limits import (
    COMMENT_TEXT_MAX_UTF16,
    MAX_COMMENT_IDS,
    MAX_COMMENT_THREADS,
)
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.tools.common import DESTRUCTIVE_TOOL, READ_TOOL, WRITE_TOOL, guarded

MODERATION_STATUSES = {"published", "heldForReview", "rejected"}
LIST_MODERATION_STATUSES = {"published", "heldForReview"}


def _comment_line(comment: dict[str, Any], *, indent: str = "") -> str:
    snippet = comment.get("snippet", {})
    author = snippet.get("authorDisplayName") or "(unknown author)"
    published = str(snippet.get("publishedAt", ""))[:16].replace("T", " ")
    likes = format_number(snippet.get("likeCount"))
    status = snippet.get("moderationStatus")
    status_text = f" · {status}" if status and status != "published" else ""
    text = truncate(snippet.get("textDisplay") or snippet.get("textOriginal"), 900)
    return (
        f"{indent}**{author}** · {published} · {likes} likes{status_text}\n"
        f"{indent}comment_id: `{comment.get('id', '-')}`\n"
        f"{indent}{text}"
    )


def _format_thread(
    index: int,
    thread: dict[str, Any],
    include_replies: bool,
) -> str:
    snippet = thread.get("snippet", {})
    top = snippet.get("topLevelComment") or {}
    total_replies = int(snippet.get("totalReplyCount") or 0)
    lines = [f"### {index}. thread `{thread.get('id', '-')}`", _comment_line(top)]
    if include_replies:
        replies = (thread.get("replies") or {}).get("comments") or []
        if replies:
            lines.append(f"\nReplies ({len(replies)} of {total_replies} shown):")
            lines.extend(_comment_line(reply, indent="> ") for reply in replies)
        elif total_replies:
            lines.append(
                f"\nReplies: {total_replies} exist but were not returned; "
                "use comments.list with the parent comment ID if needed."
            )
    else:
        lines.append(f"Replies: {total_replies} (not expanded)")
    return "\n".join(lines)


def _validate_comment_ids(comment_ids: list[str]) -> list[str]:
    clean = [
        str(comment_id).strip() for comment_id in (comment_ids or []) if str(comment_id).strip()
    ]
    if not clean:
        raise ToolInputError("comment_ids must contain at least one comment ID")
    if len(clean) > MAX_COMMENT_IDS:
        raise ToolInputError(f"at most {MAX_COMMENT_IDS} comment IDs per call")
    return clean


def validate_moderation(status: str, ban_author: bool, confirm: bool) -> str:
    """Validate a comments.setModerationStatus request."""
    status = (status or "").strip()
    if status not in MODERATION_STATUSES:
        raise ToolInputError("status must be one of " + ", ".join(sorted(MODERATION_STATUSES)))
    if status == "rejected" and not confirm:
        raise ToolInputError(
            "rejecting comments is irreversible. Call again with confirm=True if you "
            "have verified the comment IDs, or use heldForReview for reversible review."
        )
    if ban_author and status != "rejected":
        raise ToolInputError("ban_author is only valid when status=rejected")
    return status


def validate_list_moderation(status: str) -> str:
    """Validate the moderation filter supported by commentThreads.list."""
    status = (status or "").strip()
    if not status:
        return ""
    if status not in LIST_MODERATION_STATUSES:
        raise ToolInputError(
            "moderation_status must be published or heldForReview. YouTube cannot list "
            "rejected comments through this method, and likelySpam is deprecated."
        )
    return status


def build_top_level_comment_body(channel_id: str, video_id: str, text: str) -> dict[str, Any]:
    """Build a commentThreads.insert body for a new video comment."""
    return {
        "snippet": {
            "channelId": channel_id,
            "videoId": video_id,
            "topLevelComment": {"snippet": {"textOriginal": text}},
        }
    }


def _set_comment_moderation(
    api: Any,
    comment_ids: list[str],
    status: str,
    *,
    ban_author: bool = False,
) -> Any:
    """Apply a moderation status using the API's repeated ``id`` parameter."""
    request = (
        api.youtube()
        .comments()
        .setModerationStatus(
            id=comment_ids,
            moderationStatus=status,
            banAuthor=bool(ban_author),
        )
    )
    return api.execute(
        "comments.setModerationStatus",
        request,
        detail=f"{len(comment_ids)} comments -> {status}",
    )


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_list_comments(
        video_id: str = "",
        limit: int = 20,
        include_replies: bool = True,
        order: str = "time",
        search_terms: str = "",
        moderation_status: str = "",
        page_token: str = "",
    ) -> str:
        """List comment threads for a video or the whole channel.

        Args:
            video_id: Limit to one video; omit for all videos on the channel.
            limit: Threads to return (1-100, default 20).
            include_replies: Include the replies bundled with each thread.
            order: time (newest first) or relevance (video-specific only).
            search_terms: Optional words to filter comments.
            moderation_status: published (default) or heldForReview. YouTube cannot
                list rejected comments through this method; likelySpam is deprecated.
            page_token: Opaque token from a previous call.

        The authenticated account must own the channel or have moderator access.
        By default YouTube returns only published threads; set
        moderation_status=heldForReview to review comments awaiting moderation.
        """
        order = (order or "time").strip().lower()
        if order not in {"time", "relevance"}:
            raise ToolInputError("order must be time or relevance")
        video_id = (video_id or "").strip()
        if order == "relevance" and not video_id:
            raise ToolInputError("order=relevance requires a video_id")
        if order == "relevance" and search_terms.strip():
            raise ToolInputError("search_terms cannot be combined with order=relevance")
        limit = max(1, min(int(limit), MAX_COMMENT_THREADS))
        params: dict[str, Any] = {
            "part": "snippet,replies" if include_replies else "snippet",
            "maxResults": limit,
            "order": order,
            "textFormat": "plainText",
        }
        if video_id:
            params["videoId"] = video_id
        else:
            params["allThreadsRelatedToChannelId"] = ctx.api.channel_id()
        if search_terms.strip():
            params["searchTerms"] = search_terms.strip()
        if moderation_status:
            params["moderationStatus"] = validate_list_moderation(moderation_status)
        if page_token:
            params["pageToken"] = page_token

        response = ctx.api.execute(
            "commentThreads.list",
            ctx.api.youtube().commentThreads().list(**params),
            detail=video_id or "all channel comments",
        )
        threads = response.get("items") or []
        if not threads:
            return "No comment threads found."
        body = "\n\n".join(
            _format_thread(index, thread, include_replies)
            for index, thread in enumerate(threads, 1)
        )
        lines = [
            f"# Comment threads ({len(threads)} shown)",
            body,
        ]
        if response.get("nextPageToken"):
            lines.append(f"\nNext page token: `{response['nextPageToken']}`")
        lines.append(
            "\nUse `youtube_reply_to_comment` with a comment_id, or "
            "`youtube_moderate_comments` with one or more IDs."
        )
        return "\n".join(lines)

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_post_comment(video_id: str, text: str) -> str:
        """Post a new top-level comment on a video as the channel.

        This is useful for a pinned question or a correction notice. YouTube's
        public API cannot pin a comment; pin it manually in Studio afterwards.

        Args:
            video_id: Video to comment on.
            text: Comment text (max 10,000 characters).
        """
        video_id = (video_id or "").strip()
        text = (text or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        if not text:
            raise ToolInputError("text is required")
        if utf16_len(text) > COMMENT_TEXT_MAX_UTF16:
            raise ToolInputError(f"comment text exceeds {COMMENT_TEXT_MAX_UTF16:,} characters")

        body = build_top_level_comment_body(ctx.api.channel_id(), video_id, text)
        response = ctx.api.execute(
            "commentThreads.insert",
            ctx.api.youtube().commentThreads().insert(part="snippet", body=body),
            detail=video_id,
        )
        thread_snippet = response.get("snippet", {})
        top = thread_snippet.get("topLevelComment", {})
        comment_id = top.get("id", "-")
        url = f"https://www.youtube.com/watch?v={video_id}&lc={comment_id}"
        return (
            f"Posted a top-level comment on {video_id}.\n"
            f"Comment ID: `{comment_id}`\n"
            f"Thread ID: `{response.get('id', '-')}`\n"
            f"URL: {url}\n"
            "Pin it manually in YouTube Studio; the API cannot pin comments."
        )

    @mcp.tool(annotations=WRITE_TOOL)
    @guarded
    def youtube_reply_to_comment(comment_id: str, text: str) -> str:
        """Reply to a comment as the channel. Text is limited to 10,000 characters.

        Requires the manage scope profile (youtube.force-ssl).
        """
        comment_id = (comment_id or "").strip()
        text = (text or "").strip()
        if not comment_id:
            raise ToolInputError("comment_id is required")
        if not text:
            raise ToolInputError("text is required")
        if utf16_len(text) > COMMENT_TEXT_MAX_UTF16:
            raise ToolInputError(f"comment text exceeds {COMMENT_TEXT_MAX_UTF16:,} characters")

        response = ctx.api.execute(
            "comments.insert",
            ctx.api.youtube()
            .comments()
            .insert(
                part="snippet", body={"snippet": {"parentId": comment_id, "textOriginal": text}}
            ),
            detail=comment_id,
        )
        snippet = response.get("snippet", {})
        video_id = snippet.get("videoId", "")
        url = (
            f"https://www.youtube.com/watch?v={video_id}&lc={response.get('id')}"
            if video_id
            else "-"
        )
        return (
            f"Reply posted: `{response.get('id', '-')}`\n"
            f"Author: {snippet.get('authorDisplayName', '-')}\n"
            f"URL: {url}"
        )

    @mcp.tool(annotations=DESTRUCTIVE_TOOL)
    @guarded
    def youtube_moderate_comments(
        comment_ids: list[str],
        status: str,
        ban_author: bool = False,
        confirm: bool = False,
    ) -> str:
        """Set moderation status on one or more comments.

        Args:
            comment_ids: Comment IDs to update (max 50).
            status: published, heldForReview, or rejected.
            ban_author: Also ban the author (only valid with rejected).
            confirm: Required when status is rejected.

        `rejected` is irreversible: Google does not allow a rejected comment to
        return to published, and rejecting a top-level comment hides all of its
        replies. `heldForReview` and `published` remain reversible. The account
        must own the channel or be a moderator.
        """
        ids = _validate_comment_ids(comment_ids)
        status = validate_moderation(status, ban_author, confirm)
        _set_comment_moderation(ctx.api, ids, status, ban_author=ban_author)
        suffix = " The author was also banned." if ban_author else ""
        permanence = " This rejection is permanent." if status == "rejected" else ""
        return f"Set moderation status to {status} for {len(ids)} comment(s).{suffix}{permanence}"

    @mcp.tool(annotations=DESTRUCTIVE_TOOL)
    @guarded
    def youtube_delete_comment(comment_id: str, confirm: bool = False) -> str:
        """Permanently delete a comment. Requires confirm=True.

        The first call returns the comment text as a preview. Prefer
        `youtube_moderate_comments` with status=heldForReview when reversible
        review is enough.
        """
        comment_id = (comment_id or "").strip()
        if not comment_id:
            raise ToolInputError("comment_id is required")
        response = ctx.api.execute(
            "comments.list",
            ctx.api.youtube().comments().list(part="snippet", id=comment_id),
            detail=comment_id,
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no comment found with ID {comment_id!r}")
        comment = items[0]
        if not confirm:
            return (
                f"Preview: would permanently delete comment `{comment_id}` by "
                f"{comment.get('snippet', {}).get('authorDisplayName', '(unknown)')}:\n"
                f"{truncate(comment.get('snippet', {}).get('textDisplay'), 500)}\n"
                "Call again with confirm=True to delete."
            )
        ctx.api.execute(
            "comments.delete",
            ctx.api.youtube().comments().delete(id=comment_id),
            detail=comment_id,
        )
        return f"Deleted comment `{comment_id}`. This is permanent."
