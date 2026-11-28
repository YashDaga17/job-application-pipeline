"""Batch lifecycle manager for background job application runs.

Tracks batch execution state in SQLite, preserves references to Chrome tabs
kept open for manual review, and supports marking manual completions or
retrying failed jobs.
"""

from __future__ import annotations

import sqlite3
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any, Iterator

from pipeline.db import DB_PATH as DEFAULT_DB_PATH
from pipeline.models import Job


class BatchStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    PAUSED = "paused"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class JobInBatchStatus(str, Enum):
    QUEUED = "queued"
    APPLYING = "applying"
    SUBMITTED = "submitted"
    NEEDS_MANUAL = "needs-manual"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class BatchJob:
    job_id: str
    url: str
    company: str
    title: str
    status: str = JobInBatchStatus.QUEUED.value
    tab_id: str = ""
    error_reason: str = ""
    screenshot_path: str = ""
    started_at: str = ""
    finished_at: str = ""


@dataclass
class Batch:
    batch_id: str
    user_id: str = "default"
    status: str = BatchStatus.PENDING.value
    chrome_window_id: str = ""
    created_at: str = field(default_factory=lambda: datetime.now().isoformat())
    completed_at: str = ""
    jobs: list[BatchJob] = field(default_factory=list)

    @property
    def open_tab_count(self) -> int:
        return sum(
            1 for j in self.jobs
            if j.status in (JobInBatchStatus.NEEDS_MANUAL.value, JobInBatchStatus.BLOCKED.value)
        )

    @property
    def summary(self) -> dict[str, int]:
        return {
            "total": len(self.jobs),
            "submitted": sum(1 for j in self.jobs if j.status == JobInBatchStatus.SUBMITTED.value),
            "needs_manual": sum(1 for j in self.jobs if j.status == JobInBatchStatus.NEEDS_MANUAL.value),
            "blocked": sum(1 for j in self.jobs if j.status == JobInBatchStatus.BLOCKED.value),
            "failed": sum(1 for j in self.jobs if j.status == JobInBatchStatus.FAILED.value),
            "pending": sum(1 for j in self.jobs if j.status == JobInBatchStatus.QUEUED.value),
            "open_tabs": self.open_tab_count,
        }

    def to_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "user_id": self.user_id,
            "status": self.status,
            "chrome_window_id": self.chrome_window_id,
            "created_at": self.created_at,
            "completed_at": self.completed_at,
            "summary": self.summary,
            "jobs": [
                {
                    "job_id": j.job_id,
                    "url": j.url,
                    "company": j.company,
                    "title": j.title,
                    "status": j.status,
                    "tab_id": j.tab_id,
                    "error_reason": j.error_reason,
                    "screenshot_path": j.screenshot_path,
                    "started_at": j.started_at,
                    "finished_at": j.finished_at,
                }
                for j in self.jobs
            ],
        }


