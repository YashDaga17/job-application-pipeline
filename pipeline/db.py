"""SQLite Persistent Memory & Database Module for Job Application Pipeline.

Provides WAL-mode concurrency safety, automatic sync with markdown files & CSVs,
fast indexed queries for dashboard endpoints, and persistent application state.
"""

from __future__ import annotations

import csv
import logging
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

from pipeline.config import load_config
from pipeline.normalize import canonicalize_url

logger = logging.getLogger(__name__)

config = load_config()
DB_PATH = config.job_pipeline_dir / "pipeline.db"
_LAST_SYNC_MTIMES: dict[str, float] = {}


@contextmanager
def get_db_connection() -> Iterator[sqlite3.Connection]:
    """Connect to SQLite database with WAL mode and ensure connection closes."""
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        yield conn
    finally:
        conn.close()


def init_db() -> None:
    """Initialize database tables and indexes."""
    with get_db_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS applications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company TEXT NOT NULL,
                title TEXT NOT NULL,
                url TEXT UNIQUE,
                status TEXT NOT NULL,
                reason TEXT DEFAULT '',
                manual_next_step TEXT DEFAULT '',
                submitted_at TEXT DEFAULT '',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                company TEXT NOT NULL,
                title TEXT NOT NULL,
                location TEXT DEFAULT '',
                platform TEXT DEFAULT '',
                url TEXT UNIQUE,
                apply_mode TEXT DEFAULT '',
                fit_score INTEGER DEFAULT 0,
                ai_score TEXT DEFAULT '-',
                source TEXT NOT NULL,
                status TEXT DEFAULT 'ready',
                priority TEXT DEFAULT 'medium',
                display_order INTEGER DEFAULT 9999,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS removed_items (
                url TEXT PRIMARY KEY,
                removed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            """
        )

        # Migrate existing table if columns missing
        cursor = conn.execute("PRAGMA table_info(jobs)")
        cols = [row[1] for row in cursor.fetchall()]
        if "priority" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN priority TEXT DEFAULT 'medium'")
        if "display_order" not in cols:
            conn.execute("ALTER TABLE jobs ADD COLUMN display_order INTEGER DEFAULT 9999")

        conn.executescript(
            """
            CREATE INDEX IF NOT EXISTS idx_apps_status ON applications(status);
            CREATE INDEX IF NOT EXISTS idx_apps_url ON applications(url);
            CREATE INDEX IF NOT EXISTS idx_jobs_source ON jobs(source);
            CREATE INDEX IF NOT EXISTS idx_jobs_fit_score ON jobs(fit_score);
            CREATE INDEX IF NOT EXISTS idx_jobs_priority ON jobs(priority);
            """
        )
        conn.commit()


def save_application(
    company: str,
    title: str,
    url: str,
    status: str,
    reason: str = "",
    manual_next_step: str = "",
    submitted_at: str = "",
) -> None:
    """Upsert an application result directly into SQLite."""
    init_db()
    canon_url = canonicalize_url(url) or url
    if not canon_url:
        canon_url = f"entry::{company.strip().lower()}::{title.strip().lower()}"
    now = submitted_at or datetime.now().strftime("%Y-%m-%d %H:%M IST")

    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO applications (company, title, url, status, reason, manual_next_step, submitted_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(url) DO UPDATE SET
                company = excluded.company,
                title = excluded.title,
                status = CASE 
                    WHEN applications.status = 'submitted' AND excluded.status != 'submitted' THEN applications.status 
                    ELSE excluded.status 
                END,
                reason = CASE WHEN excluded.reason != '' THEN excluded.reason ELSE applications.reason END,
                manual_next_step = CASE WHEN excluded.manual_next_step != '' THEN excluded.manual_next_step ELSE applications.manual_next_step END,
                submitted_at = CASE WHEN excluded.submitted_at != '' THEN excluded.submitted_at ELSE applications.submitted_at END,
                updated_at = CURRENT_TIMESTAMP
            """,
            (company, title, canon_url, status, reason, manual_next_step, now),
        )
        conn.commit()


