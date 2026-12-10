"""YouTube Data API and Analytics API client.

Only official APIs are used. Every call is recorded in the local quota ledger
before it is sent, and HTTP errors are translated into actionable messages.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable
from typing import Any

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

from youtube_studio_mcp.auth import load_credentials
from youtube_studio_mcp.config import Settings
from youtube_studio_mcp.errors import ConfigurationError, YouTubeStudioError, explain_http_error
from youtube_studio_mcp.limits import MAX_VIDEO_BATCH
from youtube_studio_mcp.media import MediaInfo
from youtube_studio_mcp.quota import QuotaLedger, quota_bucket, quota_units

logger = logging.getLogger(__name__)

VIDEO_PARTS = "snippet,statistics,status,contentDetails"

# googleapiclient retries 5xx responses even for POST inserts. Retrying a
# non-idempotent insert can create duplicate comments, playlists, or caption
# tracks, so those calls are sent with retries disabled by default.
NON_IDEMPOTENT_METHODS = {
    "captions.insert",
    "comments.insert",
    "commentThreads.insert",
    "playlistImages.insert",
    "playlistItems.insert",
    "playlists.insert",
    "videos.insert",
}


class ApiClient:
    """Lazily builds authenticated services on first use."""

    def __init__(self, settings: Settings, ledger: QuotaLedger) -> None:
        self.settings = settings
        self.ledger = ledger
        self._youtube = None
        self._analytics = None
        self._lock = threading.RLock()
        self._channel_id: str | None = None
        self._uploads_playlist_id: str | None = None
        self._token_signature: tuple[int, int, int] | None = None

    def _current_token_signature(self) -> tuple[int, int, int] | None:
        try:
            stat = self.settings.resolved_token_path.stat()
        except OSError:
            return None
        return (stat.st_mtime_ns, stat.st_size, stat.st_ino)

    def _ensure_fresh(self) -> None:
        """Drop cached clients when the token file is replaced or removed.

        Re-running `ytstudio auth` swaps the token file; without this check a
        long-lived MCP server would keep talking to the old channel until the
        process restarts.
        """
        signature = self._current_token_signature()
        if signature == self._token_signature:
            return
        with self._lock:
            if signature == self._token_signature:
                return
            if self._youtube is None and self._analytics is None and self._token_signature is None:
                # First use: record the current token without a reload message.
                self._token_signature = signature
                return
            logger.info("OAuth token changed; reloading YouTube clients")
            self._youtube = None
            self._analytics = None
            self._channel_id = None
            self._uploads_playlist_id = None
            self._token_signature = signature

    def _build(self, service_name: str, version: str):
        try:
            credentials = load_credentials(self.settings)
            service = build(
                service_name,
                version,
                credentials=credentials,
                cache_discovery=False,
            )
            # load_credentials may have refreshed and rewritten the token.
            self._token_signature = self._current_token_signature()
            return service
        except YouTubeStudioError:
            raise
        except Exception as exc:  # surface a readable setup failure
            raise ConfigurationError(
                f"could not build the {service_name} {version} client: {exc}. "
                "Check the OAuth client secrets and run `ytstudio auth`."
            ) from exc

    def youtube(self):
        with self._lock:
            self._ensure_fresh()
            if self._youtube is None:
                self._youtube = self._build("youtube", "v3")
            return self._youtube

    def analytics(self):
        with self._lock:
            self._ensure_fresh()
            if self._analytics is None:
                self._analytics = self._build("youtubeAnalytics", "v2")
            return self._analytics

    def execute(
        self,
        method_name: str,
        request: Any,
        *,
        bucket: str | None = None,
        units: int | None = None,
        detail: str = "",
        retries: int | None = None,
    ) -> Any:
        self._check_read_only(method_name)
        bucket = bucket or quota_bucket(method_name)
        units = quota_units(method_name) if units is None else units
        self.ledger.record(bucket, method_name, units, detail)
        if retries is None:
            retries = 0 if method_name in NON_IDEMPOTENT_METHODS else self.settings.http_retries
        try:
            return request.execute(num_retries=retries)
        except HttpError as exc:
            raise YouTubeStudioError(explain_http_error(exc)) from exc

    def _check_read_only(self, method_name: str) -> None:
        if not self.settings.read_only:
            return
        if method_name == "videos.insert" or quota_units(method_name) >= 50:
            raise YouTubeStudioError(
                "this server is in read-only mode (YTSTUDIO_READ_ONLY=1); "
                f"{method_name} is a write operation. Restart with read-only disabled "
                "to allow writes."
            )

    def upload_video(
        self,
        body: dict[str, Any],
        media: MediaInfo,
        *,
        notify_subscribers: bool = True,
        progress_callback: Callable[[int], None] | None = None,
    ) -> dict[str, Any]:
        """Resumable videos.insert with progress logged and optionally reported."""
        self._check_read_only("videos.insert")
        media_body = MediaFileUpload(
            str(media.path),
            mimetype=media.mime_type,
            chunksize=8 * 1024 * 1024,
            resumable=True,
        )
        parts = "snippet,status"
        if body.get("localizations"):
            parts += ",localizations"
        if body.get("recordingDetails"):
            parts += ",recordingDetails"
        request = (
            self.youtube()
            .videos()
            .insert(
                part=parts,
                body=body,
                media_body=media_body,
                notifySubscribers=bool(notify_subscribers),
            )
        )
        self.ledger.record("upload", "videos.insert", 1, media.path.name)

        response: dict[str, Any] | None = None
        attempt = 0
        last_progress = -1
        while response is None:
            try:
                status, response = request.next_chunk(num_retries=self.settings.http_retries)
            except HttpError as exc:
                status_code = getattr(exc.resp, "status", 0)
                if status_code >= 500 and attempt < 6:
                    delay = min(2**attempt, 30)
                    logger.warning("transient upload error %s; retrying in %ss", status_code, delay)
                    time.sleep(delay)
                    attempt += 1
                    continue
                raise YouTubeStudioError(explain_http_error(exc)) from exc

            if status is not None:
                progress = int(status.progress() * 100)
                if progress_callback is not None:
                    try:
                        progress_callback(progress)
                    except Exception:  # progress must not break the upload
                        logger.exception("upload progress callback failed")
                if progress >= last_progress + 10 or progress == 100:
                    logger.info("upload progress: %s%%", progress)
                    last_progress = progress

        return response

    def analytics_query(self, **params: Any) -> dict[str, Any]:
        request = self.analytics().reports().query(**params)
        return self.execute(
            "reports.query",
            request,
            bucket="analytics",
            units=0,
            detail=",".join(
                str(params.get(key, "")) for key in ("metrics", "dimensions") if params.get(key)
            ),
        )

    # ------------------------------------------------------------------ helpers

    def my_channel(self, part: str = "snippet,statistics,contentDetails,brandingSettings") -> dict:
        response = self.execute(
            "channels.list",
            self.youtube().channels().list(part=part, mine=True),
            detail="mine=true",
        )
        items = response.get("items") or []
        if not items:
            raise YouTubeStudioError(
                "No YouTube channel is associated with this Google account. "
                "Create a channel in YouTube Studio first."
            )
        return items[0]

    def channel_id(self) -> str:
        self._ensure_fresh()
        if self._channel_id is None:
            self._channel_id = str(self.my_channel(part="id")["id"])
        return self._channel_id

    def uploads_playlist_id(self) -> str:
        self._ensure_fresh()
        if self._uploads_playlist_id is None:
            channel = self.my_channel(part="contentDetails")
            self._uploads_playlist_id = str(
                channel["contentDetails"]["relatedPlaylists"]["uploads"]
            )
        return self._uploads_playlist_id

    def fetch_videos(self, video_ids: Iterable[str]) -> list[dict]:
        ids = [str(video_id) for video_id in video_ids]
        results: list[dict] = []
        for start in range(0, len(ids), MAX_VIDEO_BATCH):
            batch = ids[start : start + MAX_VIDEO_BATCH]
            if not batch:
                continue
            response = self.execute(
                "videos.list",
                self.youtube()
                .videos()
                .list(
                    part=VIDEO_PARTS,
                    id=",".join(batch),
                    maxResults=MAX_VIDEO_BATCH,
                ),
                detail=f"{len(batch)} ids",
            )
            results.extend(response.get("items") or [])
        order = {video_id: index for index, video_id in enumerate(ids)}
        results.sort(key=lambda item: order.get(str(item.get("id")), 9999))
        return results

    def fetch_uploads(
        self, limit: int, page_token: str | None = None
    ) -> tuple[list[dict], str | None]:
        """Return video resources in upload order plus the next page token."""
        playlist_id = self.uploads_playlist_id()
        video_ids: list[str] = []
        next_token = page_token
        while len(video_ids) < limit:
            params: dict[str, Any] = {
                "part": "contentDetails",
                "playlistId": playlist_id,
                "maxResults": min(50, limit - len(video_ids)),
            }
            if next_token:
                params["pageToken"] = next_token
            response = self.execute(
                "playlistItems.list",
                self.youtube().playlistItems().list(**params),
                detail=f"uploads page {len(video_ids)}",
            )
            for item in response.get("items") or []:
                video_id = item.get("contentDetails", {}).get("videoId")
                if video_id:
                    video_ids.append(str(video_id))
            next_token = response.get("nextPageToken")
            if not next_token or not response.get("items"):
                break
        return self.fetch_videos(video_ids), next_token

    def find_channel_videos(self, query: str, limit: int) -> list[dict]:
        response = self.execute(
            "search.list",
            self.youtube()
            .search()
            .list(
                part="snippet",
                forMine=True,
                q=query,
                type="video",
                maxResults=max(1, min(limit, 50)),
                order="relevance",
            ),
            detail=query[:80],
        )
        return response.get("items") or []

    def list_my_playlists(self, limit: int = 50, page_token: str | None = None) -> dict:
        params: dict[str, Any] = {
            "part": "snippet,status,contentDetails",
            "mine": True,
            "maxResults": max(1, min(limit, 50)),
        }
        if page_token:
            params["pageToken"] = page_token
        return self.execute(
            "playlists.list", self.youtube().playlists().list(**params), detail="mine=true"
        )
