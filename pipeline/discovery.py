"""Job discovery engine using Tavily and web search.

Implements the source strategy from source-strategy.md:
- Tavily-based search with focused query families
- ATS page scraping (Lever, Greenhouse, Ashby, Workable)
- Portal discovery (Wellfound, Cutshort, Naukri, etc.)
- Freshness validation (7-day window)
"""

from __future__ import annotations

import csv
import logging
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from pipeline.config import Config
from pipeline.models import Job, JobStatus, Platform, RunSummary

logger = logging.getLogger(__name__)


# Tavily search query families - specifically targeting 1-year experience roles across:
# Software Developer, Full Stack, Frontend, Backend, React, Next.js, Python, AI Engineer
QUERY_FAMILIES = [
    # ATS-focused: Software Developer / SDE 1 / Junior
    'site:jobs.lever.co India Remote "Software Developer" "1 year" apply -senior -lead -staff -site:linkedin.com',
    'site:boards.greenhouse.io India Remote "Software Engineer" "1 year" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.ashbyhq.com India Remote "Software Engineer" "1-2 years" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.lever.co India Remote "SDE 1" apply -senior -lead -staff -site:linkedin.com',
    # ATS-focused: Frontend / React / Next.js
    'site:jobs.lever.co India Remote "Frontend Engineer" "React" "1 year" apply -senior -lead -staff -site:linkedin.com',
    'site:boards.greenhouse.io India Remote "Frontend Developer" "React" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.ashbyhq.com India Remote "Frontend" "Next.js" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.ashbyhq.com India Remote "React Developer" "1 year" apply -senior -lead -staff -site:linkedin.com',
    # ATS-focused: Full Stack / Backend / Python
    'site:jobs.lever.co India Remote "Full Stack Developer" "1 year" apply -senior -lead -staff -site:linkedin.com',
    'site:boards.greenhouse.io India Remote "Full Stack Engineer" "Node" "React" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.ashbyhq.com India Remote "Backend Engineer" "Python" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.lever.co India Remote "Python Developer" "FastAPI" apply -senior -lead -staff -site:linkedin.com',
    # ATS-focused: AI Engineer / LLM / GenAI
    'site:jobs.lever.co India Remote "AI Engineer" apply -senior -lead -staff -site:linkedin.com',
    'site:boards.greenhouse.io India Remote "AI Engineer" "Python" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.ashbyhq.com Remote "AI Engineer" "1 year" apply -senior -lead -staff -site:linkedin.com',
    'site:jobs.ashbyhq.com India Remote "Machine Learning Engineer" "Python" apply -senior -lead -staff -site:linkedin.com',
    # Workday-focused
    'site:myworkdayjobs.com India Remote "Software Engineer" "1 year" apply -senior -lead -staff -site:linkedin.com',
    'site:myworkdayjobs.com India Remote "AI Engineer" apply -senior -lead -staff -site:linkedin.com',
    # Portal-focused (targeted at individual direct job listings)
    'site:wellfound.com/jobs India remote "AI Engineer" "1 year" startup -senior -lead -site:linkedin.com',
    'site:wellfound.com/jobs India remote "Full Stack" "React" "1 year" startup -senior -lead -site:linkedin.com',
    'site:naukri.com/job-listings "Frontend Engineer" "React" "1 year" Bengaluru Hyderabad remote -senior -lead -site:linkedin.com',
    'site:naukri.com/job-listings "AI Engineer" "Python" "1 year" Bangalore remote -senior -lead -site:linkedin.com',
    'site:instahyre.com/job- "Software Developer" "1 year" React Python remote -senior -lead -site:linkedin.com',
    'site:instahyre.com/job- "Full Stack Developer" "React" "Node" "1 year" remote -senior -lead -site:linkedin.com',
    'site:cutshort.io/job/ "Frontend Engineer" "Next.js" "React" "1 year" remote -senior -lead -site:linkedin.com',
    'site:cutshort.io/job/ "AI Engineer" "Python" "1 year" remote -senior -lead -site:linkedin.com',
]