def sync_files_to_db(force: bool = False) -> None:
    """Parse tracker, queue, and CSV files into SQLite persistent memory.

    Skips re-parsing when tracked source files have unchanged modification times,
    unless ``force=True`` is passed.
    """
    init_db()

    tracker_path = config.job_materials_dir / "application_tracker.md"
    manual_path = config.job_pipeline_dir / "manual_apply_queue.md"
    queue_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
    deduped_path = config.job_pipeline_dir / "deduped_jobs.csv"
    raw_path = config.job_pipeline_dir / "raw_jobs.csv"

    watched_paths = (tracker_path, manual_path, queue_path, deduped_path, raw_path)
    current_mtimes = {
        str(p): (p.stat().st_mtime if p.is_file() else -1.0)
        for p in watched_paths
    }
    if not force and _LAST_SYNC_MTIMES == current_mtimes:
        return

    with get_db_connection() as conn:
        removed_urls = set(row[0] for row in conn.execute("SELECT url FROM removed_items").fetchall())

    def _is_removed(url_val: str) -> bool:
        if not url_val:
            return False
        c = canonicalize_url(url_val) or url_val
        return url_val in removed_urls or c in removed_urls

    # 1. Parse application_tracker.md via TrackerManager
    from pipeline.tracker import TrackerManager

    tracker_path = config.job_materials_dir / "application_tracker.md"
    if tracker_path.is_file():
        tm = TrackerManager(tracker_path)
        for app in tm.get_parsed_applications():
            u = canonicalize_url(app.get("url", "")) or app.get("url", "")
            if _is_removed(u):
                continue
            save_application(
                company=app.get("company", ""),
                title=app.get("title", ""),
                url=u,
                status=app.get("status", "submitted"),
                reason=app.get("reason", ""),
                manual_next_step=app.get("manual_next_step", ""),
                submitted_at=app.get("submitted_at", ""),
            )

    # 2. Parse manual_apply_queue.md
    manual_path = config.job_pipeline_dir / "manual_apply_queue.md"
    if manual_path.is_file():
        text = manual_path.read_text(errors="ignore")
        for line in text.splitlines():
            stripped = line.strip()
            if not stripped.startswith("|") or stripped.startswith("| Status") or stripped.startswith("|---"):
                continue
            parts = [p.strip() for p in stripped.split("|")]
            if len(parts) >= 9:
                try:
                    u = parts[5]
                    if _is_removed(u):
                        continue
                    save_application(
                        company=parts[2],
                        title=parts[3],
                        url=u,
                        status=parts[1],
                        reason=parts[7],
                        manual_next_step=parts[8],
                    )
                except IndexError:
                    continue

    # 3. Parse ready_to_apply_queue.md into jobs
    queue_urls = set()
    queue_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
    if queue_path.is_file():
        text = queue_path.read_text(errors="ignore")
        with get_db_connection() as conn:
            for line in text.splitlines():
                stripped = line.strip()
                if not stripped.startswith("|") or stripped.startswith("| Rank") or stripped.startswith("| ---"):
                    continue
                parts = [p.strip() for p in stripped.split("|")]
                if len(parts) >= 10:
                    try:
                        u = canonicalize_url(parts[6]) or parts[6]
                        if not u or _is_removed(u):
                            continue
                        queue_urls.add(u)
                        fit_score_val = 0
                        try:
                            fit_score_val = int(parts[8].strip())
                        except ValueError:
                            pass
                        conn.execute(
                            """
                            INSERT INTO jobs (company, title, location, platform, url, apply_mode, fit_score, ai_score, source, status)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'queue', ?)
                            ON CONFLICT(url) DO UPDATE SET
                                source='queue',
                                company=excluded.company, title=excluded.title, location=excluded.location, fit_score=excluded.fit_score
                            """,
                            (parts[2], parts[3], parts[4], parts[5], u, parts[7], fit_score_val, parts[9], parts[10] if len(parts) > 10 else "ready"),
                        )
                    except IndexError:
                        continue
            conn.commit()

    # Update jobs no longer in ready_to_apply_queue.md to source='deduped'
    with get_db_connection() as conn:
        all_queue_in_db = [r["url"] for r in conn.execute("SELECT url FROM jobs WHERE source = 'queue'").fetchall()]
        for u in all_queue_in_db:
            if u not in queue_urls:
                conn.execute("UPDATE jobs SET source = 'deduped' WHERE url = ?", (u,))
        conn.commit()

    # 4. Parse deduped_jobs.csv into jobs
    deduped_path = config.job_pipeline_dir / "deduped_jobs.csv"
    if deduped_path.is_file():
        with get_db_connection() as conn:
            with open(deduped_path, errors="ignore") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    u = canonicalize_url(row.get("url", "")) or row.get("url", "")
                    if not u or _is_removed(u):
                        continue
                    fit_score_val = 0
                    try:
                        fit_score_val = int(row.get("fit_score", 0))
                    except ValueError:
                        pass
                    conn.execute(
                        """
                        INSERT INTO jobs (company, title, location, platform, url, apply_mode, fit_score, ai_score, source, status)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'deduped', 'ready')
                        ON CONFLICT(url) DO UPDATE SET
                            company=excluded.company, title=excluded.title, location=excluded.location, fit_score=excluded.fit_score
                        """,
                        (row.get("company", ""), row.get("title", ""), row.get("location", ""), row.get("platform", ""), u, row.get("apply_mode", ""), fit_score_val, row.get("ai_score", "-")),
                    )
            conn.commit()

    # 5. Parse raw_jobs.csv into jobs
    if raw_path.is_file():
        with get_db_connection() as conn:
            with open(raw_path, errors="ignore") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    u = canonicalize_url(row.get("url", "")) or row.get("url", "")
                    if not u or _is_removed(u):
                        continue
                    conn.execute(
                        """
                        INSERT INTO jobs (company, title, location, platform, url, apply_mode, fit_score, ai_score, source, status)
                        VALUES (?, ?, ?, ?, ?, ?, 0, '-', 'raw', 'raw')
                        ON CONFLICT(url) DO UPDATE SET
                            company=excluded.company, title=excluded.title
                        """,
                        (row.get("company", ""), row.get("title", ""), row.get("location", ""), row.get("platform", ""), u, row.get("apply_mode", "")),
                    )
            conn.commit()

    _LAST_SYNC_MTIMES.clear()
    _LAST_SYNC_MTIMES.update(current_mtimes)


