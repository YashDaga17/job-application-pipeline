"""Enhanced job normalization with AI-powered scoring.

Upgraded version of the original normalize_jobs.py with:
- Pydantic model validation
- AI-powered fit scoring via Gemini
- Expanded platform detection
- Fuzzy company name matching for dedupe
- Tracker integration to skip already-applied jobs
"""

from __future__ import annotations

import csv
import json
import logging
import re
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from pipeline.ai_clients import ModelRouter
from pipeline.models import ApplyMode, Job, JobStatus, Platform
from pipeline.scorer import score_deterministic, score_jobs

logger = logging.getLogger(__name__)


TRACKING_KEYS = {
    "lever-origin", "lever-source", "gh_src", "source",
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
}


def clean_text(value: object) -> str:
    """Collapse whitespace and strip a value."""
    return re.sub(r"\s+", " ", str(value or "").strip())


def canonicalize_url(url: str) -> str:
    """Normalize a job URL for deduplication."""
    url = clean_text(url)
    if not url:
        return ""
    parsed = urlparse(url if "://" in url else f"https://{url}")
    netloc = parsed.netloc.lower()
    if netloc.startswith("www."):
        netloc = netloc[4:]
    path = re.sub(r"/+", "/", parsed.path or "/").rstrip("/")
    if path.endswith("/apply"):
        path = path[: -len("/apply")]
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k not in TRACKING_KEYS and not k.startswith("utm_")
    ]
    query = urlencode(query_pairs)
    return urlunparse(("https", netloc, path, "", query, ""))


def infer_platform(url: str, given: str = "") -> str:
    """Detect the ATS/portal platform from a URL or given value."""
    host = urlparse(url if "://" in url else f"https://{url}").netloc.lower()
    platform_map = {
        "lever.co": Platform.LEVER,
        "greenhouse": Platform.GREENHOUSE,
        "ashbyhq": Platform.ASHBY,
        "workable": Platform.WORKABLE,
        "myworkdayjobs": Platform.WORKDAY,
        "workdayjobs": Platform.WORKDAY,
        "workday.com": Platform.WORKDAY,
        "recruitee": Platform.RECRUITEE,
        "bamboohr": Platform.BAMBOOHR,
        "breezy.hr": Platform.BREEZY,
        "jazzhr": Platform.JAZZHR,
        "wellfound": Platform.WELLFOUND,
        "cutshort": Platform.CUTSHORT,
        "naukri": Platform.NAUKRI,
        "instahyre": Platform.INSTAHYRE,
        "glassdoor": Platform.GLASSDOOR,
        "indeed": Platform.INDEED,
        "linkedin": Platform.LINKEDIN,
    }
    for key, platform in platform_map.items():
        if key in host:
            return platform.value
    if given and clean_text(given).lower() not in {"company site", "other", "unknown", ""}:
        return clean_text(given)
    return Platform.COMPANY_SITE.value


def infer_role_family(title: str, given: str = "") -> str:
    """Classify a job title into a role family."""
    if given:
        return clean_text(given).lower()
    t = title.lower()
    if any(k in t for k in ("frontend", "front-end", "front end")):
        return "frontend"
    if any(k in t for k in ("full stack", "full-stack", "fullstack")):
        return "full-stack"
    if any(k in t for k in ("ai", "ml", "machine learning", "generative")):
        return "ai-engineer"
    if "product" in t and ("engineer" in t or "intern" in t):
        return "product"
    if "founding" in t:
        return "founding-engineer"
    if any(k in t for k in ("backend", "back-end", "back end")):
        return "backend"
    if any(k in t for k in ("test", "qa", "automation")):
        return "test-automation"
    if any(k in t for k in ("software engineer", "sde", "developer")):
        return "software-engineer"
    return "other"


def infer_seniority(title: str, given: str = "") -> str:
    """Classify seniority from a job title."""
    if given:
        return clean_text(given).lower()
    t = title.lower()
    if "intern" in t:
        return "intern"
    if any(k in t for k in ("sde i", "software engineer i", "junior", "sde 1", "engineer i")):
        return "junior"
    if any(k in t for k in ("senior", "sr.", "sr ")):
        return "senior"
    if any(k in t for k in ("staff", "principal", "lead", "architect")):
        return "staff"
    if any(k in t for k in ("sde ii", "engineer ii", "sde 2", "software engineer ii")):
        return "mid"
    return "unknown"


