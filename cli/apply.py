"""CLI: Apply to jobs via browser automation."""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import click
from rich.console import Console

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.ai_clients import ModelRouter
from pipeline.browser import BrowserAutomation, run_applications
from pipeline.config import load_config
from pipeline.form_filler import FormFiller
from pipeline.models import Job, ProfileDetails
from pipeline.normalize import read_input_file, normalize_row
from pipeline.queue_state import sync_ready_queue_with_tracker

console = Console()


def _load_ready_queue(queue_path: Path) -> list[Job]:
    """Parse ready_to_apply_queue.md into Job objects."""
    if not queue_path.is_file():
        return []

    jobs = []
    text = queue_path.read_text(errors="ignore")

    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|") or line.startswith("| Rank") or line.startswith("| ---"):
            continue

        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 9:
            continue

        try:
            # Format: | Rank | Company | Role | Location | Platform | URL | Apply Mode | Score | ...
            job = Job(
                company=parts[2],
                title=parts[3],
                location=parts[4],
                platform=parts[5],
                url=parts[6],
                apply_mode=parts[7],
                fit_score=int(parts[8]) if parts[8].strip().isdigit() else 50,
                status="queued",
            )
            jobs.append(job)
        except (ValueError, IndexError):
            continue

    return jobs


@click.command()
@click.option("--queue", default=None, type=click.Path(), help="Ready queue file path.")
@click.option("--cap", default=None, type=int, help="Max applications to submit.")
@click.option("--keep-tabs", default=None, type=int, help="Max failed/blocked application tabs to keep open for manual review (default: 15).")
@click.option("--no-pause", is_flag=True, help="Do not pause for ENTER prompt when tabs are kept open.")
@click.option("--headless", is_flag=True, help="Run browser in background headless mode (no window popup).")
@click.option("--chrome-profile", default="Yash Daga", help="Chrome profile name to use.")
@click.option("--verify-browser-only", is_flag=True, help="Only verify browser launch, don't apply.")
@click.option("--screenshot-dir", default=None, type=click.Path(), help="Directory for failure screenshots.")
def main(
    queue: str | None,
    cap: int | None,
    keep_tabs: int | None,
    no_pause: bool,
    headless: bool,
    chrome_profile: str,
    verify_browser_only: bool,
    screenshot_dir: str | None,
) -> None:
    """Apply to jobs from the ready queue using browser automation."""
    config = load_config()
    if headless:
        from dataclasses import replace
        config = replace(config, browser=replace(config.browser, headless=True))

    submit_cap = cap or config.pipeline.daily_submit_cap
    keep_tabs_limit = keep_tabs if keep_tabs is not None else config.pipeline.keep_tabs_limit
    queue_path = Path(queue) if queue else config.job_pipeline_dir / "ready_to_apply_queue.md"
    ss_dir = Path(screenshot_dir) if screenshot_dir else config.results_dir / "screenshots"
    resume_path = config.job_materials_dir / "Yash_Daga_Resume.pdf"

    console.print("\n[bold cyan]Job Application Runner[/bold cyan]")
    console.print(f"  Queue:          {queue_path}")
    console.print(f"  Submit cap:     {submit_cap}")
    console.print(f"  Keep-tabs cap:  {keep_tabs_limit} max tabs kept open on failure")
    console.print(f"  Chrome profile: {chrome_profile}")
    console.print(f"  Headless:       {'yes (background)' if config.browser.headless else 'no (headed)'}")
    console.print(f"  Resume:         {resume_path if resume_path.is_file() else 'not found'}")
    console.print(f"  AI available:   {'yes' if config.ai.has_any_ai else 'no'}")
    console.print(f"  Drafting model: {config.ai.drafting_model if config.ai.has_openai else 'not configured'}")
    console.print()

    if verify_browser_only:
        console.print("[dim]Browser verification mode - no applications will be submitted[/dim]")
        automation = BrowserAutomation(
            config,
            FormFiller(ProfileDetails()),
        )
        success = asyncio.run(automation.verify_browser())
        if success:
            console.print("[green]Browser launched successfully with Chrome profile[/green]")
        else:
            console.print("[red]Browser launch failed. Check Chrome profile settings.[/red]")
        return

    # Load jobs from ready queue
    removed_tracked = sync_ready_queue_with_tracker(
        queue_path,
        config.job_materials_dir / "application_tracker.md",
    )
    if removed_tracked:
        console.print(f"  Removed already tracked jobs from queue: {removed_tracked}")

    jobs = _load_ready_queue(queue_path)
    if not jobs:
        console.print(f"[yellow]No jobs found in {queue_path}[/yellow]")
        console.print("  Run [bold]python -m cli.normalize[/bold] first to create the ready queue")
        return

    # Pre-flight filter: reject directory, search, LinkedIn URLs, senior roles, and non-target roles
    from pipeline.discovery import is_valid_individual_job_url, _is_matching_role, _is_matching_experience
    valid_jobs = [
        j for j in jobs
        if is_valid_individual_job_url(j.url)
        and _is_matching_role(f"{j.title} {j.company}", j.notes or "")
        and _is_matching_experience(f"{j.title} {j.company}", j.notes or "", url=j.url)
    ]
    skipped_count = len(jobs) - len(valid_jobs)
    if skipped_count > 0:
        console.print(f"[yellow]Pre-flight skipped {skipped_count} invalid URLs, senior roles, or non-target jobs from queue.[/yellow]")
        jobs = valid_jobs

    if not jobs:
        console.print(f"[yellow]No valid 1 YOE target job postings found in {queue_path}[/yellow]")
        console.print("  Run [bold]python -m cli.discover[/bold] and [bold]python -m cli.normalize[/bold] to populate the queue.")
        return

    console.print(f"  Valid jobs in queue: {len(jobs)}")
    console.print(f"  Will process:        {min(len(jobs), submit_cap)}")
    console.print()

    # Print job queue preview
    process_count = min(len(jobs), submit_cap)
    console.print("[bold]Jobs to process:[/bold]")
    console.print(f"  {'#':<4} {'Company':<25} {'Role':<35} {'Score':<6} {'Platform':<12}")
    console.print(f"  {'─' * 84}")
    for idx, j in enumerate(jobs[:process_count], 1):
        console.print(
            f"  {idx:<4} {j.company[:24]:<25} {j.title[:34]:<35} {j.display_score:<6} {j.platform:<12}"
        )
    console.print()

    # Set up form filler
    router = ModelRouter(config.ai) if config.ai.has_any_ai else None
    profile = ProfileDetails()
    answer_bank_path = config.job_materials_dir / "job_answer_bank.md"
    filler = FormFiller(profile, answer_bank_path, router)

    # Set up tracker for incremental saving
    from pipeline.tracker import TrackerManager
    tracker = TrackerManager(config.job_materials_dir / "application_tracker.md")

    try:
        results = asyncio.run(run_applications(
            jobs=jobs[:submit_cap],
            config=config,
            form_filler=filler,
            resume_path=resume_path if resume_path.is_file() else None,
            submit_cap=submit_cap,
            screenshot_dir=ss_dir,
            tracker=tracker,
            ready_queue_path=queue_path,
            manual_queue_path=config.job_pipeline_dir / "manual_apply_queue.md",
            keep_tabs=keep_tabs_limit,
            no_pause=no_pause,
        ))
    except KeyboardInterrupt:
        console.print("\n[yellow]Application run interrupted. Completed jobs were already saved to the tracker and queues.[/yellow]")
        return

    # Display results
    results = results or []
    submitted = sum(1 for r in results if r.status == "submitted")
    blocked = sum(1 for r in results if r.status in ("blocked", "widget-blocked"))
    skipped = sum(1 for r in results if r.status == "skipped")
    needs_input = sum(1 for r in results if r.status == "needs-user-input")

    console.print()
    console.print(f"[green]Submitted:     {submitted}[/green]")
    console.print(f"[red]Blocked:       {blocked}[/red]")
    console.print(f"[dim]Skipped:       {skipped}[/dim]")
    console.print(f"[yellow]? Needs input:   {needs_input}[/yellow]")



    console.print("\n  Done! Check:")
    console.print("  - application_tracker.md for submitted applications")
    console.print("  - manual_apply_queue.md for jobs needing manual follow-up")
    console.print("  - legal_questions.md for unanswered questions")


if __name__ == "__main__":
    main()
