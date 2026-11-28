"""CLI: Import a resume PDF into a UserProfile and inspect profile state."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from rich.console import Console
from rich.panel import Panel

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.config import load_config
from pipeline.resume_parser import ResumeParser
from pipeline.user_profile import UserStore

console = Console()


@click.group()
def cli() -> None:
    """Manage candidate profiles and resumes."""


@cli.command("import")
@click.argument("resume_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--user-id", default="default", help="Target user workspace ID.")
def import_resume(resume_path: str, user_id: str) -> None:
    """Parse a PDF resume and save it to the user's profile."""
    config = load_config()
    store = UserStore(config.job_pipeline_dir)
    pdf_path = Path(resume_path).resolve()

    gemini = None
    if config.ai.has_gemini:
        from pipeline.ai_clients import GeminiClient
        gemini = GeminiClient(config.ai.gemini_api_key, config.ai.scoring_model)

    parser = ResumeParser(gemini_client=gemini)
    profile = parser.parse_to_profile(pdf_path, user_id=user_id)
    saved_path = store.save_profile(profile)

    console.print(Panel(
        f"[green]Profile saved:[/green] {saved_path}\n"
        f"[bold]Name:[/bold] {profile.full_name or '(not detected)'}\n"
        f"[bold]Email:[/bold] {profile.email or '(not detected)'}\n"
        f"[bold]Phone:[/bold] {profile.phone or '(not detected)'}\n"
        f"[bold]Skills ({len(profile.primary_skills)}):[/bold] {', '.join(profile.primary_skills[:12])}",
        title="Resume Imported",
    ))


@cli.command("show")
@click.option("--user-id", default="default", help="Target user workspace ID.")
def show_profile(user_id: str) -> None:
    """Display the saved UserProfile."""
    config = load_config()
    store = UserStore(config.job_pipeline_dir)
    profile = store.load_profile(user_id)
    if not profile:
        console.print(f"[yellow]No saved profile for user '{user_id}'. Run: python -m cli.profile import <resume.pdf>[/yellow]")
        return

    console.print(Panel(profile.to_summary_text(), title=f"User Profile ({user_id})"))


if __name__ == "__main__":
    cli()
