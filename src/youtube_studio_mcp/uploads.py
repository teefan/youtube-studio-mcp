"""In-process background upload jobs.

The upload itself still uses the resumable protocol and survives transient
HTTP errors. Jobs are process-local: a server restart loses the job and its
resumable session, which is why the status tool reports the limitation.
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime

from youtube_studio_mcp.errors import YouTubeStudioError

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int], None]
UploadWork = Callable[[ProgressCallback], str]


@dataclass
class UploadJob:
    """Snapshot of one background upload's progress and result."""

    id: str
    label: str
    status: str = "queued"
    progress: int = 0
    message: str = "queued"
    result: str = ""
    error: str = ""
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished_at: datetime | None = None


class UploadJobManager:
    """Run upload work on a daemon thread and expose thread-safe snapshots."""

    def __init__(self) -> None:
        self._jobs: dict[str, UploadJob] = {}
        self._lock = threading.RLock()

    def start(self, label: str, work: UploadWork) -> str:
        job = UploadJob(id=uuid.uuid4().hex[:12], label=label)
        with self._lock:
            self._jobs[job.id] = job
        thread = threading.Thread(
            target=self._run,
            args=(job, work),
            name=f"upload-{job.id}",
            daemon=True,
        )
        thread.start()
        return job.id

    def _run(self, job: UploadJob, work: UploadWork) -> None:
        with self._lock:
            job.status = "running"
            job.message = "uploading 0%"

        def progress(percent: int) -> None:
            with self._lock:
                job.progress = max(job.progress, min(100, int(percent)))
                job.message = f"uploading {job.progress}%"

        try:
            result = work(progress)
        except YouTubeStudioError as exc:
            self._finish(job, "failed", error=str(exc), message="failed")
        except Exception as exc:  # background work must not kill the thread silently
            logger.exception("upload job %s failed", job.id)
            self._finish(
                job,
                "failed",
                error=f"unexpected {type(exc).__name__}: {exc}",
                message="failed",
            )
        else:
            self._finish(job, "succeeded", result=result, message="complete")

    def _finish(self, job: UploadJob, status: str, **updates: object) -> None:
        with self._lock:
            job.status = status
            job.finished_at = datetime.now(UTC)
            if status == "succeeded":
                job.progress = 100
            for key, value in updates.items():
                setattr(job, key, value)

    def get(self, job_id: str) -> UploadJob | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return replace(job) if job else None

    def list_recent(self, limit: int = 10) -> list[UploadJob]:
        with self._lock:
            jobs = sorted(self._jobs.values(), key=lambda job: job.created_at, reverse=True)
            return [replace(job) for job in jobs[: max(1, limit)]]