def _create_tavily_client(api_key: str):
    """Create a Tavily client instance."""
    from tavily import TavilyClient

    return TavilyClient(api_key=api_key)


EXCLUDED_HIGH_EXP_KEYWORDS = (
    "3+ years", "4+ years", "5+ years", "6+ years", "7+ years", "8+ years",
    "10+ years", "12+ years", "15+ years", "3-5 years", "4-6 years", "5-8 years",
    "8-12 years", "5+ yoe", "6+ yoe", "7+ yoe", "8+ yoe", "10+ yoe", "3+ yoe",
    "4+ yoe", "staff engineer", "principal engineer", "engineering director",
    "director of engineering", "vp of engineering", "head of engineering",
    "senior engineer", "senior software", "senior developer", "senior frontend",
    "senior backend", "senior full stack", "sr. software", "sr software",
    "sr. frontend", "sr frontend", "sr. backend", "sr backend", "lead engineer",
    "tech lead", "engineering manager", "lead developer", "principal software",
    "engineer ii", "engineer iii", "sde ii", "sde iii", "sde 2", "sde 3",
    "sde-2", "sde-3", "software engineer ii", "software engineer iii",
    "developer ii", "developer iii", "engineer - ii", "engineer - iii"
)

TARGET_ROLE_KEYWORDS = (
    "software engineer", "software developer", "sde", "sde 1", "sde i", "sde1",
    "full stack", "full-stack", "fullstack",
    "frontend", "front-end", "front end", "ui engineer", "ui developer",
    "backend", "back-end", "back end",
    "react", "react.js", "reactjs", "next.js", "nextjs",
    "python", "fastapi", "django", "node.js", "nodejs",
    "ai engineer", "ai developer", "generative ai", "genai", "llm",
    "machine learning engineer", "ml engineer", "founding engineer", "web developer"
)

EXCLUDED_ROLE_KEYWORDS = (
    "sales", "marketing", "recruiter", "human resources", "talent acquisition",
    "business analyst", "graphic designer", "content writer", "copywriter",
    "customer support", "customer success", "operations manager", "account executive",
    "hardware engineer", "mechanical engineer", "civil engineer", "electrical engineer",
    "accounting", "finance manager", "legal counsel", "data entry", "office assistant"
)


def _is_matching_role(title: str, content: str = "") -> bool:
    """Check if title or snippet matches target software/AI/web engineering roles."""
    title_lower = title.lower()
    text = f"{title} {content}".lower()
    if any(ex in title_lower for ex in EXCLUDED_ROLE_KEYWORDS):
        return False
    return any(req in text for req in TARGET_ROLE_KEYWORDS)


