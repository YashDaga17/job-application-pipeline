"""CLI: Discover jobs from multiple sources."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from rich.console import Console

# Ensure project root is importable
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import load_config
from pipeline.discovery import run_discovery, write_raw_jobs_csv

console = Console()


@click.command()
@click.option("--target", default=None, type=int, help="Override discovery target count.")
@click.option("--min-exp", default=1, type=int, help="Minimum years of experience required (default: 1).")
@click.option("--max-exp", default=1, type=int, help="Maximum years of experience required (default: 1).")
@click.option("--max-queries", default=None, type=int, help="Max Tavily search queries to run.")
@click.option("--output", default=None, type=click.Path(), help="Output CSV path (default: job_pipeline/raw_jobs.csv).")
@click.option("--dry-run", is_flag=True, help="Show what would be discovered without writing.")
def main(
    target: int | None,
    min_exp: int,
    max_exp: int,
    max_queries: int | None,
    output: str | None,
    dry_run: bool,
) -> None:
    """Discover fresh job listings from Tavily and other sources."""
    config = load_config()

    if target:
        config.pipeline = config.pipeline.__class__(
            **{**config.pipeline.__dict__, "discovery_target": target}
        )

    console.print("\n[bold cyan]🔍 Job Discovery[/bold cyan]")
    console.print(f"  Target:     {config.pipeline.discovery_target} jobs")
    console.print(f"  Experience: {min_exp}-{max_exp} YOE (Years of Experience)")
    console.print(f"  Tavily:     {'✓' if config.ai.has_tavily else '✗ not configured'}")
    console.print()

    if not config.ai.has_tavily:
        console.print("[yellow]⚠ TAVILY_API_KEY not set. Add it to .env for automated discovery.[/yellow]")
        console.print("  You can still manually add jobs to job_pipeline/raw_jobs.csv")
        return

    jobs = run_discovery(config, min_exp=min_exp, max_exp=max_exp)

    if dry_run:
        console.print(f"\n[dim]Dry run: would write {len(jobs)} jobs[/dim]")
        for j in jobs[:10]:
            console.print(f"  • {j.title} at {j.company} ({j.location})")
        if len(jobs) > 10:
            console.print(f"  ... and {len(jobs) - 10} more")
        return

    output_path = Path(output) if output else config.job_pipeline_dir / "raw_jobs.csv"
    written = write_raw_jobs_csv(jobs, output_path)

    console.print(f"\n[green]✓ Discovered {written} jobs → {output_path}[/green]")
    console.print("  Next: run [bold]python -m cli.normalize[/bold] to dedupe and score")


if __name__ == "__main__":
    main()
