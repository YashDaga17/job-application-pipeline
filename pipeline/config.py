"""Central configuration loader for the job application pipeline.

Loads settings from .env file and validates required API keys.
Resolves Chrome profile paths automatically on macOS.
"""

from __future__ import annotations

import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

# Project root is the parent of the pipeline/ package
PROJECT_ROOT = Path(__file__).resolve().parent.parent

# Standard project paths
JOB_MATERIALS_DIR = PROJECT_ROOT / "job_materials"
JOB_PIPELINE_DIR = PROJECT_ROOT / "job_pipeline"
BATCHES_DIR = JOB_PIPELINE_DIR / "batches"
RESULTS_DIR = JOB_PIPELINE_DIR / "results"


@dataclass(frozen=True)
class AIConfig:
    """AI provider configuration."""

    gemini_api_key: str = ""
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    tavily_api_key: str = ""
    scoring_model: str = "gemini-3.5-flash-lite"
    drafting_model: str = "gpt-4o"
    ai_call_limit: int = 200

    @property
    def has_gemini(self) -> bool:
        return bool(self.gemini_api_key)

    @property
    def has_openai(self) -> bool:
        return bool(self.openai_api_key)

    @property
    def has_anthropic(self) -> bool:
        return bool(self.anthropic_api_key)

    @property
    def has_tavily(self) -> bool:
        return bool(self.tavily_api_key)

    @property
    def has_any_ai(self) -> bool:
        return self.has_gemini or self.has_openai or self.has_anthropic

    def validate_key_formats(self) -> list[str]:
        """Check API key formats and return warnings for suspicious keys.

        These are best-effort heuristics — providers may change key formats.
        Warnings don't block execution but surface problems early.
        """
        warnings: list[str] = []

        if self.openai_api_key:
            key = self.openai_api_key
            if not (key.startswith("sk-") or key.startswith("sk-proj-")):
                warnings.append(
                    f"WARNING: OPENAI_API_KEY does not start with 'sk-' (starts with '{key[:6]}...'). "
                    "Verify the key is correct."
                )
            if len(key) < 20:
                warnings.append(
                    "WARNING: OPENAI_API_KEY appears too short. Verify the key is complete."
                )

        if self.gemini_api_key:
            if len(self.gemini_api_key) < 20:
                warnings.append(
                    "WARNING: GEMINI_API_KEY appears too short. Verify the key is complete."
                )

        if self.tavily_api_key:
            if not self.tavily_api_key.startswith("tvly-"):
                warnings.append(
                    f"WARNING: TAVILY_API_KEY does not start with 'tvly-' (starts with '{self.tavily_api_key[:6]}...'). "
                    "Verify the key is correct."
                )

        return warnings


@dataclass(frozen=True)
class BrowserConfig:
    """Chrome browser automation configuration."""

    chrome_user_data_dir: str = ""
    chrome_profile_dir: str = ""
    chrome_executable_path: str = ""
    headless: bool = False

    @property
    def is_configured(self) -> bool:
        return bool(self.chrome_user_data_dir and self.chrome_profile_dir)


@dataclass(frozen=True)
class AccountConfig:
    """Account creation behavior for ATS portals."""

    allow_account_creation: bool = True
    auto_generate_password: bool = True
    keyring_service: str = "job-application-pipeline"


@dataclass(frozen=True)
class PipelineConfig:
    """Pipeline behavior configuration."""

    daily_submit_cap: int = 15
    quick_apply_cap: int = 25
    discovery_target: int = 200
    max_deduped_jobs: int = 100
    ready_queue_limit: int = 80
    batch_size: int = 5
    include_linkedin: bool = False
    freshness_days: int = 7
    apply_delay_seconds: int = 2
    log_level: str = "INFO"
    ai_call_limit: int = 200
    keep_tabs_limit: int = 5


