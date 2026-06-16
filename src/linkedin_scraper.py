"""LinkedIn job scraper using Playwright with persistent browser context."""

from __future__ import annotations

import random
import time

from playwright.sync_api import BrowserContext, Page, Playwright, sync_playwright

from src.config import Settings, get_settings
from src.database import Database
from src.job_parser import JobParser
from src.logging_config import get_logger
from src.models import JobRecord, ScrapeRunStats

logger = get_logger("scraper")


class LinkedInScraper:
    """Scrapes LinkedIn job search results and stores them in SQLite."""

    def __init__(
        self,
        settings: Settings | None = None,
        database: Database | None = None,
        parser: JobParser | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.database = database or Database.from_settings(self.settings)
        self.database.init_db()
        self.parser = parser or JobParser(
            navigation_timeout_ms=self.settings.navigation_timeout_ms
        )

    def login(self) -> None:
        """Open a headed browser for manual LinkedIn login."""
        with sync_playwright() as playwright:
            context = self._launch_context(playwright, force_headed=True)
            page = self._get_or_create_page(context)
            page.goto(
                self.settings.linkedin_base_url,
                wait_until="domcontentloaded",
                timeout=self.settings.navigation_timeout_ms,
            )
            logger.info(
                "Browser opened. Log in to LinkedIn, then press Enter in this terminal."
            )
            input("Press Enter after you have logged in...")
            context.close()

    def scrape(self, url_indices: list[int] | None = None) -> dict[str, ScrapeRunStats]:
        """Scrape configured job search URLs and persist results."""
        self.settings.validate_scrape_config()
        indices = url_indices if url_indices is not None else list(
            range(len(self.settings.jobs_urls))
        )
        results: dict[str, ScrapeRunStats] = {}

        with sync_playwright() as playwright:
            context = self._launch_context(playwright)
            try:
                page = self._get_or_create_page(context)
                for index in indices:
                    if index < 0 or index >= len(self.settings.jobs_urls):
                        logger.warning("Skipping invalid URL index: %s", index)
                        continue
                    jobs_url = self.settings.jobs_urls[index]
                    source_label = self.settings.get_url_label(index)
                    results[source_label] = self._scrape_search_url(
                        page, jobs_url, source_label
                    )
                    self._pause_between_countries()
            finally:
                context.close()

        return results

    def _pause_between_countries(self) -> None:
        pause_ms = self.settings.scrape_pause_between_countries_ms
        if pause_ms > 0:
            logger.info("Pausa %ds entre países...", pause_ms // 1000)
            time.sleep(pause_ms / 1000)

    def scrape_country(self, index: int) -> tuple[str, ScrapeRunStats]:
        """Scrape a single country search URL (opens one browser session)."""
        self.settings.validate_scrape_config()
        if index < 0 or index >= len(self.settings.jobs_urls):
            raise ValueError(f"Invalid URL index: {index}")

        jobs_url = self.settings.jobs_urls[index]
        source_label = self.settings.get_url_label(index)

        with sync_playwright() as playwright:
            context = self._launch_context(playwright)
            try:
                page = self._get_or_create_page(context)
                stats = self._scrape_search_url(page, jobs_url, source_label)
            finally:
                context.close()

        return source_label, stats

    def _launch_context(
        self,
        playwright: Playwright,
        *,
        force_headed: bool = False,
    ) -> BrowserContext:
        user_data_dir = self.settings.browser_user_data_dir
        user_data_dir.mkdir(parents=True, exist_ok=True)

        headless = False if force_headed else self.settings.headless
        context = playwright.chromium.launch_persistent_context(
            user_data_dir=str(user_data_dir),
            headless=headless,
            slow_mo=self.settings.slow_mo_ms,
            viewport={"width": 1280, "height": 900},
            locale="en-US",
            args=["--disable-blink-features=AutomationControlled"],
        )
        context.set_default_timeout(self.settings.navigation_timeout_ms)
        return context

    @staticmethod
    def _get_or_create_page(context: BrowserContext) -> Page:
        if context.pages:
            return context.pages[0]
        return context.new_page()

    def _goto_with_retry(self, page: Page, url: str) -> None:
        """Navigate with retries — LinkedIn may rate-limit rapid requests."""
        last_error: Exception | None = None
        for attempt in range(1, self.settings.scrape_goto_retries + 1):
            try:
                page.goto(
                    url,
                    wait_until="domcontentloaded",
                    timeout=self.settings.navigation_timeout_ms,
                )
                return
            except Exception as exc:
                last_error = exc
                err = str(exc)
                if attempt >= self.settings.scrape_goto_retries:
                    break
                wait_s = 5 * attempt
                logger.warning(
                    "Navigation failed (attempt %d/%d): %s — retrying in %ds",
                    attempt,
                    self.settings.scrape_goto_retries,
                    err[:120],
                    wait_s,
                )
                time.sleep(wait_s)
        assert last_error is not None
        raise last_error

    def _scrape_search_url(
        self,
        page: Page,
        jobs_url: str,
        source_label: str,
    ) -> ScrapeRunStats:
        run_id = self.database.start_scrape_run(source_label, jobs_url)
        stats = ScrapeRunStats()
        error_message: str | None = None

        logger.info("Starting scrape for [%s]: %s", source_label, jobs_url)

        try:
            self._goto_with_retry(page, jobs_url)
            self._human_delay()
            self._scroll_job_list(page)

            job_urls = self.parser.collect_job_urls(page)
            stats.jobs_found = len(job_urls)
            logger.info("Found %d job links for [%s]", len(job_urls), source_label)

            urls_to_process = job_urls
            if self.settings.max_jobs_per_run > 0:
                urls_to_process = job_urls[: self.settings.max_jobs_per_run]
                if len(job_urls) > len(urls_to_process):
                    logger.info(
                        "[%s] Capping scrape at %d jobs (MAX_JOBS_PER_RUN)",
                        source_label,
                        self.settings.max_jobs_per_run,
                    )

            for job_url in urls_to_process:
                try:
                    stored = self._process_job(page, job_url, source_label, jobs_url)
                    if stored:
                        stats.jobs_stored += 1
                    else:
                        stats.jobs_skipped += 1
                except Exception as exc:
                    stats.jobs_skipped += 1
                    logger.warning("Skipped job %s: %s", job_url, exc)
                self._human_delay()

        except Exception as exc:
            error_message = str(exc)
            logger.exception("Scrape run failed for [%s]: %s", source_label, exc)
            self._save_screenshot(page, f"scrape-error-{source_label}")
        finally:
            self.database.finish_scrape_run(run_id, stats, error=error_message)
            logger.info(
                "Finished [%s]: found=%d stored=%d skipped=%d",
                source_label,
                stats.jobs_found,
                stats.jobs_stored,
                stats.jobs_skipped,
            )

        return stats

    def _scroll_job_list(self, page: Page) -> None:
        """Scroll the job results list to load more cards."""
        list_selectors = [
            "ul.scaffold-layout__list-container",
            "ul.jobs-search__results-list",
            "div.scaffold-layout__list",
        ]
        scroll_container = None
        for selector in list_selectors:
            locator = page.locator(selector).first
            if locator.count() > 0:
                scroll_container = locator
                break

        previous_count = 0
        stagnant_rounds = 0
        max_rounds = 15

        for _ in range(max_rounds):
            if scroll_container is not None:
                scroll_container.evaluate("el => el.scrollTop = el.scrollHeight")
            else:
                page.mouse.wheel(0, 2000)

            time.sleep(self.settings.scroll_pause_ms / 1000)
            current_count = page.locator(
                "li.scaffold-layout__list-item, li.jobs-search-results__list-item, "
                "[data-occludable-job-id]"
            ).count()

            if current_count <= previous_count:
                stagnant_rounds += 1
                if stagnant_rounds >= 3:
                    break
            else:
                stagnant_rounds = 0
            previous_count = current_count

    def _process_job(
        self,
        page: Page,
        job_url: str,
        source_label: str,
        search_url: str,
    ) -> bool:
        """Open a job in the split-view panel, extract fields, and upsert."""
        opened = self.parser.open_job(page, job_url)
        if not opened:
            logger.warning("Could not open job, returning to search page: %s", job_url)
            self._goto_with_retry(page, search_url)
            return False

        self._human_delay(base_ms=500)

        if not self.parser.is_linkedin_url(page.url):
            logger.info("External redirect detected: %s", page.url)
            job = self._build_external_job(job_url, source_label)
            self.database.upsert_job(job)
            self._goto_with_retry(page, search_url)
            return False

        parsed = self.parser.parse_job_details(page, job_url)
        status = "skipped" if parsed.is_external else "scraped"

        if parsed.title == "Unknown title":
            job_id = self.parser.extract_job_id(job_url) or "unknown"
            self._save_screenshot(page, f"parse-error-{source_label}-{job_id}")

        job = JobRecord(
            title=parsed.title,
            company=parsed.company,
            location=parsed.location,
            description=parsed.description,
            easy_apply=parsed.easy_apply,
            job_url=parsed.job_url,
            linkedin_job_id=parsed.linkedin_job_id,
            source_label=source_label,
            is_external=parsed.is_external,
            status=status,
        )
        self.database.upsert_job(job)

        logger.info(
            "Stored job: %s | %s | easy_apply=%s | external=%s",
            parsed.title,
            parsed.company or "Unknown company",
            parsed.easy_apply,
            parsed.is_external,
        )

        self._goto_with_retry(page, search_url)
        return not parsed.is_external

    def _build_external_job(self, job_url: str, source_label: str) -> JobRecord:
        return JobRecord(
            title="External job (redirected off LinkedIn)",
            company=None,
            location=None,
            description=None,
            easy_apply=False,
            job_url=self.parser.normalize_job_url(job_url) or job_url,
            linkedin_job_id=self.parser.extract_job_id(job_url),
            source_label=source_label,
            is_external=True,
            status="skipped",
        )

    def _human_delay(self, base_ms: int | None = None) -> None:
        base = base_ms if base_ms is not None else self.settings.action_delay_ms
        jitter = random.randint(-200, 200)
        delay_ms = max(200, base + jitter)
        time.sleep(delay_ms / 1000)

    def _save_screenshot(self, page: Page, name: str) -> None:
        screenshots_dir = self.settings.logs_dir / "screenshots"
        screenshots_dir.mkdir(parents=True, exist_ok=True)
        path = screenshots_dir / f"{name}.png"
        try:
            page.screenshot(path=str(path), full_page=True)
            logger.info("Saved screenshot: %s", path)
        except Exception as exc:
            logger.warning("Failed to save screenshot: %s", exc)
