"""SQLite database layer for job storage and scrape run tracking."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from src.config import Settings, get_settings
from src.models import (
    ApplicationQueueItem,
    JobRecord,
    PipelineRunRecord,
    PipelineRunStats,
    ScrapeRun,
    ScrapeRunStats,
    utc_now_iso,
)


class DatabaseError(Exception):
    """Raised when a database operation fails."""


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    linkedin_job_id TEXT UNIQUE,
    title           TEXT NOT NULL,
    company         TEXT,
    location        TEXT,
    description     TEXT,
    easy_apply      INTEGER NOT NULL,
    job_url         TEXT NOT NULL UNIQUE,
    source_label    TEXT,
    is_external     INTEGER DEFAULT 0,
    match_score     INTEGER,
    recommendation  TEXT,
    status          TEXT DEFAULT 'scraped',
    scraped_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_label    TEXT,
    jobs_url        TEXT NOT NULL,
    jobs_found      INTEGER DEFAULT 0,
    jobs_stored     INTEGER DEFAULT 0,
    jobs_skipped    INTEGER DEFAULT 0,
    started_at      TEXT NOT NULL,
    completed_at    TEXT,
    status          TEXT NOT NULL,
    error_message   TEXT
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source_label);

CREATE TABLE IF NOT EXISTS application_queue (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id          INTEGER NOT NULL UNIQUE REFERENCES jobs(id),
    status          TEXT NOT NULL DEFAULT 'ready_for_review',
    report_path     TEXT,
    screenshot_path TEXT,
    filled_summary  TEXT,
    error_message   TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_queue_status ON application_queue(status);

CREATE TABLE IF NOT EXISTS pipeline_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at      TEXT NOT NULL,
    completed_at    TEXT,
    status          TEXT NOT NULL,
    summary_json    TEXT,
    error_message   TEXT
);

CREATE INDEX IF NOT EXISTS idx_pipeline_runs_started ON pipeline_runs(started_at);
"""


