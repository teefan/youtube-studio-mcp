"""YouTube Analytics API v2 reports, with Studio-like presets.

Analytics data lags roughly 48-72 hours, and the current day is incomplete.
All dates are inclusive and use YouTube's reporting calendar.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from mcp.server.mcpserver import MCPServer

from youtube_studio_mcp.errors import ToolInputError, YouTubeStudioError
from youtube_studio_mcp.formatting import format_number, table, truncate, video_url
from youtube_studio_mcp.limits import MAX_ANALYTICS_ROWS
from youtube_studio_mcp.mcp_context import AppContext
from youtube_studio_mcp.tools.common import READ_TOOL, guarded

_NAME_RE = re.compile(r"^[0-9A-Za-z,]+$")
_CURRENCY_RE = re.compile(r"^[A-Za-z]{3}$")
REPORT_TZ = ZoneInfo("America/Los_Angeles")

CHANNEL_TOTALS_METRICS = (
    "views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
    "subscribersGained,subscribersLost,likes,comments,shares"
)
REVENUE_METRICS = (
    "estimatedRevenue,estimatedAdRevenue,estimatedRedPartnerRevenue,monetizedPlaybacks"
)
TRAFFIC_METRICS = "views,estimatedMinutesWatched"


def resolve_period(
    start_date: str = "",
    end_date: str = "",
    days: int = 28,
    *,
    max_days: int = 730,
) -> tuple[date, date]:
    """Resolve an inclusive reporting period, defaulting to complete days."""
    if bool(start_date) != bool(end_date):
        raise ToolInputError("provide both start_date and end_date, or neither")
    if start_date and end_date:
        try:
            start = date.fromisoformat(start_date)
            end = date.fromisoformat(end_date)
        except ValueError as exc:
            raise ToolInputError("dates must use YYYY-MM-DD") from exc
    else:
        days = max(1, min(int(days), 365))
        end = datetime.now(REPORT_TZ).date() - timedelta(days=1)
        start = end - timedelta(days=days - 1)
    if start > end:
        raise ToolInputError("start_date must be on or before end_date")
    if (end - start).days + 1 > max_days:
        raise ToolInputError(f"date range exceeds {max_days} days")
    return start, end


def _validate_name_list(value: str, label: str) -> str:
    value = (value or "").strip()
    if not value:
        return ""
    if not _NAME_RE.fullmatch(value):
        raise ToolInputError(f"{label} must be comma-separated letters/numbers (no spaces)")
    return value


def _cell(value: Any) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:,.2f}"
    if isinstance(value, int):
        return f"{value:,}"
    return str(value)


def format_report(response: dict[str, Any], title: str, *, max_rows: int = 200) -> str:
    """Render an Analytics API response as a Markdown report."""
    headers = [str(column.get("name", "")) for column in response.get("columnHeaders", [])]
    rows = response.get("rows") or []
    if not headers:
        return f"# {title}\nNo columns returned."
    if not rows:
        return (
            f"# {title}\nNo data for this period. Analytics can lag 48-72 hours, "
            "and low-volume videos may be below reporting thresholds."
        )

    shown = rows[:max_rows]
    body = table(headers, [[_cell(value) for value in row] for row in shown])
    suffix = ""
    if len(rows) > len(shown):
        suffix = (
            f"\nShowing {len(shown):,} of {len(rows):,} rows; narrow the date range or add filters."
        )
    return f"# {title}\n{body}{suffix}"


def format_totals(response: dict[str, Any], title: str) -> str:
    """Render a single Analytics totals row as key/value lines."""
    headers = [str(column.get("name", "")) for column in response.get("columnHeaders", [])]
    rows = response.get("rows") or []
    if not headers or not rows:
        return f"# {title}\nNo data for this period."
    lines = [f"# {title}"]
    for name, value in zip(headers, rows[0], strict=False):
        lines.append(f"{name}: {_cell(value)}")
    return "\n".join(lines)


def previous_period(start: date, end: date) -> tuple[date, date]:
    """Return the same-length period immediately before [start, end]."""
    days = (end - start).days + 1
    previous_end = start - timedelta(days=1)
    return previous_end - timedelta(days=days - 1), previous_end


def format_comparison(
    current: dict[str, Any],
    previous: dict[str, Any],
    title: str,
) -> str:
    """Render current vs previous totals with absolute and percentage change."""
    headers = [str(column.get("name", "")) for column in current.get("columnHeaders", [])]
    current_rows = current.get("rows") or []
    previous_rows = previous.get("rows") or []
    if not headers or not current_rows or not previous_rows:
        return f"# {title}\nNo comparison data."
    rows = []
    for name, current_value, previous_value in zip(
        headers, current_rows[0], previous_rows[0], strict=False
    ):
        try:
            current_number = float(current_value)
            previous_number = float(previous_value)
        except (TypeError, ValueError):
            change = "-"
            percent = "-"
        else:
            delta = current_number - previous_number
            change = f"{delta:+,.2f}".rstrip("0").rstrip(".")
            percent = f"{delta / previous_number * 100:+.1f}%" if previous_number else "-"
        rows.append(
            [
                name,
                _cell(current_value),
                _cell(previous_value),
                change,
                percent,
            ]
        )
    return f"# {title}\n" + table(["Metric", "Current", "Previous", "Change", "%"], rows)


def _query(ctx: AppContext, start: date, end: date, **params: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "ids": "channel==MINE",
        "startDate": start.isoformat(),
        "endDate": end.isoformat(),
        **params,
    }
    return ctx.api.analytics_query(**payload)


def register(mcp: MCPServer, ctx: AppContext) -> None:
    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_analytics_query(
        metrics: str,
        dimensions: str = "",
        filters: str = "",
        start_date: str = "",
        end_date: str = "",
        sort: str = "",
        limit: int = 100,
        currency: str = "",
    ) -> str:
        """Run a custom YouTube Analytics query for the authenticated channel.

        Use this for questions the preset reports do not cover. Metrics and
        dimensions are comma-separated, with no spaces. Examples:
          metrics="views,estimatedMinutesWatched", dimensions="day"
          metrics="views", dimensions="video", sort="-views", limit=20
          metrics="views", dimensions="country"
          metrics="estimatedRevenue", start_date="2026-11-01", end_date="2026-11-30"
          metrics="views", dimensions="ageGroup,gender"
          filters="video==VIDEO_ID;country==VN"
          metrics="views", dimensions="insightPlaybackLocationType"
          metrics="views", dimensions="insightTrafficSourceDetail",
              filters="insightTrafficSourceType==YT_SEARCH", sort="-views"
        Common dimensions: day, video, country, deviceType, operatingSystem,
        trafficSourceType (use insightTrafficSourceType for the main source),
        insightPlaybackLocationType (Shorts feed vs watch page),
        insightTrafficSourceDetail (for example search terms),
        ageGroup, gender, subscriberStatus, elapsedVideoTimeRatio.
        Revenue metrics require the monetary scope and a monetized channel.

        Args:
            metrics: Required comma-separated metric names.
            dimensions: Optional comma-separated dimensions (omit for totals).
            filters: Optional semicolon-separated filters, e.g. video==ID;country==VN.
            start_date: YYYY-MM-DD (defaults to the last 28 complete days).
            end_date: YYYY-MM-DD.
            sort: Optional sort key, prefix with - for descending (e.g. -views).
            limit: Max rows (1-200, default 100).
            currency: Optional ISO currency for revenue, e.g. USD.
        """
        metrics = _validate_name_list(metrics, "metrics")
        if not metrics:
            raise ToolInputError("metrics is required")
        dimensions = _validate_name_list(dimensions, "dimensions")
        descending = sort.strip().startswith("-")
        sort_key = _validate_name_list(sort.strip().lstrip("-"), "sort")
        sort = f"-{sort_key}" if sort_key and descending else sort_key
        limit = max(1, min(int(limit), MAX_ANALYTICS_ROWS))
        start, end = resolve_period(start_date, end_date)
        if currency and not _CURRENCY_RE.fullmatch(currency):
            raise ToolInputError("currency must be a 3-letter ISO code such as USD or VND")

        params: dict[str, Any] = {
            "metrics": metrics,
            "maxResults": limit,
        }
        if dimensions:
            params["dimensions"] = dimensions
        if filters:
            params["filters"] = filters.strip()
        if sort:
            params["sort"] = sort
        if currency:
            params["currency"] = currency.upper()
        response = _query(ctx, start, end, **params)
        label = f"{metrics}" + (f" by {dimensions}" if dimensions else " (totals)")
        return format_report(response, f"{label}, {start} → {end}", max_rows=limit)

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_channel_report(
        days: int = 28,
        include_revenue: bool = False,
        compare_previous: bool = False,
        include_playback_location: bool = True,
    ) -> str:
        """Studio-style channel overview: totals, daily trend, top videos, traffic.

        Args:
            days: Number of complete days to cover (1-365, default 28).
            include_revenue: Add estimated revenue metrics (monetized channels
                with the monetary analytics scope only).
            compare_previous: Add a same-length previous-period comparison.
            include_playback_location: Add the Shorts-feed vs watch-page breakdown.

        Analytics usually lags 48-72 hours; the most recent complete day is used.
        """
        start, end = resolve_period(days=days)
        period = f"{start} → {end}"

        totals = _query(ctx, start, end, metrics=CHANNEL_TOTALS_METRICS)
        daily = _query(
            ctx,
            start,
            end,
            metrics="views,estimatedMinutesWatched,subscribersGained,subscribersLost",
            dimensions="day",
            sort="day",
        )
        traffic = _query(
            ctx,
            start,
            end,
            metrics=TRAFFIC_METRICS,
            dimensions="insightTrafficSourceType",
            sort="-views",
            maxResults=10,
        )
        top = _query(
            ctx,
            start,
            end,
            metrics="views,estimatedMinutesWatched,averageViewDuration,likes,comments",
            dimensions="video",
            sort="-views",
            maxResults=10,
        )

        sections = [f"# Channel report ({period})", format_totals(totals, "Totals")]
        sections.append(format_report(daily, "Daily trend", max_rows=60))
        sections.append(format_report(traffic, "Traffic sources", max_rows=10))
        if include_playback_location:
            try:
                playback = _query(
                    ctx,
                    start,
                    end,
                    metrics="views,estimatedMinutesWatched",
                    dimensions="insightPlaybackLocationType",
                    sort="-views",
                    maxResults=10,
                )
            except YouTubeStudioError as exc:
                sections.append(f"# Playback locations\nUnavailable: {exc}")
            else:
                sections.append(
                    format_report(
                        playback,
                        "Playback locations (Shorts feed vs watch page)",
                        max_rows=10,
                    )
                )
        if compare_previous:
            previous_start, previous_end = previous_period(start, end)
            try:
                previous_totals = _query(
                    ctx,
                    previous_start,
                    previous_end,
                    metrics=CHANNEL_TOTALS_METRICS,
                )
            except YouTubeStudioError as exc:
                sections.append(
                    f"# Previous period ({previous_start} → {previous_end})\nUnavailable: {exc}"
                )
            else:
                sections.append(
                    format_comparison(
                        totals,
                        previous_totals,
                        f"Previous period ({previous_start} → {previous_end})",
                    )
                )

        top_rows = top.get("rows") or []
        if top_rows:
            video_ids = [str(row[0]) for row in top_rows]
            titles: dict[str, str] = {}
            try:
                for video in ctx.api.fetch_videos(video_ids):
                    titles[str(video.get("id"))] = str(video.get("snippet", {}).get("title", ""))
            except YouTubeStudioError:
                pass
            headers = [
                "Video",
                "Title",
                "Views",
                "Watch min",
                "Avg view (s)",
                "Likes",
                "Comments",
            ]
            rows = []
            for row in top_rows:
                video_id = str(row[0])
                rows.append(
                    [
                        video_id,
                        truncate(titles.get(video_id, "(title unavailable)"), 50),
                        *[_cell(value) for value in row[1:]],
                    ]
                )
            sections.append(f"# Top videos by views\n{table(headers, rows)}")
        else:
            sections.append("# Top videos by views\nNo per-video data for this period.")

        if include_revenue:
            try:
                revenue = _query(ctx, start, end, metrics=REVENUE_METRICS)
                sections.append(format_totals(revenue, "Estimated revenue"))
            except YouTubeStudioError as exc:
                sections.append(
                    "# Estimated revenue\nUnavailable: "
                    + str(exc)
                    + "\nRevenue needs a monetized channel and the monetary analytics scope."
                )

        sections.append(
            "Note: watch time is in minutes; average view duration is in seconds. "
            "Totals may not sum exactly across dimensions due to rounding/privacy thresholds."
        )
        return "\n\n".join(sections)

    @mcp.tool(annotations=READ_TOOL)
    @guarded
    def youtube_video_report(
        video_id: str,
        days: int = 28,
        include_playback_location: bool = True,
    ) -> str:
        """Per-video analytics: totals, daily trend, traffic sources, retention.

        Args:
            video_id: The YouTube video ID.
            days: Number of complete days to cover (1-365, default 28).
            include_playback_location: Add the Shorts-feed vs watch-page breakdown.

        Retention data is unavailable for some Shorts and low-view videos; the
        section reports that instead of failing the whole tool.
        """
        video_id = (video_id or "").strip()
        if not video_id:
            raise ToolInputError("video_id is required")
        start, end = resolve_period(days=days)

        meta_response = ctx.api.execute(
            "videos.list",
            ctx.api.youtube()
            .videos()
            .list(part="snippet,statistics,status,contentDetails", id=video_id),
            detail=video_id,
        )
        items = meta_response.get("items") or []
        if not items:
            raise YouTubeStudioError(f"no video found with ID {video_id!r}")
        meta = items[0]
        stats = meta.get("statistics", {})
        filter_expr = f"video=={video_id}"

        totals = _query(
            ctx,
            start,
            end,
            metrics="views,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,"
            "likes,comments,shares,subscribersGained,subscribersLost",
            filters=filter_expr,
        )
        daily = _query(
            ctx,
            start,
            end,
            metrics="views,estimatedMinutesWatched,likes,comments",
            dimensions="day",
            filters=filter_expr,
            sort="day",
        )
        traffic = _query(
            ctx,
            start,
            end,
            metrics=TRAFFIC_METRICS,
            dimensions="insightTrafficSourceType",
            filters=filter_expr,
            sort="-views",
            maxResults=10,
        )

        header = [
            f"# {meta.get('snippet', {}).get('title', '(untitled)')}",
            f"ID: {video_id}",
            f"URL: {video_url(video_id)}",
            f"Period: {start} → {end}",
            f"Lifetime views: {format_number(stats.get('viewCount'))} | "
            f"likes: {format_number(stats.get('likeCount'))} | "
            f"comments: {format_number(stats.get('commentCount'))}",
        ]
        sections = ["\n".join(header)]
        sections.append(format_totals(totals, "Period totals"))
        sections.append(format_report(daily, "Daily trend", max_rows=60))
        sections.append(format_report(traffic, "Traffic sources", max_rows=10))
        if include_playback_location:
            try:
                playback = _query(
                    ctx,
                    start,
                    end,
                    metrics="views,estimatedMinutesWatched",
                    dimensions="insightPlaybackLocationType",
                    filters=filter_expr,
                    sort="-views",
                    maxResults=10,
                )
            except YouTubeStudioError as exc:
                sections.append(f"# Playback locations\nUnavailable: {exc}")
            else:
                sections.append(
                    format_report(
                        playback,
                        "Playback locations (Shorts feed vs watch page)",
                        max_rows=10,
                    )
                )
        try:
            retention = _query(
                ctx,
                start,
                end,
                metrics="audienceWatchRatio,relativeRetentionPerformance",
                dimensions="elapsedVideoTimeRatio",
                filters=filter_expr,
                sort="elapsedVideoTimeRatio",
            )
            sections.append(format_report(retention, "Audience retention", max_rows=100))
        except YouTubeStudioError as exc:
            sections.append(f"# Audience retention\nUnavailable: {exc}")
        sections.append(
            "Note: averageViewDuration is in seconds; averageViewPercentage is the "
            "percentage of the video watched. Analytics can lag 48-72 hours."
        )
        return "\n\n".join(sections)