def build_experience_queries(min_exp: int = 1, max_exp: int = 1) -> list[str]:
    """Generate search queries targeted specifically at 1 YOE software/AI/frontend/backend roles."""
    exp_term = f'"{min_exp} year"' if min_exp == max_exp else f'"{min_exp}-{max_exp} years"'
    queries = [
        # 1. Software Developer / SDE 1 (India / Remote)
        f'site:jobs.lever.co India Remote "Software Developer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:boards.greenhouse.io India Remote "Software Engineer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "Software Engineer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.lever.co India Remote "SDE 1" apply -senior -lead -staff -site:linkedin.com',
        f'site:myworkdayjobs.com India Remote "Software Engineer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        # 2. Frontend Developer / React / Next.js
        f'site:jobs.lever.co India Remote "Frontend Engineer" "React" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:boards.greenhouse.io India Remote "Frontend Developer" "React" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "Frontend" "Next.js" apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "React Developer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:apply.workable.com India Remote "Frontend Developer" "React" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        # 3. Full Stack Developer
        f'site:jobs.lever.co India Remote "Full Stack Developer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:boards.greenhouse.io India Remote "Full Stack Engineer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "Full Stack Engineer" "React" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "Full Stack" "Next.js" apply -senior -lead -staff -site:linkedin.com',
        # 4. Backend Developer / Python
        f'site:jobs.lever.co India Remote "Backend Engineer" "Python" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:boards.greenhouse.io India Remote "Backend Developer" "Python" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "Python Developer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        # 5. AI Engineer / GenAI / LLM
        f'site:jobs.lever.co India Remote "AI Engineer" apply -senior -lead -staff -site:linkedin.com',
        f'site:boards.greenhouse.io India Remote "AI Engineer" "Python" apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "AI Engineer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        f'site:jobs.ashbyhq.com India Remote "Machine Learning Engineer" {exp_term} apply -senior -lead -staff -site:linkedin.com',
        # 6. Target tech portals (direct job postings only)
        f'site:wellfound.com/jobs India remote "AI Engineer" {exp_term} startup -senior -lead -site:linkedin.com',
        f'site:wellfound.com/jobs India remote "Full Stack" "React" {exp_term} startup -senior -lead -site:linkedin.com',
        f'site:wellfound.com/jobs India remote "Frontend" "Next.js" {exp_term} startup -senior -lead -site:linkedin.com',
        f'site:naukri.com/job-listings "Frontend Engineer" "React" {exp_term} Bengaluru Hyderabad remote -senior -lead -site:linkedin.com',
        f'site:naukri.com/job-listings "AI Engineer" "Python" {exp_term} Bangalore remote -senior -lead -site:linkedin.com',
        f'site:instahyre.com/job- "Software Developer" {exp_term} React Python remote -senior -lead -site:linkedin.com',
        f'site:instahyre.com/job- "Full Stack Developer" "React" "Node" {exp_term} remote -senior -lead -site:linkedin.com',
        f'site:cutshort.io/job/ "Frontend Engineer" "Next.js" "React" {exp_term} remote -senior -lead -site:linkedin.com',
        f'site:cutshort.io/job/ "AI Engineer" "Python" {exp_term} remote -senior -lead -site:linkedin.com',
    ]
    return queries


_SENIORITY_TITLE_PATTERNS = [
    re.compile(r"\b(senior|sr\.?|principal|lead|architect|staff|manager|director|vp|head\s+of|tech\s+lead|team\s+lead)\b", re.IGNORECASE),
    re.compile(r"\b(sde|engineer|developer)[-_ ]?(ii|iii|iv|v|2|3|4|5)\b", re.IGNORECASE),
    re.compile(r"\b(level\s*[2-9]|l[2-9]|ic[2-9]|e[2-9])\b", re.IGNORECASE),
]

_SENIORITY_CONTENT_PATTERNS = [
    re.compile(r"\b(senior|principal|architect|staff\s+engineer|engineering\s+manager|tech\s+lead)\b", re.IGNORECASE),
]

_URL_SLUG_PATTERNS = [
    re.compile(r"[-_/](senior|sr|lead|principal|architect|staff|manager|director|vp)[-_/]", re.IGNORECASE),
    re.compile(r"[-_/](sde[-_]?(ii|iii|iv|2|3|4|5)|engineer[-_]?(ii|iii|iv|2|3|4|5)|developer[-_]?(ii|iii|iv|2|3|4|5))[-_/]", re.IGNORECASE),
]

_RANGE_PATTERN = re.compile(r"\b(\d+)\s*(?:-|to)\s*(\d+)\s*(?:years?|yoe|yrs?)\b", re.IGNORECASE)
_PLUS_PATTERN = re.compile(r"\b(\d+)\+\s*(?:years?|yoe|yrs?)\b", re.IGNORECASE)
_MINIMUM_PATTERN = re.compile(r"\b(?:minimum|at least|req(?:uire[sd]?)?|min\.?)\s*(?:of\s*)?(\d+)\s*(?:years?|yoe|yrs?)\b", re.IGNORECASE)
_SINGLE_EXP_PATTERN = re.compile(r"\b(\d+)\s*(?:years?|yoe|yrs?)\s*(?:of\s*)?(?:exp|experience)\b", re.IGNORECASE)

_URL_RANGE_PATTERN = re.compile(r"[-_/](\d+)[-_](?:to[-_])?(\d+)[-_]years", re.IGNORECASE)
_URL_PLUS_PATTERN = re.compile(r"[-_/](\d+)[-_]plus[-_]years", re.IGNORECASE)
_URL_EXP_PATTERN = re.compile(r"[-_/](\d+)(?:[-_]years|yoe)", re.IGNORECASE)