class BatchManager:
    """SQLite-backed batch lifecycle manager."""

    def __init__(self, db_path: Path | None = None, user_id: str = "default") -> None:
        self.db_path = Path(db_path) if db_path else DEFAULT_DB_PATH
        self.user_id = user_id
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_tables()

    @contextmanager
    def _conn(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            yield conn
        finally:
            conn.close()

    def _init_tables(self) -> None:
        with self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS batches (
                    batch_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL DEFAULT 'default',
                    status TEXT NOT NULL DEFAULT 'pending',
                    chrome_window_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    completed_at TEXT DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS batch_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    url TEXT NOT NULL,
                    company TEXT NOT NULL,
                    title TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    tab_id TEXT DEFAULT '',
                    error_reason TEXT DEFAULT '',
                    screenshot_path TEXT DEFAULT '',
                    started_at TEXT DEFAULT '',
                    finished_at TEXT DEFAULT '',
                    UNIQUE(batch_id, job_id)
                );

                CREATE INDEX IF NOT EXISTS idx_batch_jobs_batch ON batch_jobs(batch_id);
                CREATE INDEX IF NOT EXISTS idx_batch_jobs_status ON batch_jobs(status);
                """
            )
            conn.commit()

    def create_batch(self, jobs: list[Job], batch_id: str | None = None) -> Batch:
        """Create and persist a new application batch."""
        bid = batch_id or f"batch-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
        now = datetime.now().isoformat()
        batch_jobs = [
            BatchJob(
                job_id=uuid.uuid4().hex[:10],
                url=j.url,
                company=j.company,
                title=j.title,
            )
            for j in jobs
        ]
        batch = Batch(
            batch_id=bid,
            user_id=self.user_id,
            status=BatchStatus.PENDING.value,
            created_at=now,
            jobs=batch_jobs,
        )

        with self._conn() as conn:
            conn.execute(
                "INSERT INTO batches (batch_id, user_id, status, created_at) VALUES (?, ?, ?, ?)",
                (batch.batch_id, batch.user_id, batch.status, batch.created_at),
            )
            for bj in batch.jobs:
                conn.execute(
                    """
                    INSERT INTO batch_jobs (batch_id, job_id, url, company, title, status)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (batch.batch_id, bj.job_id, bj.url, bj.company, bj.title, bj.status),
                )
            conn.commit()

        return batch

    def set_batch_status(self, batch_id: str, status: str, chrome_window_id: str = "") -> None:
        completed_at = (
            datetime.now().isoformat()
            if status in (BatchStatus.COMPLETED.value, BatchStatus.PARTIAL.value, BatchStatus.FAILED.value)
            else ""
        )
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE batches
                SET status = ?,
                    chrome_window_id = CASE WHEN ? != '' THEN ? ELSE chrome_window_id END,
                    completed_at = CASE WHEN ? != '' THEN ? ELSE completed_at END
                WHERE batch_id = ?
                """,
                (status, chrome_window_id, chrome_window_id, completed_at, completed_at, batch_id),
            )
            conn.commit()

    def record_job_result(
        self,
        batch_id: str,
        url: str,
        status: str,
        *,
        tab_id: str = "",
        error_reason: str = "",
        screenshot_path: str = "",
    ) -> None:
        """Update a job's status within a batch and recompute batch status if finished."""
        now = datetime.now().isoformat()
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE batch_jobs
                SET status = ?,
                    tab_id = CASE WHEN ? != '' THEN ? ELSE tab_id END,
                    error_reason = ?,
                    screenshot_path = ?,
                    finished_at = ?
                WHERE batch_id = ? AND url = ?
                """,
                (status, tab_id, tab_id, error_reason, screenshot_path, now, batch_id, url),
            )
            conn.commit()

    def finalize_batch(self, batch_id: str) -> Batch | None:
        """Compute final batch status (completed vs partial) from job outcomes."""
        batch = self.get_batch(batch_id)
        if not batch:
            return None
        if batch.open_tab_count > 0:
            final_status = BatchStatus.PARTIAL.value
        elif any(j.status == JobInBatchStatus.FAILED.value for j in batch.jobs):
            final_status = BatchStatus.PARTIAL.value
        else:
            final_status = BatchStatus.COMPLETED.value
        self.set_batch_status(batch_id, final_status)
        return self.get_batch(batch_id)

    def get_batch(self, batch_id: str) -> Batch | None:
        with self._conn() as conn:
            row = conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
            if not row:
                return None
            job_rows = conn.execute(
                "SELECT * FROM batch_jobs WHERE batch_id = ? ORDER BY id ASC", (batch_id,)
            ).fetchall()

        return Batch(
            batch_id=row["batch_id"],
            user_id=row["user_id"],
            status=row["status"],
            chrome_window_id=row["chrome_window_id"],
            created_at=row["created_at"],
            completed_at=row["completed_at"],
            jobs=[
                BatchJob(
                    job_id=jr["job_id"],
                    url=jr["url"],
                    company=jr["company"],
                    title=jr["title"],
                    status=jr["status"],
                    tab_id=jr["tab_id"],
                    error_reason=jr["error_reason"],
                    screenshot_path=jr["screenshot_path"],
                    started_at=jr["started_at"],
                    finished_at=jr["finished_at"],
                )
                for jr in job_rows
            ],
        )

    def list_batches(self, limit: int = 20) -> list[dict[str, Any]]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT batch_id FROM batches WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
                (self.user_id, limit),
            ).fetchall()
        batches = [self.get_batch(r["batch_id"]) for r in rows]
        return [b.to_dict() for b in batches if b is not None]

    def get_open_tabs(self, batch_id: str) -> list[BatchJob]:
        batch = self.get_batch(batch_id)
        if not batch:
            return []
        return [
            j for j in batch.jobs
            if j.status in (JobInBatchStatus.NEEDS_MANUAL.value, JobInBatchStatus.BLOCKED.value)
        ]

    def mark_manually_applied(self, batch_id: str, url: str) -> bool:
        """Mark a kept-open tab as manually submitted by the user."""
        now = datetime.now().isoformat()
        with self._conn() as conn:
            cur = conn.execute(
                """
                UPDATE batch_jobs
                SET status = ?, finished_at = ?, error_reason = ''
                WHERE batch_id = ? AND url = ?
                """,
                (JobInBatchStatus.SUBMITTED.value, now, batch_id, url),
            )
            conn.commit()
            updated = cur.rowcount > 0
        if updated:
            self.finalize_batch(batch_id)
        return updated

    def get_retryable_jobs(self, batch_id: str) -> list[BatchJob]:
        batch = self.get_batch(batch_id)
        if not batch:
            return []
        return [
            j for j in batch.jobs
            if j.status in (JobInBatchStatus.FAILED.value, JobInBatchStatus.BLOCKED.value)
        ]
