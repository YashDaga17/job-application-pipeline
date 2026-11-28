"""Pydantic data models for the job application pipeline.

Replaces loose CSV dicts with validated, typed models for jobs,
application results, batches, and run summaries.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator


class JobStatus(str, Enum):
    """Status of a job in the pipeline."""

    RAW = "raw"
    QUEUED = "queued"
    SUBMITTED = "submitted"
    BLOCKED = "blocked"
    SKIPPED = "skipped"
    DUPLICATE = "duplicate"
    NEEDS_USER_INPUT = "needs-user-input"
    WIDGET_BLOCKED = "widget-blocked"
    MANUAL = "ready-manual"


class RoleFamily(str, Enum):
    """Normalized role family categories."""

    FRONTEND = "frontend"
    FULL_STACK = "full-stack"
    AI_ENGINEER = "ai-engineer"
    PRODUCT = "product"
    FOUNDING_ENGINEER = "founding-engineer"
    BACKEND = "backend"
    SOFTWARE_ENGINEER = "software-engineer"
    TEST_AUTOMATION = "test-automation"
    OTHER = "other"


class Seniority(str, Enum):
    """Seniority level."""

    INTERN = "intern"
    ENTRY = "entry"
    JUNIOR = "junior"
    MID = "mid"
    SENIOR = "senior"
    STAFF = "staff"
    UNKNOWN = "unknown"


class RemoteType(str, Enum):
    """Work mode."""

    REMOTE = "remote"
    HYBRID = "hybrid"
    ONSITE = "onsite"
    UNKNOWN = "unknown"


class Platform(str, Enum):
    """Job platform / ATS."""

    LEVER = "Lever"
    GREENHOUSE = "Greenhouse"
    ASHBY = "Ashby"
    WORKABLE = "Workable"
    RECRUITEE = "Recruitee"
    BAMBOOHR = "BambooHR"
    BREEZY = "Breezy"
    JAZZHR = "JazzHR"
    WELLFOUND = "Wellfound"
    CUTSHORT = "Cutshort"
    NAUKRI = "Naukri"
    INSTAHYRE = "Instahyre"
    GLASSDOOR = "Glassdoor"
    INDEED = "Indeed"
    LINKEDIN = "LinkedIn"
    WORKDAY = "Workday"
    COMPANY_SITE = "Company site"


class ApplyMode(str, Enum):
    """How to apply for a job."""

    DIRECT_ATS = "direct-ats"
    PORTAL_QUICK_APPLY = "portal-quick-apply"
    BROWSER_REVIEW = "browser-review"
    MANUAL = "manual"


class Job(BaseModel):
    """A single job listing in the pipeline."""

    source: str = ""
    company: str = ""
    title: str = ""
    location: str = ""
    url: str = ""
    canonical_url: str = ""
    platform: str = Platform.COMPANY_SITE.value
    role_family: str = RoleFamily.OTHER.value
    seniority: str = Seniority.UNKNOWN.value
    remote_type: str = RemoteType.UNKNOWN.value
    fit_score: int = Field(default=50, ge=0, le=100)
    status: str = JobStatus.RAW.value
    notes: str = ""
    apply_mode: str = ApplyMode.BROWSER_REVIEW.value

    # AI-generated fields (populated when AI scoring is enabled)
    ai_score: int | None = Field(default=None, ge=0, le=100)
    ai_reason: str = ""

    # Metadata
    discovered_at: datetime | None = None
    posted_date: str = ""

    @field_validator("fit_score", mode="before")
    @classmethod
    def coerce_fit_score(cls, v: object) -> int:
        try:
            val = int(v) if v is not None and v != "" else 50
            return max(0, min(100, val))
        except (ValueError, TypeError):
            return 50

    @field_validator("url", mode="before")
    @classmethod
    def sanitize_url(cls, v: object) -> str:
        s = str(v or "").strip().replace("\r", "").replace("\n", "").replace("\0", "")
        return s[:2048]

    @field_validator("company", "title", mode="before")
    @classmethod
    def sanitize_short_text(cls, v: object) -> str:
        s = str(v or "").strip().replace("\r", " ").replace("\n", " ").replace("\0", "")
        return s[:200]

    @field_validator("location", mode="before")
    @classmethod
    def sanitize_location(cls, v: object) -> str:
        s = str(v or "").strip().replace("\r", " ").replace("\n", " ").replace("\0", "")
        return s[:150]

    @property
    def display_score(self) -> int:
        """Return AI score if available, otherwise the deterministic score."""
        return self.ai_score if self.ai_score is not None else self.fit_score

    def dedupe_key(self) -> str:
        """Generate a dedupe key for this job."""
        if self.canonical_url:
            return self.canonical_url
        return f"{self.company}|{self.title}|{self.location}".lower().strip()

    model_config = ConfigDict(use_enum_values=True)


class ApplicationResult(BaseModel):
    """Result of applying to a single job."""

    job: Job
    status: str = JobStatus.QUEUED.value
    confirmation_url: str = ""
    error_reason: str = ""
    screenshot_path: str = ""
    missing_question: str = ""
    manual_next_step: str = ""
    applied_at: datetime | None = None
    attempt_count: int = 0


class BatchEntry(BaseModel):
    """A single batch in the manifest."""

    batch: int
    path: str
    count: int


class RunSummary(BaseModel):
    """Summary statistics for a pipeline run."""

    run_id: str = ""
    started_at: datetime = Field(default_factory=datetime.now)
    finished_at: datetime | None = None
    mode: str = "low-credit"

    # Discovery
    raw_discovered: int = 0
    after_dedupe: int = 0
    after_tracker_filter: int = 0
    linkedin_excluded: int = 0

    # Application
    submitted: int = 0
    blocked: int = 0
    skipped: int = 0
    needs_user_input: int = 0
    manual_queued: int = 0

    # Errors
    errors: list[str] = Field(default_factory=list)

    @property
    def total_processed(self) -> int:
        return self.submitted + self.blocked + self.skipped + self.needs_user_input

    def to_report(self) -> str:
        """Generate a human-readable run report."""
        duration = ""
        if self.finished_at:
            delta = self.finished_at - self.started_at
            duration = f" ({delta.total_seconds():.0f}s)"

        lines = [
            "┌─────────────────────────────────────────────┐",
            "│          Pipeline Run Summary                │",
            "├─────────────────────────────────────────────┤",
            f"│  Mode:            {self.mode:<26}│",
            f"│  Started:         {self.started_at.strftime('%Y-%m-%d %H:%M'):<26}│",
            f"│  Duration:        {duration.strip() or 'running...':<26}│",
            "├─────────────────────────────────────────────┤",
            f"│  Raw discovered:  {self.raw_discovered:<26}│",
            f"│  After dedupe:    {self.after_dedupe:<26}│",
            f"│  After tracker:   {self.after_tracker_filter:<26}│",
            f"│  LinkedIn excl:   {self.linkedin_excluded:<26}│",
            "├─────────────────────────────────────────────┤",
            f"│  ✓ Submitted:     {self.submitted:<26}│",
            f"│  ✗ Blocked:       {self.blocked:<26}│",
            f"│  ⊘ Skipped:       {self.skipped:<26}│",
            f"│  ? Needs input:   {self.needs_user_input:<26}│",
            f"│  ⇢ Manual queue:  {self.manual_queued:<26}│",
            "└─────────────────────────────────────────────┘",
        ]
        if self.errors:
            lines.append("")
            lines.append("Errors:")
            for err in self.errors[:10]:
                lines.append(f"  • {err}")
        return "\n".join(lines)


# ----- Profile data models -----

class ProfileDetails(BaseModel):
    """Structured user profile loaded from profile_details.md."""

    full_name: str = "Yash Daga"
    email: str = "dagayash7@gmail.com"
    phone: str = "9535417493"
    location: str = "HSR Layout, Bengaluru, Karnataka 560102"
    linkedin: str = "linkedin.com/in/yashdaga17/"
    github: str = "github.com/YashDaga17"
    portfolio: str = "https://yashdaga17.github.io/Portfolio/"
    current_company: str = "Sutra AI"
    current_role: str = "AI Engineer"
    total_experience: str = "1.3 years"
    notice_period: str = "0 days"
    current_ctc: str = "4 LPA"
    expected_ctc: str = "7 LPA"
    expected_salary_usd: str = "50000"
    monthly_current_ctc: str = "33,333 INR"
    monthly_expected_ctc: str = "58,333 INR"
    education: str = "B.Tech in Computer Science, VIT (8.63 CGPA)"
    nationality: str = "Indian"
    us_work_auth: str = "Yes"
    us_sponsorship: str = "Yes"
    india_visa_required: str = "No"
    pronouns: str = "He/him"
    age_range: str = "21-25"
    gender: str = "Male"
    race_ethnicity: str = "Decline to self-identify"
    veteran_status: str = "I am not a protected veteran"
    disability_status: str = "No, I do not have a disability"
    primary_skills: list[str] = Field(default_factory=lambda: [
        "TypeScript", "JavaScript", "Python", "React.js", "Next.js",
        "Tailwind CSS", "Node.js", "FastAPI", "Supabase", "Firebase",
        "LangChain", "Langfuse", "Google Gemini", "Playwright", "Jest",
    ])

    @property
    def first_name(self) -> str:
        return self.full_name.split()[0] if self.full_name else "Yash"

    @property
    def last_name(self) -> str:
        return self.full_name.split()[-1] if self.full_name else "Daga"

    @property
    def university(self) -> str:
        return "Vellore Institute of Technology"

    @property
    def degree(self) -> str:
        return "Bachelor's Degree"

    @property
    def graduation_year(self) -> str:
        return "2024"

    @property
    def current_city(self) -> str:
        return "Bengaluru"

    @property
    def current_location(self) -> str:
        return "Bengaluru, India"

    @property
    def total_experience_years(self) -> str:
        return "1.3"

    @property
    def notice_period_days(self) -> str:
        return "0"

    @property
    def current_ctc_lpa(self) -> str:
        return "4"

    @property
    def expected_ctc_lpa(self) -> str:
        return "7"

    @property
    def expected_salary_usd_val(self) -> str:
        return "50000"
