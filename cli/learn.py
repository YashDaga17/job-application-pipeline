"""CLI: Save and memorize a new screening answer for future applications."""

from __future__ import annotations

import sys
from pathlib import Path

import click
from rich.console import Console

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from pipeline.answer_learner import learn_answer, get_learned_answers

console = Console()


@click.command()
@click.option("--question", "-q", default=None, help="The question or form label text.")
@click.option("--answer", "-a", default=None, help="Your confirmed answer.")
@click.option("--key", "-k", default="", help="Optional normalized field key name.")
@click.option("--list", "-l", "list_all", is_flag=True, help="List all previously learned answers.")
def main(question: str | None, answer: str | None, key: str, list_all: bool) -> None:
    """Learn and memorize answers to common or custom screening questions."""
    if list_all:
        answers = get_learned_answers()
        if not answers:
            console.print("[dim]No custom learned answers recorded yet.[/dim]")
            return

        console.print(f"\n[bold cyan]Learned Answers Memory ({len(answers)} entries):[/bold cyan]\n")
        for i, item in enumerate(answers, 1):
            console.print(f"  [bold]{i}. Q:[/bold] {item['question']}")
            console.print(f"     [green]A:[/green] {item['answer']}")
            if item.get("field_key"):
                console.print(f"     [dim]Key: {item['field_key']}[/dim]")
            console.print()
        return

    # Interactive mode if arguments are missing
    if not question:
        question = click.prompt("Enter the question/label to memorize")
    if not answer:
        answer = click.prompt("Enter your confirmed answer")

    try:
        res = learn_answer(question=question, answer=answer, field_key=key, source="cli")
        console.print("\n[bold green]✓ Successfully memorized answer![/bold green]")
        console.print(f"  [bold]Question:[/bold] {res['question']}")
        console.print(f"  [bold]Answer:[/bold]   {res['answer']}")
        console.print(f"  [dim]Saved to: {res['saved_to']}[/dim]\n")
    except Exception as e:
        console.print(f"\n[red]✗ Failed to learn answer: {e}[/red]\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