def _is_matching_experience(title: str, content: str = "", url: str = "") -> bool:
    """Check if job title, content snippet, or URL matches 1-3 YOE candidate experience constraints."""
    # 1. URL checks
    if url:
        for pat in _URL_SLUG_PATTERNS:
            if pat.search(url):
                return False
        for m in _URL_RANGE_PATTERN.finditer(url):
            low, high = int(m.group(1)), int(m.group(2))
            if low >= 4 or (low >= 3 and high >= 5):
                return False
        for m in _URL_PLUS_PATTERN.finditer(url):
            if int(m.group(1)) >= 3:
                return False
        for m in _URL_EXP_PATTERN.finditer(url):
            if int(m.group(1)) >= 4:
                return False

    # 2. Title checks
    for pat in _SENIORITY_TITLE_PATTERNS:
        if pat.search(title):
            return False

    # Check title ranges
    for m in _RANGE_PATTERN.finditer(title):
        low, high = int(m.group(1)), int(m.group(2))
        if low >= 4 or (low >= 3 and high >= 5):
            return False
    for m in _PLUS_PATTERN.finditer(title):
        if int(m.group(1)) >= 3:
            return False

    # 3. Content checks
    if content:
        for pat in _SENIORITY_CONTENT_PATTERNS:
            if pat.search(content):
                return False
        for m in _RANGE_PATTERN.finditer(content):
            low, high = int(m.group(1)), int(m.group(2))
            if low >= 4 or (low >= 3 and high >= 5):
                return False
        for m in _PLUS_PATTERN.finditer(content):
            if int(m.group(1)) >= 3:
                return False
        for m in _MINIMUM_PATTERN.finditer(content):
            if int(m.group(1)) >= 3:
                return False
        for m in _SINGLE_EXP_PATTERN.finditer(content):
            if int(m.group(1)) >= 4:
                return False

    return True


