"""Manual pipeline: scrape → score → apply per country with session summary."""

from __future__ import annotations

import time

from src.config import Settings, get_settings
from src.database import Database
from src.easy_apply import EasyApplyAgent
from src.linkedin_scraper import LinkedInScraper
from src.logging_config import get_logger
from src.models import CountryRunStats, PipelineRunStats, ScrapeRunStats, utc_now_iso
from src.notifications import notify_pipeline_complete
from src.ollama_client import OllamaClient
from src.scorer import JobScorer

logger = get_logger("pipeline")


class PipelineRunner:
    """Orchestrates scrape, score, and apply sequentially per country."""

    def __init__(
        self,
        settings: Settings | None = None,
        database: Database | None = None,
        scraper: LinkedInScraper | None = None,
        scorer: JobScorer | None = None,
        apply_agent: EasyApplyAgent | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.database = database or Database.from_settings(self.settings)
        self.database.init_db()
        self.scraper = scraper or LinkedInScraper(
            settings=self.settings,
            database=self.database,
        )
        self.scorer = scorer
        self.apply_agent = apply_agent

    def run(
        self,
        *,
        url_indices: list[int] | None = None,
        skip_scrape: bool = False,
        skip_score: bool = False,
        skip_apply: bool = False,
        score_limit: int | None = None,
        apply_limit: int | None = None,
    ) -> PipelineRunStats:
        if self.settings.auto_submit:
            raise ValueError("AUTO_SUBMIT must be false. Submit is not enabled.")

        if not skip_scrape:
            self.settings.validate_scrape_config()

        indices = self._resolve_indices(url_indices)
        effective_score_limit = (
            score_limit if score_limit is not None else self.settings.max_score_per_country
        )
        effective_apply_limit = (
            apply_limit if apply_limit is not None else self.settings.max_apply_per_run
        )

        needs_ollama = not skip_score or not skip_apply
        stats = PipelineRunStats(started_at=utc_now_iso())
        country_labels = [self.settings.get_url_label(i) for i in indices]

        logger.info(
            "Starting pipeline for %d country/countries: %s "
            "(scrape=%s score=%s apply=%s score_limit=%d apply_limit=%d)",
            len(indices),
            ", ".join(country_labels),
            not skip_scrape,
            not skip_score,
            not skip_apply,
            effective_score_limit,
            effective_apply_limit,
        )

        scrape_results: dict[str, ScrapeRunStats] = {}
        if not skip_scrape:
            for i, index in enumerate(indices):
                if index < 0 or index >= len(self.settings.jobs_urls):
                    continue
                label, scrape_stats = self.scraper.scrape_country(index)
                scrape_results[label] = scrape_stats
                if i < len(indices) - 1:
                    pause_s = self.settings.scrape_pause_between_countries_ms / 1000
                    logger.info(
                        "Pausa %.0fs antes del siguiente país (evitar bloqueo LinkedIn)...",
                        pause_s,
                    )
                    time.sleep(pause_s)

        def process_countries(
            scorer: JobScorer | None,
            apply_agent: EasyApplyAgent | None,
        ) -> None:
            for index in indices:
                if index < 0 or index >= len(self.settings.jobs_urls):
                    logger.warning("Skipping invalid URL index: %s", index)
                    continue

                source_label = self.settings.get_url_label(index)
                country = CountryRunStats(source_label=source_label)
                logger.info("Processing country [%s] (index=%d)", source_label, index)

                if not skip_scrape:
                    scrape_stats = scrape_results.get(source_label, ScrapeRunStats())
                    country.scraped = scrape_stats.jobs_stored
                    logger.info(
                        "[%s] Scraped: stored=%d skipped=%d",
                        source_label,
                        scrape_stats.jobs_stored,
                        scrape_stats.jobs_skipped,
                    )

                if not skip_score and scorer is not None:
                    try:
                        score_stats = scorer.score_pending_jobs(
                            limit=effective_score_limit,
                            source_label=source_label,
                        )
                        country.scored = score_stats.jobs_scored
                        country.apply_candidates = score_stats.apply_count
                        stats.errors += score_stats.errors
                    except Exception as exc:
                        stats.errors += 1
                        logger.exception("Score failed for [%s]: %s", source_label, exc)

                if not skip_apply and apply_agent is not None:
                    try:
                        apply_stats = apply_agent.apply_pending_jobs(
                            limit=effective_apply_limit,
                            source_label=source_label,
                        )
                        country.queued = apply_stats.queued
                        country.apply_failed = apply_stats.failed
                    except Exception as exc:
                        stats.errors += 1
                        logger.exception("Apply failed for [%s]: %s", source_label, exc)

                stats.countries.append(country)

        try:
            if needs_ollama:
                with OllamaClient(self.settings) as ollama:
                    if not ollama.health_check():
                        raise RuntimeError(ollama.describe_availability_error())

                    scorer = self.scorer or JobScorer(
                        settings=self.settings,
                        database=self.database,
                        ollama_client=ollama,
                    )
                    apply_agent = self.apply_agent or EasyApplyAgent(
                        settings=self.settings,
                        database=self.database,
                        ollama_client=ollama,
                    )
                    process_countries(scorer, apply_agent)
            else:
                process_countries(None, None)

        except Exception as exc:
            stats.status = "failed"
            stats.completed_at = utc_now_iso()
            self.database.save_pipeline_run(stats, error_message=str(exc))
            raise

        stats.completed_at = utc_now_iso()
        self.database.save_pipeline_run(stats)
        notify_pipeline_complete(stats, self.settings)
        return stats

    def _resolve_indices(self, url_indices: list[int] | None) -> list[int]:
        """Default: all configured countries in JOBS_URLS order."""
        if url_indices is not None:
            indices = url_indices
        else:
            indices = list(range(len(self.settings.jobs_urls)))

        if not indices:
            raise ValueError("No URL indices to process.")

        if len(self.settings.jobs_urls) != len(self.settings.jobs_url_labels):
            logger.warning(
                "JOBS_URLS (%d) and JOBS_URL_LABELS (%d) length mismatch",
                len(self.settings.jobs_urls),
                len(self.settings.jobs_url_labels),
            )

        return indices
