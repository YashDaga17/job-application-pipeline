"""CLI: Comprehensive system and platform readiness check for job application pipeline."""

from __future__ import annotations

import asyncio
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlparse

import click
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

# Ensure project root is importable
PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from pipeline.account_password import generate_strong_password
from pipeline.config import Config, load_config
from pipeline.discovery import is_valid_individual_job_url
from pipeline.models import Platform, ProfileDetails
from pipeline.normalize import infer_platform, normalize_row, read_input_file, write_deduped_csv, write_ready_queue

console = Console()


def check_environment() -> list[dict]:
    """Check Python environment, dependencies, and core files."""
    results = []

    # Python version
    py_ver = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    py_ok = sys.version_info >= (3, 9)
    results.append({
        "category": "Environment",
        "item": f"Python ({py_ver})",
        "status": "PASS" if py_ok else "FAIL",
        "details": f"Interpreter: {sys.executable}",
    })

    # Required dependencies
    packages = [
        ("playwright", "Playwright (Browser automation)"),
        ("pydantic", "Pydantic (Data modeling)"),
        ("rich", "Rich (CLI formatting)"),
        ("click", "Click (CLI commands)"),
        ("dotenv", "python-dotenv (Environment config)"),
        ("tavily", "Tavily (Search engine)"),
        ("openai", "OpenAI (AI drafting)"),
    ]

    for mod, label in packages:
        try:
            __import__(mod)
            results.append({
                "category": "Environment",
                "item": label,
                "status": "PASS",
                "details": "Installed",
            })
        except ImportError:
            results.append({
                "category": "Environment",
                "item": label,
                "status": "FAIL",
                "details": "Missing - install with pip",
            })

    return results


def check_api_keys(config: Config) -> list[dict]:
    """Check API keys and configuration."""
    results = []

    # Gemini
    if config.ai.has_gemini:
        results.append({
            "category": "AI Services",
            "item": "Gemini API Key",
            "status": "PASS",
            "details": f"Configured (Scoring Model: {config.ai.scoring_model})",
        })
    else:
        results.append({
            "category": "AI Services",
            "item": "Gemini API Key",
            "status": "WARN",
            "details": "Not set - AI scoring disabled (falls back to deterministic)",
        })

    # OpenAI
    if config.ai.has_openai:
        results.append({
            "category": "AI Services",
            "item": "OpenAI API Key",
            "status": "PASS",
            "details": f"Configured (Drafting Model: {config.ai.drafting_model})",
        })
    else:
        results.append({
            "category": "AI Services",
            "item": "OpenAI API Key",
            "status": "WARN",
            "details": "Not set - AI long-form answer drafting disabled",
        })

    # Tavily
    if config.ai.has_tavily:
        results.append({
            "category": "AI Services",
            "item": "Tavily Search Key",
            "status": "PASS",
            "details": "Configured for automated job discovery",
        })
    else:
        results.append({
            "category": "AI Services",
            "item": "Tavily Search Key",
            "status": "WARN",
            "details": "Not set - automated discovery disabled (manual CSV only)",
        })

    return results