def is_valid_individual_job_url(url: str) -> bool:
    """Check if a URL points to an actual job posting and NOT a directory, category, or search list page.
    Also strictly rejects any LinkedIn URLs, non-HTTP schemes, spam aggregators, and loopback/internal hosts.
    """
    if not url:
        return False
    url_lower = url.lower().strip()

    # 1. Scheme & Protocol Guardrails: Only accept valid http/https URLs
    if not url_lower.startswith("http://") and not url_lower.startswith("https://"):
        return False

    # Block dangerous pseudo-protocols and control schemes
    if any(url_lower.startswith(bad) for bad in ("javascript:", "data:", "file:", "about:", "blob:", "chrome:", "ftp:")):
        return False

    # 2. Strictly reject LinkedIn to prevent any account restrictions
    if "linkedin.com" in url_lower or "linkedin" in url_lower:
        return False

    try:
        parsed = urlparse(url_lower)
        scheme = parsed.scheme.lower()
        if scheme not in ("http", "https"):
            return False

        host = parsed.netloc.lower().split(":")[0]  # remove port if present
        if not host:
            return False

        # 3. SSRF & Internal Network Guardrails: reject loopback, private, and cloud metadata IPs
        if host in ("localhost", "127.0.0.1", "0.0.0.0", "169.254.169.254", "::1"):
            return False
        if host.startswith("10.") or host.startswith("192.168.") or (host.startswith("172.") and host.split(".")[1].isdigit() and 16 <= int(host.split(".")[1]) <= 31):
            return False

        # 4. Block spam aggregators, redirect loops, and low-quality scrapers
        blocked_aggregators = (
            "bebee.com", "jooble.org", "neuvoo.com", "talent.com", "jobted.com",
            "jobrapid.com", "adzuna.com", "careerjet.com", "learn4good.com",
            "postjobfree.com", "whatjobs.com", "ziprecruiter.com", "clickajob.com"
        )
        if any(agg in host for agg in blocked_aggregators):
            return False

        path = parsed.path.rstrip("/")
        path_segments = [seg for seg in path.split("/") if seg]
    except Exception:
        return False

    # 5. Reject general directory / category / landing page tokens
    bad_tokens = (
        "/earlycareers", "/early-careers", "/students", "/university-recruiting",
        "/all-jobs", "/search-results", "/job-search", "/search/jobs",
        "/categories/", "/category/", "/role/", "/location/", "/salaries",
        "/hiring-data", "/jobs-in-", "/locations/", "/internships", "/internship-jobs"
    )
    if any(token in path.lower() for token in bad_tokens):
        return False

    # 6. Wellfound (AngelList): reject directory, category, location, and search pages
    if "wellfound.com" in host:
        if any(bad in path.lower() for bad in ("/role/", "/location/", "/remote", "/salaries", "/hiring-data", "/jobs-in-", "/r/")):
            return False
        if re.search(r"^/jobs/\d+", path) or re.search(r"^/l/[a-zA-Z0-9_-]+", path) or re.search(r"^/company/[^/]+/jobs/\d+", path):
            return True
        return False

    # 7. Naukri: reject search, city, skill category listings
    if "naukri.com" in host:
        if "job-listings" in path:
            return True
        return False

    # 8. Workday: reject search/overview pages, must have specific /job/ path
    if "myworkdayjobs.com" in host or "workdayjobs.com" in host or "workday.com" in host:
        if "/job/" in path:
            return True
        return False

    # 9. Lever: must have /company/job-uuid (at least 2 segments)
    if "lever.co" in host:
        if len(path_segments) >= 2:
            return True
        return False

    # 10. Greenhouse: must have /company/jobs/job-id
    if "greenhouse.io" in host:
        if len(path_segments) >= 2 and any(seg.isdigit() for seg in path_segments):
            return True
        if len(path_segments) >= 3:
            return True
        return False

    # 11. Ashby: must have /company/job-id
    if "ashbyhq.com" in host:
        if len(path_segments) >= 2:
            return True
        return False

    # 12. Workable: must have /company/j/job-id
    if "workable.com" in host:
        if len(path_segments) >= 3 or "/j/" in path:
            return True
        return False

    # 13. SmartRecruiters: must have /company/job-id
    if "smartrecruiters.com" in host:
        if len(path_segments) >= 2:
            return True
        return False

    # 14. Jobvite: must have /job/ or /jobs/ with id
    if "jobvite.com" in host:
        if "/job/" in path or "/jobs/" in path:
            return True
        return False

    # 15. Cutshort
    if "cutshort.io" in host:
        if "/job/" in path:
            return True
        return False

    # 16. Instahyre
    if "instahyre.com" in host:
        if "/job-" in path or "/candidate/opportunity" in path or "/jobs/" in path:
            return True
        return False

    # 17. Work at a Startup / YC
    if "workatastartup.com" in host:
        if re.search(r"^/jobs/\d+", path):
            return True
        return False
    if "ycombinator.com" in host:
        if "/jobs/" in path and len(path_segments) >= 3:
            return True
        return False

    # 18. Known aggregators (reactjobs, remoterocketship, remoteok, weworkremotely, himalayas)
    if any(agg in host for agg in ("reactjobs.io", "remoterocketship.com", "remoteok.com", "weworkremotely.com", "himalayas.app")):
        if any(bad in path.lower() for bad in ("/jobs/next", "/jobs/react", "/jobs/remote", "/categories/", "/country/", "/skills/", "/entry-level")):
            return False
        if len(path_segments) < 3 and not any(char.isdigit() for char in path):
            return False

    # 19. General indicator check for company sites
    job_indicators = [
        "recruitee.com",
        "bamboohr.com",
        "breezy.hr",
        "jazzhr.com",
        "/careers",
        "/jobs",
        "/apply",
        "/openings",
    ]
    if not any(ind in url_lower for ind in job_indicators):
        return False

    # Reject obvious directory endings or search aggregations
    bad_endings = ("-jobs", "-jobs/", "/jobs", "/jobs/", "/careers", "/careers/", "/search", "/search/", "/openings", "/openings/", "/positions", "/positions/")
    if any(path.endswith(end) for end in bad_endings):
        return False
    if re.search(r"/\d+[-_]jobs", path) or re.search(r"-jobs-in-", path):
        return False

    return True


