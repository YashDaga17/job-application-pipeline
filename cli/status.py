"""CLI: Show pipeline status and statistics."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from rich.console import Console
from rich.table import Table

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import load_config
from pipeline.tracker import TrackerManager

console = Console()


def _count_queue_lines(path: Path) -> int:
    """Count data rows in a markdown queue file."""
    if not path.is_file():
        return 0
    count = 0
    for line in path.read_text(errors="ignore").splitlines():
        line = line.strip()
        if line.startswith("|") and not line.startswith("| Rank") and not line.startswith("| ---") and not line.startswith("| Status") and not line.startswith("| #"):
            count += 1
    return count


@click.command()
@click.option("--full", is_flag=True, help="Show full config details.")
@click.option("--check", "run_check", is_flag=True, help="Run complete system and platform readiness check.")
def main(full: bool, run_check: bool) -> None:
    """Show current pipeline status and statistics."""
    if run_check:
        from cli.check import main as check_main
        from click.testing import CliRunner
        sys.argv = ["check"]
        check_main()
        return

    config = load_config()

    console.print()
    console.print("[bold cyan]📊 Pipeline Status[/bold cyan]")
    console.print()

    # Config summary
    if full:
        console.print(config.summary())
        console.print()

    # Tracker stats
    tracker_path = config.job_materials_dir / "application_tracker.md"
    tracker = TrackerManager(tracker_path)
    stats = tracker.get_stats()

    table = Table(title="Application Tracker", show_header=True)
    table.add_column("Metric", style="cyan")
    table.add_column("Count", justify="right", style="bold")

    table.add_row("Total tracked URLs", str(stats["total_tracked"]))
    table.add_row("Submitted", f"[green]{stats['submitted']}[/green]")
    table.add_row("Blocked/Skipped", f"[red]{stats['blocked']}[/red]")

    console.print(table)
    console.print()

    # Queue stats
    queue_table = Table(title="Queue Files", show_header=True)
    queue_table.add_column("File", style="cyan")
    queue_table.add_column("Jobs", justify="right")
    queue_table.add_column("Status", style="dim")

    files = [
        ("raw_jobs.csv", config.job_pipeline_dir / "raw_jobs.csv"),
        ("deduped_jobs.csv", config.job_pipeline_dir / "deduped_jobs.csv"),
        ("ready_to_apply_queue.md", config.job_pipeline_dir / "ready_to_apply_queue.md"),
        ("manual_apply_queue.md", config.job_pipeline_dir / "manual_apply_queue.md"),
        ("legal_questions.md", config.job_pipeline_dir / "legal_questions.md"),
    ]

    for name, path in files:
        if path.is_file():
            if name.endswith(".csv"):
                # Count CSV rows
                lines = sum(1 for _ in open(path)) - 1  # minus header
                count = max(0, lines)
            else:
                count = _count_queue_lines(path)
            queue_table.add_row(name, str(count), "[green]exists[/green]")
        else:
            queue_table.add_row(name, "-", "[dim]missing[/dim]")

    console.print(queue_table)
    console.print()

    # Batch info
    batches_dir = config.job_pipeline_dir / "batches"
    results_dir = config.job_pipeline_dir / "results"

    batch_count = len(list(batches_dir.glob("batch_*.md"))) if batches_dir.is_dir() else 0
    result_count = len(list(results_dir.glob("*_result.md"))) if results_dir.is_dir() else 0

    console.print(f"  Batches: {batch_count} | Results: {result_count}")

    # Material files
    console.print()
    material_table = Table(title="Job Materials", show_header=True)
    material_table.add_column("File", style="cyan")
    material_table.add_column("Status")

    materials = [
        "profile_details.md",
        "job_answer_bank.md",
        "target_preferences.md",
        "cover_letter.md",
        "projects.md",
        "Yash_Daga_Resume.pdf",
    ]

    for name in materials:
        path = config.job_materials_dir / name
        if path.is_file():
            size = path.stat().st_size
            material_table.add_row(name, f"[green]✓ ({size:,} bytes)[/green]")
        else:
            material_table.add_row(name, "[red]✗ missing[/red]")

    console.print(material_table)

    # AI config
    console.print()
    console.print("[bold]AI Configuration:[/bold]")
    console.print(f"  Gemini:    {'[green]✓ ' + config.ai.scoring_model + '[/green]' if config.ai.has_gemini else '[red]✗ GEMINI_API_KEY not set[/red]'}")
    console.print(f"  OpenAI:    {'[green]✓ ' + config.ai.drafting_model + '[/green]' if config.ai.has_openai else '[red]✗ OPENAI_API_KEY not set[/red]'}")
    console.print(f"  Tavily:    {'[green]✓ configured[/green]' if config.ai.has_tavily else '[red]✗ TAVILY_API_KEY not set[/red]'}")

    # Browser config
    console.print()
    console.print("[bold]Browser:[/bold]")
    if config.browser.is_configured:
        console.print(f"  [green]✓ Chrome profile: {config.browser.chrome_profile_dir}[/green]")
    else:
        console.print("  [yellow]⊘ Auto-detect mode — will scan for 'Yash Daga' profile at runtime[/yellow]")

    console.print()


if __name__ == "__main__":
    main()
