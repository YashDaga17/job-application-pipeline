"""Multi-user profile and isolated workspace store.

Replaces hardcoded single-candidate defaults with per-user profiles,
resumes, and isolated SQLite databases.
"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from pipeline.models import ProfileDetails


class UserProfile(BaseModel):
    """Dynamic user profile — supports multi-user workspaces without hardcoded defaults."""

    user_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    full_name: str = ""
    email: str = ""
    phone: str = ""
    location: str = ""

    # Professional
    current_company: str = ""
    current_role: str = ""
    total_experience_years: float = 0.0
    notice_period_days: int = 0
    current_ctc: str = ""
    expected_ctc: str = ""
    expected_salary_usd: str = ""

    # Education
    university: str = ""
    degree: str = ""
    graduation_year: str = ""
    cgpa: str = ""

    # Links
    linkedin: str = ""
    github: str = ""
    portfolio: str = ""

    # Skills & Experience
    primary_skills: list[str] = Field(default_factory=list)
    work_experience: list[dict[str, Any]] = Field(default_factory=list)
    work_authorizations: dict[str, bool] = Field(default_factory=dict)

    # Resume data
    resume_path: str = ""
    resume_text: str = ""
    resume_embedding: list[float] = Field(default_factory=list)

    # Job Preferences
    target_roles: list[str] = Field(default_factory=list)
    target_locations: list[str] = Field(default_factory=list)
    min_salary: int = 0
    min_experience_filter: int = 1
    max_experience_filter: int = 3
    excluded_companies: list[str] = Field(default_factory=list)

    def to_profile_details(self) -> ProfileDetails:
        """Convert to legacy ProfileDetails for FormFiller compatibility."""
        education_str = ", ".join(p for p in (self.degree, self.university, self.cgpa) if p)
        return ProfileDetails(
            full_name=self.full_name or "Candidate",
            email=self.email,
            phone=self.phone,
            location=self.location,
            linkedin=self.linkedin,
            github=self.github,
            portfolio=self.portfolio,
            current_company=self.current_company,
            current_role=self.current_role,
            total_experience=f"{self.total_experience_years:g} years" if self.total_experience_years else "0 years",
            notice_period=f"{self.notice_period_days} days",
            current_ctc=self.current_ctc,
            expected_ctc=self.expected_ctc,
            expected_salary_usd=self.expected_salary_usd,
            education=education_str,
            primary_skills=list(self.primary_skills),
        )

    def to_summary_text(self) -> str:
        """Render a concise plain-text summary for AI scoring and drafting."""
        skills = ", ".join(self.primary_skills[:20]) if self.primary_skills else "Not specified"
        roles = ", ".join(self.target_roles) if self.target_roles else "Software Engineer"
        locs = ", ".join(self.target_locations) if self.target_locations else self.location or "Remote"
        return (
            f"{self.full_name or 'Candidate'} — {self.current_role or 'Software Engineer'} "
            f"with {self.total_experience_years:g} years experience.\n"
            f"Current company: {self.current_company or 'N/A'} ({self.location or 'N/A'}).\n"
            f"Skills: {skills}.\n"
            f"Education: {self.degree or ''} {self.university or ''} ({self.graduation_year or ''}).\n"
            f"Notice: {self.notice_period_days} days. Expected CTC: {self.expected_ctc or 'Flexible'}.\n"
            f"Target roles: {roles}. Target locations: {locs}."
        )


class UserStore:
    """Per-user isolated filesystem and SQLite storage."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.users_dir = self.base_dir / "users"
        self.users_dir.mkdir(parents=True, exist_ok=True)

    def get_user_dir(self, user_id: str) -> Path:
        safe_id = "".join(c for c in user_id if c.isalnum() or c in ("-", "_")) or "default"
        user_dir = self.users_dir / safe_id
        user_dir.mkdir(parents=True, exist_ok=True)
        return user_dir

    def get_resumes_dir(self, user_id: str) -> Path:
        resumes_dir = self.get_user_dir(user_id) / "resumes"
        resumes_dir.mkdir(parents=True, exist_ok=True)
        return resumes_dir

    def get_user_db_path(self, user_id: str) -> Path:
        return self.get_user_dir(user_id) / "pipeline.db"

    def get_profile_path(self, user_id: str) -> Path:
        return self.get_user_dir(user_id) / "profile.json"

    def save_profile(self, profile: UserProfile) -> Path:
        path = self.get_profile_path(profile.user_id)
        path.write_text(profile.model_dump_json(indent=2), encoding="utf-8")
        return path

    def load_profile(self, user_id: str = "default") -> UserProfile | None:
        path = self.get_profile_path(user_id)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return UserProfile.model_validate(data)
        except Exception:
            return None

    def list_users(self) -> list[str]:
        if not self.users_dir.is_dir():
            return []
        return sorted(p.name for p in self.users_dir.iterdir() if p.is_dir())