def _is_likely_job_url(url: str) -> bool:
    """Quick check if a URL looks like a valid individual job posting."""
    return is_valid_individual_job_url(url)


def discover_with_tavily(
    config: Config,
    *,
    min_exp: int = 1,
    max_exp: int = 1,
    max_queries: int | None = None,
    max_results_per_query: int = 20,
) -> list[Job]:
    """Discover jobs using Tavily search API filtered by experience range and policy rules."""
    if not config.ai.has_tavily:
        logger.warning("Tavily API key not configured. Skipping Tavily discovery.")
        return []

    from pipeline.normalize import infer_platform

    client = _create_tavily_client(config.ai.tavily_api_key)
    jobs: list[Job] = []
    seen_urls: set[str] = set()

    queries = build_experience_queries(min_exp, max_exp)
    if max_queries:
        queries = queries[:max_queries]

    from concurrent.futures import ThreadPoolExecutor, as_completed

    def _run_single_query(idx_query: tuple[int, str]) -> list[dict]:
        idx, q = idx_query
        logger.info("Running Tavily query %d/%d (%d-%d YOE): %s", idx, len(queries), min_exp, max_exp, q[:80])
        try:
            response = client.search(
                query=q,
                search_depth="basic",
                max_results=max_results_per_query,
                include_answer=False,
            )
            return response.get("results", [])
        except Exception:
            logger.exception("Tavily query %d failed: %s", idx, q[:60])
            return []

    raw_results: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(5, max(1, len(queries)))) as pool:
        futures = [pool.submit(_run_single_query, (i, q)) for i, q in enumerate(queries, 1)]
        for fut in as_completed(futures):
            raw_results.extend(fut.result())

    for result in raw_results:
        url = result.get("url", "").strip()
        if not url or url in seen_urls:
            continue

        # Strict rejection of LinkedIn
        if "linkedin.com" in url.lower() or "linkedin" in url.lower():
            continue

        if not _is_likely_job_url(url):
            continue

        title = result.get("title", "").strip()
        content = result.get("content", "").strip()

        if "linkedin" in title.lower():
            continue

        if not _is_matching_experience(title, content, url=url):
            continue

        if not _is_matching_role(title, content):
            continue

        seen_urls.add(url)

        job = Job(
            source="Tavily",
            title=_extract_title(title, url),
            company=_extract_company(title, url),
            location=_extract_location(content, title),
            url=url,
            platform=infer_platform(url),
            notes=f"Tavily snippet ({min_exp}-{max_exp} YOE): {content[:200]}",
            status=JobStatus.RAW,
            discovered_at=datetime.now(),
        )
        jobs.append(job)

    logger.info("Tavily discovery found %d raw jobs from %d queries", len(jobs), len(queries))
    return jobs


def _extract_company(title: str, url: str) -> str:
    """Try to extract company name from title or URL."""
    # Common pattern: "Role at Company" or "Company - Role"
    if " at " in title:
        return title.split(" at ", 1)[1].strip().split(" - ")[0].strip()
    if " - " in title:
        parts = title.split(" - ")
        # For Lever URLs, company is usually the first path segment
        return parts[0].strip()

    # From URL: extract from Lever/Ashby/Greenhouse paths
    url_lower = url.lower()
    if "lever.co/" in url_lower:
        path = url.split("lever.co/", 1)[1]
        return path.split("/")[0].replace("-", " ").title()
    if "ashbyhq.com/" in url_lower:
        path = url.split("ashbyhq.com/", 1)[1]
        return path.split("/")[0].replace("-", " ").title()
    if "greenhouse.io/" in url_lower:
        path = url.split("greenhouse.io/", 1)[1]
        return path.split("/")[0].replace("-", " ").title()

    return ""


