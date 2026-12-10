"""MCP server assembly and transports.

stdout is reserved for JSON-RPC in stdio mode, so all application logging goes
to stderr. YouTube API calls are synchronous; the MCP SDK runs tool handlers in
worker threads, which keeps the event loop responsive.
"""

from __future__ import annotations

import logging
import os
import signal
import sys
from typing import Any

from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp import __version__
from youtube_studio_mcp.config import Settings, get_settings
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.tools import (
    account,
    analytics,
    captions,
    comments,
    diagnostics,
    playlists,
    validation,
    videos,
)

logger = logging.getLogger(__name__)

INSTRUCTIONS = """
Manage a YouTube channel the way YouTube Studio does, using only official
YouTube APIs. Typical workflow:

- Start with `youtube_account_summary` to confirm the channel and token.
- Use `youtube_channel_report` or `youtube_analytics_query` for analytics.
  Analytics can lag 48-72 hours; prefer complete days.
- List videos with `youtube_list_videos` (uploads playlist, cheap) rather than
  repeated search.
- Before uploading, call `youtube_validate_publish_package` and
  `youtube_probe_media` to check metadata, chapters, thumbnails, captions and
  duration/aspect. Uploads default to private; never make a video public
  without explicit user confirmation (`confirm_public=True`).
- For large 4K masters, pass `background=True` to `youtube_upload_video` and
  poll `youtube_upload_status`; a synchronous upload can block the client for
  a long time.
- `made_for_kids` is a legal audience declaration. Decide it explicitly for
  every upload; the tool refuses to guess.
- Set `contains_synthetic_media=True` when narration uses a cloned or synthetic
  voice. On updates, pass it explicitly whenever you change status fields,
  because YouTube does not return it.
- Finish uploads with `youtube_set_thumbnail` and `youtube_upload_captions`
  (it maps .vi_VN/.en_US/.zh_TW filenames to YouTube language codes). Add
  translated titles/descriptions with `youtube_set_localizations`.
  Wait until processing succeeds before setting a thumbnail on a Short.
- Destructive tools require confirm=True and should only be used when the user
  explicitly asks; deletion through the API is permanent.
- `youtube_quota_usage` shows this machine's estimated quota use. search.list
  and videos.insert each have a small separate daily bucket.
""".strip()


def build_server(settings: Settings | None = None) -> MCPServer:
    settings = settings or get_settings()
    configure_logging(settings.log_level)
    ctx = AppContext.create(settings)

    instructions = f"Active local account alias: {settings.account_label}.\n\n{INSTRUCTIONS}"
    mcp = MCPServer(
        "youtube-studio",
        title="YouTube Studio",
        version=__version__,
        instructions=instructions,
    )

    account.register(mcp, ctx)
    analytics.register(mcp, ctx)
    videos.register(mcp, ctx)
    comments.register(mcp, ctx)
    playlists.register(mcp, ctx)
    captions.register(mcp, ctx)
    validation.register(mcp, ctx)
    diagnostics.register(mcp, ctx)

    if settings.read_only:
        logger.info("read-only mode: write API calls will be refused")
    return mcp


def configure_logging(level: str = "INFO") -> None:
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    logging.basicConfig(
        level=numeric,
        stream=sys.stderr,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    # Google API client logs can be noisy at DEBUG.
    logging.getLogger("googleapiclient.discovery_cache").setLevel(logging.ERROR)


def run_stdio(settings: Settings | None = None) -> None:
    mcp = build_server(settings)
    _install_stdio_sigint_handler()
    mcp.run(transport="stdio")


def run_streamable_http(
    host: str = "127.0.0.1",
    port: int = 8820,
    path: str = "/mcp",
    settings: Settings | None = None,
) -> None:
    mcp = build_server(settings)
    mcp.run(
        transport="streamable-http",
        host=host,
        port=port,
        streamable_http_path=path,
    )


def _install_stdio_sigint_handler() -> None:
    """Shut down promptly on Ctrl+C/SIGTERM.

    The SDK stdio reader parks on a blocking readline; asyncio cancellation
    cannot interrupt it, so exit immediately. The OS reclaims the SQLite ledger
    and sockets.
    """

    def _shutdown(signum: int, _frame: Any) -> None:
        os._exit(130 if signum == signal.SIGINT else 0)

    try:
        signal.signal(signal.SIGINT, _shutdown)
        signal.signal(signal.SIGTERM, _shutdown)
    except (ValueError, OSError):
        pass


if __name__ == "__main__":
    run_stdio()
