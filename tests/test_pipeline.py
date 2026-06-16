"""Unit tests for manual pipeline runner."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from src.config import Settings
from src.database import Database
from src.models import ApplyRunStats, CountryRunStats, PipelineRunStats, ScrapeRunStats, ScoreRunStats
from src.pipeline import PipelineRunner


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_path=tmp_path / "jobs.db",
        profile_path=tmp_path / "profile.json",
        jobs_urls=["https://example.com/us", "https://example.com/es"],
        jobs_url_labels=["US-remote", "ES-remote"],
        auto_submit=False,
        notify_on_complete=False,
        scrape_pause_between_countries_ms=0,
    )


@pytest.fixture
def runner(settings: Settings) -> PipelineRunner:
    db = Database(settings.database_path)
    db.init_db()
    return PipelineRunner(
        settings=settings,
        database=db,
        scraper=MagicMock(),
        scorer=MagicMock(),
        apply_agent=MagicMock(),
    )


@patch("src.pipeline.notify_pipeline_complete")
@patch("src.pipeline.OllamaClient")
def test_pipeline_run_per_country(
    mock_ollama_cls: MagicMock,
    mock_notify: MagicMock,
    runner: PipelineRunner,
) -> None:
    mock_ollama = MagicMock()
    mock_ollama.health_check.return_value = True
    mock_ollama_cls.return_value.__enter__.return_value = mock_ollama

    runner.scraper.scrape_country.side_effect = [
        ("US-remote", ScrapeRunStats(jobs_stored=3)),
        ("ES-remote", ScrapeRunStats(jobs_stored=2)),
    ]
    runner.scorer.score_pending_jobs.side_effect = [
        ScoreRunStats(jobs_scored=2, apply_count=1),
        ScoreRunStats(jobs_scored=1, apply_count=1),
    ]
    runner.apply_agent.apply_pending_jobs.side_effect = [
        ApplyRunStats(queued=1, failed=0),
        ApplyRunStats(queued=1, failed=0),
    ]

    stats = runner.run(url_indices=[0, 1])

    assert runner.scraper.scrape_country.call_count == 2
    assert len(stats.countries) == 2
    assert stats.countries[0].source_label == "US-remote"
    assert stats.countries[0].scraped == 3
    assert stats.countries[0].scored == 2
    assert stats.countries[0].queued == 1
    assert stats.countries[1].source_label == "ES-remote"
    assert stats.countries[1].scraped == 2
    assert stats.total_queued() == 2
    mock_notify.assert_called_once()


@patch("src.pipeline.notify_pipeline_complete")
@patch("src.pipeline.OllamaClient")
def test_pipeline_skip_scrape(
    mock_ollama_cls: MagicMock,
    mock_notify: MagicMock,
    runner: PipelineRunner,
) -> None:
    mock_ollama = MagicMock()
    mock_ollama.health_check.return_value = True
    mock_ollama_cls.return_value.__enter__.return_value = mock_ollama

    runner.scorer.score_pending_jobs.return_value = ScoreRunStats(jobs_scored=1)
    runner.apply_agent.apply_pending_jobs.return_value = ApplyRunStats()

    stats = runner.run(url_indices=[0], skip_scrape=True)

    runner.scraper.scrape.assert_not_called()
    runner.scraper.scrape_country.assert_not_called()
    assert stats.countries[0].scraped == 0
    assert stats.countries[0].scored == 1


@patch("src.pipeline.notify_pipeline_complete")
@patch("src.pipeline.OllamaClient")
def test_pipeline_defaults_to_all_countries(
    mock_ollama_cls: MagicMock,
    mock_notify: MagicMock,
    runner: PipelineRunner,
) -> None:
    mock_ollama = MagicMock()
    mock_ollama.health_check.return_value = True
    mock_ollama_cls.return_value.__enter__.return_value = mock_ollama

    runner.scraper.scrape.return_value = {}
    runner.scorer.score_pending_jobs.return_value = ScoreRunStats()
    runner.apply_agent.apply_pending_jobs.return_value = ApplyRunStats()

    stats = runner.run(skip_scrape=True, skip_score=False, skip_apply=True)

    assert len(stats.countries) == 2
    labels = [c.source_label for c in stats.countries]
    assert labels == ["US-remote", "ES-remote"]
    runner.scraper.scrape.assert_not_called()


def test_pipeline_rejects_auto_submit(settings: Settings) -> None:
    settings = settings.model_copy(update={"auto_submit": True})
    runner = PipelineRunner(settings=settings)
    with pytest.raises(ValueError, match="AUTO_SUBMIT"):
        runner.run(url_indices=[0], skip_scrape=True, skip_score=True, skip_apply=True)
