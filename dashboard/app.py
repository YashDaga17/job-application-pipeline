"""FastAPI dashboard for the Job Application Pipeline.

Serves a rich web UI to:
- View application results (submitted, blocked, skipped)
- Browse past job listings with filtering
- Upload Excel/CSV files to import new jobs
- Trigger normalize/score pipeline runs
"""

from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, HTTPException, Query, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pipeline.config import load_config
from pipeline.db import (
    generate_excel_export_bytes,
    get_db_applications,
    get_db_jobs,
    get_db_stats,
    remove_item_by_url,
    save_application,
    sync_files_to_db,
    update_job_priority,
    update_jobs_order,
)
from pipeline.models import Job
from pipeline.queue_state import remove_from_ready_queue, sync_ready_queue_with_tracker

logger = logging.getLogger(__name__)

config = load_config()

app = FastAPI(
    title="Job Application Pipeline",
    description="AI-powered job discovery, scoring, and browser automation dashboard",
    version="1.0.0",
)

ALLOWED_ORIGINS = [
    "http://127.0.0.1:5173",
    "http://localhost:5173",
    "http://127.0.0.1:8000",
    "http://localhost:8000",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=True,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


@app.middleware("http")
async def add_security_headers(request, call_next):
    response = await call_next(request)
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    return response


# Concurrency lock to prevent multiple simultaneous background jobs
_PIPELINE_LOCK = asyncio.Lock()
MAX_UPLOAD_SIZE = 15 * 1024 * 1024  # 15 MB
MAX_UPLOAD_ROWS = 5000

# Static files
DASHBOARD_DIR = Path(__file__).resolve().parent
STATIC_DIR = DASHBOARD_DIR / "static"
STATIC_DIR.mkdir(exist_ok=True)

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# Helper functions

def _parse_tracker() -> dict[str, list[dict]]:
    """Parse application_tracker.md into structured data."""
    tracker_path = config.job_materials_dir / "application_tracker.md"
    if not tracker_path.is_file():
        return {"submitted": [], "blocked": [], "notes": []}

    from pipeline.tracker import TrackerManager
    tm = TrackerManager(tracker_path)
    all_apps = tm.get_parsed_applications()

    submitted = [a for a in all_apps if a.get("status") == "submitted"]
    blocked = [a for a in all_apps if a.get("status") != "submitted"]

    text = tracker_path.read_text(errors="ignore")
    notes = []
    in_notes = False
    for line in text.splitlines():
        if "## Current Batch Notes" in line:
            in_notes = True
        elif line.startswith("## "):
            in_notes = False
        elif in_notes and line.strip().startswith("- "):
            notes.append(line.strip("- ").strip())

    return {"submitted": submitted, "blocked": blocked, "notes": notes}


def _read_csv_jobs(path: Path) -> list[dict]:
    """Read jobs from a CSV file."""
    if not path.is_file():
        return []
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def _read_queue_jobs(path: Path) -> list[dict]:
    """Parse markdown table in ready_to_apply_queue.md."""
    if not path.is_file():
        return []
    jobs = []
    text = path.read_text(errors="ignore")
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or stripped.startswith("| Rank") or stripped.startswith("| ---"):
            continue
        parts = [p.strip() for p in stripped.split("|")]
        if len(parts) >= 10:
            try:
                jobs.append({
                    "rank": parts[1],
                    "company": parts[2],
                    "title": parts[3],
                    "location": parts[4],
                    "platform": parts[5],
                    "url": parts[6],
                    "apply_mode": parts[7],
                    "fit_score": parts[8],
                    "ai_score": parts[9] if len(parts) > 9 else "-",
                    "status": parts[10] if len(parts) > 10 else "ready",
                })
            except IndexError:
                continue
    return jobs


def _score_as_int(job: dict) -> int:
    """Read either fit_score or score as an integer for filtering."""
    raw = job.get("fit_score") or job.get("score") or 0
    try:
        return int(str(raw).strip())
    except (TypeError, ValueError):
        return 0


def _match_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _queue_row_matches(line: str, company: str, title: str, url: str) -> bool:
    stripped = line.strip()
    if not stripped.startswith("|") or stripped.startswith("| Rank") or stripped.startswith("| ---"):
        return False

    parts = [p.strip() for p in stripped.split("|")]
    if len(parts) < 10:
        return False

    row_company = parts[2]
    row_title = parts[3]
    row_url = parts[6]

    if url and row_url.strip() == url.strip():
        return True

    return _match_text(company) == _match_text(row_company) and _match_text(title) == _match_text(row_title)


def _renumber_queue_row(line: str, rank: int) -> str:
    parts = [p.strip() for p in line.strip().split("|")]
    if len(parts) < 10:
        return line
    parts[1] = str(rank)
    return "| " + " | ".join(parts[1:-1]) + " |"


def _remove_from_ready_queue(queue_path: Path, company: str, title: str, url: str) -> bool:
    """Remove a matching markdown-table row from ready_to_apply_queue.md."""
    return remove_from_ready_queue(
        queue_path,
        Job(company=company, title=title, url=url, status="queued"),
    )


def _sync_ready_queue() -> int:
    """Drop already tracked applications from the ready queue."""
    return sync_ready_queue_with_tracker(
        config.job_pipeline_dir / "ready_to_apply_queue.md",
        config.job_materials_dir / "application_tracker.md",
    )


def _submitted_count_from_tracker_text(content: str) -> int:
    in_submitted = False
    count = 0
    for line in content.splitlines():
        stripped = line.strip()
        if "## Submitted" in stripped:
            in_submitted = True
            continue
        if stripped.startswith("##") and in_submitted:
            break
        if in_submitted and re.match(r"^\d+\.\s+", stripped):
            count += 1
    return count


def _append_manual_submission(tracker_path: Path, company: str, title: str, url: str) -> None:
    """Append a manual submission entry without waiting for the browser runner."""
    if tracker_path.exists():
        content = tracker_path.read_text(errors="ignore")
    else:
        content = "# Application Tracker\n\n## Submitted\n\n## Blocked / Skipped\n"

    next_rank = _submitted_count_from_tracker_text(content) + 1
    now = datetime.now().strftime("%Y-%m-%d %H:%M IST")
    entry = (
        f"\n{next_rank}. {company} - {title} (Manually Applied)\n"
        f"   - Link: {url}\n"
        f"   - Status: submitted\n"
        f"   - Submitted: {now}\n"
    )

    if "## Submitted" in content:
        insert_at = content.find("## Blocked")
        if insert_at == -1:
            insert_at = content.find("## Skipped")
        if insert_at != -1:
            content = content[:insert_at].rstrip() + "\n" + entry + "\n" + content[insert_at:].lstrip()
        else:
            content = content.rstrip() + "\n" + entry
    else:
        content = content.rstrip() + "\n\n## Submitted\n" + entry

    tracker_path.write_text(content.rstrip() + "\n")
    save_application(company, title, url, "submitted", submitted_at=now)


class ManualApplyRequest(BaseModel):
    company: str = Field(..., max_length=200)
    title: str = Field(..., max_length=200)
    url: str = Field(..., max_length=2048)


class RemoveJobRequest(BaseModel):
    url: str = Field(default="", max_length=2048)
    company: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=200)