class Database:
    """Thin repository over SQLite for jobs and scrape runs."""

    def __init__(self, database_path: Path) -> None:
        self.database_path = database_path

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> Database:
        settings = settings or get_settings()
        return cls(settings.database_path)

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        except sqlite3.Error as exc:
            connection.rollback()
            raise DatabaseError(str(exc)) from exc
        finally:
            connection.close()

    def init_db(self) -> None:
        try:
            with self.connect() as connection:
                connection.executescript(SCHEMA_SQL)
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to initialize database: {exc}") from exc

    def upsert_job(self, job: JobRecord) -> int:
        now = utc_now_iso()
        scraped_at = job.scraped_at or now
        updated_at = job.updated_at or now

        sql = """
            INSERT INTO jobs (
                linkedin_job_id, title, company, location, description,
                easy_apply, job_url, source_label, is_external,
                match_score, recommendation, status, scraped_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_url) DO UPDATE SET
                linkedin_job_id = excluded.linkedin_job_id,
                title = excluded.title,
                company = excluded.company,
                location = excluded.location,
                description = excluded.description,
                easy_apply = excluded.easy_apply,
                source_label = excluded.source_label,
                is_external = excluded.is_external,
                status = CASE
                    WHEN jobs.match_score IS NOT NULL THEN jobs.status
                    ELSE excluded.status
                END,
                match_score = COALESCE(jobs.match_score, excluded.match_score),
                recommendation = COALESCE(jobs.recommendation, excluded.recommendation),
                updated_at = excluded.updated_at
        """
        params = (
            job.linkedin_job_id,
            job.title,
            job.company,
            job.location,
            job.description,
            int(job.easy_apply),
            job.job_url,
            job.source_label,
            int(job.is_external),
            job.match_score,
            job.recommendation,
            job.status,
            scraped_at,
            updated_at,
        )

        try:
            with self.connect() as connection:
                cursor = connection.execute(sql, params)
                if cursor.lastrowid:
                    return int(cursor.lastrowid)
                row = connection.execute(
                    "SELECT id FROM jobs WHERE job_url = ?",
                    (job.job_url,),
                ).fetchone()
                if row is None:
                    raise DatabaseError("Job upsert succeeded but row not found.")
                return int(row["id"])
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to upsert job: {exc}") from exc

    def get_job_by_url(self, url: str) -> JobRecord | None:
        try:
            with self.connect() as connection:
                row = connection.execute(
                    "SELECT * FROM jobs WHERE job_url = ?",
                    (url,),
                ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to fetch job: {exc}") from exc

        if row is None:
            return None
        return _row_to_job(row)

    def get_job_by_id(self, job_id: int) -> JobRecord | None:
        try:
            with self.connect() as connection:
                row = connection.execute(
                    "SELECT * FROM jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to fetch job: {exc}") from exc

        if row is None:
            return None
        return _row_to_job(row)

    def get_jobs_pending_score(
        self,
        *,
        limit: int | None = None,
        rescore: bool = False,
        source_label: str | None = None,
    ) -> list[JobRecord]:
        sql = """
            SELECT * FROM jobs
            WHERE easy_apply = 1
              AND is_external = 0
              AND description IS NOT NULL
              AND TRIM(description) != ''
              AND title != 'Unknown title'
        """
        params: list[object] = []
        if not rescore:
            sql += " AND match_score IS NULL AND status = 'scraped'"
        if source_label is not None:
            sql += " AND source_label = ?"
            params.append(source_label)
        sql += " ORDER BY scraped_at DESC"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        try:
            with self.connect() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to fetch pending score jobs: {exc}") from exc

        return [_row_to_job(row) for row in rows]

    def update_job_score(
        self,
        job_id: int | None,
        score: int,
        recommendation: str,
    ) -> None:
        if job_id is None:
            raise DatabaseError("Cannot update score without job id")
        sql = """
            UPDATE jobs
            SET match_score = ?,
                recommendation = ?,
                status = 'scored',
                updated_at = ?
            WHERE id = ?
        """
        try:
            with self.connect() as connection:
                connection.execute(
                    sql,
                    (score, recommendation, utc_now_iso(), job_id),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to update job score: {exc}") from exc

    def get_jobs_ready_to_apply(
        self,
        *,
        threshold: int,
        limit: int | None = None,
        job_id: int | None = None,
        source_label: str | None = None,
    ) -> list[JobRecord]:
        sql = """
            SELECT * FROM jobs
            WHERE easy_apply = 1
              AND is_external = 0
              AND recommendation = 'apply'
              AND match_score >= ?
              AND status NOT IN ('applied', 'queued')
              AND id NOT IN (
                  SELECT job_id FROM application_queue
                  WHERE status IN ('ready_for_review', 'submitted')
              )
        """
        params: list[object] = [threshold]
        if job_id is not None:
            sql += " AND id = ?"
            params.append(job_id)
        if source_label is not None:
            sql += " AND source_label = ?"
            params.append(source_label)
        sql += " ORDER BY match_score DESC, scraped_at DESC"
        if limit is not None:
            sql += f" LIMIT {int(limit)}"

        try:
            with self.connect() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to fetch jobs ready to apply: {exc}") from exc

        return [_row_to_job(row) for row in rows]

    def enqueue_application(
        self,
        job_id: int,
        *,
        status: str,
        report_path: str | None = None,
        screenshot_path: str | None = None,
        filled_summary: str | None = None,
        error_message: str | None = None,
    ) -> int:
        now = utc_now_iso()
        sql = """
            INSERT INTO application_queue (
                job_id, status, report_path, screenshot_path,
                filled_summary, error_message, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                status = excluded.status,
                report_path = excluded.report_path,
                screenshot_path = excluded.screenshot_path,
                filled_summary = excluded.filled_summary,
                error_message = excluded.error_message,
                updated_at = excluded.updated_at
        """
        try:
            with self.connect() as connection:
                cursor = connection.execute(
                    sql,
                    (
                        job_id,
                        status,
                        report_path,
                        screenshot_path,
                        filled_summary,
                        error_message,
                        now,
                        now,
                    ),
                )
                if cursor.lastrowid:
                    return int(cursor.lastrowid)
                row = connection.execute(
                    "SELECT id FROM application_queue WHERE job_id = ?",
                    (job_id,),
                ).fetchone()
                if row is None:
                    raise DatabaseError("Queue upsert succeeded but row not found.")
                return int(row["id"])
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to enqueue application: {exc}") from exc

    def list_queue(self, status: str | None = None) -> list[ApplicationQueueItem]:
        sql = """
            SELECT q.*, j.title, j.company, j.job_url, j.match_score
            FROM application_queue q
            JOIN jobs j ON j.id = q.job_id
        """
        params: list[object] = []
        if status is not None:
            sql += " WHERE q.status = ?"
            params.append(status)
        sql += " ORDER BY q.created_at DESC"

        try:
            with self.connect() as connection:
                rows = connection.execute(sql, params).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to list application queue: {exc}") from exc

        return [_row_to_queue_item(row) for row in rows]

    def update_job_status(self, job_id: int, status: str) -> None:
        sql = "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?"
        try:
            with self.connect() as connection:
                connection.execute(sql, (status, utc_now_iso(), job_id))
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to update job status: {exc}") from exc

    def start_scrape_run(self, source_label: str | None, jobs_url: str) -> int:
        sql = """
            INSERT INTO scrape_runs (
                source_label, jobs_url, started_at, status
            ) VALUES (?, ?, ?, 'running')
        """
        try:
            with self.connect() as connection:
                cursor = connection.execute(
                    sql,
                    (source_label, jobs_url, utc_now_iso()),
                )
                return int(cursor.lastrowid)
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to start scrape run: {exc}") from exc

    def finish_scrape_run(
        self,
        run_id: int,
        stats: ScrapeRunStats,
        *,
        error: str | None = None,
    ) -> None:
        status = "failed" if error else "completed"
        sql = """
            UPDATE scrape_runs
            SET jobs_found = ?,
                jobs_stored = ?,
                jobs_skipped = ?,
                completed_at = ?,
                status = ?,
                error_message = ?
            WHERE id = ?
        """
        try:
            with self.connect() as connection:
                connection.execute(
                    sql,
                    (
                        stats.jobs_found,
                        stats.jobs_stored,
                        stats.jobs_skipped,
                        utc_now_iso(),
                        status,
                        error,
                        run_id,
                    ),
                )
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to finish scrape run: {exc}") from exc

    def save_pipeline_run(
        self,
        stats: PipelineRunStats,
        *,
        error_message: str | None = None,
    ) -> int:
        sql = """
            INSERT INTO pipeline_runs (
                started_at, completed_at, status, summary_json, error_message
            ) VALUES (?, ?, ?, ?, ?)
        """
        try:
            with self.connect() as connection:
                cursor = connection.execute(
                    sql,
                    (
                        stats.started_at,
                        stats.completed_at,
                        stats.status,
                        json.dumps(stats.to_dict()),
                        error_message,
                    ),
                )
                return int(cursor.lastrowid)
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to save pipeline run: {exc}") from exc

    def get_pipeline_runs_today(self) -> list[PipelineRunRecord]:
        from datetime import date

        today = date.today().isoformat()
        sql = """
            SELECT * FROM pipeline_runs
            WHERE started_at LIKE ?
            ORDER BY started_at DESC
        """
        try:
            with self.connect() as connection:
                rows = connection.execute(sql, (f"{today}%",)).fetchall()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Failed to fetch pipeline runs: {exc}") from exc

        records: list[PipelineRunRecord] = []
        for row in rows:
            summary_raw = row["summary_json"]
            summary = (
                PipelineRunStats.from_dict(json.loads(summary_raw))
                if summary_raw
                else PipelineRunStats(started_at=row["started_at"])
            )
            records.append(
                PipelineRunRecord(
                    id=int(row["id"]),
                    started_at=row["started_at"],
                    completed_at=row["completed_at"],
                    status=row["status"],
                    summary=summary,
                    error_message=row["error_message"],
                )
            )
        return records


def _row_to_job(row: sqlite3.Row) -> JobRecord:
    return JobRecord(
        id=int(row["id"]),
        linkedin_job_id=row["linkedin_job_id"],
        title=row["title"],
        company=row["company"],
        location=row["location"],
        description=row["description"],
        easy_apply=bool(row["easy_apply"]),
        job_url=row["job_url"],
        source_label=row["source_label"],
        is_external=bool(row["is_external"]),
        match_score=row["match_score"],
        recommendation=row["recommendation"],
        status=row["status"],
        scraped_at=row["scraped_at"],
        updated_at=row["updated_at"],
    )


def _row_to_queue_item(row: sqlite3.Row) -> ApplicationQueueItem:
    return ApplicationQueueItem(
        id=int(row["id"]),
        job_id=int(row["job_id"]),
        status=row["status"],
        report_path=row["report_path"],
        screenshot_path=row["screenshot_path"],
        filled_summary=row["filled_summary"],
        error_message=row["error_message"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        title=row["title"],
        company=row["company"],
        job_url=row["job_url"],
        match_score=row["match_score"],
    )


def init_db(settings: Settings | None = None) -> Database:
    database = Database.from_settings(settings)
    database.init_db()
    return database