def infer_remote_type(text: str, given: str = "") -> str:
    """Classify work mode from text."""
    if given:
        return clean_text(given).lower()
    t = text.lower()
    if "remote" in t:
        return "remote"
    if "hybrid" in t:
        return "hybrid"
    if any(k in t for k in ("onsite", "on-site", "in-office")):
        return "onsite"
    return "unknown"


def infer_apply_mode(platform: str) -> str:
    """Determine apply mode from platform."""
    direct_ats = {
        Platform.LEVER.value, Platform.GREENHOUSE.value, Platform.ASHBY.value,
        Platform.WORKABLE.value, Platform.WORKDAY.value, Platform.RECRUITEE.value,
        Platform.BAMBOOHR.value, Platform.BREEZY.value, Platform.JAZZHR.value,
    }
    portal_quick = {
        Platform.NAUKRI.value, Platform.INDEED.value, Platform.WELLFOUND.value,
        Platform.CUTSHORT.value, Platform.INSTAHYRE.value, Platform.GLASSDOOR.value,
    }
    if platform in direct_ats:
        return ApplyMode.DIRECT_ATS.value
    if platform in portal_quick:
        return ApplyMode.PORTAL_QUICK_APPLY.value
    return ApplyMode.BROWSER_REVIEW.value


# ---------------------------------------------------------------------------
# URL & title validation helpers
# ---------------------------------------------------------------------------

# UUID pattern: 8-4-4-4-12 hex chars
_UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)

# ATS listing page patterns: these URLs are company career pages, not individual jobs
_LISTING_PAGE_HOSTS = {
    "jobs.lever.co",
    "boards.greenhouse.io",
    "jobs.ashbyhq.com",
}


def _is_listing_page_url(url: str) -> bool:
    """Check if a URL is a directory/search listing page rather than a specific individual job posting."""
    from pipeline.discovery import is_valid_individual_job_url
    return not is_valid_individual_job_url(url)


def _clean_job_title(title: str, company: str) -> str:
    """Clean a job title:
    - Strip 'Company - ' or 'Company — ' prefix
    - Strip ' - Lever', ' - Greenhouse' etc. suffixes
    """
    if not title:
        return title

    # Strip ATS suffixes like '- Lever', '- Greenhouse' FIRST (they're appended by the platform)
    for ats_suffix in (" - Lever", " - Greenhouse", " - Ashby", " - Workable"):
        if title.endswith(ats_suffix):
            title = title[:-len(ats_suffix)].strip()

    # Then strip 'Company - Title' prefix
    if company:
        for sep in (" - ", " — ", " – ", ": "):
            prefix = f"{company}{sep}"
            if title.startswith(prefix):
                title = title[len(prefix):].strip()
                break

    return title


def normalize_row(row: dict[str, str]) -> Job:
    """Normalize a raw CSV row into a validated Job model."""
    url = clean_text(row.get("url") or row.get("link") or row.get("href") or "")
    company = clean_text(row.get("company", ""))
    title = clean_text(row.get("title", ""))
    location = clean_text(row.get("location", ""))
    notes = clean_text(row.get("notes", ""))
    platform = infer_platform(url, row.get("platform", ""))

    # Clean title — strip company prefix and ATS suffixes
    title = _clean_job_title(title, company)

    return Job(
        source=clean_text(row.get("source", "")),
        company=company,
        title=title,
        location=location,
        url=url,
        canonical_url=canonicalize_url(url),
        platform=platform,
        role_family=infer_role_family(title, row.get("role_family", "")),
        seniority=infer_seniority(title, row.get("seniority", "")),
        remote_type=infer_remote_type(f"{title} {location} {notes}", row.get("remote_type", "")),
        fit_score=int(row.get("fit_score") or 0) or 50,
        status=row.get("status", "") or JobStatus.QUEUED.value,
        notes=notes,
        apply_mode=infer_apply_mode(platform),
    )