class UpdatePriorityRequest(BaseModel):
    url: str = Field(default="", max_length=2048)
    company: str = Field(default="", max_length=200)
    title: str = Field(default="", max_length=200)
    priority: str = Field(default="high", pattern="^(high|medium|low)$")


class ReorderJobsRequest(BaseModel):
    urls: list[str] = Field(..., max_length=1000)


class DiscoverRequest(BaseModel):
    min_exp: int = Field(default=1, ge=0, le=10)
    max_exp: int = Field(default=3, ge=0, le=20)
    target: int = Field(default=200, ge=1, le=500)


# API endpoints

@app.get("/", response_class=HTMLResponse)
async def serve_dashboard():
    """Serve the main dashboard HTML."""
    html_path = DASHBOARD_DIR / "index.html"
    if not html_path.is_file():
        return HTMLResponse("<h1>Dashboard not found. Run setup.</h1>", status_code=500)
    return HTMLResponse(html_path.read_text())


@app.get("/api/stats")
async def get_stats():
    """Get pipeline statistics from persistent SQLite DB."""
    db_stats = get_db_stats()
    queue_sync_removed = _sync_ready_queue()

    return {
        "submitted_count": db_stats["submitted_count"],
        "blocked_count": db_stats["blocked_count"],
        "queue_count": db_stats["queue_count"],
        "queue_sync_removed": queue_sync_removed,
        "deduped_count": db_stats["deduped_count"],
        "raw_count": db_stats["raw_count"],
        "ai_configured": config.ai.has_any_ai,
        "gemini_model": config.ai.scoring_model if config.ai.has_gemini else None,
        "openai_configured": config.ai.has_openai,
        "drafting_model": config.ai.drafting_model if config.ai.has_openai else None,
        "tavily_configured": config.ai.has_tavily,
        "browser_configured": config.browser.is_configured,
    }


