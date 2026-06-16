"""Unit tests for job_parser module."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest
from playwright.sync_api import sync_playwright

from src.job_parser import JobParser

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


@pytest.fixture
def parser() -> JobParser:
    return JobParser(navigation_timeout_ms=5000)


@pytest.fixture
def page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True)
        context = browser.new_context()
        test_page = context.new_page()
        yield test_page
        context.close()
        browser.close()


def test_normalize_job_url(parser: JobParser) -> None:
    assert (
        parser.normalize_job_url("/jobs/view/1234567890/?ref=search")
        == "https://www.linkedin.com/jobs/view/1234567890/"
    )
    assert (
        parser.normalize_job_url(
            "https://www.linkedin.com/jobs/view/999/?trackingId=abc"
        )
        == "https://www.linkedin.com/jobs/view/999/"
    )


def test_extract_job_id(parser: JobParser) -> None:
    assert parser.extract_job_id("https://www.linkedin.com/jobs/view/888/") == "888"
    assert parser.extract_job_id("/jobs/view/777") == "777"
    assert parser.extract_job_id("https://example.com") is None


def test_collect_job_urls_dedupes(parser: JobParser, page) -> None:
    page.set_content(_load_fixture("job_search_list.html"))
    urls = parser.collect_job_urls(page)
    assert sorted(urls) == sorted([
        "https://www.linkedin.com/jobs/view/1111111111/",
        "https://www.linkedin.com/jobs/view/2222222222/",
        "https://www.linkedin.com/jobs/view/3333333333/",
    ])


def test_parse_job_details_easy_apply(parser: JobParser, page) -> None:
    page.set_content(_load_fixture("job_detail_easy_apply.html"))
    job_url = "https://www.linkedin.com/jobs/view/4426833053/"
    parsed = parser.parse_job_details(page, job_url)

    assert parsed.title == "Backend Engineer"
    assert parsed.company == "Acme Corp"
    assert parsed.location == "Madrid, Spain (Remote)"
    assert "backend engineer" in (parsed.description or "").lower()
    assert parsed.easy_apply is True
    assert parsed.is_external is False
    assert parsed.linkedin_job_id == "4426833053"


def test_detect_easy_apply_spanish_aria_label(parser: JobParser, page) -> None:
    page.set_content(
        """
        <div class="jobs-details">
            <button aria-label="Solicitud sencilla"></button>
        </div>
        """
    )
    assert parser.detect_easy_apply(page) is True


def test_detect_external_apply(parser: JobParser, page) -> None:
    page.set_content(_load_fixture("job_detail_external_apply.html"))
    job_url = "https://www.linkedin.com/jobs/view/4429198712/"
    parsed = parser.parse_job_details(page, job_url)

    assert parsed.title == "Platform Engineer"
    assert parsed.easy_apply is False
    assert parsed.is_external is True


def test_open_job_in_panel_clicks_card(parser: JobParser) -> None:
    mock_page = MagicMock()
    mock_card = MagicMock()
    mock_card.count.return_value = 1
    mock_page.locator.return_value.first = mock_card
    mock_page.wait_for_selector = MagicMock()

    job_url = "https://www.linkedin.com/jobs/view/4426833053/"
    result = parser.open_job_in_panel(mock_page, job_url)

    assert result is True
    mock_card.scroll_into_view_if_needed.assert_called_once()
    mock_card.click.assert_called_once()
    assert mock_page.wait_for_selector.called


def test_open_job_in_panel_returns_false_when_card_missing(parser: JobParser) -> None:
    mock_page = MagicMock()
    mock_card = MagicMock()
    mock_card.count.return_value = 0
    mock_page.locator.return_value.first = mock_card

    result = parser.open_job_in_panel(
        mock_page,
        "https://www.linkedin.com/jobs/view/4426833053/",
    )
    assert result is False


def test_open_job_falls_back_to_navigation(parser: JobParser) -> None:
    mock_page = MagicMock()
    mock_card = MagicMock()
    mock_card.count.return_value = 0
    mock_page.locator.return_value.first = mock_card

    job_url = "https://www.linkedin.com/jobs/view/4426833053/"
    result = parser.open_job(mock_page, job_url)

    assert result is True
    mock_page.goto.assert_called_once_with(
        job_url,
        wait_until="domcontentloaded",
        timeout=parser.navigation_timeout_ms,
    )


def test_open_job_in_panel_on_split_view_fixture(parser: JobParser, page) -> None:
    page.set_content(_load_fixture("job_split_view.html"))
    job_url = "https://www.linkedin.com/jobs/view/4426833053/"

    opened = parser.open_job_in_panel(page, job_url)
    assert opened is True

    parsed = parser.parse_job_details(page, job_url)
    assert parsed.title == "Software Engineer"
    assert parsed.company == "Tech Inc"