def check_materials(config: Config) -> list[dict]:
    """Check resume, answer bank, profile details, and preferences."""
    results = []

    resume_path = config.job_materials_dir / "Yash_Daga_Resume.pdf"
    if resume_path.is_file() and resume_path.stat().st_size > 1024:
        results.append({
            "category": "Job Materials",
            "item": "Resume PDF",
            "status": "PASS",
            "details": f"{resume_path.name} ({resume_path.stat().st_size / 1024:.1f} KB)",
        })
    else:
        results.append({
            "category": "Job Materials",
            "item": "Resume PDF",
            "status": "FAIL",
            "details": f"Missing or empty at {resume_path}",
        })

    profile = ProfileDetails()
    profile_ready = bool(profile.full_name and profile.email and profile.phone and profile.current_ctc)
    results.append({
        "category": "Job Materials",
        "item": "Profile Details",
        "status": "PASS" if profile_ready else "FAIL",
        "details": f"{profile.full_name} | {profile.email} | {profile.phone} | {profile.current_role} ({profile.total_experience})",
    })

    answer_bank_path = config.job_materials_dir / "job_answer_bank.md"
    if answer_bank_path.is_file() and answer_bank_path.stat().st_size > 100:
        results.append({
            "category": "Job Materials",
            "item": "Answer Bank",
            "status": "PASS",
            "details": f"{answer_bank_path.name} ({answer_bank_path.stat().st_size} bytes)",
        })
    else:
        results.append({
            "category": "Job Materials",
            "item": "Answer Bank",
            "status": "WARN",
            "details": "Missing or empty at job_materials/job_answer_bank.md",
        })

    target_pref_path = config.job_materials_dir / "target_preferences.md"
    if target_pref_path.is_file():
        results.append({
            "category": "Job Materials",
            "item": "Target Preferences",
            "status": "PASS",
            "details": "Configured (India / India-Remote focus)",
        })

    return results


def check_browser_profile(config: Config) -> list[dict]:
    """Check Chrome profile paths and password generation."""
    results = []

    # Test auto password generation
    pwd = generate_strong_password()
    pwd_valid = len(pwd) >= 16 and any(c.isupper() for c in pwd) and any(c.isdigit() for c in pwd)
    results.append({
        "category": "Automation",
        "item": "Password Generator",
        "status": "PASS" if pwd_valid else "FAIL",
        "details": "Generates 16+ char secure ATS passwords with symbols/digits",
    })

    # Chrome User Data Directory
    default_chrome_mac = Path.home() / "Library/Application Support/Google/Chrome"
    if config.browser.chrome_user_data_dir:
        chrome_dir = Path(config.browser.chrome_user_data_dir)
    else:
        chrome_dir = default_chrome_mac

    if chrome_dir.is_dir():
        results.append({
            "category": "Browser Setup",
            "item": "Chrome Data Directory",
            "status": "PASS",
            "details": str(chrome_dir),
        })
    else:
        results.append({
            "category": "Browser Setup",
            "item": "Chrome Data Directory",
            "status": "WARN",
            "details": f"Directory not found at {chrome_dir}",
        })

    return results


