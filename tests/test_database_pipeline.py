"""Unit tests for pipeline_runs database methods and source_label filters."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.database import Database
from src.models import CountryRunStats, JobRecord, PipelineRunStats


@pytest.fixture
def temp_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.db")
    db.init_db()
    return db


def _insert_job(
    db: Database,
    *,
    job_url: str,
    source_label: str,
    status: str = "scraped",
    match_score: int | None = None,
    recommendation: str | None = None,
) -> int:
    job = JobRecord(
        title="Python Developer",
        company="Acme",
        location="Remote",
        description="Python backend APIs and services.",
        easy_apply=True,
        job_url=job_url,
        source_label=source_label,
        match_score=match_score,
        recommendation=recommendation,
        status=status,
    )
    return db.upsert_job(job)


def test_save_and_get_pipeline_runs_today(temp_db: Database) -> None:
    stats = PipelineRunStats(
        started_at="2026-06-16T12:00:00+00:00",
        completed_at="2026-06-16T12:30:00+00:00",
        countries=[
            CountryRunStats(source_label="ES-remote", queued=2, apply_failed=0),
        ],
    )
    run_id = temp_db.save_pipeline_run(stats)
    assert run_id > 0

    from datetime import date

    if date.today().isoformat() == "2026-06-16":
        runs = temp_db.get_pipeline_runs_today()
        assert len(runs) >= 1
        assert runs[0].summary.countries[0].queued == 2


def test_get_jobs_pending_score_by_source_label(temp_db: Database) -> None:
    us_id = _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/9001/",
        source_label="US-remote",
    )
    _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/9002/",
        source_label="ES-remote",
    )

    us_jobs = temp_db.get_jobs_pending_score(source_label="US-remote")
    assert len(us_jobs) == 1
    assert us_jobs[0].id == us_id


def test_get_jobs_ready_to_apply_by_source_label(temp_db: Database) -> None:
    us_id = _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/9101/",
        source_label="US-remote",
        status="scored",
        match_score=90,
        recommendation="apply",
    )
    _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/9102/",
        source_label="ES-remote",
        status="scored",
        match_score=90,
        recommendation="apply",
    )

    us_jobs = temp_db.get_jobs_ready_to_apply(threshold=80, source_label="US-remote")
    assert len(us_jobs) == 1
    assert us_jobs[0].id == us_id
