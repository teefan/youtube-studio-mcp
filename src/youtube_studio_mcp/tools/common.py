"""Shared tool annotations and error boundary."""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import Any, TypeVar

from mcp.types import ToolAnnotations

from youtube_studio_mcp.errors import YouTubeStudioError

F = TypeVar("F", bound=Callable[..., Any])

READ_TOOL = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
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

    return wrapper  # type: ignore[return-value]
