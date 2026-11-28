"""Durable queue updates for application runs.

The browser runner must update files after every processed job so an interrupted
run still leaves an honest tracker, ready queue, and manual handoff queue.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path

from pipeline.models import ApplicationResult, Job, JobStatus


def _match_text(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()


def _queue_row_matches(line: str, job: Job) -> bool:
    stripped = line.strip()
    if not stripped.startswith("|") or stripped.startswith("| Rank") or stripped.startswith("| ---"):
        return False

    parts = [p.strip() for p in stripped.split("|")]
    if len(parts) < 10:
        return False

    row_company = parts[2]
    row_title = parts[3]
    row_url = parts[6]

    if job.url and row_url.strip() == job.url.strip():
        return True

    return _match_text(job.company) == _match_text(row_company) and _match_text(job.title) == _match_text(row_title)


def _renumber_queue_row(line: str, rank: int) -> str:
    parts = [p.strip() for p in line.strip().split("|")]
    if len(parts) < 10:
        return line
    parts[1] = str(rank)
    return "| " + " | ".join(parts[1:-1]) + " |"


def remove_from_ready_queue(queue_path: Path, job: Job) -> bool:
    """Remove a processed job from the markdown ready queue and renumber it."""
    if not queue_path.exists():
        return False

    removed = False
    rank = 1
    new_lines: list[str] = []

    for line in queue_path.read_text(errors="ignore").splitlines():
        stripped = line.strip()
        is_data_row = (
            stripped.startswith("|")
            and not stripped.startswith("| Rank")
            and not stripped.startswith("| ---")
        )

        if is_data_row and _queue_row_matches(line, job):
            removed = True
            continue

        if is_data_row:
            new_lines.append(_renumber_queue_row(line, rank))
            rank += 1
        else:
            new_lines.append(line)

    if removed:
        queue_path.write_text("\n".join(new_lines).rstrip() + "\n")

    return removed


def sync_ready_queue_with_tracker(queue_path: Path, tracker_path: Path) -> int:
    """Remove queue rows that already appear in application_tracker.md."""
    if not queue_path.exists() or not tracker_path.exists():
        return 0

    from pipeline.normalize import canonicalize_url
    from pipeline.tracker import TrackerManager

    tracker = TrackerManager(tracker_path)
    removed = 0

    for job in _read_ready_queue_jobs(queue_path):
        job.canonical_url = canonicalize_url(job.url)
        if tracker.is_already_applied(job) and remove_from_ready_queue(queue_path, job):
            removed += 1

    return removed


def append_manual_queue(manual_queue_path: Path, result: ApplicationResult) -> bool:
    """Append a job to the manual handoff queue unless it is already present."""
    if result.status == JobStatus.SUBMITTED.value:
        return False

    manual_queue_path.parent.mkdir(parents=True, exist_ok=True)
    if manual_queue_path.exists():
        content = manual_queue_path.read_text(errors="ignore")
    else:
        content = _manual_queue_header()

    if result.job.url and result.job.url in content:
        return False

    now = datetime.now().strftime("%Y-%m-%d %H:%M IST")
    reason = result.error_reason or "Automation did not complete this application."
    next_step = result.manual_next_step or _manual_next_step(result)
    row = (
        f"| {_manual_status(result)} | {_cell(result.job.company)} | {_cell(result.job.title)} | "
        f"{_cell(result.job.location)} | {_cell(result.job.url)} | {_cell(result.job.platform)} | "
        f"{_cell(reason)} | {_cell(next_step)} | {now} |"
    )

    content = content.rstrip() + "\n" + row + "\n"
    manual_queue_path.write_text(content)
    return True


def record_result_state(
    job_pipeline_dir: Path,
    result: ApplicationResult,
    *,
    ready_queue_path: Path | None = None,
    manual_queue_path: Path | None = None,
) -> None:
    """Persist ready/manual queue state for one completed application result."""
    ready_path = ready_queue_path or job_pipeline_dir / "ready_to_apply_queue.md"
    manual_path = manual_queue_path or job_pipeline_dir / "manual_apply_queue.md"
    remove_from_ready_queue(ready_path, result.job)
    if result.status in {
        JobStatus.BLOCKED.value,
        JobStatus.WIDGET_BLOCKED.value,
        JobStatus.NEEDS_USER_INPUT.value,
        JobStatus.MANUAL.value,
    }:
        append_manual_queue(manual_path, result)


def _manual_queue_header() -> str:
    return "\n".join(
        [
            "# Manual Apply Queue",
            "",
            "Use this file when automation cannot complete all viable applications.",
            "",
            "| Status | Company | Role | Location | URL | Source | Reason automation stopped | Manual next step | Last checked |",
            "|---|---|---|---|---|---|---|---|---|",
        ]
    )


def _read_ready_queue_jobs(queue_path: Path) -> list[Job]:
    jobs: list[Job] = []

    for line in queue_path.read_text(errors="ignore").splitlines():
        stripped = line.strip()
        if not stripped.startswith("|") or stripped.startswith("| Rank") or stripped.startswith("| ---"):
            continue

        parts = [p.strip() for p in stripped.split("|")]
        if len(parts) < 10:
            continue

        try:
            jobs.append(
                Job(
                    company=parts[2],
                    title=parts[3],
                    location=parts[4],
                    platform=parts[5],
                    url=parts[6],
                    apply_mode=parts[7],
                    fit_score=int(parts[8]) if parts[8].isdigit() else 50,
                    ai_score=int(parts[9]) if parts[9].isdigit() else None,
                    status=parts[10] if len(parts) > 10 else "ready",
                )
            )
        except (ValueError, IndexError):
            continue

    return jobs


def _manual_status(result: ApplicationResult) -> str:
    reason = result.error_reason.lower()
    if result.status == JobStatus.NEEDS_USER_INPUT.value:
        return "needs-answer"
    if "login" in reason:
        return "needs-login"
    if "captcha" in reason or "bot detection" in reason:
        return "captcha"
    if result.status == JobStatus.WIDGET_BLOCKED.value:
        return "widget-blocked"
    if result.status == JobStatus.MANUAL.value:
        return "credit-time-stop"
    return "ready-manual"


def _manual_next_step(result: ApplicationResult) -> str:
    if result.status == JobStatus.NEEDS_USER_INPUT.value:
        return "Review the question, answer it, then submit manually."
    if result.status == JobStatus.WIDGET_BLOCKED.value:
        return "Open the job link manually, verify the filled fields, then submit."
    if "login" in result.error_reason.lower():
        return "Sign in to the platform, then retry or submit manually."
    if "captcha" in result.error_reason.lower():
        return "Complete the verification manually, then submit."
    return "Open the job link manually and complete the remaining steps."


def _cell(value: object) -> str:
    text = str(value or "").replace("|", "/").replace("\n", " ")
    return re.sub(r"\s+", " ", text).strip()