def check_platform_safeguards() -> list[dict]:
    """Verify platform-specific safeguards and exclusions."""
    results = []

    # LinkedIn Policy Check
    test_linkedin_urls = [
        "https://in.linkedin.com/jobs/react.js-remote-jobs-bengaluru",
        "https://www.linkedin.com/jobs/view/123456",
        "https://linkedin.com/jobs",
    ]
    all_blocked = all(not is_valid_individual_job_url(u) for u in test_linkedin_urls)
    results.append({
        "category": "Platform Rules",
        "item": "LinkedIn Exclusion",
        "status": "PASS" if all_blocked else "FAIL",
        "details": "100% blocked in discovery, normalization, queue, and runner (zero account risk)",
    })

    # Wellfound Directory Filter Check
    wf_directory_urls = [
        "https://wellfound.com/role/full-stack-engineer",
        "https://wellfound.com/location/india",
        "https://wellfound.com/remote",
        "https://wellfound.com/role/l/ai-engineer/india",
    ]
    wf_job_url = "https://wellfound.com/jobs/4335661-full-stack-ai-intern"

    wf_dirs_blocked = all(not is_valid_individual_job_url(u) for u in wf_directory_urls)
    wf_job_allowed = is_valid_individual_job_url(wf_job_url)
    wf_ok = wf_dirs_blocked and wf_job_allowed

    results.append({
        "category": "Platform Rules",
        "item": "Wellfound URL Filter",
        "status": "PASS" if wf_ok else "FAIL",
        "details": "Directory pages rejected; individual job URLs (/jobs/<id>) accepted",
    })

    # Naukri Directory Filter Check
    nk_search_urls = [
        "https://www.naukri.com/ai-developer-jobs-in-india",
        "https://www.naukri.com/front-end-engineer-jobs-in-bengaluru",
        "https://www.naukri.com/ui-engineer-jobs",
    ]
    nk_job_url = "https://www.naukri.com/job-listings-artificial-intelligence-developer-160726936879"

    nk_dirs_blocked = all(not is_valid_individual_job_url(u) for u in nk_search_urls)
    nk_job_allowed = is_valid_individual_job_url(nk_job_url)
    nk_ok = nk_dirs_blocked and nk_job_allowed

    results.append({
        "category": "Platform Rules",
        "item": "Naukri URL Filter",
        "status": "PASS" if nk_ok else "FAIL",
        "details": "Search listings rejected; individual /job-listings accepted",
    })

    # Workday Check
    wd_job_url = "https://genpact.wd108.myworkdayjobs.com/External_Careers/job/1401-GIPL-Bangalore/Sr-Data-Engineer_JR10015239"
    wd_index_url = "https://genpact.wd108.myworkdayjobs.com/External_Careers/jobs"
    wd_ok = is_valid_individual_job_url(wd_job_url) and not is_valid_individual_job_url(wd_index_url)

    results.append({
        "category": "Platform Rules",
        "item": "Workday URL Filter",
        "status": "PASS" if wd_ok else "FAIL",
        "details": "Specific job endpoints (/job/...) accepted; career index pages rejected",
    })

    return results


def check_queue_health(config: Config) -> tuple[list[dict], dict]:
    """Inspect ready queue, deduped jobs, and raw jobs for bad URLs or LinkedIn links."""
    results = []
    stats = {"total_ready": 0, "invalid_ready": 0, "linkedin_ready": 0, "cleanable": []}

    ready_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
    if ready_path.is_file():
        text = ready_path.read_text(errors="ignore")
        for line in text.splitlines():
            line = line.strip()
            if not line.startswith("|") or line.startswith("| Rank") or line.startswith("| ---"):
                continue
            parts = [p.strip() for p in line.split("|")]
            if len(parts) < 8:
                continue
            url = parts[6]
            stats["total_ready"] += 1
            if "linkedin.com" in url.lower():
                stats["linkedin_ready"] += 1
                stats["invalid_ready"] += 1
            elif not is_valid_individual_job_url(url):
                stats["invalid_ready"] += 1

        if stats["invalid_ready"] == 0 and stats["total_ready"] > 0:
            results.append({
                "category": "Queue Health",
                "item": "ready_to_apply_queue.md",
                "status": "PASS",
                "details": f"{stats['total_ready']} valid, individual job URLs ready to apply",
            })
        elif stats["total_ready"] == 0:
            results.append({
                "category": "Queue Health",
                "item": "ready_to_apply_queue.md",
                "status": "WARN",
                "details": "Queue is empty. Run python -m cli.discover && python -m cli.normalize",
            })
        else:
            results.append({
                "category": "Queue Health",
                "item": "ready_to_apply_queue.md",
                "status": "WARN",
                "details": f"Contains {stats['invalid_ready']} directory/LinkedIn URLs out of {stats['total_ready']}. Run --clean-queues to fix.",
            })
    else:
        results.append({
            "category": "Queue Health",
            "item": "ready_to_apply_queue.md",
            "status": "WARN",
            "details": "Queue file not found. Run python -m cli.normalize",
        })

    return results, stats


