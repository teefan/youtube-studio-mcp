"""Channel identity, account summary, and local auth diagnostics."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.auth import describe_auth, token_status
from youtube_studio_mcp.formatting import channel_url, format_number, truncate
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.tools.common import LOCAL_READ_TOOL, READ_TOOL, guarded


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(annotations=LOCAL_READ_TOOL)
    @guarded
    def youtube_auth_status() -> str:
        """Show the local OAuth setup: client secret, token, scopes, and expiry.

        This never calls YouTube. Use it first when another tool reports an
        authentication error.
        """
        return describe_auth(ctx.settings)

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_account_summary() -> str:
        """Show the authenticated channel's identity and public statistics.

        Returns the channel ID, handle, URL, subscriber/view/video counts, and
        uploads playlist. Public statistics only; use `youtube_channel_report`
        for views, watch time, and revenue over a date range.
        """
        channel = ctx.api.my_channel()
        snippet = channel.get("snippet", {})
        stats = channel.get("statistics", {})
        content = channel.get("contentDetails", {})
        branding = channel.get("brandingSettings", {}).get("channel", {})

        handle = snippet.get("customUrl")
        subs = (
            "hidden"
            if stats.get("hiddenSubscriberCount")
            else format_number(stats.get("subscriberCount"))
        )
        lines = [
            f"# {snippet.get('title', '(untitled channel)')}",
            f"Account alias: {ctx.settings.account_label}",
            f"Channel ID: {channel.get('id')}",
            f"Handle: {handle or '-'}",
            f"URL: {channel_url(str(channel.get('id')), handle)}",
            f"Subscribers: {subs}",
            f"Total views: {format_number(stats.get('viewCount'))}",
            f"Public videos: {format_number(stats.get('videoCount'))}",
            f"Created: {snippet.get('publishedAt', '-')}",
            f"Country: {snippet.get('country') or branding.get('country') or '-'}",
            f"Default language: {snippet.get('defaultLanguage') or '-'}",
            f"Uploads playlist: {content.get('relatedPlaylists', {}).get('uploads', '-')}",
        ]
        if snippet.get("description"):
            lines.append(f"Description: {truncate(snippet['description'], 300)}")
        keywords = branding.get("keywords")
        if keywords:
            clean_keywords = keywords.replace('"', "")
            lines.append(f"Keywords: {truncate(clean_keywords, 300)}")

        status = token_status(ctx.settings)
        lines.append("")
        lines.append(f"Scope profile: {ctx.settings.scopes_profile}")
        lines.append(f"Granted scopes: {', '.join(status.scope_labels) or 'unknown'}")
        lines.append(
            "Note: public subscriber/view counts can differ from analytics; analytics has a "
            "48-72 hour lag and is the source of truth for reporting."
        )
        return "\n".join(lines)
