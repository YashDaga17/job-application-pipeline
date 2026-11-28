"""AI-enhanced fit scoring for job listings.

Combines deterministic scoring rules from fit-scoring.md with
AI-powered analysis when Gemini/OpenAI is available.
"""

from __future__ import annotations

import logging

from pipeline.ai_clients import ModelRouter
from pipeline.models import Job

logger = logging.getLogger(__name__)


# Profile summary for AI scoring prompts
PROFILE_SUMMARY = """Yash Daga — Software Engineer with 1.3 years experience.
Current role: AI Engineer at Sutra AI (Bengaluru, India).
Skills: TypeScript, JavaScript, Python, React, Next.js, Tailwind CSS, Node.js,
FastAPI, Supabase, Firebase, LangChain, Langfuse, Google Gemini, Playwright, Jest.
Education: B.Tech CS from VIT (8.63 CGPA, May 2024).
Notice: 0 days. Current CTC: 4 LPA. Expected: 7 LPA.
Target roles: Frontend Engineer, Full-Stack Developer, AI Engineer, Product Intern, Founding Engineer.
Target locations: India (Bengaluru, Delhi, Hyderabad, Chennai, Goa) + remote from India.
Achievements: Google Agentic AI Hackathon 2nd runner up, Protostars 2nd prize, MLH 1st prize."""


# Deterministic scoring signals from fit-scoring.md
POSITIVE_SIGNALS = [
    "frontend", "front-end", "full stack", "full-stack", "fullstack",
    "ai engineer", "generative ai", "product engineer", "founding",
    "sde i", "sde 1", "junior", "entry level", "1 year", "1-2 years", "1-3 years", "0-2 years",
    "react", "next.js", "node", "typescript",
    "python", "fastapi", "gemini", "langchain", "firebase", "supabase",
    "india remote", "bengaluru", "bangalore", "hyderabad", "chennai",
    "delhi", "gurugram", "noida", "mumbai", "pune",
]

NEGATIVE_SIGNALS = [
    "10+ years", "8+ years", "7+ years", "6+ years", "5+ years", "4+ years", "3+ years",
    "6-11 years", "5-10 years", "4-8 years", "3-6 years", "3-5 years",
    "principal", "staff", "architect", "manager", "director", "tech lead",
    "sde ii", "sde iii", "sde 2", "sde 3", "engineer ii", "developer ii",
    "us work authorization", "canada work authorization", "uk right to work",
    "us only", "must reside in the us", "w2 only", "no c2c",
    "salesforce", "sap", "autosar", "embedded systems only",
    "no sponsorship", "must be authorized to work in the u.s.",
]

STRONG_ATS_PLATFORMS = {"Lever", "Greenhouse", "Ashby", "Workable", "Workday", "Wellfound", "Naukri"}


def score_deterministic(job: Job) -> int:
    """Score a job using deterministic rules from fit-scoring.md.

    Args:
        job: Job to score.

    Returns:
        Score 0–100.
    """
    text = " ".join([
        job.title, job.location, job.notes, job.role_family,
        job.seniority, job.remote_type,
    ]).lower()

    score = 50

    # Positive signals: +3 each
    score += sum(3 for term in POSITIVE_SIGNALS if term in text)

    # Negative signals: -8 each
    score -= sum(8 for term in NEGATIVE_SIGNALS if term in text)

    # Platform bonus
    if job.platform in STRONG_ATS_PLATFORMS:
        score += 5

    # Seniority adjustments
    if job.seniority in ("intern", "junior", "entry"):
        score += 5
    elif job.seniority in ("staff", "principal"):
        score -= 10

    return max(0, min(100, score))


def score_with_ai(
    job: Job,
    router: ModelRouter,
    job_description: str = "",
) -> tuple[int, str]:
    """Score a job using AI for deeper analysis.

    Args:
        job: Job to score.
        router: ModelRouter with available AI providers.
        job_description: Full job description text (if available).

    Returns:
        Tuple of (score, reason).
    """
    desc = job_description or f"{job.title} at {job.company}. {job.notes}"

    try:
        result = router.score_job(
            job_title=f"{job.title} at {job.company} ({job.location})",
            job_description=desc,
            profile_summary=PROFILE_SUMMARY,
        )
        score = max(0, min(100, int(result.get("score", 50))))
        reason = result.get("reason", "AI scored")
        logger.debug("AI score for %s at %s: %d — %s", job.title, job.company, score, reason)
        return score, reason
    except Exception:
        logger.exception("AI scoring failed for %s at %s", job.title, job.company)
        return score_deterministic(job), "AI scoring failed — deterministic fallback"


def score_jobs(
    jobs: list[Job],
    router: ModelRouter | None = None,
    use_ai: bool = True,
    max_workers: int = 8,
) -> list[Job]:
    """Score and sort a list of jobs by fit using a fast two-stage token-efficient pipeline.

    Stage 1: Deterministic fast-filter (0 tokens, instantaneous).
    Stage 2: Parallel AI scoring for high-potential candidate jobs via ThreadPoolExecutor.

    Args:
        jobs: List of jobs to score.
        router: Optional ModelRouter for AI scoring.
        use_ai: Whether to attempt AI scoring.
        max_workers: Maximum concurrent AI scoring worker threads.

    Returns:
        Jobs sorted by display_score (highest first).
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    use_ai = use_ai and router is not None and router.has_ai

    # Stage 1: Deterministic scoring for all jobs (instantaneous)
    ai_candidates: list[Job] = []
    for job in jobs:
        # Preserve custom user scores from spreadsheet uploads if present
        if job.fit_score != 50 and getattr(job, "fit_score", 50) != 50:
            continue

        job.fit_score = score_deterministic(job)

        # Token-saving guardrail: Only spend AI tokens on viable candidate jobs (score >= 40)
        # Disqualified jobs (< 40) stay deterministic without wasting API credits
        if use_ai and job.fit_score >= 40:
            ai_candidates.append(job)

    # Stage 2: Parallel AI scoring for eligible jobs
    if use_ai and router and ai_candidates:
        def _score_single(j: Job) -> tuple[Job, int, str]:
            try:
                score, reason = score_with_ai(j, router)
                return j, score, reason
            except Exception:
                return j, j.fit_score, "Deterministic fallback"

        with ThreadPoolExecutor(max_workers=min(max_workers, len(ai_candidates))) as executor:
            future_map = {executor.submit(_score_single, j): j for j in ai_candidates}
            for future in as_completed(future_map):
                try:
                    job_obj, ai_score, ai_reason = future.result()
                    job_obj.ai_score = ai_score
                    job_obj.ai_reason = ai_reason
                except Exception:
                    pass

    # Sort jobs by display_score descending
    jobs.sort(key=lambda j: j.display_score, reverse=True)

    ai_count = sum(1 for j in jobs if j.ai_score is not None)
    logger.info(
        "Scored %d jobs in parallel (%d with AI, %d deterministic fast-filtered)",
        len(jobs), ai_count, len(jobs) - ai_count,
    )

    return jobs