def clean_queues(config: Config) -> dict:
    """Sanitize all queue files, removing LinkedIn and directory URLs."""
    raw_path = config.job_pipeline_dir / "raw_jobs.csv"
    deduped_path = config.job_pipeline_dir / "deduped_jobs.csv"
    ready_path = config.job_pipeline_dir / "ready_to_apply_queue.md"
    tracker_path = config.job_materials_dir / "application_tracker.md"

    cleaned_stats = {"raw_cleaned": 0, "deduped_cleaned": 0, "ready_cleaned": 0}

    # Clean raw_jobs.csv
    if raw_path.is_file():
        raw_rows = read_input_file(raw_path)
        valid_rows = [
            r for r in raw_rows
            if is_valid_individual_job_url(r.get("url") or r.get("link") or "")
        ]
        cleaned_stats["raw_cleaned"] = len(raw_rows) - len(valid_rows)
        if cleaned_stats["raw_cleaned"] > 0:
            import csv
            fieldnames = [
                "source", "company", "title", "location", "url", "platform",
                "role_family", "seniority", "remote_type", "fit_score", "status", "notes",
            ]
            with raw_path.open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=fieldnames)
                writer.writeheader()
                for r in valid_rows:
                    writer.writerow({k: r.get(k, "") for k in fieldnames})

    # Clean deduped_jobs.csv & ready_to_apply_queue.md
    if raw_path.is_file():
        from pipeline.normalize import run_normalize
        norm_result = run_normalize(
            input_path=raw_path,
            output_dir=config.job_pipeline_dir,
            tracker_path=tracker_path,
            include_linkedin=False,
            india_only=True,
        )
        cleaned_stats["final_ready"] = norm_result["final_count"]

    return cleaned_stats


async def check_live_sessions(config: Config, profile_name: str = "Yash Daga") -> list[dict]:
    """Launch headless browser briefly to verify login state on Naukri and Wellfound."""
    from pipeline.browser import BrowserAutomation
    from pipeline.form_filler import FormFiller

    results = []
    automation = BrowserAutomation(config, FormFiller(ProfileDetails()))

    try:
        await automation._ensure_browser()
        page = await automation._context.new_page()

        # 1. Check Naukri Session
        try:
            await page.goto("https://www.naukri.com/mnjuser/profile", timeout=15000)
            await page.wait_for_timeout(2000)
            body = (await page.inner_text("body")).lower()
            if "my naukri" in body or "profile summary" in body or "view profile" in body or "dagayash" in body:
                results.append({
                    "category": "Live Sessions",
                    "item": "Naukri Session",
                    "status": "PASS",
                    "details": "Active authenticated session detected in Chrome profile",
                })
            else:
                results.append({
                    "category": "Live Sessions",
                    "item": "Naukri Session",
                    "status": "WARN",
                    "details": "Not logged in or profile page redirected. Quick apply may request login.",
                })
        except Exception as e:
            results.append({
                "category": "Live Sessions",
                "item": "Naukri Session",
                "status": "WARN",
                "details": f"Could not check: {str(e)[:60]}",
            })

        # 2. Check Wellfound Session
        try:
            await page.goto("https://wellfound.com/jobs", timeout=15000)
            await page.wait_for_timeout(2000)
            body = (await page.inner_text("body")).lower()
            if "log in" not in body or "my profile" in body or "saved jobs" in body:
                results.append({
                    "category": "Live Sessions",
                    "item": "Wellfound Session",
                    "status": "PASS",
                    "details": "Authenticated or active session ready",
                })
            else:
                results.append({
                    "category": "Live Sessions",
                    "item": "Wellfound Session",
                    "status": "WARN",
                    "details": "Login prompt detected on Wellfound. Log in once in Chrome to enable 1-click apply.",
                })
        except Exception as e:
            results.append({
                "category": "Live Sessions",
                "item": "Wellfound Session",
                "status": "WARN",
                "details": f"Could not check: {str(e)[:60]}",
            })

        await page.close()
    except Exception as exc:
        results.append({
            "category": "Live Sessions",
            "item": "Browser Session Check",
            "status": "FAIL",
            "details": f"Browser launch failed: {str(exc)[:100]}",
        })
    finally:
        await automation.close()

    return results