def read_input_file(path: Path) -> list[dict[str, str]]:
    """Read raw jobs from CSV or JSON file."""
    if path.suffix.lower() == ".json":
        data = json.loads(path.read_text())
        if isinstance(data, dict):
            data = data.get("jobs", data.get("results", []))
        return [dict(item) for item in data]
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def dedupe_jobs(jobs: list[Job]) -> list[Job]:
    """Remove duplicate jobs by canonical URL, then by company+title+location.

    Args:
        jobs: List of jobs to deduplicate.

    Returns:
        Deduplicated list, sorted by fit score descending.
    """
    seen: set[str] = set()
    output: list[Job] = []

    for job in jobs:
        key = job.dedupe_key()
        if key in seen:
            continue
        seen.add(key)
        output.append(job)

    # Try fuzzy company name matching for remaining potential dupes
    try:
        from thefuzz import fuzz

        final: list[Job] = []
        for job in output:
            is_dupe = False
            for existing in final:
                if (
                    fuzz.ratio(job.company.lower(), existing.company.lower()) > 85
                    and fuzz.ratio(job.title.lower(), existing.title.lower()) > 80
                ):
                    is_dupe = True
                    break
            if not is_dupe:
                final.append(job)
        output = final
    except ImportError:
        logger.debug("thefuzz not available, skipping fuzzy dedupe")

    output.sort(key=lambda j: j.display_score, reverse=True)
    removed = len(jobs) - len(output)
    if removed:
        logger.info("Dedupe removed %d duplicates (%d → %d)", removed, len(jobs), len(output))
    return output


def filter_tracked(jobs: list[Job], tracker_path: Path | None) -> tuple[list[Job], int]:
    """Remove jobs that already appear in the application tracker.

    Args:
        jobs: Jobs to filter.
        tracker_path: Path to application_tracker.md.

    Returns:
        Tuple of (filtered jobs, number removed).
    """
    if tracker_path is None or not tracker_path.is_file():
        return jobs, 0

    text = tracker_path.read_text(errors="ignore")

    # Extract canonical URLs from tracker
    tracker_urls = {
        canonicalize_url(match.rstrip(".,);]"))
        for match in re.findall(r"https?://[^\s<>)\]]+", text)
    }
    tracker_urls.discard("")

    # Also extract company+title pairs for non-URL matching
    tracker_lines = [clean_text(line).lower() for line in text.splitlines()]

    kept: list[Job] = []
    for job in jobs:
        # URL match
        if job.canonical_url and job.canonical_url in tracker_urls:
            continue
        # Company+title match
        company = job.company.lower()
        title = job.title.lower()
        if company and title and any(company in line and title in line for line in tracker_lines):
            continue
        kept.append(job)

    removed = len(jobs) - len(kept)
    if removed:
        logger.info("Tracker filter removed %d already-applied jobs", removed)
    return kept, removed


def filter_linkedin(jobs: list[Job], include: bool = False) -> tuple[list[Job], int]:
    """Exclude LinkedIn jobs unless explicitly included."""
    if include:
        return jobs, 0
    kept = [
        j for j in jobs
        if j.platform != Platform.LINKEDIN.value
        and "linkedin.com" not in (j.url or "").lower()
        and "linkedin.com" not in (j.canonical_url or "").lower()
    ]
    removed = len(jobs) - len(kept)
    return kept, removed


