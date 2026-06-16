"""Job scoring using Ollama and candidate profile."""

from __future__ import annotations

import json

from src.config import Settings, get_settings
from src.database import Database
from src.logging_config import get_logger
from src.models import CandidateProfile, JobRecord, ScoreResult, ScoreRunStats
from src.ollama_client import OllamaClient, OllamaError, parse_json_response

logger = get_logger("scorer")

SYSTEM_PROMPT = (
    "You are an expert technical recruiter. Evaluate job-candidate fit. "
    "Respond ONLY with valid JSON, no markdown, no extra text. "
    'Use this exact schema: {"score": <0-100>, "recommendation": "apply"|"skip", '
    '"reason": "<brief explanation>"}'
)

MAX_DESCRIPTION_CHARS = 4000


class JobScorer:
    """Scores scraped jobs against a candidate profile via Ollama."""

    def __init__(
        self,
        settings: Settings | None = None,
        database: Database | None = None,
        ollama_client: OllamaClient | None = None,
        profile: CandidateProfile | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.database = database or Database.from_settings(self.settings)
        self.ollama = ollama_client or OllamaClient(self.settings)
        self.profile = profile or CandidateProfile.from_json(self.settings.profile_path)

    def score_pending_jobs(
        self,
        *,
        limit: int | None = None,
        rescore: bool = False,
        job_id: int | None = None,
        source_label: str | None = None,
    ) -> ScoreRunStats:
        stats = ScoreRunStats()

        if job_id is not None:
            job = self.database.get_job_by_id(job_id)
            if job is None:
                logger.error("Job id=%d not found", job_id)
                stats.errors += 1
                return stats
            jobs = [job] if self._is_eligible(job, rescore=rescore) else []
            if not jobs:
                logger.warning("Job id=%d is not eligible for scoring", job_id)
                return stats
        else:
            jobs = self.database.get_jobs_pending_score(
                limit=limit,
                rescore=rescore,
                source_label=source_label,
            )

        label_info = f" [{source_label}]" if source_label else ""
        logger.info("Scoring %d job(s)%s", len(jobs), label_info)

        for job in jobs:
            try:
                result = self.score_job(job)
                self.database.update_job_score(
                    job.id,
                    result.score,
                    result.recommendation,
                )
                stats.jobs_scored += 1
                stats.record_scored(job.source_label)
                if result.recommendation == "apply":
                    stats.apply_count += 1
                else:
                    stats.skip_count += 1
                logger.info(
                    "Scored job id=%s | %s | score=%d | %s | %s",
                    job.id,
                    job.title,
                    result.score,
                    result.recommendation,
                    result.reason,
                )
            except (OllamaError, ValueError) as exc:
                stats.errors += 1
                logger.warning("Failed to score job id=%s (%s): %s", job.id, job.title, exc)

        return stats

    def score_job(self, job: JobRecord) -> ScoreResult:
        prompt = self._build_prompt(job)
        raw = self.ollama.chat_json(prompt, SYSTEM_PROMPT)
        return self._parse_score_result(raw)

    def _build_prompt(self, job: JobRecord) -> str:
        description = job.description or ""
        if len(description) > MAX_DESCRIPTION_CHARS:
            description = description[:MAX_DESCRIPTION_CHARS] + "..."

        profile_data = {
            "name": self.profile.name,
            "country": self.profile.country,
            "english_level": self.profile.english_level,
            "years_python": self.profile.years_python,
            "years_java": self.profile.years_java,
            "remote_only": self.profile.remote_only,
            "preferred_countries": self.profile.preferred_countries,
            "salary_expectation": self.profile.salary_expectation,
        }

        job_data = {
            "title": job.title,
            "company": job.company,
            "location": job.location,
            "description": description,
        }

        return (
            "Evaluate how well this candidate matches the job.\n\n"
            f"CANDIDATE PROFILE:\n{json.dumps(profile_data, indent=2)}\n\n"
            f"JOB:\n{json.dumps(job_data, indent=2)}\n\n"
            "Consider: skills match, seniority, remote preference, "
            "preferred countries, and salary expectations.\n"
            f"Recommend apply only if score >= {self.settings.match_score_threshold}."
        )

    def _parse_score_result(self, raw: dict) -> ScoreResult:
        return apply_score_result(raw, self.settings.match_score_threshold)

    @staticmethod
    def _is_eligible(job: JobRecord, *, rescore: bool = False) -> bool:
        if not job.easy_apply or job.is_external:
            return False
        if not job.description or not job.description.strip():
            return False
        if job.title == "Unknown title":
            return False
        if not rescore and job.match_score is not None:
            return False
        if not rescore and job.status != "scraped":
            return False
        return True


def apply_score_result(raw: dict, threshold: int) -> ScoreResult:
    """Parse and normalize a raw score dict from Ollama."""
    score = int(raw.get("score", 0))
    score = max(0, min(100, score))

    recommendation = str(raw.get("recommendation", "skip")).lower().strip()
    if recommendation not in ("apply", "skip"):
        recommendation = "apply" if score >= threshold else "skip"

    if score < threshold:
        recommendation = "skip"

    reason = str(raw.get("reason", "")).strip() or "No reason provided"
    return ScoreResult(score=score, recommendation=recommendation, reason=reason)


def parse_score_response(content: str, threshold: int = 80) -> ScoreResult:
    """Parse a score response string (used by tests)."""
    raw = parse_json_response(content)
    return apply_score_result(raw, threshold)