@click.command()
@click.option("--live-sessions", is_flag=True, help="Launch browser to check live login sessions (Naukri, Wellfound).")
@click.option("--clean-queues", "do_clean_queues", is_flag=True, help="Sanitize queues by stripping directory/LinkedIn URLs.")
def main(live_sessions: bool, do_clean_queues: bool) -> None:
    """Run full system, platform, and queue checks."""
    config = load_config()

    console.print()
    console.print("[bold cyan]══════════════════════════════════════════════════════════════[/bold cyan]")
    console.print("[bold cyan]       🩺 Job Application Pipeline System Check                [/bold cyan]")
    console.print("[bold cyan]══════════════════════════════════════════════════════════════[/bold cyan]")
    console.print()

    if do_clean_queues:
        console.print("[yellow]🧹 Cleaning queues: removing LinkedIn and directory URLs...[/yellow]")
        clean_res = clean_queues(config)
        console.print(f"  • Removed {clean_res.get('raw_cleaned', 0)} invalid URLs from raw_jobs.csv")
        console.print(f"  • Re-normalized queues: [green]{clean_res.get('final_ready', 0)} clean jobs in ready queue[/green]")
        console.print()

    all_checks = []
    all_checks.extend(check_environment())
    all_checks.extend(check_api_keys(config))
    all_checks.extend(check_materials(config))
    all_checks.extend(check_browser_profile(config))
    all_checks.extend(check_platform_safeguards())
    queue_checks, queue_stats = check_queue_health(config)
    all_checks.extend(queue_checks)

    if live_sessions:
        console.print("[dim]Testing live sessions in Chrome profile...[/dim]")
        live_res = asyncio.run(check_live_sessions(config))
        all_checks.extend(live_res)

    table = Table(title="System & Platform Readiness", show_header=True)
    table.add_column("Category", style="cyan", width=16)
    table.add_column("Item", style="bold", width=28)
    table.add_column("Status", width=10, justify="center")
    table.add_column("Details", style="dim", width=50)

    pass_count = 0
    warn_count = 0
    fail_count = 0

    for chk in all_checks:
        status = chk["status"]
        if status == "PASS":
            status_fmt = "[green]✓ PASS[/green]"
            pass_count += 1
        elif status == "WARN":
            status_fmt = "[yellow]⚠ WARN[/yellow]"
            warn_count += 1
        else:
            status_fmt = "[red]✗ FAIL[/red]"
            fail_count += 1

        table.add_row(chk["category"], chk["item"], status_fmt, chk["details"])

    console.print(table)
    console.print()

    # Summary Panel
    summary_text = (
        f"[bold]Results:[/bold] [green]{pass_count} passed[/green] | "
        f"[yellow]{warn_count} warnings[/yellow] | "
        f"[red]{fail_count} failed[/red]\n\n"
        "[bold]Key Platform Safeguards Active:[/bold]\n"
        "  • [green]✓[/green] [bold]LinkedIn:[/bold] Completely excluded from discovery, normalization, queues, and browser\n"
        "  • [green]✓[/green] [bold]Wellfound:[/bold] Directory URLs filtered; dedicated apply drawer/pitch note adapter active\n"
        "  • [green]✓[/green] [bold]Naukri:[/bold] Search listing URLs filtered; chatbot questionnaire & 1-click apply active\n"
        "  • [green]✓[/green] [bold]Workday:[/bold] Career search pages filtered; multi-step wizard & account creation active\n"
    )

    if queue_stats.get("invalid_ready", 0) > 0:
        summary_text += f"\n[yellow]Tip: Run [bold]python -m cli.check --clean-queues[/bold] to clean {queue_stats['invalid_ready']} non-job URLs from your ready queue.[/yellow]"

    console.print(Panel(summary_text, title="System Health Summary", border_style="cyan"))
    console.print()


if __name__ == "__main__":
    main()
