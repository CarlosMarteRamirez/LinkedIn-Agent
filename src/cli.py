"""Command-line interface for the LinkedIn agent."""

from __future__ import annotations

import argparse
import sys

from src.config import get_settings
from src.database import init_db
from src.easy_apply import EasyApplyAgent
from src.linkedin_scraper import LinkedInScraper
from src.logging_config import setup_logging
from src.notifications import aggregate_countries_from_runs, print_today_summary
from src.ollama_client import OllamaClient
from src.pipeline import PipelineRunner
from src.scorer import JobScorer


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="LinkedIn Easy Apply automation",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("init-db", help="Initialize the SQLite database")

    subparsers.add_parser(
        "login",
        help="Open browser for manual LinkedIn login (persistent session)",
    )

    scrape_parser = subparsers.add_parser(
        "scrape",
        help="Scrape job listings from configured LinkedIn search URLs",
    )
    scrape_parser.add_argument(
        "--url-index",
        type=int,
        action="append",
        dest="url_indices",
        help="Scrape only the search URL at this index (0-based). Repeatable.",
    )

    score_parser = subparsers.add_parser(
        "score",
        help="Score scraped jobs against candidate profile using Ollama",
    )
    score_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Score at most N jobs",
    )
    score_parser.add_argument(
        "--rescore",
        action="store_true",
        help="Re-score jobs that already have a match_score",
    )
    score_parser.add_argument(
        "--job-id",
        type=int,
        default=None,
        help="Score a single job by database id",
    )

    apply_parser = subparsers.add_parser(
        "apply",
        help="Fill Easy Apply forms and save to review queue (no submit)",
    )
    apply_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Apply to at most N eligible jobs",
    )
    apply_parser.add_argument(
        "--job-id",
        type=int,
        default=None,
        help="Apply to a single job by database id",
    )

    queue_parser = subparsers.add_parser(
        "queue",
        help="Manage application review queue",
    )
    queue_subparsers = queue_parser.add_subparsers(dest="queue_command", required=True)
    queue_list_parser = queue_subparsers.add_parser("list", help="List queued applications")
    queue_list_parser.add_argument(
        "--status",
        type=str,
        default=None,
        help="Filter by status (ready_for_review, failed, submitted)",
    )

    run_parser = subparsers.add_parser(
        "run",
        help="Manual pipeline: scrape → score → apply (AI fills Easy Apply forms)",
        description=(
            "Run the full pipeline for every country in JOBS_URL_LABELS. "
            "Easy Apply forms are filled from profile.json + CV + Ollama for "
            "unknown questions, then saved to the review queue (no auto-submit)."
        ),
    )
    run_parser.add_argument(
        "--url-index",
        type=int,
        action="append",
        dest="url_indices",
        help="Limit to this search URL index (0-based). Omit to process ALL countries.",
    )
    run_parser.add_argument(
        "--skip-scrape",
        action="store_true",
        help="Skip scraping; score/apply existing jobs in DB",
    )
    run_parser.add_argument(
        "--skip-score",
        action="store_true",
        help="Skip Ollama scoring",
    )
    run_parser.add_argument(
        "--skip-apply",
        action="store_true",
        help="Skip Easy Apply form filling",
    )
    run_parser.add_argument(
        "--score-limit",
        type=int,
        default=None,
        help="Score at most N jobs per country (default: MAX_SCORE_PER_COUNTRY from .env, 2000)",
    )
    run_parser.add_argument(
        "--apply-limit",
        type=int,
        default=None,
        help="Apply to at most N jobs per country",
    )

    session_parser = subparsers.add_parser(
        "session",
        help="View pipeline session summaries",
    )
    session_subparsers = session_parser.add_subparsers(
        dest="session_command",
        required=True,
    )
    session_subparsers.add_parser(
        "summary",
        help="Show aggregated apply stats for today by country",
    )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings)

    if args.command == "init-db":
        database = init_db(settings)
        print(f"Database initialized at {database.database_path}")
        return 0

    if args.command == "login":
        scraper = LinkedInScraper(settings=settings)
        scraper.login()
        print("Login session saved. You can now run: python -m src.cli scrape")
        return 0

    if args.command == "scrape":
        try:
            settings.validate_scrape_config()
        except ValueError as exc:
            print(f"Configuration error: {exc}", file=sys.stderr)
            return 1

        scraper = LinkedInScraper(settings=settings)
        results = scraper.scrape(url_indices=args.url_indices)
        total_stored = sum(s.jobs_stored for s in results.values())
        total_found = sum(s.jobs_found for s in results.values())
        print(f"Scrape completed: found={total_found} stored={total_stored}")
        for label, scrape_stats in results.items():
            print(
                f"  [{label}] found={scrape_stats.jobs_found} "
                f"stored={scrape_stats.jobs_stored} skipped={scrape_stats.jobs_skipped}"
            )
        return 0

    if args.command == "run":
        if settings.auto_submit:
            print("AUTO_SUBMIT must be false.", file=sys.stderr)
            return 1

        try:
            runner = PipelineRunner(settings=settings)
            indices = runner._resolve_indices(args.url_indices)
            labels = [settings.get_url_label(i) for i in indices]
            print(f"Países a procesar ({len(labels)}): {', '.join(labels)}")
            print(
                f"Límites: scrape={'sin tope' if settings.max_jobs_per_run == 0 else settings.max_jobs_per_run} "
                f"| score={args.score_limit or settings.max_score_per_country}/país "
                f"| apply={args.apply_limit or settings.max_apply_per_run}/país"
            )

            stats = runner.run(
                url_indices=args.url_indices,
                skip_scrape=args.skip_scrape,
                skip_score=args.skip_score,
                skip_apply=args.skip_apply,
                score_limit=args.score_limit,
                apply_limit=args.apply_limit,
            )
        except (ValueError, RuntimeError) as exc:
            print(f"Pipeline error: {exc}", file=sys.stderr)
            if not args.skip_scrape:
                print(
                    "\nLos trabajos ya scrapeados se guardaron en la base de datos. "
                    "Puedes continuar con:\n"
                    "  python -m src.cli run --skip-scrape",
                    file=sys.stderr,
                )
            return 1

        print(
            f"\nPipeline completed: countries={len(stats.countries or [])} "
            f"queued={stats.total_queued()} errors={stats.errors}"
        )
        return 0 if stats.errors == 0 or stats.total_queued() > 0 else 1

    if args.command == "session":
        database = init_db(settings)
        if args.session_command == "summary":
            runs = database.get_pipeline_runs_today()
            summaries = [record.summary for record in runs]
            countries = aggregate_countries_from_runs(summaries)
            print_today_summary(countries)
            return 0

    if args.command == "score":
        with OllamaClient(settings) as ollama:
            if not ollama.health_check():
                print(
                    f"Ollama is not available or model '{settings.ollama_model}' "
                    "is not installed. Run: ollama serve && ollama pull qwen3:14b",
                    file=sys.stderr,
                )
                return 1

            scorer = JobScorer(settings=settings, ollama_client=ollama)
            stats = scorer.score_pending_jobs(
                limit=args.limit,
                rescore=args.rescore,
                job_id=args.job_id,
            )

        print(
            f"Scoring completed: scored={stats.jobs_scored} "
            f"apply={stats.apply_count} skip={stats.skip_count} "
            f"errors={stats.errors}"
        )
        return 0 if stats.errors == 0 else 1

    if args.command == "apply":
        if settings.auto_submit:
            print("AUTO_SUBMIT must be false in Phase 4.", file=sys.stderr)
            return 1

        with OllamaClient(settings) as ollama:
            if not ollama.health_check():
                print(
                    f"Ollama is not available or model '{settings.ollama_model}' "
                    "is not installed. Required for unknown form questions.",
                    file=sys.stderr,
                )
                return 1

            agent = EasyApplyAgent(settings=settings, ollama_client=ollama)
            stats = agent.apply_pending_jobs(
                limit=args.limit,
                job_id=args.job_id,
            )

        print(
            f"Apply completed: attempted={stats.attempted} "
            f"queued={stats.queued} failed={stats.failed}"
        )
        return 0 if stats.failed == 0 or stats.queued > 0 else 1

    if args.command == "queue":
        database = init_db(settings)
        if args.queue_command == "list":
            items = database.list_queue(status=args.status)
            if not items:
                print("No items in application queue.")
                return 0

            print(f"{'ID':<5} {'JobID':<6} {'Score':<6} {'Status':<18} {'Title':<40} Company")
            print("-" * 100)
            for item in items:
                title = (item.title or "")[:38]
                company = (item.company or "")[:20]
                score = item.match_score if item.match_score is not None else "-"
                print(
                    f"{item.id:<5} {item.job_id:<6} {score!s:<6} {item.status:<18} "
                    f"{title:<40} {company}"
                )
                if item.report_path:
                    print(f"       Report: {item.report_path}")
            return 0

    parser.print_help()
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
