"""Unit tests for scorer module."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from pathlib import Path

import pytest

from src.database import Database
from src.models import CandidateProfile, JobRecord
from src.scorer import JobScorer, apply_score_result, parse_score_response


@pytest.fixture
def profile() -> CandidateProfile:
    return CandidateProfile(
        name="Test User",
        email="test@example.com",
        phone="+1234567890",
        country="Dominican Republic",
        english_level="Professional",
        years_python=5,
        years_java=4,
        remote_only=True,
        preferred_countries=["Spain"],
        salary_min_eur=50000,
        cv_path=Path("data/cv.pdf"),
        answers={"remote_work": "Yes"},
    )


@pytest.fixture
def temp_db(tmp_path: Path) -> Database:
    db = Database(tmp_path / "test.db")
    db.init_db()
    return db


def _insert_job(db: Database, **kwargs: object) -> int:
    job = JobRecord(
        title=str(kwargs.get("title", "Python Developer")),
        company=str(kwargs.get("company", "Acme")),
        location=str(kwargs.get("location", "Remote")),
        description=str(kwargs.get("description", "Python backend role")),
        easy_apply=bool(kwargs.get("easy_apply", True)),
        job_url=str(kwargs.get("job_url", "https://www.linkedin.com/jobs/view/111/")),
        is_external=bool(kwargs.get("is_external", False)),
        status=str(kwargs.get("status", "scraped")),
        match_score=kwargs.get("match_score"),  # type: ignore[arg-type]
    )
    return db.upsert_job(job)


def test_parse_score_response_valid_json() -> None:
    content = '{"score": 87, "recommendation": "apply", "reason": "Strong Python match"}'
    result = parse_score_response(content, threshold=80)
    assert result.score == 87
    assert result.recommendation == "apply"
    assert "Python" in result.reason


def test_parse_score_response_with_markdown_fence() -> None:
    content = '```json\n{"score": 72, "recommendation": "apply", "reason": "ok"}\n```'
    result = parse_score_response(content, threshold=80)
    assert result.score == 72
    assert result.recommendation == "skip"


def test_threshold_forces_skip() -> None:
    high = apply_score_result(
        {"score": 85, "recommendation": "apply", "reason": "good"},
        threshold=80,
    )
    low = apply_score_result(
        {"score": 75, "recommendation": "apply", "reason": "weak"},
        threshold=80,
    )
    assert high.recommendation == "apply"
    assert low.recommendation == "skip"


def test_get_jobs_pending_score(temp_db: Database) -> None:
    eligible_id = _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/100/",
        easy_apply=True,
    )
    _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/101/",
        easy_apply=False,
    )
    _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/102/",
        title="Unknown title",
    )
    _insert_job(
        temp_db,
        job_url="https://www.linkedin.com/jobs/view/103/",
        match_score=90,
        status="scored",
    )

    pending = temp_db.get_jobs_pending_score()
    assert len(pending) == 1
    assert pending[0].id == eligible_id


def test_score_job_mocked_ollama(temp_db: Database, profile: CandidateProfile) -> None:
    job_id = _insert_job(temp_db, job_url="https://www.linkedin.com/jobs/view/200/")
    job = temp_db.get_job_by_id(job_id)
    assert job is not None

    mock_ollama = MagicMock()
    mock_ollama.chat_json.return_value = {
        "score": 88,
        "recommendation": "apply",
        "reason": "Great backend fit",
    }

    scorer = JobScorer(database=temp_db, ollama_client=mock_ollama, profile=profile)
    result = scorer.score_job(job)
    assert result.score == 88
    assert result.recommendation == "apply"

    scorer.database.update_job_score(job_id, result.score, result.recommendation)
    updated = temp_db.get_job_by_id(job_id)
    assert updated is not None
    assert updated.match_score == 88
    assert updated.recommendation == "apply"
    assert updated.status == "scored"


def test_upsert_preserves_existing_score(temp_db: Database) -> None:
    job_id = _insert_job(temp_db, job_url="https://www.linkedin.com/jobs/view/300/")
    temp_db.update_job_score(job_id, 92, "apply")

    job = temp_db.get_job_by_id(job_id)
    assert job is not None
    job.title = "Updated Title"
    temp_db.upsert_job(job)

    updated = temp_db.get_job_by_id(job_id)
    assert updated is not None
    assert updated.title == "Updated Title"
    assert updated.match_score == 92
    assert updated.recommendation == "apply"
    assert updated.status == "scored"
