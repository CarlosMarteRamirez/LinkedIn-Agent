"""Domain models for jobs and scrape runs."""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


@dataclass
class ParsedJob:
    title: str
    company: str | None
    location: str | None
    description: str | None
    easy_apply: bool
    job_url: str
    linkedin_job_id: str | None
    is_external: bool


@dataclass
class JobRecord:
    title: str
    company: str | None
    location: str | None
    description: str | None
    easy_apply: bool
    job_url: str
    linkedin_job_id: str | None = None
    source_label: str | None = None
    is_external: bool = False
    status: str = "scraped"
    match_score: int | None = None
    recommendation: str | None = None
    scraped_at: str | None = None
    updated_at: str | None = None
    id: int | None = None


@dataclass
class CandidateProfile:
    name: str
    email: str
    phone: str
    country: str
    english_level: str
    years_python: int
    years_java: int
    remote_only: bool
    preferred_countries: list[str]
    salary_min_eur: int
    cv_path: Path
    answers: dict[str, str]

    @property
    def salary_expectation(self) -> str:
        if self.answers.get("salary_expectation"):
            return self.answers["salary_expectation"]
        return f"{self.salary_min_eur} EUR"

    @classmethod
    def from_json(cls, path: Path, project_root: Path | None = None) -> CandidateProfile:
        data = json.loads(path.read_text(encoding="utf-8"))
        root = project_root or path.parent.parent
        cv_raw = data.get("cv_path", "data/cv.pdf")
        cv_path = Path(cv_raw)
        if not cv_path.is_absolute():
            cv_path = root / cv_path

        answers_raw = data.get("answers", {})
        answers = {str(k): str(v) for k, v in answers_raw.items()} if answers_raw else {}

        if "salary_min_eur" in data:
            salary_min = int(data["salary_min_eur"])
        elif "salary_min_usd" in data:
            salary_min = int(data["salary_min_usd"])
        else:
            salary_min = 0

        return cls(
            name=str(data["name"]),
            email=str(data["email"]),
            phone=str(data["phone"]),
            country=str(data["country"]),
            english_level=str(data["english_level"]),
            years_python=int(data["years_python"]),
            years_java=int(data["years_java"]),
            remote_only=bool(data["remote_only"]),
            preferred_countries=[str(c) for c in data["preferred_countries"]],
            salary_min_eur=salary_min,
            cv_path=cv_path,
            answers=answers,
        )


@dataclass
class ScoreResult:
    score: int
    recommendation: str
    reason: str


@dataclass
class ApplicationQueueItem:
    id: int
    job_id: int
    status: str
    report_path: str | None
    screenshot_path: str | None
    filled_summary: str | None
    error_message: str | None
    created_at: str
    updated_at: str
    title: str | None = None
    company: str | None = None
    job_url: str | None = None
    match_score: int | None = None


@dataclass
class SourceApplyStats:
    attempted: int = 0
    queued: int = 0
    failed: int = 0


@dataclass
class ApplyRunStats:
    attempted: int = 0
    queued: int = 0
    failed: int = 0
    by_source: dict[str, SourceApplyStats] | None = None

    def __post_init__(self) -> None:
        if self.by_source is None:
            self.by_source = {}

    def record(self, source_label: str | None, *, queued: bool = False, failed: bool = False) -> None:
        label = source_label or "unknown"
        assert self.by_source is not None
        if label not in self.by_source:
            self.by_source[label] = SourceApplyStats()
        entry = self.by_source[label]
        entry.attempted += 1
        if queued:
            entry.queued += 1
        if failed:
            entry.failed += 1


@dataclass
class FilledField:
    step: int
    field: str
    value: str
    source: str


@dataclass
class ScoreRunStats:
    jobs_scored: int = 0
    apply_count: int = 0
    skip_count: int = 0
    errors: int = 0
    by_source: dict[str, int] | None = None

    def __post_init__(self) -> None:
        if self.by_source is None:
            self.by_source = {}

    def record_scored(self, source_label: str | None) -> None:
        label = source_label or "unknown"
        assert self.by_source is not None
        self.by_source[label] = self.by_source.get(label, 0) + 1


@dataclass
class ScrapeRunStats:
    jobs_found: int = 0
    jobs_stored: int = 0
    jobs_skipped: int = 0


@dataclass
class ScrapeRun:
    id: int
    source_label: str | None
    jobs_url: str
    jobs_found: int
    jobs_stored: int
    jobs_skipped: int
    started_at: str
    completed_at: str | None
    status: str
    error_message: str | None = None


@dataclass
class CountryRunStats:
    source_label: str
    scraped: int = 0
    scored: int = 0
    apply_candidates: int = 0
    queued: int = 0
    apply_failed: int = 0

    def to_dict(self) -> dict[str, object]:
        return {
            "source_label": self.source_label,
            "scraped": self.scraped,
            "scored": self.scored,
            "apply_candidates": self.apply_candidates,
            "queued": self.queued,
            "apply_failed": self.apply_failed,
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> CountryRunStats:
        return cls(
            source_label=str(data["source_label"]),
            scraped=int(data.get("scraped", 0)),
            scored=int(data.get("scored", 0)),
            apply_candidates=int(data.get("apply_candidates", 0)),
            queued=int(data.get("queued", 0)),
            apply_failed=int(data.get("apply_failed", 0)),
        )


@dataclass
class PipelineRunStats:
    started_at: str
    countries: list[CountryRunStats] | None = None
    completed_at: str | None = None
    errors: int = 0
    status: str = "completed"

    def __post_init__(self) -> None:
        if self.countries is None:
            self.countries = []

    def to_dict(self) -> dict[str, object]:
        return {
            "started_at": self.started_at,
            "completed_at": self.completed_at,
            "errors": self.errors,
            "status": self.status,
            "countries": [c.to_dict() for c in self.countries or []],
        }

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> PipelineRunStats:
        countries_raw = data.get("countries", [])
        countries = [
            CountryRunStats.from_dict(c)  # type: ignore[arg-type]
            for c in countries_raw  # type: ignore[union-attr]
        ]
        return cls(
            started_at=str(data["started_at"]),
            completed_at=str(data["completed_at"]) if data.get("completed_at") else None,
            errors=int(data.get("errors", 0)),
            status=str(data.get("status", "completed")),
            countries=countries,
        )

    def total_queued(self) -> int:
        return sum(c.queued for c in self.countries or [])


@dataclass
class PipelineRunRecord:
    id: int
    started_at: str
    completed_at: str | None
    status: str
    summary: PipelineRunStats
    error_message: str | None = None