@app.get("/api/applications")
async def get_applications(status: str = Query(default="all", pattern="^(all|submitted|blocked)$")):
    """Get application results from persistent SQLite DB with optional status filter."""
    apps = get_db_applications(status_filter=status)
    return {"applications": apps, "total": len(apps)}


@app.get("/api/jobs")
async def get_jobs(
    source: str = Query(default="deduped", pattern="^(raw|deduped|queue)$"),
    search: str = Query(default=""),
    min_score: int = Query(default=0, ge=0, le=100),
):
    """Get job listings with filtering from SQLite DB."""
    jobs = get_db_jobs(source=source, search=search, min_score=min_score)
    return {"jobs": jobs, "total": len(jobs), "source": source}


@app.get("/api/export")
async def export_to_excel():
    """Export all applications and job listings to a multi-sheet Excel file."""
    excel_bytes = generate_excel_export_bytes()
    filename = f"job_pipeline_export_{datetime.now().strftime('%Y%m%d_%H%M')}.xlsx"
    return Response(
        content=excel_bytes,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Content-Length": str(len(excel_bytes)),
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        },
    )


@app.post("/api/jobs/remove")
async def remove_job(req: RemoveJobRequest):
    """Remove a job listing or application entry from SQLite and queue files."""
    if not req.url and not req.company:
        raise HTTPException(400, "URL or Company parameter is required")
    remove_item_by_url(url=req.url, company=req.company, title=req.title)
    return {"status": "success", "url": req.url, "company": req.company}


@app.post("/api/jobs/priority")
async def set_job_priority(req: UpdatePriorityRequest):
    """Set job priority level (high, medium, low)."""
    if not req.url and not req.company:
        raise HTTPException(400, "URL or Company parameter is required")
    update_job_priority(url=req.url, company=req.company, title=req.title, priority=req.priority)
    return {"status": "success", "priority": req.priority}


@app.post("/api/jobs/reorder")
async def reorder_jobs(req: ReorderJobsRequest):
    """Update job drag-and-drop display order."""
    if not req.urls:
        raise HTTPException(400, "URLs list is required")
    update_jobs_order(req.urls)
    return {"status": "success", "count": len(req.urls)}


@app.get("/api/notes")
async def get_notes():
    """Get batch notes from tracker."""
    tracker = _parse_tracker()
    return {"notes": tracker["notes"]}