def _extract_title(title: str, url: str) -> str:
    """Extract role title from the page title."""
    # Remove company suffixes
    for sep in [" at ", " — ", " | ", " – "]:
        if sep in title:
            title = title.split(sep)[0].strip()
            break
    # Remove common prefixes
    for prefix in ["Apply for ", "Job: ", "Career: "]:
        if title.startswith(prefix):
            title = title[len(prefix):]
    return title.strip()


def _extract_location(content: str, title: str) -> str:
    """Try to extract location from content or title."""
    text = f"{title} {content}".lower()

    # Check for known Indian cities/states using word boundaries (avoids 'Indiana')
    india_cities = [
        "bengaluru", "bangalore", "delhi", "new delhi", "ncr", "hyderabad",
        "chennai", "mumbai", "pune", "goa", "noida", "gurgaon", "gurugram",
        "kolkata", "ahmedabad", "kochi", "cochin", "jaipur", "chandigarh",
        "coimbatore", "indore", "surat", "vadodara", "kerala", "karnataka",
        "maharashtra", "telangana", "tamil nadu", "haryana",
    ]
    found = []
    for city in india_cities:
        if re.search(r"\b" + re.escape(city) + r"\b", text):
            found.append(city.title())

    if re.search(r"\bindia\b", text) and not re.search(r"\bindiana\b", text):
        if "India" not in found:
            found.append("India")

    # Check for foreign indicators
    foreign_locs = [
        "united states", "usa", "canada", "germany", "united kingdom",
        "london", "berlin", "toronto", "vancouver", "san francisco",
        "new york", "brazil", "australia", "singapore", "nebraska", "indiana",
        "poland", "ireland", "spain", "portugal", "netherlands",
    ]
    foreign_found = []
    for floc in foreign_locs:
        if re.search(r"\b" + re.escape(floc) + r"\b", text):
            foreign_found.append(floc.title())

    if found:
        if "remote" in text:
            return f"{', '.join(found[:2])} Remote"
        return ", ".join(found[:2])

    if foreign_found:
        if "remote" in text:
            return f"{', '.join(foreign_found[:2])} Remote"
        return ", ".join(foreign_found[:2])

    if "remote" in text:
        return "Remote"

    return ""


def write_raw_jobs_csv(jobs: list[Job], output_path: Path) -> int:
    """Write discovered jobs to raw_jobs.csv.

    Appends to existing file if it exists.

    Args:
        jobs: List of Job objects to write.
        output_path: Path to the raw_jobs.csv file.

    Returns:
        Number of jobs written.
    """
    output_path.parent.mkdir(parents=True, exist_ok=True)

    fieldnames = [
        "source", "company", "title", "location", "url", "platform",
        "role_family", "seniority", "remote_type", "fit_score", "status", "notes",
    ]

    # Check if file exists and has content
    file_exists = output_path.is_file() and output_path.stat().st_size > 0

    with output_path.open("a", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        if not file_exists:
            writer.writeheader()

        for job in jobs:
            writer.writerow({
                "source": job.source,
                "company": job.company,
                "title": job.title,
                "location": job.location,
                "url": job.url,
                "platform": job.platform,
                "role_family": job.role_family,
                "seniority": job.seniority,
                "remote_type": job.remote_type,
                "fit_score": job.fit_score,
                "status": job.status,
                "notes": job.notes,
            })

    logger.info("Wrote %d jobs to %s", len(jobs), output_path)
    return len(jobs)


def run_discovery(
    config: Config,
    summary: RunSummary | None = None,
    min_exp: int = 1,
    max_exp: int = 1,
) -> list[Job]:
    """Run the full discovery pipeline filtered by experience constraints."""
    all_jobs: list[Job] = []

    # Phase 1: Tavily discovery with experience constraints
    tavily_jobs = discover_with_tavily(config, min_exp=min_exp, max_exp=max_exp)
    all_jobs.extend(tavily_jobs)

    if summary:
        summary.raw_discovered = len(all_jobs)

    logger.info("Discovery complete: %d total raw jobs (%d-%d YOE)", len(all_jobs), min_exp, max_exp)
    return all_jobs
