"""Structured terminal logging for the job application pipeline.

Provides human-readable, color-coded terminal output so users can follow
exactly what the automation agent is doing: which fields it fills, which it
skips, what decisions it makes, and why.

Usage:
    from pipeline.run_logger import rlog
    rlog.job_header(1, 5, job)
    rlog.field_filled("First Name", "first_name", "Yash")
    rlog.job_summary(stats)
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

logger = logging.getLogger("pipeline.agent")


# ── ANSI color helpers (work in every modern terminal) ──────────────────────

class _C:
    """ANSI escape codes for terminal colors."""
    RESET   = "\033[0m"
    BOLD    = "\033[1m"
    DIM     = "\033[2m"
    CYAN    = "\033[36m"
    GREEN   = "\033[32m"
    YELLOW  = "\033[33m"
    RED     = "\033[31m"
    MAGENTA = "\033[35m"
    BLUE    = "\033[34m"
    WHITE   = "\033[97m"


class PipelineLogFormatter(logging.Formatter):
    """Custom logging formatter that renders structured automation output cleanly without ugly prefixes."""

    def format(self, record: logging.LogRecord) -> str:
        msg = record.getMessage()

        # Structured agent banner or table line (already formatted with borders / ANSI codes)
        if record.name == "pipeline.agent":
            return msg

        # Standard technical log formatting
        time_str = self.formatTime(record, "%H:%M:%S")
        level = record.levelname

        if level == "DEBUG":
            lvl_fmt = f"{_C.DIM}DEBUG{_C.RESET}"
        elif level == "INFO":
            lvl_fmt = f"{_C.CYAN}INFO {_C.RESET}"
        elif level == "WARNING":
            lvl_fmt = f"{_C.YELLOW}WARN {_C.RESET}"
        elif level == "ERROR":
            lvl_fmt = f"{_C.RED}ERROR{_C.RESET}"
        elif level == "CRITICAL":
            lvl_fmt = f"{_C.BOLD}{_C.RED}CRIT {_C.RESET}"
        else:
            lvl_fmt = f"{level:<5}"

        mod_name = record.name.replace("pipeline.", "")

        if record.levelno <= logging.DEBUG:
            return f"{_C.DIM}[{time_str}]{_C.RESET} {lvl_fmt} {_C.DIM}[{mod_name}:{record.lineno}]{_C.RESET} {msg}"

        return f"{_C.DIM}[{time_str}]{_C.RESET} {lvl_fmt} {_C.DIM}[{mod_name}]{_C.RESET} {msg}"


def _trunc(value: str, max_len: int = 60) -> str:
    """Truncate a string for display, adding ellipsis if needed."""
    if not value:
        return "(empty)"
    value = value.replace("\n", " ").replace("\r", "")
    if len(value) > max_len:
        return value[:max_len - 3] + "..."
    return value


# ── Stats tracker for a single job's form-fill phase ────────────────────────

@dataclass
class FormFillStats:
    """Accumulates field-level statistics during a single form-fill pass."""
    total_scanned: int = 0
    filled_profile: int = 0
    filled_ai: int = 0
    skipped_sensitive: int = 0
    skipped_marketing: int = 0
    skipped_has_value: int = 0
    skipped_no_answer: int = 0
    skipped_unsafe: int = 0
    checkboxes_checked: int = 0
    checkboxes_skipped: int = 0
    radio_selected: int = 0
    dropdowns_selected: int = 0
    resume_uploaded: bool = False
    password_filled: bool = False

    # Detailed log of each field decision
    field_log: list[dict] = field(default_factory=list)

    def record(self, label: str, decision: str, value: str = "", key: str = "") -> None:
        """Record a single field decision."""
        self.field_log.append({
            "label": label,
            "decision": decision,
            "value": value,
            "key": key,
        })

    @property
    def total_filled(self) -> int:
        return self.filled_profile + self.filled_ai

    @property
    def total_skipped(self) -> int:
        return (self.skipped_sensitive + self.skipped_marketing +
                self.skipped_has_value + self.skipped_no_answer + self.skipped_unsafe)


class RunLogger:
    """Structured terminal output for agent visibility."""

    def __init__(self) -> None:
        self._current_stats: FormFillStats | None = None

    # ── Job-level banners ───────────────────────────────────────────────

    def job_header(self, index: int, total: int, job) -> None:
        """Print a prominent banner when starting a new job."""
        logger.info("")
        logger.info(
            "%s%s══════════════════════════════════════════════════════════════%s",
            _C.BOLD, _C.CYAN, _C.RESET,
        )
        logger.info(
            "%s%s  JOB %d/%d: %s — %s%s",
            _C.BOLD, _C.WHITE, index, total, job.company, job.title, _C.RESET,
        )
        logger.info(
            "%s  URL:   %s%s", _C.DIM, job.url, _C.RESET,
        )
        logger.info(
            "%s  Score: %d | Platform: %s | Mode: %s%s",
            _C.DIM, job.display_score, job.platform, job.apply_mode, _C.RESET,
        )
        logger.info(
            "%s%s══════════════════════════════════════════════════════════════%s",
            _C.BOLD, _C.CYAN, _C.RESET,
        )

    def job_result(self, index: int, total: int, result) -> None:
        """Print the final outcome for a processed job."""
        status = result.status
        job = result.job

        if status == "submitted":
            color = _C.GREEN
            icon = "SUBMITTED"
        elif status == "needs-user-input":
            color = _C.YELLOW
            icon = "NEEDS INPUT"
        elif status in ("blocked", "widget-blocked"):
            color = _C.RED
            icon = "BLOCKED"
        elif status == "skipped":
            color = _C.DIM
            icon = "SKIPPED"
        else:
            color = _C.RED
            icon = status.upper()

        logger.info("")
        logger.info(
            "%s%s  [RESULT] %s — %s at %s%s",
            _C.BOLD, color, icon, job.title, job.company, _C.RESET,
        )
        if result.error_reason:
            logger.info(
                "%s  Reason: %s%s", color, result.error_reason, _C.RESET,
            )
        if result.manual_next_step:
            logger.info(
                "%s  Next step: %s%s", _C.YELLOW, result.manual_next_step, _C.RESET,
            )
        if result.confirmation_url:
            logger.info(
                "%s  Confirmation: %s%s", _C.GREEN, result.confirmation_url, _C.RESET,
            )
        logger.info("")

    # ── Phase markers ───────────────────────────────────────────────────

    def phase(self, name: str, detail: str = "") -> None:
        """Log a high-level phase transition."""
        msg = f"{_C.BOLD}{_C.BLUE}[{name}]{_C.RESET} {detail}" if detail else f"{_C.BOLD}{_C.BLUE}[{name}]{_C.RESET}"
        logger.info(msg)

    def detect(self, check: str, result: bool, detail: str = "") -> None:
        """Log a detection check result."""
        icon = f"{_C.RED}YES{_C.RESET}" if result else f"{_C.GREEN}No{_C.RESET}"
        extra = f" — {detail}" if detail else ""
        logger.info(
            "  %s[DETECT]%s %-25s %s%s",
            _C.MAGENTA, _C.RESET, check + ":", icon, extra,
        )

    # ── Navigation logging ──────────────────────────────────────────────

    def navigate(self, action: str, detail: str = "") -> None:
        """Log a navigation action."""
        logger.info(
            "  %s[NAVIGATE]%s %s%s",
            _C.CYAN, _C.RESET, action,
            f" — {_trunc(detail, 80)}" if detail else "",
        )

    def page_switch(self, from_url: str, to_url: str) -> None:
        """Log switching between browser tabs/pages."""
        logger.info(
            "  %s[NAVIGATE]%s Switched tab: %s → %s",
            _C.CYAN, _C.RESET, _trunc(from_url, 50), _trunc(to_url, 50),
        )

    # ── Form-fill logging ───────────────────────────────────────────────

    def new_form_stats(self) -> FormFillStats:
        """Create and track a new FormFillStats for the current form-fill."""
        self._current_stats = FormFillStats()
        return self._current_stats

    def field_filled(self, label: str, key: str, value: str, source: str = "profile") -> None:
        """Log a field that was successfully filled."""
        src_label = f"{_C.GREEN}{source}{_C.RESET}"
        logger.info(
            "  %s[FILL]%s %-35s ← %s (%s: %s)",
            _C.GREEN, _C.RESET,
            _trunc(label, 35),
            _trunc(value, 40),
            src_label,
            key or "matched",
        )

    def field_skipped(self, label: str, reason: str, key: str = "") -> None:
        """Log a field that was skipped."""
        logger.info(
            "  %s[SKIP]%s %-35s — %s%s",
            _C.YELLOW, _C.RESET,
            _trunc(label, 35),
            reason,
            f" (key: {key})" if key else "",
        )

    def field_sensitive(self, label: str) -> None:
        """Log a sensitive field that needs manual review."""
        logger.info(
            "  %s[SENSITIVE]%s %-35s — Needs manual review (demographic/legal)",
            _C.RED, _C.RESET,
            _trunc(label, 35),
        )

    def checkbox_decision(self, label: str, checked: bool, reason: str) -> None:
        """Log a checkbox decision."""
        if checked:
            logger.info(
                "  %s[CHECKBOX]%s %-35s → CHECKED (%s)",
                _C.GREEN, _C.RESET, _trunc(label, 35), reason,
            )
        else:
            logger.info(
                "  %s[CHECKBOX]%s %-35s → SKIPPED (%s)",
                _C.YELLOW, _C.RESET, _trunc(label, 35), reason,
            )

    def radio_selected(self, question: str, chosen: str, source: str = "profile") -> None:
        """Log a radio button selection."""
        logger.info(
            "  %s[RADIO]%s %-35s → \"%s\" (%s)",
            _C.GREEN, _C.RESET, _trunc(question, 35), _trunc(chosen, 30), source,
        )

    def dropdown_selected(self, label: str, chosen: str, source: str = "profile") -> None:
        """Log a dropdown selection."""
        logger.info(
            "  %s[SELECT]%s %-35s → \"%s\" (%s)",
            _C.GREEN, _C.RESET, _trunc(label, 35), _trunc(chosen, 30), source,
        )

    def resume_upload(self, filename: str, success: bool) -> None:
        """Log resume upload attempt."""
        if success:
            logger.info(
                "  %s[UPLOAD]%s Resume uploaded: %s",
                _C.GREEN, _C.RESET, filename,
            )
        else:
            logger.info(
                "  %s[UPLOAD]%s Resume upload failed or no file input found",
                _C.YELLOW, _C.RESET,
            )

    def password_field(self, filled: bool) -> None:
        """Log password field handling."""
        if filled:
            logger.info(
                "  %s[FILL]%s Password field → filled from stored credentials",
                _C.GREEN, _C.RESET,
            )
        else:
            logger.info(
                "  %s[SKIP]%s Password field → no stored credentials available",
                _C.YELLOW, _C.RESET,
            )

    # ── Chatbot logging ─────────────────────────────────────────────────

    def chatbot_exchange(self, question: str, answer: str, key: str = "") -> None:
        """Log a chatbot Q&A exchange."""
        logger.info(
            "  %s[CHATBOT]%s Q: \"%s\"",
            _C.MAGENTA, _C.RESET, _trunc(question, 70),
        )
        logger.info(
            "  %s[CHATBOT]%s A: \"%s\"%s",
            _C.GREEN, _C.RESET, _trunc(answer, 70),
            f" (key: {key})" if key else "",
        )

    def chatbot_stuck(self, question: str) -> None:
        """Log when chatbot asks something we can't answer."""
        logger.info(
            "  %s[CHATBOT]%s Cannot answer: \"%s\" — needs user input",
            _C.YELLOW, _C.RESET, _trunc(question, 70),
        )

    # ── Submit logging ──────────────────────────────────────────────────

    def submit_attempt(self, selector: str) -> None:
        """Log a submit button click attempt."""
        logger.info(
            "  %s[SUBMIT]%s Clicking: %s",
            _C.BOLD + _C.CYAN, _C.RESET, selector,
        )

    def submit_result(self, outcome: str, detail: str = "") -> None:
        """Log the result of a submit attempt."""
        if outcome == "success":
            color = _C.GREEN
        elif outcome == "needs-input":
            color = _C.YELLOW
        else:
            color = _C.RED
        logger.info(
            "  %s[SUBMIT]%s Result: %s%s",
            color, _C.RESET, outcome.upper(),
            f" — {detail}" if detail else "",
        )

    # ── Flow step logging ───────────────────────────────────────────────

    def flow_step(self, step: int, max_steps: int, url: str, filled: int, uploaded: bool, action: str = "") -> None:
        """Log a step in the multi-step application flow."""
        logger.info(
            "  %s[FLOW]%s Step %d/%d — URL: %s | Filled: %d | Resume: %s%s",
            _C.BLUE, _C.RESET,
            step, max_steps,
            _trunc(url, 50),
            filled,
            "yes" if uploaded else "no",
            f" | Action: {action}" if action else "",
        )

    # ── Form fill summary ───────────────────────────────────────────────

    def form_fill_summary(self, stats: FormFillStats) -> None:
        """Print a summary table after form filling."""
        logger.info("")
        logger.info("  %s┌─ FORM FILL REPORT ────────────────────────────┐%s", _C.CYAN, _C.RESET)
        logger.info("  %s│%s Total fields scanned:  %-24d%s│%s", _C.CYAN, _C.RESET, stats.total_scanned, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Filled (profile):      %-24d%s│%s", _C.CYAN, _C.RESET, stats.filled_profile, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Filled (AI):           %-24d%s│%s", _C.CYAN, _C.RESET, stats.filled_ai, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Dropdowns selected:    %-24d%s│%s", _C.CYAN, _C.RESET, stats.dropdowns_selected, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Radio buttons:         %-24d%s│%s", _C.CYAN, _C.RESET, stats.radio_selected, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Checkboxes checked:    %-24d%s│%s", _C.CYAN, _C.RESET, stats.checkboxes_checked, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Skipped (sensitive):   %-24d%s│%s", _C.CYAN, _C.RESET, stats.skipped_sensitive, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Skipped (has value):   %-24d%s│%s", _C.CYAN, _C.RESET, stats.skipped_has_value, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Skipped (no answer):   %-24d%s│%s", _C.CYAN, _C.RESET, stats.skipped_no_answer, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Skipped (marketing):   %-24d%s│%s", _C.CYAN, _C.RESET, stats.skipped_marketing, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Skipped (unsafe):      %-24d%s│%s", _C.CYAN, _C.RESET, stats.skipped_unsafe, _C.CYAN, _C.RESET)
        logger.info("  %s│%s Password filled:       %-24s%s│%s", _C.CYAN, _C.RESET, "Yes" if stats.password_filled else "No", _C.CYAN, _C.RESET)
        logger.info("  %s│%s Resume uploaded:        %-24s%s│%s", _C.CYAN, _C.RESET, "Yes" if stats.resume_uploaded else "No", _C.CYAN, _C.RESET)
        logger.info("  %s└────────────────────────────────────────────────┘%s", _C.CYAN, _C.RESET)
        logger.info("")

    # ── Batch summary ───────────────────────────────────────────────────

    def batch_summary(self, results: list) -> None:
        """Print the final batch summary after all jobs are processed."""
        submitted = sum(1 for r in results if r.status == "submitted")
        blocked = sum(1 for r in results if r.status in ("blocked", "widget-blocked"))
        skipped = sum(1 for r in results if r.status == "skipped")
        needs_input = sum(1 for r in results if r.status == "needs-user-input")
        total = len(results)

        logger.info("")
        logger.info("%s%s╔══════════════════════════════════════════════════════╗%s", _C.BOLD, _C.CYAN, _C.RESET)
        logger.info("%s%s║           APPLICATION BATCH COMPLETE                 ║%s", _C.BOLD, _C.CYAN, _C.RESET)
        logger.info("%s%s╠══════════════════════════════════════════════════════╣%s", _C.BOLD, _C.CYAN, _C.RESET)
        logger.info("%s%s║%s  Total processed:    %-31d%s║%s", _C.BOLD, _C.CYAN, _C.RESET, total, _C.CYAN, _C.RESET)
        logger.info("%s%s║%s  %sSubmitted:          %-31d%s║%s", _C.BOLD, _C.CYAN, _C.RESET, _C.GREEN, submitted, _C.CYAN, _C.RESET)
        logger.info("%s%s║%s  %sNeeds user input:   %-31d%s║%s", _C.BOLD, _C.CYAN, _C.RESET, _C.YELLOW, needs_input, _C.CYAN, _C.RESET)
        logger.info("%s%s║%s  %sBlocked:            %-31d%s║%s", _C.BOLD, _C.CYAN, _C.RESET, _C.RED, blocked, _C.CYAN, _C.RESET)
        logger.info("%s%s║%s  %sSkipped:            %-31d%s║%s", _C.BOLD, _C.CYAN, _C.RESET, _C.DIM, skipped, _C.CYAN, _C.RESET)
        logger.info("%s%s╚══════════════════════════════════════════════════════╝%s", _C.BOLD, _C.CYAN, _C.RESET)
        logger.info("")

        # Per-job result table
        if results:
            logger.info("  %s%-4s %-25s %-30s %-15s%s", _C.DIM, "#", "Company", "Role", "Status", _C.RESET)
            logger.info("  %s%s%s", _C.DIM, "─" * 76, _C.RESET)
            for i, r in enumerate(results, 1):
                if r.status == "submitted":
                    color = _C.GREEN
                elif r.status == "needs-user-input":
                    color = _C.YELLOW
                elif r.status in ("blocked", "widget-blocked"):
                    color = _C.RED
                else:
                    color = _C.DIM
                logger.info(
                    "  %-4d %-25s %-30s %s%-15s%s",
                    i,
                    _trunc(r.job.company, 25),
                    _trunc(r.job.title, 30),
                    color, r.status, _C.RESET,
                )
            logger.info("")

    # ── Portal handoff logging ──────────────────────────────────────────

    def portal_handoff(self, step: int, action: str, url: str = "") -> None:
        """Log source portal handoff progress."""
        logger.info(
            "  %s[HANDOFF]%s Step %d: %s%s",
            _C.MAGENTA, _C.RESET, step, action,
            f" — {_trunc(url, 50)}" if url else "",
        )

    # ── AI usage logging ────────────────────────────────────────────────

    def ai_generating(self, field_label: str, model: str = "") -> None:
        """Log when AI is being called to generate an answer."""
        logger.info(
            "  %s[AI]%s Generating answer for \"%s\"%s",
            _C.MAGENTA, _C.RESET,
            _trunc(field_label, 50),
            f" using {model}" if model else "",
        )

    def ai_generated(self, field_label: str, answer_len: int) -> None:
        """Log when AI successfully generated an answer."""
        logger.info(
            "  %s[AI]%s Generated %d chars for \"%s\"",
            _C.GREEN, _C.RESET, answer_len, _trunc(field_label, 50),
        )

    def ai_choice(self, question: str, chosen: str) -> None:
        """Log when AI selected a choice option."""
        logger.info(
            "  %s[AI]%s Choice selected for \"%s\" → \"%s\"",
            _C.MAGENTA, _C.RESET,
            _trunc(question, 40), _trunc(chosen, 30),
        )

    # ── Keep-tabs logging ────────────────────────────────────────────────

    def kept_tabs_summary(self, kept: list[tuple[str, str, str]]) -> None:
        """Log summary of tabs kept open for manual review.

        Args:
            kept: List of (url, company, title) tuples.
        """
        logger.info("")
        logger.info(
            "%s╔══════════════════════════════════════════════════════╗%s",
            _C.CYAN, _C.RESET,
        )
        logger.info(
            "%s║     %d TAB(S) KEPT OPEN FOR MANUAL REVIEW           ║%s",
            _C.CYAN, len(kept), _C.RESET,
        )
        logger.info(
            "%s╠══════════════════════════════════════════════════════╣%s",
            _C.CYAN, _C.RESET,
        )
        for i, (url, company, title) in enumerate(kept, 1):
            logger.info(
                "%s║%s  %d. %s — %s",
                _C.CYAN, _C.RESET, i,
                _trunc(company, 20), _trunc(title, 35),
            )
            logger.info(
                "%s║%s     %s",
                _C.CYAN, _C.RESET, _trunc(url, 55),
            )
        logger.info(
            "%s╠══════════════════════════════════════════════════════╣%s",
            _C.CYAN, _C.RESET,
        )
        logger.info(
            "%s║%s  Review the tabs above, fill missing fields, and   %s║%s",
            _C.CYAN, _C.YELLOW, _C.CYAN, _C.RESET,
        )
        logger.info(
            "%s║%s  click Submit manually. Press ENTER when done.     %s║%s",
            _C.CYAN, _C.YELLOW, _C.CYAN, _C.RESET,
        )
        logger.info(
            "%s╚══════════════════════════════════════════════════════╝%s",
            _C.CYAN, _C.RESET,
        )
        logger.info("")


# Module-level singleton
rlog = RunLogger()