@app.post("/api/upload")
async def upload_jobs(file: UploadFile = File(...)):
    """Upload Excel or CSV file with job listings to import with size and security checks."""
    if not file.filename:
        raise HTTPException(400, "No file provided")

    safe_filename = Path(file.filename).name.strip()
    ext = Path(safe_filename).suffix.lower()
    if ext not in (".csv", ".xlsx", ".xls"):
        raise HTTPException(400, f"Unsupported file type: {ext}. Use .csv, .xlsx, or .xls")

    content = await file.read()
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, f"File size exceeds maximum allowed limit of {MAX_UPLOAD_SIZE // (1024 * 1024)} MB")

    rows: list[dict[str, str]] = []

    try:
        if ext == ".csv":
            text = content.decode("utf-8", errors="ignore")
            reader = csv.DictReader(io.StringIO(text))
            for idx, r in enumerate(reader):
                if idx >= MAX_UPLOAD_ROWS:
                    break
                rows.append(r)

        elif ext in (".xlsx", ".xls"):
            import openpyxl

            wb = openpyxl.load_workbook(io.BytesIO(content), data_only=True, read_only=True)
            ws = wb.active
            if ws is None:
                raise HTTPException(400, "Excel file has no active sheet")

            # Extract header and rows with maximum rows guard
            first_row = next(ws.iter_rows(values_only=False), None)
            if not first_row:
                raise HTTPException(400, "Excel sheet is empty")

            first_row_is_data = any(c.hyperlink for c in first_row) or any(str(c.value or "").strip().startswith("http") for c in first_row)

            headers = []
            if not first_row_is_data:
                for cell in first_row:
                    h = str(cell.value or "").strip().lower().replace(" ", "_")
                    if h in ("apply", "job_link", "link", "href"): h = "url"
                    elif h in ("role", "job_title"): h = "title"
                    elif h in ("employer", "organization"): h = "company"
                    elif h in ("country", "city", "place"): h = "location"
                    elif h in ("source", "job_board"): h = "platform"
                    headers.append(h)
                min_row = 2
            else:
                for i in range(len(first_row)):
                    headers.append(f"col_{i}")
                min_row = 1

            for row_idx, row in enumerate(ws.iter_rows(min_row=min_row), 1):
                if row_idx > MAX_UPLOAD_ROWS:
                    break
                entry = {}
                url_found = False
                for i, cell in enumerate(row):
                    h = headers[i] if i < len(headers) else f"col_{i}"
                    val = str(cell.value or "").strip()

                    # Check for hidden hyperlink
                    if cell.hyperlink and cell.hyperlink.target:
                        val = str(cell.hyperlink.target).strip()
                        if not url_found:
                            entry["url"] = val
                            url_found = True

                    # Check for plain text URL
                    elif val.startswith("http") and not url_found:
                        entry["url"] = val
                        url_found = True

                    # Auto-detect scores (High/Medium/Low)
                    val_lower = val.lower()
                    if val_lower in ("high", "medium", "low"):
                        h = "fit_score"
                        if val_lower == "high": val = "100"
                        elif val_lower == "medium": val = "75"
                        else: val = "50"

                    entry[h] = val

                if entry.get("url"):
                    rows.append(entry)
            wb.close()

    except Exception as e:
        raise HTTPException(400, f"Failed to parse file: {str(e)}")

    if not rows:
        raise HTTPException(400, "No valid job rows found. Ensure file has 'url' column or cells with clickable links.")

    # Normalize URL column aliases for CSVs
    if ext == ".csv":
        for row in rows:
            for alias in ("link", "href", "apply"):
                if alias in row and "url" not in row:
                    row["url"] = row.pop(alias)

            if "url" not in row:
                for k, v in row.items():
                    if str(v).strip().startswith("http"):
                        row["url"] = str(v).strip()
                        break

    # Security check: Validate that URLs are valid http/https schemes and not local or dangerous protocols
    valid_rows = []
    for r in rows:
        url_val = r.get("url", "").strip()
        if (url_val.startswith("http://") or url_val.startswith("https://")) and not any(
            bad in url_val.lower() for bad in ("javascript:", "data:", "file:", "about:", "blob:", "127.0.0.1", "localhost", "169.254.169.254")
        ):
            valid_rows.append(r)

    if not valid_rows:
        raise HTTPException(400, "No rows with valid external web URLs found. Each row must have a valid http/https URL.")

    # Write to raw_jobs.csv (append mode)
    output_path = config.job_pipeline_dir / "raw_jobs.csv"
    fieldnames = [
        "source", "company", "title", "location", "url", "platform",
        "role_family", "seniority", "remote_type", "fit_score", "status", "notes",
    ]

    file_exists = output_path.is_file() and output_path.stat().st_size > 0

    with output_path.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()
        for row in valid_rows:
            writer.writerow({
                "source": row.get("source", f"upload:{safe_filename}"),
                "company": row.get("company", "")[:200],
                "title": row.get("title", "")[:200],
                "location": row.get("location", "")[:150],
                "url": row.get("url", "")[:2048],
                "platform": row.get("platform", "")[:50],
                "role_family": row.get("role_family", "")[:50],
                "seniority": row.get("seniority", "")[:50],
                "remote_type": row.get("remote_type", "")[:50],
                "fit_score": row.get("fit_score", "50"),
                "status": "raw",
                "notes": row.get("notes", "")[:500],
            })

    return {
        "message": f"Imported {len(valid_rows)} jobs from {safe_filename}",
        "imported": len(valid_rows),
        "skipped": len(rows) - len(valid_rows),
        "output": str(output_path),
    }


