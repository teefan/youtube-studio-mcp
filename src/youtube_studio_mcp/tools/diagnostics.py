"""Local diagnostics that do not call YouTube."""

from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.quota import format_usage_report
from youtube_studio_mcp.tools.common import LOCAL_READ_TOOL, guarded


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(annotations=LOCAL_READ_TOOL)
    @guarded
    def youtube_quota_usage() -> str:
        """Show locally recorded API usage for today (Pacific Time).

        Google does not expose remaining quota, so this is a best-effort,
        per-account and per-machine ledger, not an account/project-wide total.
        It helps avoid burning the separate 100/day search and upload buckets.
        """
        return format_usage_report(
            ctx.ledger.usage_today(),
            db_path=ctx.settings.quota_db_path,
            available=ctx.ledger.available,
        )
