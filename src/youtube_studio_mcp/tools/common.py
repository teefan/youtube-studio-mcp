"""Shared tool annotations and error boundary."""

from __future__ import annotations

import functools
import logging
from collections.abc import Callable
from typing import Any, TypeVar

from mcp.types import ToolAnnotations

from youtube_studio_mcp.errors import YouTubeStudioError

logger = logging.getLogger(__name__)

F = TypeVar("F", bound=Callable[..., Any])

READ_TOOL = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
LOCAL_READ_TOOL = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE_TOOL = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
DESTRUCTIVE_TOOL = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)


def guarded(fn: F) -> F:
    """Turn expected failures into readable tool text instead of a stack trace."""

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except YouTubeStudioError as exc:
            return f"ERROR: {exc}"
        except (TypeError, ValueError, OSError) as exc:
            # Local validation/coercion failures: keep them readable instead of
            # leaking a traceback into the MCP client.
            logger.warning("invalid tool input in %s: %s", fn.__name__, exc)
            return f"ERROR: invalid input: {exc}"
        except Exception as exc:
            logger.exception("unexpected failure in tool %s", fn.__name__)
            return f"ERROR: unexpected {type(exc).__name__}; see the server logs."

    return wrapper  # type: ignore[return-value]