@app.post("/api/discover")
async def trigger_discovery(req: DiscoverRequest):
    """Trigger job discovery filtered by experience range with concurrency protection."""
    if not config.ai.has_tavily:
        raise HTTPException(400, "TAVILY_API_KEY is not configured in .env")

    if _PIPELINE_LOCK.locked():
        raise HTTPException(409, "A pipeline discovery or normalization task is already in progress. Please wait.")

    async with _PIPELINE_LOCK:
        from pipeline.discovery import run_discovery, write_raw_jobs_csv
        from pipeline.normalize import run_normalize

        def _discover_task():
            jobs = run_discovery(config, min_exp=req.min_exp, max_exp=req.max_exp)
            output_path = config.job_pipeline_dir / "raw_jobs.csv"
            written = write_raw_jobs_csv(jobs, output_path)

            run_normalize(
                input_path=output_path,
                output_dir=config.job_pipeline_dir,
                tracker_path=config.job_materials_dir / "application_tracker.md",
                india_only=True,
            )
            return written

        loop = asyncio.get_running_loop()
        written_count = await loop.run_in_executor(None, _discover_task)

        return {
            "status": "success",
            "message": f"Discovered and normalized fresh jobs matching {req.min_exp}-{req.max_exp} YOE!",
            "count": written_count,
            "min_exp": req.min_exp,
            "max_exp": req.max_exp,
        }