@dataclass
class Config:
    """Master configuration aggregating all sub-configs."""

    ai: AIConfig = field(default_factory=AIConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    account: AccountConfig = field(default_factory=AccountConfig)
    pipeline: PipelineConfig = field(default_factory=PipelineConfig)

    # Resolved paths
    project_root: Path = PROJECT_ROOT
    job_materials_dir: Path = JOB_MATERIALS_DIR
    job_pipeline_dir: Path = JOB_PIPELINE_DIR
    batches_dir: Path = BATCHES_DIR
    results_dir: Path = RESULTS_DIR

    def validate(self) -> list[str]:
        """Return a list of warnings/errors about the configuration."""
        issues: list[str] = []

        if not self.ai.has_any_ai:
            issues.append(
                "WARNING: No AI API keys configured. Set GEMINI_API_KEY or OPENAI_API_KEY in .env "
                "for AI-powered scoring and answer generation."
            )

        # Validate API key formats (catches malformed keys before they fail mid-batch)
        issues.extend(self.ai.validate_key_formats())

        if not self.ai.has_tavily:
            issues.append(
                "WARNING: TAVILY_API_KEY not set. Job discovery will be limited to manual CSV input."
            )

        if self.ai.has_openai and not self.ai.has_gemini:
            issues.append(
                "INFO: Only OpenAI configured. Scoring will use gpt-4o-mini (slower and costlier than Gemini)."
            )

        if self.ai.has_gemini and not self.ai.has_openai:
            issues.append(
                "INFO: Only Gemini configured. Long-form answers will use gemini-3.5-flash instead of gpt-4o."
            )

        if not self.browser.is_configured:
            issues.append(
                "INFO: Chrome profile not configured. Browser automation will attempt auto-detection."
            )

        if not self.job_materials_dir.is_dir():
            issues.append(f"ERROR: Job materials directory not found: {self.job_materials_dir}")

        if not self.job_pipeline_dir.is_dir():
            issues.append(f"ERROR: Job pipeline directory not found: {self.job_pipeline_dir}")

        return issues

    def summary(self) -> str:
        """Return a human-readable config summary (no secrets exposed)."""
        lines = [
            "Job Application Pipeline Config",
            "================================",
            "",
            "AI Providers:",
            f"  Gemini:    {'configured' if self.ai.has_gemini else 'not set'}",
            f"  OpenAI:    {'configured' if self.ai.has_openai else 'not set'}",
            f"  Anthropic: {'configured' if self.ai.has_anthropic else 'not set'}",
            f"  Tavily:    {'configured' if self.ai.has_tavily else 'not set'}",
            "",
            "Models:",
            f"  Scoring:  {self.ai.scoring_model}",
            f"  Drafting: {self.ai.drafting_model}",
            "",
            "Browser:",
            f"  Chrome profile: {'configured' if self.browser.is_configured else 'auto-detect'}",
            f"  Profile dir:    {self.browser.chrome_profile_dir or '(auto)'}",
            "",
            "Pipeline Limits:",
            f"  Daily submit cap:   {self.pipeline.daily_submit_cap}",
            f"  Quick apply cap:    {self.pipeline.quick_apply_cap}",
            f"  Discovery target:   {self.pipeline.discovery_target}",
            f"  Freshness window:   {self.pipeline.freshness_days} days",
            f"  Apply delay:        {self.pipeline.apply_delay_seconds}s",
            f"  Include LinkedIn:   {self.pipeline.include_linkedin}",
            "",
            f"Project root: {self.project_root}",
        ]
        return "\n".join(lines)


def _getenv_bool(key: str, default: bool = False) -> bool:
    """Read a boolean from an environment variable."""
    val = os.getenv(key, "").strip().lower()
    if not val:
        return default
    return val in ("1", "true", "yes", "on")


def _getenv_int(key: str, default: int) -> int:
    """Read an integer from an environment variable."""
    val = os.getenv(key, "").strip()
    if not val:
        return default
    try:
        return int(val)
    except ValueError:
        logger.warning("Invalid integer for %s=%r, using default %d", key, val, default)
        return default


def load_config(env_path: Path | None = None) -> Config:
    """Load configuration from .env file and environment variables.

    Args:
        env_path: Optional explicit path to .env file. Defaults to PROJECT_ROOT/.env.

    Returns:
        Fully resolved Config instance.
    """
    if env_path is None:
        env_path = PROJECT_ROOT / ".env"

    if env_path.is_file():
        load_dotenv(env_path, override=True)
        logger.info("Loaded environment from %s", env_path)
    else:
        logger.warning("No .env file found at %s - using environment variables only", env_path)

    ai = AIConfig(
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        anthropic_api_key=os.getenv("ANTHROPIC_API_KEY", "").strip(),
        tavily_api_key=os.getenv("TAVILY_API_KEY", "").strip(),
        scoring_model=os.getenv("SCORING_MODEL", "gemini-3.5-flash-lite").strip(),
        drafting_model=os.getenv("DRAFTING_MODEL", "gpt-4o").strip(),
        ai_call_limit=_getenv_int("AI_CALL_LIMIT", 200),
    )

    browser = BrowserConfig(
        chrome_user_data_dir=os.getenv("CHROME_USER_DATA_DIR", "").strip(),
        chrome_profile_dir=os.getenv("CHROME_PROFILE_DIR", "").strip(),
        chrome_executable_path=os.getenv("CHROME_EXECUTABLE_PATH", "").strip(),
        headless=_getenv_bool("HEADLESS", False),
    )

    account = AccountConfig(
        allow_account_creation=_getenv_bool("ALLOW_ACCOUNT_CREATION", True),
        auto_generate_password=_getenv_bool("AUTO_GENERATE_APPLICATION_PASSWORD", True),
        keyring_service=os.getenv("ACCOUNT_KEYRING_SERVICE", "job-application-pipeline").strip()
        or "job-application-pipeline",
    )

    pipeline = PipelineConfig(
        daily_submit_cap=_getenv_int("DAILY_SUBMIT_CAP", 15),
        quick_apply_cap=_getenv_int("QUICK_APPLY_CAP", 25),
        discovery_target=_getenv_int("DISCOVERY_TARGET", 200),
        max_deduped_jobs=_getenv_int("MAX_DEDUPED_JOBS", 100),
        ready_queue_limit=_getenv_int("READY_QUEUE_LIMIT", 80),
        batch_size=_getenv_int("BATCH_SIZE", 5),
        include_linkedin=_getenv_bool("INCLUDE_LINKEDIN", False),
        freshness_days=_getenv_int("FRESHNESS_DAYS", 7),
        apply_delay_seconds=min(max(_getenv_int("APPLY_DELAY_SECONDS", 10), 5), 15),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        keep_tabs_limit=_getenv_int("KEEP_TABS_LIMIT", 15),
    )

    config = Config(ai=ai, browser=browser, account=account, pipeline=pipeline)

    # Configure logging
    root_level = getattr(logging, config.pipeline.log_level, logging.INFO)
    verbose = _getenv_bool("VERBOSE_LOGGING", False)

    from pipeline.run_logger import PipelineLogFormatter

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG if verbose else root_level)

    # Replace root handlers to ensure clean formatting without duplicate output
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setFormatter(PipelineLogFormatter())
    root_logger.addHandler(console_handler)

    # In verbose mode, set all pipeline loggers to DEBUG for maximum field-level visibility
    if verbose:
        for logger_name in ("pipeline", "pipeline.agent", "pipeline.browser", "pipeline.form_filler"):
            logging.getLogger(logger_name).setLevel(logging.DEBUG)
        logger.info("VERBOSE_LOGGING enabled — pipeline loggers set to DEBUG")

    # Suppress noisy third-party loggers that clutter the agent output
    for noisy_logger in ("urllib3", "httpx", "httpcore", "playwright", "asyncio", "google"):
        logging.getLogger(noisy_logger).setLevel(logging.WARNING)

    return config


if __name__ == "__main__":
    # Quick validation entrypoint: python -m pipeline.config --validate
    cfg = load_config()
    print(cfg.summary())
    print()
    issues = cfg.validate()
    if issues:
        print("Issues found:")
        for issue in issues:
            print(f"  - {issue}")
        sys.exit(1 if any(i.startswith("ERROR") for i in issues) else 0)
    else:
        print("Configuration is valid.")
