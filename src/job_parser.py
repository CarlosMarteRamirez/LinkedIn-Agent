"""LinkedIn job DOM parsing and URL helpers."""

from __future__ import annotations

import re
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Locator, Page, TimeoutError as PlaywrightTimeoutError

from src.logging_config import get_logger
from src.models import ParsedJob

logger = get_logger("job_parser")

LINKEDIN_JOB_ID_PATTERN = re.compile(r"/jobs/view/(\d+)")
EASY_APPLY_PATTERN = re.compile(
    r"easy apply|solicitud sencilla|candidatura simplificada|"
    r"candidature simplifiée|einfach bewerben|candidatura semplice",
    re.IGNORECASE,
)

DETAIL_ROOT_SELECTORS = [
    "div.jobs-search__job-details",
    "div.jobs-details",
    "div.job-view-layout",
    "[data-job-details]",
]

TITLE_SELECTORS = [
    "h1.job-details-jobs-unified-top-card__job-title",
    "h1.t-24",
    "h1",
]

COMPANY_SELECTORS = [
    "a.job-details-jobs-unified-top-card__company-name",
    "div.job-details-jobs-unified-top-card__company-name a",
    "span.jobs-unified-top-card__company-name",
    "h4.base-search-card__subtitle",
]

LOCATION_SELECTORS = [
    "span.job-details-jobs-unified-top-card__bullet",
    "span.jobs-unified-top-card__bullet",
    "div.job-details-jobs-unified-top-card__primary-description-container span",
]

DESCRIPTION_SELECTORS = [
    "div#job-details",
    "div.jobs-description__content",
    "article.jobs-description__container",
    "div.jobs-box__html-content",
]

JOB_LINK_SELECTORS = [
    "a.job-card-container__link",
    "a.job-card-list__title",
    "a[href*='/jobs/view/']",
]

SHOW_MORE_SELECTORS = [
    "button:has-text('Show more')",
    "button:has-text('see more')",
    "button.jobs-description__footer-button",
]