def get_db_stats() -> dict[str, Any]:
    """Get fast pipeline statistics matching TrackerManager and disk files 100%."""
    from pipeline.tracker import TrackerManager

    tracker_path = config.job_materials_dir / "application_tracker.md"
    tracker = TrackerManager(tracker_path)

    queue_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
    queue_count = 0
    if queue_path.is_file():
        for line in queue_path.read_text(errors="ignore").splitlines():
            s = line.strip()
            if s.startswith("|") and not s.startswith("| Rank") and not s.startswith("| ---") and not s.startswith("| Status") and not s.startswith("| #"):
                queue_count += 1

    deduped_path = config.job_pipeline_dir / "deduped_jobs.csv"
    deduped_count = 0
    if deduped_path.is_file():
        with open(deduped_path, errors="ignore") as f:
            deduped_count = max(0, sum(1 for _ in f) - 1)

    raw_path = config.job_pipeline_dir / "raw_jobs.csv"
    raw_count = 0
    if raw_path.is_file():
        with open(raw_path, errors="ignore") as f:
            raw_count = max(0, sum(1 for _ in f) - 1)

    return {
        "submitted_count": tracker.submitted_count,
        "blocked_count": tracker.blocked_count,
        "queue_count": queue_count,
        "deduped_count": deduped_count,
        "raw_count": raw_count,
    }


def get_db_applications(status_filter: str = "all") -> list[dict[str, Any]]:
    """Fetch applications from SQLite with optional status filtering."""
    sync_files_to_db()
    with get_db_connection() as conn:
        if status_filter == "submitted":
            rows = conn.execute("SELECT * FROM applications WHERE status = 'submitted' ORDER BY updated_at DESC").fetchall()
        elif status_filter == "blocked":
            rows = conn.execute("SELECT * FROM applications WHERE status != 'submitted' ORDER BY updated_at DESC").fetchall()
        else:
            rows = conn.execute("SELECT * FROM applications ORDER BY updated_at DESC").fetchall()

        return [dict(row) for row in rows]


