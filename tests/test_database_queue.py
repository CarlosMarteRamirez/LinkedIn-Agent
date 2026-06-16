"""Unit tests for application queue database methods."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.database import Database
from src.models import JobRecord


@pytest.fixture
def temp_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.db")
    db.init_db()
    return db


def _insert_scored_job(
    db: Database,
    *,
    job_url: str,
    recommendation: str = "apply",
    match_score: int = 85,
    easy_apply: bool = True,
    status: str = "scored",
) -> int:
    job = JobRecord(
        title="Python Developer",
        company="Acme",
        location="Remote",
        description="Python backend developer role with APIs.",
        easy_apply=easy_apply,
        job_url=job_url,
        recommendation=recommendation,
        match_score=match_score,
        status=status,
    )
    return db.upsert_job(job)


def test_get_jobs_ready_to_apply(temp_db: Database) -> None:
    eligible_id = _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/500/",
    )
    _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/501/",
        recommendation="skip",
        match_score=60,
    )
    _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/502/",
        match_score=70,
    )

    ready = temp_db.get_jobs_ready_to_apply(threshold=80)
    assert len(ready) == 1
    assert ready[0].id == eligible_id


def test_enqueue_application_and_list_queue(temp_db: Database) -> None:
    job_id = _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/600/",
    )
    queue_id = temp_db.enqueue_application(
        job_id,
        status="ready_for_review",
        report_path="logs/reports/600_acme.md",
        filled_summary='[{"field": "phone"}]',
    )
    assert queue_id > 0

    items = temp_db.list_queue()
    assert len(items) == 1
    assert items[0].job_id == job_id
    assert items[0].status == "ready_for_review"
    assert items[0].title == "Python Developer"


def test_ready_to_apply_excludes_queued_jobs(temp_db: Database) -> None:
    job_id = _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/700/",
    )
    temp_db.enqueue_application(job_id, status="ready_for_review")

    ready = temp_db.get_jobs_ready_to_apply(threshold=80)
    assert len(ready) == 0


def test_ready_to_apply_excludes_submitted_jobs(temp_db: Database) -> None:
    job_id = _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/702/",
    )
    temp_db.enqueue_application(job_id, status="submitted")

    ready = temp_db.get_jobs_ready_to_apply(threshold=80)
    assert len(ready) == 0


def test_ready_to_apply_allows_failed_retry(temp_db: Database) -> None:
    job_id = _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/701/",
    )
    temp_db.enqueue_application(job_id, status="failed", error_message="modal timeout")

    ready = temp_db.get_jobs_ready_to_apply(threshold=80)
    assert len(ready) == 1
    assert ready[0].id == job_id


def test_update_job_status(temp_db: Database) -> None:
    job_id = _insert_scored_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/800/",
    )
    temp_db.update_job_status(job_id, "queued")
    job = temp_db.get_job_by_id(job_id)
    assert job is not None
    assert job.status == "queued"
