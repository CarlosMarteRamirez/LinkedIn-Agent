"""Application configuration loaded from environment and .env file."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolve_path(value: Path) -> Path:
    path = Path(value)
    if path.is_absolute():
        return path
    return PROJECT_ROOT / path


class Settings(BaseSettings):
    """Typed application settings."""

    model_config = SettingsConfigDict(
        env_file=PROJECT_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LinkedIn
    jobs_urls: Annotated[list[str], NoDecode] = Field(default_factory=list)
    jobs_url_labels: Annotated[list[str], NoDecode] = Field(default_factory=list)
    linkedin_base_url: str = "https://www.linkedin.com"

    # Browser (persistent context)
    browser_user_data_dir: Path = Path("browser_data")
    headless: bool = False
    slow_mo_ms: int = 100
    navigation_timeout_ms: int = 30_000

    # Scraper behavior
    max_jobs_per_run: int = 0  # 0 = scrape all jobs found per search URL
    scroll_pause_ms: int = 1500
    action_delay_ms: int = 800
    scrape_pause_between_countries_ms: int = 45_000
    scrape_goto_retries: int = 3

    # Storage
    database_path: Path = Path("database/jobs.db")
    logs_dir: Path = Path("logs")

    # Profile / scoring / apply
    profile_path: Path = Path("data/profile.json")
    cv_path: Path = Path("data/cv.pdf")
    reports_dir: Path = Path("logs/reports")
    auto_submit: bool = False
    max_score_per_country: int = 2000
    max_apply_per_run: int = 10
    easy_apply_step_timeout_ms: int = 15_000

    # Notifications
    notify_on_complete: bool = True
    notify_sound: bool = False

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen3:14b"
    ollama_timeout_seconds: int = 120
    match_score_threshold: int = 80

    @field_validator("jobs_urls", "jobs_url_labels", mode="before")
    @classmethod
    def parse_list_field(cls, value: Any) -> list[str]:
        if value is None:
            return []
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        if isinstance(value, str):
            stripped = value.strip()
            if not stripped:
                return []
            if stripped.startswith("["):
                try:
                    parsed = json.loads(stripped)
                except json.JSONDecodeError as exc:
                    raise ValueError(
                        "JOBS_URLS/labels JSON invalid. Put the full JSON array on "
                        "one line in .env (multi-line arrays are not supported)."
                    ) from exc
                if not isinstance(parsed, list):
                    raise ValueError("Expected a JSON array.")
                return [str(item).strip() for item in parsed if str(item).strip()]
            return [item.strip() for item in stripped.split(",") if item.strip()]
        raise ValueError("Expected a list or comma-separated / JSON string.")

    @field_validator(
        "browser_user_data_dir",
        "database_path",
        "logs_dir",
        "profile_path",
        "cv_path",
        "reports_dir",
        mode="after",
    )
    @classmethod
    def resolve_paths(cls, value: Path) -> Path:
        return _resolve_path(value)

    def get_url_label(self, index: int) -> str:
        if index < len(self.jobs_url_labels):
            return self.jobs_url_labels[index]
        return f"url-{index}"

    def validate_scrape_config(self) -> None:
        if not self.jobs_urls:
            raise ValueError(
                "No jobs URLs configured. Set JOBS_URLS in .env (see .env.example)."
            )


@lru_cache
def get_settings() -> Settings:
    return Settings()
