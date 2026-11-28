"""Application tracker manager.

Reads/writes application_tracker.md and manages application state.
Provides merge, dedupe, and export functionality.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

from pipeline.db import save_application
from pipeline.models import ApplicationResult, Job, JobStatus
from pipeline.normalize import canonicalize_url, clean_text

logger = logging.getLogger(__name__)


class TrackerManager:
    """Manages the application_tracker.md file.

    Handles reading existing state, merging new results, and
    writing updates without losing existing data.
    """

    def __init__(self, tracker_path: Path) -> None:
        self.tracker_path = tracker_path
        self._submitted_urls: set[str] = set()
        self._blocked_urls: set[str] = set()
        self._all_urls: set[str] = set()
        self._content: str = ""

        if tracker_path.is_file():
            self._content = tracker_path.read_text(errors="ignore")
            self._parse_existing()

    def _parse_existing(self) -> None:
        """Parse existing tracker content to extract known URLs and companies."""
        for match in re.findall(r"https?://[^\s<>)\]]+", self._content):
            url = canonicalize_url(match.rstrip(".,);]"))
            if url:
                self._all_urls.add(url)

        # Detect submitted vs blocked sections
        in_submitted = False
        in_blocked = False
        for line in self._content.splitlines():
            stripped = line.strip()
            if "## Submitted" in stripped:
                in_submitted = True
                in_blocked = False
            elif "## Blocked" in stripped or "## Skipped" in stripped:
                in_submitted = False
                in_blocked = True
            elif stripped.startswith("##"):
                in_submitted = False
                in_blocked = False

            # If we see a numbered entry, it's definitely a submitted job even if appended at the end
            num_match = re.match(r"^(\d+)\.\s+(.+)$", stripped)
            if num_match:
                in_submitted = True
                in_blocked = False

            urls_in_line = re.findall(r"https?://[^\s<>)\]]+", stripped)
            for url in urls_in_line:
                canon = canonicalize_url(url.rstrip(".,);]"))
                if canon:
                    if in_submitted:
                        self._submitted_urls.add(canon)
                    elif in_blocked:
                        self._blocked_urls.add(canon)

    def is_already_applied(self, job: Job) -> bool:
        """Check if a job has already been submitted or blocked."""
        if job.canonical_url and job.canonical_url in self._all_urls:
            return True
        company = job.company.lower()
        title = job.title.lower()
        if company and title:
            for line in self._content.lower().splitlines():
                if company in line and title in line:
                    return True
        return False

    @property
    def submitted_count(self) -> int:
        return len(self._submitted_urls)

    @property
    def blocked_count(self) -> int:
        return len(self._blocked_urls)

    @property
    def total_tracked(self) -> int:
        return len(self._all_urls)

    def get_parsed_applications(self) -> list[dict[str, str]]:
        """Parse all application entries from application_tracker.md into structured dicts."""
        entries: list[dict[str, str]] = []
        current_section = ""
        current_entry: dict[str, str] = {}

        def _commit():
            nonlocal current_entry
            if current_entry.get("company") or current_entry.get("url"):
                entries.append(dict(current_entry))
                current_entry = {}

        for line in self._content.splitlines():
            stripped = line.strip()
            if stripped.startswith("## Submitted"):
                _commit()
                current_section = "submitted"
            elif stripped.startswith("## Blocked") or stripped.startswith("## Skipped") or stripped.startswith("## Manual"):
                _commit()
                current_section = "blocked"
            elif stripped.startswith("## "):
                _commit()
                current_section = ""

            num_match = re.match(r"^\d+\.\s+(.+)", stripped)
            if num_match:
                _commit()
                title_line = num_match.group(1).strip()
                company, title = title_line, title_line
                if " - " in title_line:
                    parts = title_line.split(" - ", 1)
                    company, title = parts[0].strip(), parts[1].strip()
                current_entry = {
                    "company": company,
                    "title": title,
                    "url": "",
                    "status": current_section or "submitted",
                    "reason": "",
                    "manual_next_step": "",
                    "submitted_at": "",
                }
            elif stripped.startswith("- ") and " - " in stripped[2:] and not stripped.startswith("- Link:") and not stripped.startswith("- Status:") and not stripped.startswith("- Reason:"):
                _commit()
                parts = stripped[2:].split(" - ", 1)
                current_entry = {
                    "company": parts[0].strip(),
                    "title": parts[1].strip() if len(parts) > 1 else "",
                    "url": "",
                    "status": current_section or "blocked",
                    "reason": "",
                    "manual_next_step": "",
                    "submitted_at": "",
                }
            elif "- Link:" in stripped and current_entry:
                current_entry["url"] = stripped.split("Link:", 1)[1].strip()
            elif "- Status:" in stripped and current_entry:
                current_entry["status"] = stripped.split("Status:", 1)[1].strip().lower()
            elif "- Reason:" in stripped and current_entry:
                current_entry["reason"] = stripped.split("Reason:", 1)[1].strip()
            elif "- Submitted:" in stripped and current_entry:
                current_entry["submitted_at"] = stripped.split("Submitted:", 1)[1].strip()

        _commit()
        return entries

    def merge_results(self, results: list[ApplicationResult]) -> int:
        """Merge application results into the tracker.

        Appends new entries to the appropriate sections.

        Args:
            results: List of ApplicationResult objects.

        Returns:
            Number of new entries added.
        """
        new_submitted: list[str] = []
        new_blocked: list[str] = []
        added = 0

        for result in results:
            canon = canonicalize_url(result.job.url)
            if canon in self._all_urls:
                continue

            self._all_urls.add(canon)
            added += 1
            now = datetime.now().strftime("%Y-%m-%d %H:%M IST")

            if result.status == JobStatus.SUBMITTED.value:
                save_application(
                    company=result.job.company,
                    title=result.job.title,
                    url=result.job.url,
                    status="submitted",
                    submitted_at=now,
                )
                entry = (
                    f"\n{self.submitted_count + len(new_submitted) + 1}. "
                    f"{result.job.company} - {result.job.title}\n"
                    f"   - Link: {result.job.url}\n"
                    f"   - Status: submitted\n"
                    f"   - Submitted: {now}\n"
                )
                if result.confirmation_url:
                    entry += f"   - Confirmation: {result.confirmation_url}\n"
                new_submitted.append(entry)
                self._submitted_urls.add(canon)

            elif result.status in (
                JobStatus.BLOCKED.value,
                JobStatus.SKIPPED.value,
                JobStatus.WIDGET_BLOCKED.value,
                JobStatus.NEEDS_USER_INPUT.value,
            ):
                save_application(
                    company=result.job.company,
                    title=result.job.title,
                    url=result.job.url,
                    status=result.status,
                    reason=result.error_reason or "",
                    manual_next_step=result.manual_next_step or "",
                )
                entry = (
                    f"\n- {result.job.company} - {result.job.title}\n"
                    f"  - Link: {result.job.url}\n"
                    f"  - Status: {result.status}\n"
                    f"  - Reason: {result.error_reason or 'Unknown'}\n"
                )
                new_blocked.append(entry)
                self._blocked_urls.add(canon)

        # Append to tracker file
        if new_submitted or new_blocked:
            with self.tracker_path.open("a") as f:
                if new_submitted:
                    f.write("\n")
                    for entry in new_submitted:
                        f.write(entry)
                if new_blocked:
                    f.write("\n")
                    for entry in new_blocked:
                        f.write(entry)

            self._content = self.tracker_path.read_text(errors="ignore")
            logger.info(
                "Merged %d results: %d submitted, %d blocked/skipped",
                added, len(new_submitted), len(new_blocked),
            )

        return added

    def get_stats(self) -> dict:
        """Get summary statistics from the tracker."""
        return {
            "total_tracked": self.total_tracked,
            "submitted": self.submitted_count,
            "blocked": self.blocked_count,
            "tracker_path": str(self.tracker_path),
        }

    def to_csv(self, output_path: Path) -> None:
        """Export tracker entries to CSV for analysis."""
        import csv

        entries: list[dict] = []
        current_section = ""

        for line in self._content.splitlines():
            stripped = line.strip()
            if stripped.startswith("## "):
                current_section = stripped[3:].strip()
            elif "- Link:" in stripped:
                url = stripped.split("Link:", 1)[1].strip()
                entries.append({"section": current_section, "url": url})

        if entries:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            with output_path.open("w", newline="") as f:
                writer = csv.DictWriter(f, fieldnames=["section", "url"])
                writer.writeheader()
                writer.writerows(entries)
            logger.info("Exported %d tracker entries to %s", len(entries), output_path)