def get_db_jobs(source: str = "deduped", search: str = "", min_score: int = 0) -> list[dict[str, Any]]:
    """Fetch job listings from SQLite DB with filtering, sorted by priority and order."""
    sync_files_to_db()
    with get_db_connection() as conn:
        query = "SELECT * FROM jobs WHERE source = ? AND fit_score >= ?"
        params: list[Any] = [source, min_score]

        if search:
            query += " AND (LOWER(company) LIKE ? OR LOWER(title) LIKE ? OR LOWER(location) LIKE ?)"
            s_param = f"%{search.lower()}%"
            params.extend([s_param, s_param, s_param])

        query += """
            ORDER BY
                CASE LOWER(priority)
                    WHEN 'high' THEN 1
                    WHEN 'medium' THEN 2
                    WHEN 'low' THEN 3
                    ELSE 2
                END ASC,
                display_order ASC,
                fit_score DESC
        """
        rows = conn.execute(query, params).fetchall()
        return [dict(row) for row in rows]


def update_job_priority(url: str = "", company: str = "", title: str = "", priority: str = "high") -> bool:
    """Update priority level ('high', 'medium', 'low') for a job listing in SQLite and ready queue."""
    init_db()
    canon_url = canonicalize_url(url) or url if url else ""

    with get_db_connection() as conn:
        if url:
            conn.execute("UPDATE jobs SET priority = ? WHERE url = ? OR url = ?", (priority, url, canon_url))
        if company:
            conn.execute(
                "UPDATE jobs SET priority = ? WHERE LOWER(company) = LOWER(?) AND (LOWER(title) = LOWER(?) OR ? = '')",
                (priority, company, title, title),
            )
        conn.commit()

    _sync_ready_queue_file_order()
    return True


def update_jobs_order(ordered_urls: list[str]) -> bool:
    """Update display order for a list of job URLs."""
    init_db()
    with get_db_connection() as conn:
        for idx, u in enumerate(ordered_urls):
            c_url = canonicalize_url(u) or u
            conn.execute(
                "UPDATE jobs SET display_order = ? WHERE url = ? OR url = ?",
                (idx + 1, u, c_url),
            )
        conn.commit()

    _sync_ready_queue_file_order()
    return True


def _sync_ready_queue_file_order() -> None:
    """Rewrite ready_to_apply_queue.md preserving priority & user re-ordering."""
    queue_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
    if not queue_path.is_file():
        return

    text = queue_path.read_text(errors="ignore")
    lines = text.splitlines()
    header_lines = []
    job_rows = []

    for l in lines:
        stripped = l.strip()
        if stripped.startswith("|") and not stripped.startswith("| Rank") and not stripped.startswith("| ---"):
            parts = [p.strip() for p in stripped.split("|")]
            if len(parts) >= 10:
                job_rows.append(parts)
        else:
            header_lines.append(l)

    if not job_rows:
        return

    with get_db_connection() as conn:
        db_map = {
            r["url"]: (r["priority"] or "medium", r["display_order"] if r["display_order"] is not None else 9999)
            for r in conn.execute("SELECT url, priority, display_order FROM jobs").fetchall()
        }

    p_weight = {"high": 0, "medium": 1, "low": 2}

    def _sort_key(parts):
        u = canonicalize_url(parts[6]) or parts[6]
        prio, order = db_map.get(u, ("medium", 9999))
        return (p_weight.get(str(prio).lower(), 1), order if order is not None else 9999)

    job_rows.sort(key=_sort_key)

    new_lines = list(header_lines)
    for idx, parts in enumerate(job_rows, 1):
        parts[1] = str(idx)
        new_lines.append("| " + " | ".join(parts[1:]) + " |")

    queue_path.write_text("\n".join(new_lines) + "\n")