@app.post("/api/normalize")
async def run_normalize_api():
    """Run the normalization pipeline on raw jobs with concurrency protection."""
    if _PIPELINE_LOCK.locked():
        raise HTTPException(409, "A pipeline discovery or normalization task is already in progress. Please wait.")

    async with _PIPELINE_LOCK:
        try:
            from pipeline.ai_clients import ModelRouter
            from pipeline.normalize import run_normalize

            raw_path = config.job_pipeline_dir / "raw_jobs.csv"
            if not raw_path.is_file():
                raise HTTPException(400, "No raw_jobs.csv found. Upload jobs first.")

            router = None
            if config.ai.has_any_ai:
                router = ModelRouter(config.ai)

            def _normalize_task():
                return run_normalize(
                    input_path=raw_path,
                    output_dir=config.job_pipeline_dir,
                    tracker_path=config.job_materials_dir / "application_tracker.md",
                    batch_size=config.pipeline.batch_size,
                    max_jobs=config.pipeline.max_deduped_jobs,
                    ready_limit=config.pipeline.ready_queue_limit,
                    include_linkedin=config.pipeline.include_linkedin,
                    router=router,
                    use_ai_scoring=config.ai.has_any_ai,
                )

            loop = asyncio.get_running_loop()
            result = await loop.run_in_executor(None, _normalize_task)

            return {
                "message": "Normalization complete",
                "result": result,
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.exception("Normalization failed in dashboard API")
            raise HTTPException(500, "Normalization pipeline encountered an error. Check server logs.")


@app.get("/api/config")
async def get_config():
    """Get current pipeline configuration (no secrets)."""
    return {
        "ai": {
            "gemini": config.ai.has_gemini,
            "openai": config.ai.has_openai,
            "anthropic": config.ai.has_anthropic,
            "tavily": config.ai.has_tavily,
            "scoring_model": config.ai.scoring_model,
            "drafting_model": config.ai.drafting_model,
        },
        "browser": {
            "configured": config.browser.is_configured,
            "profile_dir": config.browser.chrome_profile_dir or "(auto-detect Yash Daga)",
        },
        "account": {
            "allow_account_creation": config.account.allow_account_creation,
            "auto_generate_password": config.account.auto_generate_password,
            "keyring_service": config.account.keyring_service,
        },
        "pipeline": {
            "daily_submit_cap": config.pipeline.daily_submit_cap,
            "quick_apply_cap": config.pipeline.quick_apply_cap,
            "discovery_target": config.pipeline.discovery_target,
            "freshness_days": config.pipeline.freshness_days,
            "include_linkedin": config.pipeline.include_linkedin,
        },
    }


class LearnAnswerRequest(BaseModel):
    question: str = Field(..., min_length=2, max_length=500)
    answer: str = Field(..., min_length=1, max_length=2000)
    field_key: str = Field(default="", max_length=100)


@app.post("/api/learn")
async def api_learn_answer(req: LearnAnswerRequest):
    """Save a new question & answer into persistent answer memory."""
    from pipeline.answer_learner import learn_answer
    try:
        result = learn_answer(question=req.question, answer=req.answer, field_key=req.field_key, source="dashboard")
        return result
    except Exception as e:
        raise HTTPException(400, str(e))


class DeleteAnswerRequest(BaseModel):
    question: str = Field(..., min_length=1, max_length=500)


@app.get("/api/learned-answers")
async def api_get_learned_answers():
    """Get all memorized answers from SQLite database."""
    from pipeline.answer_learner import get_learned_answers
    return {"answers": get_learned_answers()}


@app.post("/api/learned-answers/delete")
async def api_delete_learned_answer(req: DeleteAnswerRequest):
    """Delete a learned question and answer from memory."""
    from pipeline.answer_learner import delete_learned_answer
    try:
        success = delete_learned_answer(req.question)
        return {"success": success, "question": req.question}
    except Exception as e:
        raise HTTPException(400, str(e))


@app.post("/api/manual-apply")
async def manual_apply(req: ManualApplyRequest):
    """Mark a blocked or queued job as manually applied."""
    tracker_path = config.job_materials_dir / "application_tracker.md"
    queue_path = config.job_pipeline_dir / "ready_to_apply_queue.md"

    removed_from_queue = _remove_from_ready_queue(queue_path, req.company, req.title, req.url)
    _append_manual_submission(tracker_path, req.company, req.title, req.url)

    return {"success": True, "removed_from_queue": removed_from_queue}


# --- Multi-user Profile, Resume Parsing, Matching & Batch Lifecycle ---


class ProfileUpdateRequest(BaseModel):
    user_id: str = Field(default="default", max_length=100)
    full_name: str = Field(default="", max_length=200)
    email: str = Field(default="", max_length=200)
    phone: str = Field(default="", max_length=50)
    location: str = Field(default="", max_length=200)
    current_company: str = Field(default="", max_length=200)
    current_role: str = Field(default="", max_length=200)
    total_experience_years: float = Field(default=0.0, ge=0.0, le=60.0)
    notice_period_days: int = Field(default=0, ge=0, le=365)
    expected_ctc: str = Field(default="", max_length=100)
    university: str = Field(default="", max_length=200)
    degree: str = Field(default="", max_length=200)
    linkedin: str = Field(default="", max_length=500)
    github: str = Field(default="", max_length=500)
    portfolio: str = Field(default="", max_length=500)
    primary_skills: list[str] = Field(default_factory=list, max_length=100)
    target_roles: list[str] = Field(default_factory=list, max_length=50)


class MatchJobRequest(BaseModel):
    user_id: str = Field(default="default", max_length=100)
    jd_text: str = Field(..., min_length=10, max_length=20000)


class BatchManualCompleteRequest(BaseModel):
    url: str = Field(..., max_length=2048)


@app.get("/api/profile")
async def get_profile(user_id: str = Query(default="default", max_length=100)):
    """Get the active user profile (or fallback to ProfileDetails)."""
    from pipeline.models import ProfileDetails
    from pipeline.user_profile import UserProfile, UserStore

    store = UserStore(config.job_pipeline_dir)
    profile = store.load_profile(user_id)
    if profile is None:
        legacy = ProfileDetails()
        profile = UserProfile(
            user_id=user_id,
            full_name=legacy.full_name,
            email=legacy.email,
            phone=legacy.phone,
            location=legacy.location,
            current_company=legacy.current_company,
            current_role=legacy.current_role,
            linkedin=legacy.linkedin,
            github=legacy.github,
            portfolio=legacy.portfolio,
            primary_skills=legacy.primary_skills,
        )
    data = profile.model_dump()
    data.pop("resume_embedding", None)
    return {"profile": data}


@app.post("/api/profile")
async def update_profile(req: ProfileUpdateRequest):
    """Save or update a user's profile."""
    from pipeline.user_profile import UserProfile, UserStore

    store = UserStore(config.job_pipeline_dir)
    existing = store.load_profile(req.user_id)
    if existing:
        updated = existing.model_copy(update=req.model_dump(exclude={"user_id"}))
    else:
        updated = UserProfile(**req.model_dump())
    store.save_profile(updated)
    data = updated.model_dump()
    data.pop("resume_embedding", None)
    return {"status": "saved", "profile": data}


@app.post("/api/resume/upload")
async def upload_resume(
    file: UploadFile = File(...),
    user_id: str = Query(default="default", max_length=100),
):
    """Upload a PDF resume, parse it into UserProfile, and store it per-user."""
    from pipeline.resume_parser import ResumeParser
    from pipeline.user_profile import UserStore

    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(400, "Only PDF resumes are supported.")

    content = await file.read()
    if len(content) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, f"Resume exceeds max size of {MAX_UPLOAD_SIZE // (1024 * 1024)} MB.")
    if not content.startswith(b"%PDF-"):
        raise HTTPException(400, "Invalid PDF file header.")

    store = UserStore(config.job_pipeline_dir)
    resumes_dir = store.get_resumes_dir(user_id)
    safe_name = Path(file.filename).name.strip()
    dest_path = resumes_dir / safe_name
    dest_path.write_bytes(content)

    gemini = None
    if config.ai.has_gemini:
        from pipeline.ai_clients import GeminiClient
        gemini = GeminiClient(config.ai.gemini_api_key, config.ai.scoring_model)

    parser = ResumeParser(gemini_client=gemini)
    loop = asyncio.get_running_loop()
    profile = await loop.run_in_executor(None, lambda: parser.parse_to_profile(dest_path, user_id=user_id))
    store.save_profile(profile)

    data = profile.model_dump()
    data.pop("resume_embedding", None)
    return {"status": "parsed", "profile": data}