def write_deduped_csv(jobs: list[Job], output_path: Path) -> None:
    """Write deduplicated jobs to CSV."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "source", "company", "title", "location", "url", "canonical_url",
        "platform", "role_family", "seniority", "remote_type", "fit_score",
        "ai_score", "ai_reason", "status", "notes", "apply_mode",
    ]
    with output_path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for job in jobs:
            writer.writerow({
                "source": job.source,
                "company": job.company,
                "title": job.title,
                "location": job.location,
                "url": job.url,
                "canonical_url": job.canonical_url,
                "platform": job.platform,
                "role_family": job.role_family,
                "seniority": job.seniority,
                "remote_type": job.remote_type,
                "fit_score": job.fit_score,
                "ai_score": job.ai_score or "",
                "ai_reason": job.ai_reason,
                "status": job.status,
                "notes": job.notes,
                "apply_mode": job.apply_mode,
            })
    logger.info("Wrote %d deduped jobs to %s", len(jobs), output_path)


def write_ready_queue(jobs: list[Job], output_path: Path, limit: int = 80) -> None:
    """Write top-ranked jobs to ready_to_apply_queue.md."""
    output_path.parent.mkdir(parents=True, exist_ok=True)

    def md(v: str) -> str:
        return clean_text(v).replace("|", "/")

    lines = [
        "# Ready To Apply Queue",
        "",
        "Jobs here have passed normalization, duplicate checks, tracker checks, and scoring. Apply from top to bottom.",
        "",
        "| Rank | Company | Role | Location | Platform | URL | Apply Mode | Score | AI Score | Status |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]

    for rank, job in enumerate(jobs[:limit], start=1):
        ai = str(job.ai_score) if job.ai_score is not None else "-"
        lines.append(
            f"| {rank} | {md(job.company)} | {md(job.title)} | {md(job.location)} "
            f"| {md(job.platform)} | {md(job.url)} | {job.apply_mode} "
            f"| {job.fit_score} | {ai} | ready |"
        )

    lines.extend([
        "",
        "## Rules",
        "",
        "- Add only jobs that are ready for browser submission or quick manual submission.",
        "- Keep high-confidence, simple-form, direct ATS jobs at the top.",
        "- Move blocked or unclear jobs to `manual_apply_queue.md` or `legal_questions.md`.",
        "- Do not keep duplicates of jobs already in `application_tracker.md`.",
    ])

    output_path.write_text("\n".join(lines) + "\n")
    logger.info("Wrote %d jobs to ready queue: %s", min(limit, len(jobs)), output_path)


def write_batches(
    jobs: list[Job],
    output_dir: Path,
    batch_size: int = 5,
) -> list[dict]:
    """Split jobs into batch files for application agents."""
    batches_dir = output_dir / "batches"
    batches_dir.mkdir(parents=True, exist_ok=True)

    def md(v: str) -> str:
        return clean_text(v).replace("|", "/")

    manifest = []
    for index in range(0, len(jobs), batch_size):
        batch_rows = jobs[index : index + batch_size]
        batch_number = index // batch_size + 1
        path = batches_dir / f"batch_{batch_number:03d}.md"

        lines = [
            f"# Batch {batch_number:03d}",
            "",
            "| # | Company | Title | Location | Fit | AI | Platform | URL | Apply Mode | Notes |",
            "|---|---|---|---|---:|---:|---|---|---|---|",
        ]
        for offset, job in enumerate(batch_rows, start=1):
            ai = str(job.ai_score) if job.ai_score is not None else "-"
            lines.append(
                f"| {offset} | {md(job.company)} | {md(job.title)} | {md(job.location)} "
                f"| {job.fit_score} | {ai} | {md(job.platform)} | {md(job.url)} "
                f"| {job.apply_mode} | {md(job.notes)} |"
            )

        path.write_text("\n".join(lines) + "\n")
        manifest.append({"batch": batch_number, "path": str(path), "count": len(batch_rows)})

    manifest_path = output_dir / "batch_manifest.json"
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n")
    logger.info("Created %d batch files in %s", len(manifest), batches_dir)
    return manifest


# 1. Native Indian ATS platforms (100% Indian jobs)
INDIAN_PLATFORMS = ("naukri", "instahyre", "cutshort", "hirist", "iimjobs")

# 2. Indian Cities, Tech Hubs, States, Regions (Regex with word boundaries to avoid 'Indiana')
INDIA_LOCATION_REGEX = re.compile(
    r"\b("
    r"india|bengaluru|bangalore|hyderabad|pune|mumbai|delhi|new\s+delhi|ncr|"
    r"gurugram|gurgaon|noida|greater\s+noida|chennai|madras|kolkata|calcutta|"
    r"ahmedabad|kochi|cochin|trivandrum|thiruvananthapuram|jaipur|chandigarh|"
    r"coimbatore|indore|surat|vadodara|baroda|nagpur|bhopal|visakhapatnam|vizag|"
    r"mysore|mysuru|mangalore|mangaluru|mohali|hubli|hubballi|dehradun|nashik|nasik|"
    r"goa|panaji|kerala|karnataka|maharashtra|telangana|tamil\s+nadu|tamilnadu|"
    r"haryana|uttar\s+pradesh|gujarat|rajasthan|punjab|west\s+bengal|odisha|bhubaneswar|"
    r"work\s+from\s+home\s*-\s*india|anywhere\s+in\s+india|india\s+remote|remote\s*-\s*india|"
    r"remote\s*\(\s*india\s*\)|remote,\s*india|india\s*\(\s*remote\s*\)|india,\s*remote|"
    r"remote\s+in\s+india|remote\s+across\s+india|india-based|based\s+in\s+india|"
    r"resident\s+of\s+india|apac\s*\(\s*india\s*\)|apac\s*-\s*india|asia\s*\(\s*india\s*\)"
    r")\b",
    re.IGNORECASE,
)

# 3. Foreign Country/State/City/Region Exclusions (Regex with word boundaries)
FOREIGN_LOCATION_REGEX = re.compile(
    r"\b("
    # US Cities & Regions
    r"united\s+states|usa|u\.s\.a?|us\s+remote|remote\s*-\s*us|remote\s*\(\s*us\s*\)|remote\s+us|"
    r"us\s+only|us\s+based|us\s+time\s*zone|north\s+america|"
    r"san\s+francisco|sf\s+bay|bay\s+area|silicon\s+valley|san\s+jose|los\s+angeles|san\s+diego|"
    r"seattle|austin|dallas|houston|boston|chicago|denver|boulder|atlanta|miami|tampa|orlando|"
    r"charlotte|raleigh|philadelphia|pittsburgh|phoenix|portland|salt\s+lake\s+city|minneapolis|"
    r"detroit|las\s+vegas|nashville|richmond|"
    # US States
    r"alabama|alaska|arizona|arkansas|california|colorado|connecticut|delaware|florida|georgia|"
    r"hawaii|idaho|illinois|indiana|iowa|kansas|kentucky|louisiana|maine|maryland|massachusetts|"
    r"michigan|minnesota|mississippi|missouri|montana|nebraska|nevada|new\s+hampshire|new\s+jersey|"
    r"new\s+mexico|new\s+york|north\s+carolina|north\s+dakota|ohio|oklahoma|oregon|pennsylvania|"
    r"rhode\s+island|south\s+carolina|south\s+dakota|tennessee|texas|utah|vermont|virginia|"
    r"washington|west\s+virginia|wisconsin|wyoming|"
    # US Postal Abbreviations
    r",\s*(?:ca|ny|tx|wa|ma|il|co|fl|nc|pa|ga|va|oh|nj|or|az|mi|mn|mo|tn|md|wi|ky|sc|al|ok|ct|ut|nv|ia|ar|ms|ks|nm|ne|id|wv|hi|nh|me|mt|ri|de|sd|nd|ak|vt|wy)\b|"
    # US Visa / Auth
    r"us\s+citizen|green\s+card|w2\s+only|no\s+c2c|corp-to-corp|authorized\s+to\s+work\s+in\s+the\s+u\.?s\.?|"
    r"must\s+be\s+located\s+in\s+the\s+u\.?s\.?|must\s+reside\s+in\s+the\s+u\.?s\.?|us\s+work\s+authorization|"
    # Canada
    r"canada|toronto|vancouver|montreal|ottawa|calgary|edmonton|waterloo|ontario|british\s+columbia|"
    r"quebec|canada\s+remote|remote\s*-\s*canada|remote\s*\(\s*canada\s*\)|"
    # UK & Europe
    r"united\s+kingdom|uk|u\.k\.|great\s+britain|london|manchester|birmingham|edinburgh|bristol|"
    r"cambridge|oxford|england|scotland|uk\s+remote|remote\s*-\s*uk|uk\s+right\s+to\s+work|"
    r"ireland|dublin|germany|berlin|munich|frankfurt|hamburg|france|paris|netherlands|amsterdam|"
    r"rotterdam|switzerland|zurich|geneva|sweden|stockholm|norway|oslo|denmark|copenhagen|finland|"
    r"helsinki|poland|warsaw|krakow|spain|madrid|barcelona|portugal|lisbon|porto|italy|rome|milan|"
    r"austria|vienna|belgium|brussels|czech|prague|romania|bucharest|estonia|tallinn|hungary|"
    r"budapest|greece|athens|europe|european\s+union|eu\s+remote|emea|"
    # Asia-Pacific & Others
    r"singapore|japan|tokyo|australia|sydney|melbourne|brisbane|new\s+zealand|auckland|hong\s+kong|"
    r"taiwan|taipei|south\s+korea|seoul|philippines|manila|vietnam|indonesia|jakarta|malaysia|"
    r"kuala\s+lumpur|thailand|bangkok|uae|dubai|abu\s+dhabi|saudi\s+arabia|riyadh|israel|tel\s+aviv|"
    r"south\s+africa|brazil|sao\s+paulo|mexico|mexico\s+city|argentina|buenos\s+aires|colombia|bogota|"
    r"chile|santiago|latam"
    r")\b",
    re.IGNORECASE,
)

# 4. Explicit Worldwide/Global Remote (without foreign constraints)
GLOBAL_REMOTE_REGEX = re.compile(
    r"\b(worldwide|global\s+remote|anywhere\s+in\s+the\s+world|work\s+from\s+anywhere)\b",
    re.IGNORECASE,
)


def is_india_job(j: Job) -> bool:
    """Determine with high precision whether a job is based in India or offers India-friendly remote work."""
    # 1. Native Indian ATS platforms are 100% India
    if any(p in j.platform.lower() for p in INDIAN_PLATFORMS):
        return True

    location_str = (j.location or "").strip()
    notes_str = (j.notes or "").strip()
    title_str = (j.title or "").strip()
    company_str = (j.company or "").strip()
    url_str = (j.url or "").strip()

    loc_search = f"{location_str} {notes_str} {title_str} {company_str} {url_str}"

    has_india = bool(INDIA_LOCATION_REGEX.search(loc_search))
    has_foreign = bool(FOREIGN_LOCATION_REGEX.search(loc_search))

    if has_india:
        if has_foreign:
            # If both India and a foreign indicator are in the text (e.g. multinational company listing):
            # Prioritize the explicit location field
            if INDIA_LOCATION_REGEX.search(location_str) or INDIA_LOCATION_REGEX.search(title_str):
                return True
            if FOREIGN_LOCATION_REGEX.search(location_str) and not INDIA_LOCATION_REGEX.search(location_str):
                return False
        return True

    if has_foreign:
        return False

    # Check for verified worldwide remote with zero foreign restrictions
    if GLOBAL_REMOTE_REGEX.search(loc_search):
        return True

    # Unknown, ambiguous, or blank location on global ATS -> reject under strict India-only mode
    return False


def filter_india_jobs(jobs: list[Job], india_only: bool = True) -> tuple[list[Job], int]:
    """Filter jobs to retain only verified India / India-Remote locations."""
    if not india_only:
        return jobs, 0

    kept = [j for j in jobs if is_india_job(j)]
    removed = len(jobs) - len(kept)
    if removed:
        logger.info("India location filter removed %d non-India jobs (%d → %d)", removed, len(jobs), len(kept))
    return kept, removed


def run_normalize(
    input_path: Path,
    output_dir: Path,
    tracker_path: Path | None = None,
    *,
    batch_size: int = 5,
    max_jobs: int = 100,
    ready_limit: int = 80,
    include_linkedin: bool = False,
    india_only: bool = True,
    router: ModelRouter | None = None,
    use_ai_scoring: bool = False,
) -> dict:
    """Run the full normalization pipeline."""
    # Read and normalize
    raw_rows = read_input_file(input_path)
    jobs = [normalize_row(row) for row in raw_rows]
    total_raw = len(jobs)

    # Filter out listing-page URLs (company career pages, not job postings)
    before_url_filter = len(jobs)
    jobs = [
        j for j in jobs
        if not _is_listing_page_url(j.url)
        and not (j.title and j.company and j.title.strip().lower() == j.company.strip().lower())
    ]
    url_filtered = before_url_filter - len(jobs)
    if url_filtered:
        logger.info("Filtered %d listing-page URLs (not individual job postings)", url_filtered)

    # Filter out non-matching roles and senior experience
    from pipeline.discovery import _is_matching_role, _is_matching_experience
    before_role_filter = len(jobs)
    jobs = [
        j for j in jobs
        if _is_matching_role(f"{j.title} {j.company}", j.notes)
        and _is_matching_experience(f"{j.title} {j.company}", j.notes, url=j.url)
    ]
    role_filtered = before_role_filter - len(jobs)
    if role_filtered:
        logger.info("Filtered %d non-matching roles or senior positions", role_filtered)

    # Filter LinkedIn
    jobs, linkedin_excluded = filter_linkedin(jobs, include_linkedin)

    # Filter India locations
    jobs, india_excluded = filter_india_jobs(jobs, india_only)

    # Dedupe
    jobs = dedupe_jobs(jobs)
    after_dedupe = len(jobs)

    # Filter already tracked
    jobs, tracker_removed = filter_tracked(jobs, tracker_path)

    # Cap
    jobs = jobs[:max_jobs]

    # Score (deterministic + optional AI)
    jobs = score_jobs(jobs, router=router, use_ai=use_ai_scoring)

    # Write outputs
    write_deduped_csv(jobs, output_dir / "deduped_jobs.csv")
    write_ready_queue(jobs, output_dir / "ready_to_apply_queue.md", ready_limit)
    manifest = write_batches(jobs, output_dir, batch_size)

    summary = {
        "total_raw": total_raw,
        "linkedin_excluded": linkedin_excluded,
        "india_excluded": india_excluded,
        "after_dedupe": after_dedupe,
        "tracker_removed": tracker_removed,
        "final_count": len(jobs),
        "batches": len(manifest),
        "ready_queue_size": min(ready_limit, len(jobs)),
    }

    logger.info(
        "Normalize complete: raw=%d dedupe=%d tracked=%d final=%d batches=%d",
        total_raw, after_dedupe - total_raw + linkedin_excluded,
        tracker_removed, len(jobs), len(manifest),
    )
    return summary