def remove_item_by_url(url: str = "", company: str = "", title: str = "") -> bool:
    """Remove a job listing or application entry permanently from SQLite and files."""
    init_db()
    canon_url = canonicalize_url(url) or url if url else ""

    with get_db_connection() as conn:
        if url:
            conn.execute("INSERT OR REPLACE INTO removed_items (url) VALUES (?)", (url,))
            if canon_url:
                conn.execute("INSERT OR REPLACE INTO removed_items (url) VALUES (?)", (canon_url,))
            conn.execute("DELETE FROM applications WHERE url = ? OR url = ?", (url, canon_url))
            conn.execute("DELETE FROM jobs WHERE url = ? OR url = ?", (url, canon_url))

        if company:
            conn.execute(
                "DELETE FROM applications WHERE LOWER(company) = LOWER(?) AND (LOWER(title) = LOWER(?) OR ? = '')",
                (company, title, title),
            )
            conn.execute(
                "DELETE FROM jobs WHERE LOWER(company) = LOWER(?) AND (LOWER(title) = LOWER(?) OR ? = '')",
                (company, title, title),
            )
        conn.commit()

    # Clean up ready_to_apply_queue.md
    queue_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
    if queue_path.is_file():
        text = queue_path.read_text(errors="ignore")
        lines = []
        for l in text.splitlines():
            if url and (url in l or (canon_url and canon_url in l)):
                continue
            if company and company.lower() in l.lower() and (not title or title.lower() in l.lower()):
                continue
            lines.append(l)
        queue_path.write_text("\n".join(lines) + "\n")

    # Clean up manual_apply_queue.md
    manual_path = config.job_pipeline_dir / "manual_apply_queue.md"
    if manual_path.is_file():
        text = manual_path.read_text(errors="ignore")
        lines = []
        for l in text.splitlines():
            if url and (url in l or (canon_url and canon_url in l)):
                continue
            if company and company.lower() in l.lower() and (not title or title.lower() in l.lower()):
                continue
            lines.append(l)
        manual_path.write_text("\n".join(lines) + "\n")

    return True


def generate_excel_export_bytes() -> bytes:
    """Generate a multi-sheet Excel workbook containing all application and job data."""
    import io
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    sync_files_to_db()
    wb = openpyxl.Workbook()
    wb.remove(wb.active)  # Remove default sheet

    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    align_center = Alignment(horizontal="center", vertical="center")

    with get_db_connection() as conn:
        # 1. Submitted Applications
        ws_sub = wb.create_sheet(title="Submitted Applications")
        ws_sub.append(["Company", "Role / Title", "Application Link", "Status", "Submitted At"])
        sub_rows = conn.execute(
            "SELECT company, title, url, status, submitted_at FROM applications WHERE status = 'submitted' ORDER BY updated_at DESC"
        ).fetchall()
        for r in sub_rows:
            ws_sub.append([r["company"], r["title"], r["url"], r["status"], r["submitted_at"]])

        # 2. Blocked & Manual Handoff
        ws_block = wb.create_sheet(title="Blocked & Manual Handoff")
        ws_block.append(["Company", "Role / Title", "Application Link", "Status", "Reason Stopped", "Manual Next Step"])
        block_rows = conn.execute(
            "SELECT company, title, url, status, reason, manual_next_step FROM applications WHERE status != 'submitted' ORDER BY updated_at DESC"
        ).fetchall()
        for r in block_rows:
            ws_block.append([r["company"], r["title"], r["url"], r["status"], r["reason"], r["manual_next_step"]])

        # 3. Ready Queue
        ws_queue = wb.create_sheet(title="Ready Queue")
        ws_queue.append(["Company", "Role / Title", "Location", "Platform", "Application Link", "Fit Score", "Status"])
        queue_rows = conn.execute(
            "SELECT company, title, location, platform, url, fit_score, status FROM jobs WHERE source = 'queue' ORDER BY fit_score DESC"
        ).fetchall()
        for r in queue_rows:
            ws_queue.append([r["company"], r["title"], r["location"], r["platform"], r["url"], r["fit_score"], r["status"]])

        # 4. All Jobs Overview
        ws_all = wb.create_sheet(title="All Discovered Jobs")
        ws_all.append(["Company", "Role / Title", "Location", "Platform", "Application Link", "Fit Score", "Source", "Status"])
        all_rows = conn.execute(
            "SELECT company, title, location, platform, url, fit_score, source, status FROM jobs ORDER BY fit_score DESC"
        ).fetchall()
        for r in all_rows:
            ws_all.append([r["company"], r["title"], r["location"], r["platform"], r["url"], r["fit_score"], r["source"], r["status"]])

    # Style sheets and adjust column widths
    for ws in wb.worksheets:
        for cell in ws[1]:
            cell.font = header_font
            cell.fill = header_fill
            cell.alignment = align_center

        for col in ws.columns:
            max_len = max(len(str(cell.value or "")) for cell in col)
            col_letter = get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 65)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