@app.post("/api/match")
async def match_resume_to_jd(req: MatchJobRequest):
    """Score and explain how well the user's resume matches a job description."""
    from pipeline.matcher import ResumeJobMatcher
    from pipeline.models import ProfileDetails
    from pipeline.user_profile import UserProfile, UserStore

    store = UserStore(config.job_pipeline_dir)
    profile = store.load_profile(req.user_id)
    if profile is None:
        legacy = ProfileDetails()
        profile = UserProfile(
            user_id=req.user_id,
            full_name=legacy.full_name,
            current_company=legacy.current_company,
            current_role=legacy.current_role,
            location=legacy.location,
            primary_skills=legacy.primary_skills,
        )
    resume_text = profile.resume_text or profile.to_summary_text()
    skills = profile.primary_skills
    embedding = profile.resume_embedding

    gemini = None
    if config.ai.has_gemini:
        from pipeline.ai_clients import GeminiClient
        gemini = GeminiClient(config.ai.gemini_api_key, config.ai.scoring_model)

    matcher = ResumeJobMatcher(gemini_client=gemini)
    loop = asyncio.get_running_loop()
    result = await loop.run_in_executor(
        None,
        lambda: matcher.explain_match(
            resume_text=resume_text,
            jd_text=req.jd_text,
            candidate_skills=skills,
            resume_embedding=embedding or None,
        ),
    )
    return result


@app.get("/api/batches")
async def list_batches(user_id: str = Query(default="default", max_length=100)):
    """List application batches and open-tab counts."""
    from pipeline.batch_manager import BatchManager

    bm = BatchManager(user_id=user_id)
    return {"batches": bm.list_batches()}


@app.get("/api/batches/{batch_id}")
async def get_batch_detail(batch_id: str, user_id: str = Query(default="default", max_length=100)):
    """Get detailed status and kept-open tabs for a specific batch."""
    from pipeline.batch_manager import BatchManager

    bm = BatchManager(user_id=user_id)
    batch = bm.get_batch(batch_id)
    if not batch:
        raise HTTPException(404, f"Batch '{batch_id}' not found.")
    return batch.to_dict()


@app.post("/api/batches/{batch_id}/manual-complete")
async def mark_batch_job_complete(
    batch_id: str,
    req: BatchManualCompleteRequest,
    user_id: str = Query(default="default", max_length=100),
):
    """Mark a kept-open tab in a batch as manually submitted."""
    from pipeline.batch_manager import BatchManager

    bm = BatchManager(user_id=user_id)
    ok = bm.mark_manually_applied(batch_id, req.url)
    if not ok:
        raise HTTPException(404, "Batch or job URL not found.")
    return {"status": "updated", "batch": bm.get_batch(batch_id).to_dict()}


# Launch helper

def start_dashboard(host: str = "127.0.0.1", port: int = 5173):
    """Start the dashboard server."""
    import uvicorn
    print(f"\nDashboard: http://{host}:{port}\n")
    uvicorn.run(app, host=host, port=port, log_level="info")


if __name__ == "__main__":
    start_dashboard()
