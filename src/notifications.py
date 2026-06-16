"""Terminal and macOS notifications for pipeline session summaries."""

from __future__ import annotations

import subprocess
import sys

from src.config import Settings, get_settings
from src.models import CountryRunStats, PipelineRunStats


def format_country_summary(stats: PipelineRunStats) -> str:
    """Compact one-line summary for macOS notification."""
    if not stats.countries:
        return "Sin actividad en esta sesión."

    parts: list[str] = []
    for country in stats.countries:
        short = _short_label(country.source_label)
        parts.append(f"{short}:{country.queued}")

    total = stats.total_queued()
    return f"{' '.join(parts)} | Total: {total} en cola"


def _short_label(source_label: str) -> str:
    """US-remote -> US, ES-remote -> ES."""
    return source_label.split("-")[0].upper()


def print_session_summary(stats: PipelineRunStats, *, file=None) -> None:
    """Print an aligned table to the terminal."""
    out = file or sys.stdout
    print("\n=== Resumen de sesión ===", file=out)
    if stats.started_at:
        print(f"Inicio:  {stats.started_at}", file=out)
    if stats.completed_at:
        print(f"Fin:     {stats.completed_at}", file=out)

    if not stats.countries:
        print("Sin países procesados.", file=out)
        return

    header = f"{'País':<14} {'Scrape':>7} {'Score':>7} {'Candidatos':>11} {'En cola':>8} {'Fallidos':>9}"
    print(header, file=out)
    print("-" * len(header), file=out)

    for country in stats.countries:
        print(
            f"{country.source_label:<14} "
            f"{country.scraped:>7} "
            f"{country.scored:>7} "
            f"{country.apply_candidates:>11} "
            f"{country.queued:>8} "
            f"{country.apply_failed:>9}",
            file=out,
        )

    total_queued = stats.total_queued()
    total_failed = sum(c.apply_failed for c in stats.countries)
    print(f"\nTotal en cola: {total_queued} | Total fallidos: {total_failed}", file=out)
    if stats.errors:
        print(f"Errores: {stats.errors}", file=out)


def print_today_summary(
    countries: list[CountryRunStats],
    *,
    file=None,
) -> None:
    """Print aggregated per-country stats for today's pipeline runs."""
    out = file or sys.stdout
    print("\n=== Resumen de hoy ===", file=out)

    if not countries:
        print("No hay sesiones registradas hoy.", file=out)
        return

    header = f"{'País':<14} {'En cola':>8} {'Fallidos':>9}"
    print(header, file=out)
    print("-" * len(header), file=out)

    total_queued = 0
    total_failed = 0
    for country in countries:
        print(
            f"{country.source_label:<14} {country.queued:>8} {country.apply_failed:>9}",
            file=out,
        )
        total_queued += country.queued
        total_failed += country.apply_failed

    print(f"\nTotal en cola hoy: {total_queued} | Total fallidos: {total_failed}", file=out)


def aggregate_countries_from_runs(runs: list[PipelineRunStats]) -> list[CountryRunStats]:
    """Sum queued/failed counts per source_label across multiple pipeline runs."""
    totals: dict[str, CountryRunStats] = {}

    for run in runs:
        for country in run.countries or []:
            if country.source_label not in totals:
                totals[country.source_label] = CountryRunStats(
                    source_label=country.source_label,
                )
            entry = totals[country.source_label]
            entry.queued += country.queued
            entry.apply_failed += country.apply_failed
            entry.scraped += country.scraped
            entry.scored += country.scored
            entry.apply_candidates += country.apply_candidates

    return sorted(totals.values(), key=lambda c: c.source_label)


def send_macos_notification(
    title: str,
    message: str,
    *,
    settings: Settings | None = None,
) -> bool:
    """Send a native macOS notification via osascript. Returns True on success."""
    settings = settings or get_settings()
    if not settings.notify_on_complete:
        return False

    escaped_title = title.replace('"', '\\"')
    escaped_message = message.replace('"', '\\"')
    script = f'display notification "{escaped_message}" with title "{escaped_title}"'
    if settings.notify_sound:
        script += ' sound name "Glass"'

    try:
        subprocess.run(
            ["osascript", "-e", script],
            check=True,
            capture_output=True,
        )
        return True
    except (subprocess.CalledProcessError, FileNotFoundError):
        return False


def notify_pipeline_complete(stats: PipelineRunStats, settings: Settings | None = None) -> None:
    """Print terminal summary and optionally send macOS notification."""
    settings = settings or get_settings()
    print_session_summary(stats)
    if settings.notify_on_complete:
        message = format_country_summary(stats)
        send_macos_notification("LinkedIn Agent", message, settings=settings)
