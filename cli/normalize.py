"""CLI: Normalize, dedupe, score, and queue jobs."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.ai_clients import ModelRouter
from pipeline.config import load_config
from pipeline.normalize import run_normalize

console = Console()


@click.command()
@click.option("--input", "input_path", default=None, type=click.Path(exists=True), help="Input CSV/JSON file.")
@click.option("--output-dir", default=None, type=click.Path(), help="Output directory.")
@click.option("--tracker", default=None, type=click.Path(), help="Application tracker path.")
@click.option("--batch-size", default=5, type=int, help="Jobs per batch (default: 5).")
@click.option("--max-jobs", default=None, type=int, help="Max jobs to keep after dedupe.")
@click.option("--ready-limit", default=None, type=int, help="Max jobs in ready queue.")
@click.option("--use-ai-scoring/--no-ai-scoring", default=False, help="Enable/disable AI-powered scoring (default: disabled).")
@click.option("--india-only/--all-locations", default=True, help="Filter jobs to India / India Remote locations only (default: True).")
@click.option("--include-linkedin", is_flag=True, help="Include LinkedIn jobs.")
@click.option("--dry-run", is_flag=True, help="Show results without writing files.")
def main(
    input_path: str | None,
    output_dir: str | None,
    tracker: str | None,
    batch_size: int,
    max_jobs: int | None,
    ready_limit: int | None,
    use_ai_scoring: bool,
    india_only: bool,
    include_linkedin: bool,
    dry_run: bool,
) -> None:
    """Normalize, dedupe, score, and queue raw jobs for applications."""
    config = load_config()

    inp = Path(input_path) if input_path else config.job_pipeline_dir / "raw_jobs.csv"
    out = Path(output_dir) if output_dir else config.job_pipeline_dir
    trk = Path(tracker) if tracker else config.job_materials_dir / "application_tracker.md"
    max_j = max_jobs or config.pipeline.max_deduped_jobs
    ready_l = ready_limit or config.pipeline.ready_queue_limit

    console.print("\n[bold cyan]⚙ Job Normalization Pipeline[/bold cyan]")
    console.print(f"  Input:      {inp}")
    console.print(f"  Output:     {out}")
    console.print(f"  Tracker:    {trk}")
    console.print(f"  Batch size: {batch_size}")
    console.print(f"  Max jobs:   {max_j}")
    console.print(f"  Location:   {'🇮🇳 India / India-Remote only' if india_only else '🌍 All locations'}")
    console.print(f"  AI scoring: {'✓ ' + config.ai.scoring_model if use_ai_scoring and config.ai.has_gemini else '✗ deterministic only'}")
    console.print()

    if not inp.is_file():
        console.print(f"[red]✗ Input file not found: {inp}[/red]")
        console.print("  Run [bold]python -m cli.discover[/bold] first to populate raw_jobs.csv")
        raise SystemExit(1)

    # Set up AI router if scoring is enabled
    router = None
    if use_ai_scoring and config.ai.has_any_ai:
        router = ModelRouter(config.ai)
        console.print(f"[green]  AI router: Gemini={'✓' if router.gemini else '✗'} OpenAI={'✓' if router.openai else '✗'}[/green]")

    if dry_run:
        console.print("[dim]  Dry run mode — no files will be written[/dim]")

    summary = run_normalize(
        input_path=inp,
        output_dir=out,
        tracker_path=trk,
        batch_size=batch_size,
        max_jobs=max_j,
        ready_limit=ready_l,
        include_linkedin=include_linkedin,
        india_only=india_only,
        router=router,
        use_ai_scoring=use_ai_scoring,
    )

    # Display results
    table = Table(title="Normalization Results", show_header=True)
    table.add_column("Metric", style="cyan")
    table.add_column("Count", justify="right", style="green")

    table.add_row("Raw input jobs", str(summary["total_raw"]))
    table.add_row("LinkedIn excluded", str(summary["linkedin_excluded"]))
    table.add_row("Non-India excluded", str(summary.get("india_excluded", 0)))
    table.add_row("After dedupe", str(summary["after_dedupe"]))
    table.add_row("Tracker removed", str(summary["tracker_removed"]))
    table.add_row("Final count", str(summary["final_count"]))
    table.add_row("Batches created", str(summary["batches"]))
    table.add_row("Ready queue size", str(summary["ready_queue_size"]))

    console.print()
    console.print(table)
    console.print()
    console.print("[green]✓ Normalization complete[/green]")
    console.print("  Next: run [bold]python -m cli.apply[/bold] to submit applications")


if __name__ == "__main__":
    main()
