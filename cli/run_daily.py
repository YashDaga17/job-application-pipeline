"""CLI: Run the full daily low-credit pipeline."""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

import click
from rich.console import Console

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import load_config
from pipeline.models import RunSummary

console = Console()


@click.command()
@click.option("--discover/--no-discover", default=True, help="Run discovery phase.")
@click.option("--normalize/--no-normalize", "do_normalize", default=True, help="Run normalization phase.")
@click.option("--apply/--no-apply", "do_apply", default=False, help="Run application phase (default: off).")
@click.option("--cap", default=None, type=int, help="Override submit cap.")
@click.option("--use-ai/--no-ai", default=False, help="Enable/disable AI scoring (default: disabled).")
def main(
    discover: bool,
    do_normalize: bool,
    do_apply: bool,
    cap: int | None,
    use_ai: bool,
) -> None:
    """Run the full daily low-credit job pipeline.

    Default behavior: discover + normalize + queue (no auto-submit).
    Add --apply to also run browser submissions.
    """
    config = load_config()
    summary = RunSummary(
        run_id=f"daily-{datetime.now().strftime('%Y%m%d-%H%M')}",
        mode="low-credit",
    )

    console.print()
    console.print("[bold cyan]╔══════════════════════════════════════════╗[/bold cyan]")
    console.print("[bold cyan]║    Daily Low-Credit Job Pipeline        ║[/bold cyan]")
    console.print("[bold cyan]╚══════════════════════════════════════════╝[/bold cyan]")
    console.print()
    console.print(f"  Run ID: {summary.run_id}")
    console.print(f"  Mode:   {summary.mode}")
    console.print(f"  Phases: {'discover ' if discover else ''}{'normalize ' if do_normalize else ''}{'apply' if do_apply else ''}")
    console.print(f"  AI:     {'✓ ' + config.ai.scoring_model if use_ai and config.ai.has_gemini else '✗ deterministic'}")
    console.print()

    # Phase 1: Discovery
    if discover:
        console.print("[bold]Phase 1: Discovery[/bold]")
        try:
            from pipeline.discovery import run_discovery, write_raw_jobs_csv

            jobs = run_discovery(config, summary)
            if jobs:
                output = config.job_pipeline_dir / "raw_jobs.csv"
                write_raw_jobs_csv(jobs, output)
                console.print(f"  [green]✓ Discovered {len(jobs)} raw jobs[/green]")
            else:
                console.print("  [yellow]⚠ No jobs discovered (check TAVILY_API_KEY)[/yellow]")
        except Exception as e:
            console.print(f"  [red]✗ Discovery failed: {e}[/red]")
            summary.errors.append(f"Discovery: {e}")
        console.print()

    # Phase 2: Normalization
    if do_normalize:
        console.print("[bold]Phase 2: Normalize, Dedupe & Score[/bold]")
        try:
            from pipeline.ai_clients import ModelRouter
            from pipeline.normalize import run_normalize

            router = None
            if use_ai and config.ai.has_any_ai:
                router = ModelRouter(config.ai)

            raw_path = config.job_pipeline_dir / "raw_jobs.csv"
            if raw_path.is_file():
                result = run_normalize(
                    input_path=raw_path,
                    output_dir=config.job_pipeline_dir,
                    tracker_path=config.job_materials_dir / "application_tracker.md",
                    batch_size=config.pipeline.batch_size,
                    max_jobs=config.pipeline.max_deduped_jobs,
                    ready_limit=config.pipeline.ready_queue_limit,
                    include_linkedin=config.pipeline.include_linkedin,
                    router=router,
                    use_ai_scoring=use_ai,
                )
                summary.after_dedupe = result["after_dedupe"]
                summary.after_tracker_filter = result["final_count"]
                summary.linkedin_excluded = result["linkedin_excluded"]
                console.print(f"  [green]✓ Normalized: {result['final_count']} jobs ready[/green]")
                console.print(f"    Deduped: {result['after_dedupe']} | Tracker removed: {result['tracker_removed']}")
                console.print(f"    Batches: {result['batches']} | Ready queue: {result['ready_queue_size']}")
            else:
                console.print(f"  [yellow]⚠ No raw_jobs.csv found at {raw_path}[/yellow]")
        except Exception as e:
            console.print(f"  [red]✗ Normalization failed: {e}[/red]")
            summary.errors.append(f"Normalize: {e}")
        console.print()

    # Phase 3: Application (only if --apply is passed)
    if do_apply:
        submit_cap = cap or config.pipeline.daily_submit_cap
        console.print(f"[bold]Phase 3: Browser Applications (cap: {submit_cap})[/bold]")
        console.print("  [yellow]⚠ Browser mode — Chrome will open with your Yash Daga profile[/yellow]")

        try:
            import asyncio
            from pipeline.ai_clients import ModelRouter
            from pipeline.browser import run_applications
            from pipeline.form_filler import FormFiller
            from pipeline.models import ProfileDetails
            from pipeline.queue_state import sync_ready_queue_with_tracker

            router = ModelRouter(config.ai) if config.ai.has_any_ai else None
            profile = ProfileDetails()
            filler = FormFiller(
                profile,
                config.job_materials_dir / "job_answer_bank.md",
                router,
            )

            # Load ready queue (with tracker dedup — same as cli/apply.py)
            from cli.apply import _load_ready_queue
            queue_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
            tracker_path = config.job_materials_dir / "application_tracker.md"
            manual_queue_path = config.job_pipeline_dir / "manual_apply_queue.md"

            removed_tracked = sync_ready_queue_with_tracker(queue_path, tracker_path)
            if removed_tracked:
                console.print(f"  Removed {removed_tracked} already-tracked jobs from queue")

            jobs = _load_ready_queue(queue_path)
            from pipeline.discovery import is_valid_individual_job_url
            jobs = [j for j in jobs if is_valid_individual_job_url(j.url)]

            if jobs:
                resume_path = config.job_materials_dir / "Yash_Daga_Resume.pdf"

                # Set up tracker for incremental saving (per-job durability)
                from pipeline.tracker import TrackerManager
                tracker = TrackerManager(tracker_path)

                results = asyncio.run(run_applications(
                    jobs=jobs[:submit_cap],
                    config=config,
                    form_filler=filler,
                    resume_path=resume_path if resume_path.is_file() else None,
                    submit_cap=submit_cap,
                    screenshot_dir=config.results_dir / "screenshots",
                    tracker=tracker,
                    ready_queue_path=queue_path,
                    manual_queue_path=manual_queue_path,
                ))

                summary.submitted = sum(1 for r in results if r.status == "submitted")
                summary.blocked = sum(1 for r in results if r.status in ("blocked", "widget-blocked"))
                summary.skipped = sum(1 for r in results if r.status == "skipped")
                summary.needs_user_input = sum(1 for r in results if r.status == "needs-user-input")

                console.print(f"  [green]✓ Submitted: {summary.submitted}[/green]")
                console.print(f"  [red]✗ Blocked:   {summary.blocked}[/red]")
                console.print(f"  [dim]⊘ Skipped:   {summary.skipped}[/dim]")
            else:
                console.print("  [yellow]No jobs in ready queue[/yellow]")
        except Exception as e:
            console.print(f"  [red]✗ Application phase failed: {e}[/red]")
            summary.errors.append(f"Apply: {e}")
        console.print()
    else:
        console.print("[dim]Phase 3: Skipped (use --apply to enable browser submissions)[/dim]")
        console.print()

    # Final summary
    summary.finished_at = datetime.now()
    console.print(summary.to_report())


if __name__ == "__main__":
    main()