class JobParser:
    """Extracts job metadata from LinkedIn search and detail views."""

    def __init__(self, navigation_timeout_ms: int = 30_000) -> None:
        self.navigation_timeout_ms = navigation_timeout_ms

    def collect_job_urls(self, page: Page) -> list[str]:
        """Extract unique normalized job detail URLs from the search results list."""
        urls: list[str] = []
        seen: set[str] = set()

        for selector in JOB_LINK_SELECTORS:
            for element in page.locator(selector).all():
                href = element.get_attribute("href")
                if not href:
                    continue
                absolute = self.normalize_job_url(href)
                if not absolute or absolute in seen:
                    continue
                if "/jobs/view/" not in absolute:
                    continue
                seen.add(absolute)
                urls.append(absolute)

        return urls

    def open_job_in_panel(self, page: Page, job_url: str) -> bool:
        """Click the matching job card and wait for the detail panel to load."""
        job_id = self.extract_job_id(job_url)
        if not job_id:
            logger.warning("Cannot open job panel without job ID: %s", job_url)
            return False

        card_selector = f'a[href*="/jobs/view/{job_id}"]'
        card = page.locator(card_selector).first
        if card.count() == 0:
            logger.debug("Job card not found for ID %s", job_id)
            return False

        try:
            card.scroll_into_view_if_needed(timeout=5000)
            card.click(timeout=5000)
            self._wait_for_detail_panel(page)
            return True
        except PlaywrightTimeoutError:
            logger.warning("Timed out opening job panel for %s", job_url)
            return False
        except Exception as exc:
            logger.warning("Failed to open job panel for %s: %s", job_url, exc)
            return False

    def navigate_to_job(self, page: Page, job_url: str) -> bool:
        """Fallback: navigate directly to a job detail URL."""
        try:
            page.goto(
                job_url,
                wait_until="domcontentloaded",
                timeout=self.navigation_timeout_ms,
            )
            self._wait_for_detail_panel(page)
            return True
        except PlaywrightTimeoutError:
            logger.warning("Timed out navigating to job %s", job_url)
            return False

    def open_job(self, page: Page, job_url: str) -> bool:
        """Open a job via split-view click, falling back to direct navigation."""
        if self.open_job_in_panel(page, job_url):
            return True
        logger.info("Split-view click failed, falling back to direct navigation: %s", job_url)
        return self.navigate_to_job(page, job_url)

    def parse_job_details(self, page: Page, job_url: str) -> ParsedJob:
        """Extract job fields from the current page detail view."""
        self._expand_description(page)

        scope = self._detail_scope(page)
        title = self._first_text(scope, TITLE_SELECTORS) or "Unknown title"
        company = self._first_text(scope, COMPANY_SELECTORS)
        location = self._first_text(scope, LOCATION_SELECTORS)
        description = self._first_text(
            scope,
            DESCRIPTION_SELECTORS,
            allow_empty=False,
        )

        easy_apply = self.detect_easy_apply(page)
        is_external = self.detect_external_apply(page, easy_apply)
        linkedin_job_id = self.extract_job_id(job_url)

        if title == "Unknown title":
            logger.warning("Could not resolve title for %s", job_url)

        return ParsedJob(
            title=title.strip(),
            company=company.strip() if company else None,
            location=location.strip() if location else None,
            description=description.strip() if description else None,
            easy_apply=easy_apply,
            job_url=self.normalize_job_url(job_url) or job_url,
            linkedin_job_id=linkedin_job_id,
            is_external=is_external,
        )

    def detect_easy_apply(self, page: Page) -> bool:
        scope = self._detail_scope(page)
        buttons = scope.locator("button").all()
        for button in buttons:
            try:
                text = button.inner_text(timeout=1000).strip()
            except Exception:
                text = ""
            aria = button.get_attribute("aria-label") or ""
            label = f"{text} {aria}".strip()
            if not EASY_APPLY_PATTERN.search(label):
                continue
            disabled = button.get_attribute("disabled")
            aria_disabled = button.get_attribute("aria-disabled")
            if disabled is not None or aria_disabled == "true":
                return False
            return True
        return False

    def detect_external_apply(self, page: Page, has_easy_apply: bool) -> bool:
        if has_easy_apply:
            return False

        if "externalApply" in page.url or "external" in page.url.lower():
            return True

        scope = self._detail_scope(page)
        apply_buttons = scope.locator(
            "button:has-text('Apply'), a:has-text('Apply')"
        ).all()
        for button in apply_buttons:
            try:
                text = button.inner_text(timeout=1000).strip()
            except Exception:
                continue
            if EASY_APPLY_PATTERN.search(text):
                continue
            if re.search(r"\bapply\b", text, re.IGNORECASE):
                target = button.get_attribute("target")
                href = button.get_attribute("href")
                if target == "_blank":
                    return True
                if href and not self.is_linkedin_url(urljoin(page.url, href)):
                    return True
        return False

    @staticmethod
    def normalize_job_url(href: str) -> str | None:
        parsed = urlparse(href)
        if parsed.scheme and parsed.netloc:
            base = f"{parsed.scheme}://{parsed.netloc}"
            path = parsed.path
        else:
            base = "https://www.linkedin.com"
            path = href

        match = LINKEDIN_JOB_ID_PATTERN.search(path)
        if not match:
            return urljoin(base, path.split("?")[0]) if path else None

        return f"https://www.linkedin.com/jobs/view/{match.group(1)}/"

    @staticmethod
    def extract_job_id(job_url: str) -> str | None:
        match = LINKEDIN_JOB_ID_PATTERN.search(job_url)
        return match.group(1) if match else None

    @staticmethod
    def is_linkedin_url(url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        return host.endswith("linkedin.com")

    def _wait_for_detail_panel(self, page: Page) -> None:
        for selector in DETAIL_ROOT_SELECTORS + TITLE_SELECTORS:
            try:
                page.wait_for_selector(selector, timeout=8000)
                return
            except PlaywrightTimeoutError:
                continue
        raise PlaywrightTimeoutError("Job detail panel did not load")

    def _detail_scope(self, page: Page) -> Page | Locator:
        for selector in DETAIL_ROOT_SELECTORS:
            locator = page.locator(selector).first
            if locator.count() > 0:
                return locator
        return page

    def _expand_description(self, page: Page) -> None:
        scope = self._detail_scope(page)
        for selector in SHOW_MORE_SELECTORS:
            button = scope.locator(selector).first
            if button.count() > 0 and button.is_visible():
                try:
                    button.click(timeout=3000)
                except Exception:
                    pass
                break

    @staticmethod
    def _first_text(
        scope: Page | Locator,
        selectors: list[str],
        *,
        allow_empty: bool = True,
    ) -> str | None:
        for selector in selectors:
            locator = scope.locator(selector).first
            if locator.count() == 0:
                continue
            try:
                text = locator.inner_text(timeout=3000).strip()
            except Exception:
                continue
            if text or allow_empty:
                return text or None
        return None
