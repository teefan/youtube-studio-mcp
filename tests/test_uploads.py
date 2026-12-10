from __future__ import annotations

import time

from youtube_studio_mcp.errors import ToolInputError
from youtube_studio_mcp.uploads import UploadJobManager


def _wait(manager: UploadJobManager, job_id: str):
    deadline = time.time() + 2
    while time.time() < deadline:
        job = manager.get(job_id)
        if job is not None and job.status in {"succeeded", "failed"}:
            return job
        time.sleep(0.01)
    raise AssertionError(f"job {job_id} did not finish")


def test_upload_job_reports_progress_and_result() -> None:
    manager = UploadJobManager()

    def work(progress) -> str:
        progress(25)
        progress(110)
        return "upload complete"

    job_id = manager.start("clip.mp4", work)
    job = _wait(manager, job_id)

    assert job.status == "succeeded"
    assert job.progress == 100
    assert job.result == "upload complete"
    assert job.error == ""
    assert manager.list_recent()[0].id == job_id


def test_upload_job_captures_expected_failure() -> None:
    manager = UploadJobManager()

    def work(_progress) -> str:
        raise ToolInputError("quota exhausted")

    job_id = manager.start("clip.mp4", work)
    job = _wait(manager, job_id)

    assert job.status == "failed"
    assert "quota exhausted" in job.error
    assert job.finished_at is not None
