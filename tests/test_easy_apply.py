"""Unit tests for easy_apply module."""

from __future__ import annotations

from pathlib import Path

import pytest

from src.easy_apply import (
    ALREADY_APPLIED_PATTERN,
    FieldAnswerResolver,
    NEXT_BUTTON_PATTERN,
    NEXT_PATTERN,
    SAVE_APPLICATION_PATTERN,
    normalize_label,
    match_option,
    title_tokens,
    titles_match,
)
from src.easy_apply import EasyApplyAgent
from src.models import CandidateProfile, FilledField, JobRecord


@pytest.fixture
def profile() -> CandidateProfile:
    return CandidateProfile(
        name="Test User",
        email="test@example.com",
        phone="+18095551234",
        country="Dominican Republic",
        english_level="Professional",
        years_python=5,
        years_java=4,
        remote_only=True,
        preferred_countries=["Spain"],
        salary_min_eur=50000,
        cv_path=Path("data/cv.pdf"),
        answers={
            "visa_sponsorship_required": "No",
            "willing_to_relocate": "No",
            "remote_work": "Yes",
        },
    )


@pytest.fixture
def job() -> JobRecord:
    return JobRecord(
        id=1,
        title="Backend Engineer",
        company="Acme",
        location="Remote",
        description="Python role",
        easy_apply=True,
        job_url="https://www.linkedin.com/jobs/view/1/",
        match_score=90,
        recommendation="apply",
    )


def test_normalize_label() -> None:
    assert normalize_label("Mobile phone number") == "mobile_phone_number"
    assert normalize_label("English Level?") == "english_level"


def test_resolve_phone_from_profile(profile: CandidateProfile, job: JobRecord) -> None:
    resolver = FieldAnswerResolver(profile, ollama=None, job=job)
    value, source = resolver.resolve("Mobile phone number", "tel")
    assert value == "+18095551234"
    assert source == "profile"


def test_resolve_email_from_profile(profile: CandidateProfile, job: JobRecord) -> None:
    resolver = FieldAnswerResolver(profile, ollama=None, job=job)
    value, source = resolver.resolve("Email address", "email")
    assert value == "test@example.com"
    assert source == "profile"


def test_resolve_visa_from_answers(profile: CandidateProfile, job: JobRecord) -> None:
    resolver = FieldAnswerResolver(profile, ollama=None, job=job)
    value, source = resolver.resolve("Will you require visa sponsorship?", "radio")
    assert value == "No"
    assert source == "answers"


def test_match_option_spanish_yes() -> None:
    assert match_option("Sí", ["No", "Sí"]) == "Sí"
    assert match_option("yes", ["No", "Yes"]) == "Yes"


def test_next_pattern_does_not_match_save_button() -> None:
    assert NEXT_PATTERN.search("Save") is None
    assert NEXT_PATTERN.search("Guardar") is None
    assert NEXT_PATTERN.search("Siguiente") is not None
    assert NEXT_PATTERN.search("Next") is not None


def test_save_application_pattern() -> None:
    assert SAVE_APPLICATION_PATTERN.search("Save this application?") is not None
    assert SAVE_APPLICATION_PATTERN.search("Guardar esta solicitud") is not None


def test_next_button_pattern() -> None:
    assert NEXT_BUTTON_PATTERN.search("Next") is not None
    assert NEXT_BUTTON_PATTERN.search("Siguiente") is not None
    assert NEXT_BUTTON_PATTERN.search("Save") is None


def test_already_applied_pattern() -> None:
    assert ALREADY_APPLIED_PATTERN.search("Applied") is not None
    assert ALREADY_APPLIED_PATTERN.search("Solicitud enviada") is not None


def test_titles_match_detects_mismatch() -> None:
    assert titles_match("Backend Engineer", "Backend Engineer") is True
    assert titles_match(
        "Backend Engineer",
        "Engineering Program Lead",
    ) is False


def test_titles_match_allows_similar() -> None:
    assert titles_match(
        "Python Backend Developer FREELANCE - (remote, 34-38€/h)",
        "Python Backend Developer FREELANCE - (remote, 34-38€/h)",
    ) is True


def test_profile_loads_salary_min_usd(tmp_path: Path) -> None:
    profile_path = tmp_path / "profile.json"
    profile_path.write_text(
        '{"name":"A","email":"a@b.com","phone":"1","country":"DO",'
        '"english_level":"B2","years_python":1,"years_java":0,'
        '"remote_only":false,"preferred_countries":["ES"],'
        '"salary_min_usd":20000,"cv_path":"cv.pdf","answers":{}}',
        encoding="utf-8",
    )
    profile = CandidateProfile.from_json(profile_path, tmp_path)
    assert profile.salary_min_eur == 20000


def test_generate_report(tmp_path: Path, profile: CandidateProfile, job: JobRecord) -> None:
    from src.config import Settings
    from src.database import Database

    settings = Settings(
        database_path=tmp_path / "jobs.db",
        reports_dir=tmp_path / "reports",
        logs_dir=tmp_path / "logs",
        profile_path=tmp_path / "profile.json",
        cv_path=tmp_path / "cv.pdf",
    )
    agent = EasyApplyAgent(
        settings=settings,
        database=Database(settings.database_path),
        profile=profile,
    )
    agent.database.init_db()

    filled = [
        FilledField(step=1, field="Mobile phone", value="+18095551234", source="profile"),
    ]
    report_path = agent._generate_report(job, filled, None)

    assert report_path.exists()
    content = report_path.read_text(encoding="utf-8")
    assert "Backend Engineer" in content
    assert "NOT submitted" in content
    assert "Mobile phone" in content


def test_auto_submit_raises() -> None:
    from src.config import Settings

    with pytest.raises(ValueError, match="AUTO_SUBMIT"):
        EasyApplyAgent(settings=Settings(auto_submit=True))
