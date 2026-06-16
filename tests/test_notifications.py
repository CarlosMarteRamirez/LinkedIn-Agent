"""Unit tests for notifications module."""

from __future__ import annotations

from io import StringIO
from unittest.mock import MagicMock, patch

from src.config import Settings
from src.models import CountryRunStats, PipelineRunStats
from src.notifications import (
    aggregate_countries_from_runs,
    format_country_summary,
    print_session_summary,
    send_macos_notification,
)


def test_format_country_summary() -> None:
    stats = PipelineRunStats(
        started_at="2026-06-16T10:00:00+00:00",
        countries=[
            CountryRunStats(source_label="US-remote", queued=2),
            CountryRunStats(source_label="ES-remote", queued=1),
        ],
    )
    message = format_country_summary(stats)
    assert "US:2" in message
    assert "ES:1" in message
    assert "Total: 3" in message


def test_print_session_summary() -> None:
    stats = PipelineRunStats(
        started_at="2026-06-16T10:00:00+00:00",
        completed_at="2026-06-16T11:00:00+00:00",
        countries=[
            CountryRunStats(
                source_label="MX-remote",
                scraped=5,
                scored=3,
                apply_candidates=1,
                queued=1,
                apply_failed=0,
            ),
        ],
    )
    buffer = StringIO()
    print_session_summary(stats, file=buffer)
    output = buffer.getvalue()
    assert "MX-remote" in output
    assert "Resumen de sesión" in output
    assert "Total en cola: 1" in output


def test_aggregate_countries_from_runs() -> None:
    run1 = PipelineRunStats(
        started_at="2026-06-16T10:00:00+00:00",
        countries=[
            CountryRunStats(source_label="US-remote", queued=2, apply_failed=1),
        ],
    )
    run2 = PipelineRunStats(
        started_at="2026-06-16T14:00:00+00:00",
        countries=[
            CountryRunStats(source_label="US-remote", queued=1),
            CountryRunStats(source_label="ES-remote", queued=3),
        ],
    )
    aggregated = aggregate_countries_from_runs([run1, run2])
    by_label = {c.source_label: c for c in aggregated}
    assert by_label["US-remote"].queued == 3
    assert by_label["US-remote"].apply_failed == 1
    assert by_label["ES-remote"].queued == 3


@patch("src.notifications.subprocess.run")
def test_send_macos_notification(mock_run: MagicMock) -> None:
    settings = Settings(notify_on_complete=True, notify_sound=False)
    result = send_macos_notification("Title", "Message", settings=settings)
    assert result is True
    mock_run.assert_called_once()
    args = mock_run.call_args[0][0]
    assert args[0] == "osascript"


@patch("src.notifications.subprocess.run")
def test_send_macos_notification_disabled(mock_run: MagicMock) -> None:
    settings = Settings(notify_on_complete=False)
    result = send_macos_notification("Title", "Message", settings=settings)
    assert result is False
    mock_run.assert_not_called()
