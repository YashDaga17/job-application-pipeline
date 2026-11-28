"""Playwright-based browser automation for job applications.

Launches Chrome with the user's profile for logged-in portal access.
Handles ATS form filling (Lever, Greenhouse, Ashby, Workable),
resume uploads, and graceful failure handling.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from pipeline.account_password import get_application_account_password
from pipeline.chrome_profiles import get_launch_args
from pipeline.config import Config
from pipeline.form_filler import FormFiller
from pipeline.models import ApplicationResult, Job, JobStatus, Platform, ProfileDetails
from pipeline.queue_state import record_result_state
from pipeline.run_logger import rlog, FormFillStats

logger = logging.getLogger(__name__)

_NON_ALPHANUM_RE = re.compile(r"[^a-z0-9]+")
_SLUG_RE = re.compile(r"[^a-z0-9]+")
_WHITESPACE_RE = re.compile(r"\s+")

BLOCKED_RESOURCE_TYPES = {"image", "media", "font"}
BLOCKED_HOST_PATTERNS = (
    "google-analytics.com",
    "googletagmanager.com",
    "analytics.google.com",
    "hotjar.com",
    "segment.com",
    "segment.io",
    "intercom.io",
    "intercomcdn.com",
    "facebook.net",
    "connect.facebook.net",
    "clarity.ms",
    "sentry.io",
    "browser.sentry-cdn.com",
    "datadoghq.com",
    "mixpanel.com",
    "amplitude.com",
    "doubleclick.net",
    "adnxs.com",
    "criteo.com",
    "advertising.com",
)

CUTSHORT_PITCH_MESSAGE = (
    "Hi \n\n"
    "I'm a Full Stack Developer with a strong focus on AI integrations and cloud-native applications. "
    "I love taking complex technical problems and turning them into seamless, production-ready products. "
    "Most recently, I won a Google Cloud hackathon by building a vision-based AI platform from scratch, "
    "and I'm very comfortable navigating the entire stack to ship features quickly.\n\n"
    "I’m looking to join a fast-paced, builder-centric startup where I can take true ownership of the product "
    "and drive real impact. I’d love to chat about the engineering challenges your team is currently tackling "
    "and see if my background aligns with what you're building!\n\n"
    "Best,\n"
    "Yash Daga"
)

# Stealth JS — masks Playwright/CDP fingerprints so ATS bot-detection scores lower
_STEALTH_JS = """
() => {
    // Hide webdriver flag
    Object.defineProperty(navigator, 'webdriver', { get: () => undefined });
    // Fake chrome runtime presence
    if (!window.chrome) window.chrome = { runtime: {} };
    // Spoof plugin array (real Chrome has plugins)
    Object.defineProperty(navigator, 'plugins', { get: () => [1, 2, 3, 4, 5] });
    // Spoof languages
    Object.defineProperty(navigator, 'languages', { get: () => ['en-US', 'en'] });
    // Remove automation-specific permissions prompt mock
    const origQuery = window.navigator.permissions && window.navigator.permissions.query;
    if (origQuery) {
        window.navigator.permissions.query = (params) =>
            params.name === 'notifications'
                ? Promise.resolve({ state: Notification.permission })
                : origQuery(params);
    }
}
"""


async def _fast_route_interceptor(route):
    """Abort non-essential heavy media and analytics trackers for 3x faster page loads."""
    req = route.request
    if req.resource_type in BLOCKED_RESOURCE_TYPES:
        try:
            return await route.abort()
        except Exception:
            return
    url_lower = req.url.lower()
    if any(pat in url_lower for pat in BLOCKED_HOST_PATTERNS):
        try:
            return await route.abort()
        except Exception:
            return
    try:
        return await route.continue_()
    except Exception:
        return


class BrowserAutomation:
    """Manages browser-based job application submission.

    Uses Playwright with the user's Chrome profile to:
    - Navigate to job application pages
    - Fill forms using profile data and AI
    - Upload resumes
    - Submit applications
    - Capture screenshots on failure
    """

    def __init__(
        self,
        config: Config,
        form_filler: FormFiller,
        resume_path: Path | None = None,
        *,
        keep_tabs: int = 0,
    ) -> None:
        self.config = config
        self.form_filler = form_filler
        self.resume_path = resume_path
        self._browser = None
        self._context = None
        self._launch_args: dict | None = None
        self._account_password: str | None = None
        self._job_baseline_pages: set | None = None
        # Tab retention: keep up to N tabs open for manual review
        self._keep_tabs_limit = keep_tabs
        self._kept_pages: list[tuple[str, str, str]] = []  # (url, company, title)
        self._kept_page_objects: list[object] = []  # Page instances kept open
        # Background Multi-Tab Pipelining cache
        self._preloaded_pages: dict[str, object] = {}
        # Concurrency lock to prevent simultaneous Chrome persistent context launches
        self._browser_lock = asyncio.Lock()

    async def preload_job_page(self, job: Job) -> object | None:
        """Pre-load and pre-fill a job in a background tab while the active job is being processed."""
        if not job or not job.url:
            return None
        from pipeline.discovery import is_valid_individual_job_url
        if not is_valid_individual_job_url(job.url):
            return None
        if "linkedin.com" in (job.url or "").lower() or (job.platform or "").lower() == "linkedin":
            return None

        try:
            await self._ensure_browser()
            page = await self._context.new_page()
            self._preloaded_pages[job.url] = page
            try:
                await page.route("**/*", _fast_route_interceptor)
            except Exception:
                pass

            logger.info("Pre-loading background tab for: %s at %s", job.title, job.company)
            await page.goto(job.url, wait_until="domcontentloaded", timeout=20000)

            # Fast batch fill standard profile fields in background
            await self._fast_batch_fill_js(page, job)

            return page
        except Exception as exc:
            self._preloaded_pages.pop(job.url, None)
            logger.debug("Background pre-load failed for %s: %s", job.url, exc)
            return None

    def _resolve_launch_args(self) -> dict:
        """Resolve Chrome launch arguments."""
        if self._launch_args:
            return self._launch_args

        from pipeline.chrome_profiles import get_launch_args

        self._launch_args = get_launch_args(
            target_name="Yash Daga",
            user_data_dir=self.config.browser.chrome_user_data_dir,
            profile_dir=self.config.browser.chrome_profile_dir,
            chrome_executable=self.config.browser.chrome_executable_path,
        )
        logger.info(
            "Chrome launch: exe=%s, profile=%s",
            self._launch_args["executable_path"],
            self._launch_args["profile_dir"],
        )
        return self._launch_args

    async def _ensure_browser(self):
        """Launch browser if not already running."""
        if self._context is not None:
            return

        async with self._browser_lock:
            if self._context is not None:
                return

            from playwright.async_api import async_playwright

            args = self._resolve_launch_args()

            if not hasattr(self, "_playwright") or not self._playwright:
                self._playwright = await async_playwright().start()

            user_data_path = Path(args["user_data_dir"])
            lock_file = user_data_path / "SingletonLock"
            socket_file = user_data_path / "SingletonSocket"
            cookie_file = user_data_path / "SingletonCookie"

            for stale in (lock_file, socket_file, cookie_file):
                if stale.exists() or stale.is_symlink():
                    with contextlib.suppress(OSError):
                        stale.unlink()

            is_headless = getattr(self.config.browser, "headless", False)
            try:
                self._context = await self._playwright.chromium.launch_persistent_context(
                    user_data_dir=args["user_data_dir"],
                    executable_path=args["executable_path"],
                    channel="chrome",
                    headless=is_headless,
                    args=args["args"],
                    viewport={"width": 1440, "height": 900},
                    ignore_https_errors=True,
                    accept_downloads=True,
                )
            except Exception as exc:
                if "SingletonLock" in str(exc) or "existing browser session" in str(exc):
                    logger.warning("Stale Chrome session detected (%s). Cleaning lock file...", exc)
                    for stale in (lock_file, socket_file, cookie_file):
                        if stale.exists() or stale.is_symlink():
                            with contextlib.suppress(OSError):
                                stale.unlink()
                    await asyncio.sleep(1.0)
                    self._context = await self._playwright.chromium.launch_persistent_context(
                        user_data_dir=args["user_data_dir"],
                        executable_path=args["executable_path"],
                        channel="chrome",
                        headless=is_headless,
                        args=args["args"],
                        viewport={"width": 1440, "height": 900},
                        ignore_https_errors=True,
                        accept_downloads=True,
                    )
                else:
                    raise
            logger.info("Browser launched with Chrome profile (headless=%s)", is_headless)

    async def close(self, force: bool = False):
        """Close the browser and cleanup.
        
        If review tabs were kept open and force is False, preserves the Chrome window.
        """
        if self._kept_pages and not force:
            logger.info("Preserving Chrome window with %d open review tab(s).", len(self._kept_pages))
            return

        if self._context:
            try:
                await self._context.close()
            except Exception as exc:
                logger.warning("Browser context already closed: %s", str(exc)[:120])
            self._context = None
        if hasattr(self, "_playwright") and self._playwright:
            try:
                await self._playwright.stop()
            except Exception as exc:
                logger.warning("Playwright already stopped: %s", str(exc)[:120])
            self._playwright = None
        logger.info("Browser closed")

    async def verify_browser(self) -> bool:
        """Launch browser and verify it works with the Chrome profile.

        Returns:
            True if browser launched successfully.
        """
        try:
            await self._ensure_browser()
            page = await self._context.new_page()
            await page.goto("about:blank")
            title = await page.title()
            await page.close()
            logger.info("Browser verification successful")
            return True
        except Exception:
            logger.exception("Browser verification failed")
            return False
        finally:
            await self.close()

    async def apply_to_job(
        self,
        job: Job,
        *,
        screenshot_dir: Path | None = None,
        max_retries: int = 2,
    ) -> ApplicationResult:
        """Apply to a single job via browser automation.

        Args:
            job: Job to apply to.
            screenshot_dir: Directory to save failure screenshots.
            max_retries: Maximum submit attempts before marking blocked.

        Returns:
            ApplicationResult with status and details.
        """
        result = ApplicationResult(job=job)

        # Policy safeguard: Immediately skip invalid URLs (directories, search listings, LinkedIn)
        if "linkedin.com" in (job.url or "").lower() or (job.platform or "").lower() == "linkedin":
            result.status = JobStatus.SKIPPED.value
            result.error_reason = "LinkedIn jobs excluded by policy to prevent account restrictions"
            logger.warning("Skipped LinkedIn job by policy: %s at %s (%s)", job.title, job.company, job.url)
            return result

        from pipeline.discovery import is_valid_individual_job_url
        if not is_valid_individual_job_url(job.url):
            result.status = JobStatus.SKIPPED.value
            result.error_reason = "Invalid directory/search listing or excluded URL skipped by policy"
            logger.warning("Skipped invalid URL by policy: %s at %s (%s)", job.title, job.company, job.url)
            return result

        await self._ensure_browser()

        # Check if tab was pre-loaded in background
        preloaded_page = self._preloaded_pages.pop(job.url, None)
        if preloaded_page and not self._page_is_closed(preloaded_page):
            page = preloaded_page
            existing_pages = set(self._context.pages)
            self._job_baseline_pages = existing_pages - {page}
            rlog.phase("PIPELINE", f"⚡ Using pre-loaded background tab for: {job.title} at {job.company}")
        else:
            existing_pages = set(self._context.pages)
            pages = [p for p in self._context.pages if not self._page_is_closed(p)]
            # Reuse initial blank tab if available, otherwise open a new page
            blank_pages = [p for p in pages if p.url in ("about:blank", "chrome://newtab/", "chrome://new-tab-page/")]
            if blank_pages:
                page = blank_pages[0]
                # Close any extra blank pages
                for extra_blank in blank_pages[1:]:
                    try:
                        await extra_blank.close()
                    except Exception:
                        pass
            else:
                page = await self._context.new_page()
            self._job_baseline_pages = (set(self._context.pages) - {page})

            # Fast loading: Block tracking scripts, ad pixels, and heavy media
            try:
                await page.route("**/*", _fast_route_interceptor)
            except Exception:
                pass

            # Stealth: Mask Playwright/CDP fingerprints before navigation
            try:
                await page.add_init_script(_STEALTH_JS)
            except Exception:
                pass

            try:
                # Navigate to job page
                rlog.phase("NAVIGATE", f"Opening job page: {job.url}")
                response = await page.goto(job.url, wait_until="domcontentloaded", timeout=25000)

                if response and response.status == 404:
                    result.status = JobStatus.SKIPPED.value
                    result.error_reason = "Job page returned 404 - posting may be removed"
                    rlog.detect("HTTP 404", True, "Posting may be removed")
                    return result
            except Exception as nav_err:
                result.status = JobStatus.BLOCKED.value
                result.error_reason = f"Navigation failed: {str(nav_err)[:100]}"
                return result

        try:
            await page.wait_for_timeout(1000)
            rlog.phase("DETECT", "Running pre-fill checks...")

            # Parallel fast checks — run URL + title checks first without reading body
            current_url = page.url

            # Check for CAPTCHA/bot detection
            captcha_detected = await self._detect_blocking(page)
            rlog.detect("CAPTCHA / Bot detection", captcha_detected)
            if captcha_detected:
                result.status = JobStatus.NEEDS_USER_INPUT.value
                result.error_reason = "CAPTCHA or bot verification required"
                if screenshot_dir:
                    await self._save_screenshot(page, screenshot_dir, job, "blocked")
                return result

            # Check for login requirement
            login_required = await self._detect_login_required(page) and not self._is_glassdoor_job(page, job) and not self._is_wellfound_job(page, job) and not self._is_naukri_job(page, job) and not self._is_cutshort_job(page, job)
            rlog.detect("Login required", login_required)
            if login_required:
                result.status = JobStatus.NEEDS_USER_INPUT.value
                result.error_reason = "Login required - session may have expired"
                if screenshot_dir:
                    await self._save_screenshot(page, screenshot_dir, job, "login-required")
                return result

            # Check if already applied
            already_applied = await self._detect_already_applied(page)
            rlog.detect("Already applied", already_applied)
            if already_applied:
                result.status = JobStatus.SKIPPED.value
                result.error_reason = "Already applied to this job"
                return result

            # Check for expired job or redirection to directory
            job_expired = await self._detect_expired_job(page, job.url)
            rlog.detect("Job expired", job_expired)
            if job_expired:
                result.status = JobStatus.SKIPPED.value
                result.error_reason = "Job posting is expired or closed (redirected to directory)"
                logger.info("Skipped closed/expired job: %s at %s (%s)", job.title, job.company, job.url)
                return result

            # Check for dedicated Cutshort flow
            if self._is_cutshort_job(page, job):
                rlog.phase("CUTSHORT", "Running dedicated Cutshort application flow with custom pitch message...")
                cs_status, cs_reason = await self._complete_cutshort_flow(page, job)
                if cs_status == "success":
                    result.status = JobStatus.SUBMITTED.value
                    result.applied_at = datetime.now()
                    result.confirmation_url = page.url
                    logger.info("Successfully applied via Cutshort: %s at %s", job.title, job.company)
                    return result
                if cs_status == "skipped":
                    result.status = JobStatus.SKIPPED.value
                    result.error_reason = cs_reason
                    return result
                if cs_status == "needs-input":
                    result.status = JobStatus.NEEDS_USER_INPUT.value
                    result.error_reason = cs_reason
                    result.manual_next_step = cs_reason
                    if screenshot_dir:
                        await self._save_screenshot(page, screenshot_dir, job, "cutshort-input")
                    return result

            # Check for dedicated Wellfound flow
            if self._is_wellfound_job(page, job):
                rlog.phase("WELLFOUND", "Running dedicated Wellfound application flow...")
                wf_status, wf_reason = await self._complete_wellfound_flow(page, job)
                if wf_status == "success":
                    result.status = JobStatus.SUBMITTED.value
                    result.applied_at = datetime.now()
                    result.confirmation_url = page.url
                    logger.info("Successfully applied via Wellfound: %s at %s", job.title, job.company)
                    return result
                if wf_status == "skipped":
                    result.status = JobStatus.SKIPPED.value
                    result.error_reason = wf_reason
                    return result
                if wf_status == "needs-input":
                    result.status = JobStatus.NEEDS_USER_INPUT.value
                    result.error_reason = wf_reason
                    result.manual_next_step = wf_reason
                    if screenshot_dir:
                        await self._save_screenshot(page, screenshot_dir, job, "wellfound-input")
                    return result

            # Check for dedicated Workday flow
            if self._is_workday_job(page, job):
                rlog.phase("WORKDAY", "Running dedicated Workday application flow...")
                wd_status, wd_reason = await self._complete_workday_flow(page, job)
                if wd_status == "success":
                    result.status = JobStatus.SUBMITTED.value
                    result.applied_at = datetime.now()
                    result.confirmation_url = page.url
                    logger.info("Successfully applied via Workday: %s at %s", job.title, job.company)
                    return result
                if wd_status == "needs-input":
                    result.status = JobStatus.NEEDS_USER_INPUT.value
                    result.error_reason = wd_reason
                    result.manual_next_step = wd_reason
                    if screenshot_dir:
                        await self._save_screenshot(page, screenshot_dir, job, "workday-input")
                    return result

            # Check for dedicated Naukri flow
            if self._is_naukri_job(page, job):
                rlog.phase("NAUKRI", "Running dedicated Naukri application flow...")
                nk_status, nk_reason, page = await self._complete_naukri_flow(page, job)
                if nk_status == "success":
                    result.status = JobStatus.SUBMITTED.value
                    result.applied_at = datetime.now()
                    result.confirmation_url = page.url
                    logger.info("Successfully applied via Naukri: %s at %s", job.title, job.company)
                    return result
                if nk_status == "skipped":
                    result.status = JobStatus.SKIPPED.value
                    result.error_reason = nk_reason
                    return result
                if nk_status == "needs-input":
                    result.status = JobStatus.NEEDS_USER_INPUT.value
                    result.error_reason = nk_reason
                    result.manual_next_step = nk_reason
                    if screenshot_dir:
                        await self._save_screenshot(page, screenshot_dir, job, "naukri-input")
                    return result
                if nk_status == "redirected":
                    logger.info("Naukri redirected to external employer site: %s", page.url)

            # Check if page is already on a submission confirmation page (e.g. Naukri /saveApply or Applied to confirmation)
            if await self._success_detected(page):
                result.status = JobStatus.SUBMITTED.value
                result.applied_at = datetime.now()
                result.confirmation_url = page.url
                logger.info("Submission confirmation detected on initial page load: %s at %s", job.title, job.company)
                return result

            # Try to find and click Apply button
            rlog.phase("APPLY", "Looking for Apply button...")
            apply_clicked = await self._click_apply_button(page)
            if apply_clicked:
                await page.wait_for_timeout(1500)

            # If clicking Apply opened a new tab, switch to it
            page = await self._select_application_page(page, job.url)

            # Check again after clicking apply / tab switch if redirected to confirmation page
            if await self._success_detected(page):
                result.status = JobStatus.SUBMITTED.value
                result.applied_at = datetime.now()
                result.confirmation_url = page.url
                logger.info("Submission confirmation detected after apply click: %s at %s", job.title, job.company)
                return result

            handoff_status, handoff_reason, page = await self._handle_source_portal_handoff(page, job)
            if handoff_status == "needs-input":
                result.status = JobStatus.NEEDS_USER_INPUT.value
                result.error_reason = handoff_reason
                result.manual_next_step = handoff_reason
                if screenshot_dir:
                    await self._save_screenshot(page, screenshot_dir, job, "portal-handoff")
                return result

            # Check if this is a chatbot interface
            rlog.phase("CHATBOT", "Checking for chatbot interface...")
            chatbot_result = await self._handle_chatbot(page, job)
            if chatbot_result == "submitted":
                result.status = JobStatus.SUBMITTED.value
                result.applied_at = datetime.now()
                result.confirmation_url = page.url
                logger.info("Successfully applied via chatbot: %s at %s", job.title, job.company)
                return result
            if chatbot_result == "needs-input":
                result.status = JobStatus.NEEDS_USER_INPUT.value
                result.error_reason = "Chatbot asked a question that needs user input"
                if screenshot_dir:
                    await self._save_screenshot(page, screenshot_dir, job, "needs-input")
                return result

            rlog.phase("FORM-FILL", "Starting standard application flow...")
            flow_status, flow_reason = await self._complete_standard_application_flow(page, job)
            if flow_status == "success":
                result.status = JobStatus.SUBMITTED.value
                result.applied_at = datetime.now()
                result.confirmation_url = page.url
                logger.info("Successfully applied: %s at %s", job.title, job.company)
                return result
            if flow_status == "needs-input":
                result.status = JobStatus.NEEDS_USER_INPUT.value
                result.error_reason = flow_reason
                result.manual_next_step = flow_reason
                if screenshot_dir:
                    await self._save_screenshot(page, screenshot_dir, job, "needs-input")
                return result

            # All attempts failed
            result.status = JobStatus.WIDGET_BLOCKED.value
            result.error_reason = flow_reason or "Could not reach a submittable application form"
            result.manual_next_step = "Open manually and submit"
            if screenshot_dir:
                await self._save_screenshot(page, screenshot_dir, job, "submit-failed")

        except Exception as e:
            result.status = JobStatus.BLOCKED.value
            result.error_reason = f"Browser error: {str(e)[:200]}"
            logger.exception("Error applying to %s at %s", job.title, job.company)
            if screenshot_dir:
                try:
                    await self._save_screenshot(page, screenshot_dir, job, "error")
                except Exception:
                    pass

        finally:
            baseline_pages = self._job_baseline_pages or set()
            preloaded_set = set(self._preloaded_pages.values())
            kept_set = set(self._kept_page_objects)
            protected_pages = baseline_pages | preloaded_set | kept_set

            should_keep = (
                self._keep_tabs_limit > 0
                and len(self._kept_pages) < self._keep_tabs_limit
                and result.status != JobStatus.SUBMITTED.value
                and result.status != JobStatus.SKIPPED.value
                and page is not None
                and not self._page_is_closed(page)
            )

            if should_keep:
                # Keep the active page open for manual review
                kept_url = page.url if page else "unknown"
                self._kept_pages.append((kept_url, job.company, job.title))
                self._kept_page_objects.append(page)
                protected_pages.add(page)
                rlog.phase(
                    "KEEP-TAB",
                    f"Keeping tab open for manual review ({len(self._kept_pages)}/{self._keep_tabs_limit}): "
                    f"{job.title} at {job.company}"
                )

            # Close extra spawned pages (popups, intermediate redirects) not in protected_pages
            for open_page in list(self._context.pages if self._context else []):
                if open_page in protected_pages:
                    continue
                if not should_keep and open_page == page:
                    try:
                        await open_page.close()
                    except Exception:
                        pass
                    continue
                try:
                    await open_page.close()
                except Exception:
                    pass

            self._job_baseline_pages = None

        return result

    async def _detect_blocking(self, page) -> bool:
        """Check if the page shows CAPTCHA or bot detection."""
        blocking_indicators = [
            "captcha", "recaptcha", "hcaptcha", "cf-challenge",
            "verify you are human", "bot detected", "access denied",
        ]
        try:
            title = (await page.title()).lower()
            if any(ind in title for ind in blocking_indicators):
                return True
                
            # Only check visible body text, not raw HTML source which contains hidden scripts
            body_text = (await page.inner_text("body")).lower()
            
            # Require the blocking text to be very prominent (e.g. short page)
            # True bot pages usually have very little text
            if len(body_text) < 2000 and any(ind in body_text for ind in blocking_indicators):
                return True
                
            return False
        except Exception:
            return False

    async def _detect_login_required(self, page) -> bool:
        """Check if the page requires login."""
        login_indicators = [
            "sign in", "log in", "login", "create account",
            "sign up", "authentication required",
        ]
        try:
            # Check if URL redirected to a login page
            url = page.url.lower()
            if any(ind.replace(" ", "") in url for ind in ["signin", "login", "auth"]):
                return True

            # Check page content for login prompts in visible text only
            body_text = (await page.inner_text("body")).lower()
            # Only flag if it's primarily a login page, not just a form with login link
            login_count = sum(1 for ind in login_indicators if ind in body_text)
            
            # If the page has a lot of text, it's likely a job description, not a login wall
            if len(body_text) > 2000:
                return False
                
            return login_count >= 3
        except Exception:
            return False

    async def _detect_already_applied(self, page) -> bool:
        """Check if the job is already applied."""
        try:
            body_text = (await page.inner_text("body")).lower()
            if "you have already applied" in body_text or "already applied" in body_text:
                return True
            
            # Naukri specific check: disabled button with text "Applied"
            applied_btn = page.locator('button:has-text("Applied")')
            if await applied_btn.count() > 0:
                # Make sure it's an exact match "Applied" (not "Apply")
                if await applied_btn.first.is_visible():
                    text = await applied_btn.first.inner_text()
                    if text.strip().lower() == "applied":
                        return True
                        
            return False
        except Exception:
            return False

    async def _detect_expired_job(self, page, job_url: str = "") -> bool:
        """Check if the job posting is expired, closed, or redirected to a general careers portal."""
        try:
            current_url = page.url.lower().rstrip("/")
            if "error=true" in current_url or "error=404" in current_url or "error=not_found" in current_url:
                logger.info("Detected error/expired URL parameter: %s", page.url)
                return True

            body_text = (await self._safe_body_text(page)).lower()
            expired_phrases = (
                "job you are looking for is expired",
                "this job is no longer available",
                "this position has expired",
                "this job posting has expired",
                "job posting is expired",
                "no longer accepting applications",
                "this position has been filled",
                "job closed",
                "posting expired",
                "this job has expired",
                "job is no longer active",
                "opening is closed",
                "job expired",
                "page not found",
                "job not found",
                "position is no longer available",
                "no open positions matching",
                "the job you're looking for has been filled",
                "this role is no longer open",
                "explore other open roles",
                "we couldn't find that job",
                "the page you are looking for doesn't exist",
                "the page you are looking for does not exist",
                "this posting is closed",
                "this posting is no longer available",
            )
            for phrase in expired_phrases:
                if phrase in body_text:
                    logger.info("Detected expired job posting: '%s'", phrase)
                    return True

            title = (await page.title()).lower()
            if "job expired" in title or "expired job" in title or "position closed" in title or "page not found" in title:
                return True

            # Check if an individual job URL redirected to a generic careers directory/search page
            current_url = page.url.lower().rstrip("/")
            if job_url:
                from pipeline.discovery import is_valid_individual_job_url
                # If original URL was an individual job but current URL is a directory/search page
                if not is_valid_individual_job_url(current_url) and not any(auth in current_url for auth in ("login", "auth", "sso", "session", "myapply", "apply")):
                    logger.info("Job redirected to generic directory/careers page: %s", page.url)
                    return True
                # Check for direct career landing page redirects
                if any(current_url.endswith(suffix) for suffix in ("/careers", "/jobs", "/search", "/open-roles")):
                    logger.info("Job redirected to general careers root: %s", page.url)
                    return True

            return False
        except Exception as exc:
            logger.debug("Error checking for expired job: %s", exc)
            return False

    async def _click_apply_button(self, page) -> bool:
        """Find and click the Apply button on a job page."""
        apply_selectors = [
            '[data-ui="overview-apply-btn"]',
            '[data-ui="application-tab"]',
            'a:has-text("APPLICATION")',
            'button:has-text("Apply for this job")',
            'a:has-text("Apply for this job")',
            '[role="button"]:has-text("Apply for this job")',
            'button:has-text("APPLY FOR THIS JOB")',
            'a:has-text("APPLY FOR THIS JOB")',
            '[role="button"]:has-text("APPLY FOR THIS JOB")',
            'button:has-text("Apply on employer site")',
            'a:has-text("Apply on employer site")',
            'button:has-text("Apply on company site")',
            'a:has-text("Apply on company site")',
            'button:has-text("Apply Now")',
            'a:has-text("Apply Now")',
            '[role="button"]:has-text("Apply Now")',
            'button:has-text("Apply")',
            'a:has-text("Apply")',
            '[role="button"]:has-text("Apply")',
            '[data-qa*="apply" i]',
            '[class*="apply-button" i]',
            '[class*="apply_button" i]',
            '[id*="apply-button" i]',
            '[id*="apply_button" i]',
            'a[href*="/apply"]',
            'a[href*="#apply"]',
            'button[id*="apply" i]',
            'a[id*="apply" i]',
            '[data-qa="btn-apply"]',
            '.apply-button',
            '#apply-button',
        ]
        for selector in apply_selectors:
            try:
                if await self._click_first_visible_locator(page, page.locator(selector), selector, timeout_ms=2000):
                    rlog.navigate("Clicked apply button", selector)
                    return True
            except Exception:
                continue
        rlog.navigate("No apply button found on page")
        return False

    async def _select_application_page(self, current_page, source_url: str):
        """Pick the most likely employer/application tab after a portal click."""
        await self._wait_for_application_ui(current_page, short=True)
        if not self._context:
            return current_page

        baseline_pages = self._job_baseline_pages or set()
        preloaded_set = set(self._preloaded_pages.values())
        kept_set = set(self._kept_page_objects)
        excluded_pages = (baseline_pages | preloaded_set | kept_set) - {current_page}

        pages = [
            candidate for candidate in self._context.pages
            if candidate not in excluded_pages and not self._page_is_closed(candidate)
        ]
        if current_page not in pages:
            pages.append(current_page)
        if len(pages) <= 1:
            return current_page

        source_host = _host(source_url)
        for candidate in reversed(pages):
            candidate_url = candidate.url
            candidate_host = _host(candidate_url)
            if not candidate_host or candidate_url == "about:blank":
                continue
            if self._is_external_application_host(candidate_host, source_host):
                try:
                    await self._wait_for_application_ui(candidate, short=True)
                except Exception:
                    pass
                rlog.page_switch(current_page.url, candidate.url)
                return candidate

        return pages[-1]

    async def _complete_standard_application_flow(
        self,
        page,
        job: Job,
        *,
        max_steps: int = 5,
    ) -> tuple[str, str]:
        """Fill and advance a normal multi-step application flow."""
        last_reason = "Could not reach a submittable application form"
        prev_url = ""
        stall_count = 0  # consecutive steps with same URL and 0 new fills
        total_filled_ever = 0

        for step in range(1, max_steps + 1):
            page = await self._select_application_page(page, job.url)
            if self._page_is_closed(page):
                return "needs-input", "Application page closed before automation could continue"
            if self._requires_existing_account_login_url(page.url):
                return "needs-input", "Employer site requires existing account sign-in before applying"

            await self._wait_for_application_ui(page)
            if self._page_is_closed(page):
                return "needs-input", "Application page closed before automation could continue"
            if self._requires_existing_account_login_url(page.url):
                return "needs-input", "Employer site requires existing account sign-in before applying"

            handoff_status, handoff_reason, page = await self._handle_source_portal_handoff(page, job)
            if handoff_status == "needs-input":
                return "needs-input", handoff_reason
            page = await self._select_application_page(page, job.url)
            if self._page_is_closed(page):
                return "needs-input", "Application page closed before automation could continue"
            if self._requires_existing_account_login_url(page.url):
                return "needs-input", "Employer site requires existing account sign-in before applying"

            if await self._detect_blocking(page):
                return "needs-input", "CAPTCHA or bot detection triggered"

            body_text = await self._safe_body_text(page)
            if self._portal_requires_manual_verification_text(body_text):
                return "needs-input", "Manual email, OTP, or identity verification is required"
            if await self._success_detected(page):
                return "success", ""

            current_url = page.url

            # Apply pre-click if form is not yet revealed or is on job overview tab
            try:
                input_count = await page.locator('input:not([type="hidden"]), textarea').count()
                if input_count < 3:
                    apply_candidates = page.locator(
                        '[data-ui="overview-apply-btn"]:visible, [data-ui="application-tab"]:visible, '
                        'button:has-text("Apply for this job"):visible, a:has-text("Apply for this job"):visible, '
                        'button:has-text("APPLY FOR THIS JOB"):visible, a:has-text("APPLY FOR THIS JOB"):visible, '
                        '[role="button"]:has-text("APPLY FOR THIS JOB"):visible, '
                        'button:has-text("Apply Now"):visible, a:has-text("Apply Now"):visible, '
                        'button:has-text("Apply"):visible, a:has-text("Apply"):visible, '
                        '[data-qa*="apply"]:visible, .apply-button:visible, #apply-button:visible, '
                        'a:has-text("APPLICATION"):visible'
                    )
                    if await apply_candidates.count() > 0:
                        btn = apply_candidates.first
                        await btn.scroll_into_view_if_needed(timeout=2000)
                        await btn.click()
                        await page.wait_for_timeout(800)
            except Exception:
                pass

            filled, form_stats = await self._fill_form(page, job)
            filled += await self._handle_consent_checkboxes(page)
            uploaded = False
            if self.resume_path and self.resume_path.is_file():
                # Only upload if we haven't uploaded yet this job (avoid repeated re-uploads on same page)
                if not total_filled_ever or filled > 0:
                    uploaded = await self._upload_resume(page)
                    if uploaded:
                        form_stats.resume_uploaded = True
            rlog.form_fill_summary(form_stats)

            total_filled_ever += filled
            rlog.flow_step(step, max_steps, current_url, filled, uploaded)

            # Stall detection: same URL, no new fields filled, no upload — we're looping
            if current_url == prev_url and filled == 0 and not uploaded:
                stall_count += 1
                if stall_count >= 2:
                    # Stuck in a loop — hand off for manual review
                    if total_filled_ever > 0:
                        return "needs-input", "Form partially filled — manual submit required (auto-submit loop detected)"
                    return "needs-input", "Application form did not progress — requires manual interaction"
            else:
                stall_count = 0
            prev_url = current_url

            # 1. If form fields are present, attempt submission first
            if filled > 0 or uploaded:
                submit_result = await self._try_submit(page)
                if submit_result == "success":
                    return "success", ""
                if submit_result == "needs-input":
                    return "needs-input", "Form has required fields or validation checks for manual review"
                # Submit failed — if URL didn't change after submit, hand off immediately
                if page.url == current_url:
                    if await self._required_error_detected(page):
                        return "needs-input", "Form has required fields that automation could not answer safely"
                    return "needs-input", "Form filled — manual review and submit required"

            # 2. Check for intermediate multi-step wizard buttons (Next, Continue, etc)
            if await self._click_intermediate_application_action(page):
                await page.wait_for_timeout(800)
                continue

            if step == 1 and filled == 0 and not uploaded:
                rlog.phase("FLOW", "Waiting for application form to render...")
                await page.wait_for_timeout(1200)
                continue

            if await self._required_error_detected(page):
                return "needs-input", "Form has required fields that automation could not answer safely"

            if total_filled_ever > 0:
                return "needs-input", "Form fields filled - ready for manual review and submission"

            last_reason = "No usable Continue, Next, Apply, or Submit action was found on the application page"
            break

        return "error", last_reason

    async def _click_intermediate_application_action(self, page) -> bool:
        """Click non-final navigation buttons that reveal the real application form."""
        # Removed: "Register", "Create Account", "Create account", "Create Profile", "Create profile"
        # — these match Cutshort/other login-wall signup buttons, not real wizard steps
        labels = (
            "APPLICATION",
            "Apply for this job",
            "Apply",
            "Apply Now",
            "Apply now",
            "Apply Manually",
            "Apply manually",
            "Apply with Resume",
            "Apply with resume",
            "Submit Resume",
            "Upload Resume",
            "Start application",
            "Start Application",
            "Start my application",
            "Start My Application",
            "Start",
            "Get Started",
            "Get started",
            "Continue",
            "Continue application",
            "Continue Application",
            "Continue to next step",
            "Save and Continue",
            "Next",
            "Proceed",
            "Review",
        )
        for label in labels:
            if await self._click_exact_button_like(page, label):
                logger.info("Clicked intermediate application action: %s", label)
                return True
        return False

    async def _wait_for_application_ui(self, page, *, short: bool = False) -> None:
        # Short: just domcontentloaded + 400ms (used after intermediate clicks)
        # Normal: domcontentloaded + networkidle (capped) + 800ms
        dc_timeout = 3000 if short else 6000
        ni_timeout = 2000 if short else 4000
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=dc_timeout)
        except Exception:
            pass
        try:
            await page.wait_for_load_state("networkidle", timeout=ni_timeout)
        except Exception:
            pass
        try:
            await page.wait_for_timeout(400 if short else 800)
        except Exception:
            pass

    @staticmethod
    def _page_is_closed(page) -> bool:
        try:
            return bool(page.is_closed())
        except Exception:
            return True

    @staticmethod
    def _requires_existing_account_login_url(url: str) -> bool:
        parsed = urlparse(url)
        host = parsed.netloc.lower()
        path = parsed.path.lower()
        query = parsed.query.lower()
        value = f"{host} {path} {query}"
        existing_account_hosts = (
            "idmsa.apple.com",
            "appleid.apple.com",
            "accounts.google.com",
            "login.microsoftonline.com",
        )
        if any(provider in host for provider in existing_account_hosts):
            return True
        if "apple.com" in host and ("signin" in path or "sign-in" in path):
            return True
        return ("single sign-on" in value or "sso" in value) and "workdayjobs" not in host

    async def _handle_source_portal_handoff(self, page, job: Job) -> tuple[str, str, object]:
        """Move through source-site handoff screens before the real ATS form."""
        source_host = _host(job.url)
        current_host = _host(page.url)
        if not (_is_source_portal_host(source_host) or _is_source_portal_host(current_host)):
            return "ready", "", page

        for step in range(6):
            page = await self._select_application_page(await self._current_page(page), job.url)

            if self._external_redirect_complete(page.url, job.url):
                logger.info("Source portal handoff completed: %s", page.url)
                return "ready", "", page

            if await self._detect_blocking(page):
                return "needs-input", "Source portal showed CAPTCHA or bot verification before employer redirect", page

            body_text = await self._safe_body_text(page)
            if self._portal_requires_manual_verification_text(body_text):
                return "needs-input", "Source portal requires manual email, OTP, or identity verification", page

            dialog_scope = await self._visible_dialog_scope(page)
            if dialog_scope:
                await self._fill_form(page, job, scope=dialog_scope)
                await self._handle_consent_checkboxes(page, scope=dialog_scope)
                if await self._click_source_handoff_action(page):
                    await page.wait_for_timeout(3000)
                    continue

            if await self._click_source_handoff_action(page):
                await page.wait_for_timeout(3000)
                continue

            if await self._click_apply_button(page):
                await page.wait_for_timeout(3000)
                continue

            if self._source_redirected_without_destination_text(body_text):
                await page.wait_for_timeout(4000)
                page = await self._select_application_page(page, job.url)
                if self._external_redirect_complete(page.url, job.url):
                    return "ready", "", page
                return (
                    "needs-input",
                    "Source portal says it redirected, but the employer application tab is not available",
                    page,
                )

            if self._is_glassdoor_handoff_text(body_text):
                return "needs-input", "Glassdoor handoff modal needs a manual action that automation could not identify", page

            return "ready", "", page

        page = await self._current_page(page)
        if self._external_redirect_complete(page.url, job.url):
            return "ready", "", page
        return "needs-input", "Source portal did not redirect to the employer application after several handoff attempts", page

    async def _current_page(self, page):
        if self._context and self._context.pages:
            return self._context.pages[-1]
        return page

    async def _safe_body_text(self, page) -> str:
        try:
            return await page.inner_text("body")
        except Exception:
            return ""

    async def _click_source_handoff_action(self, page) -> bool:
        # Do not click generic buttons on Glassdoor community/forum pages
        page_url = getattr(page, "url", "").lower()
        if "/community/" in page_url or "/reviews/" in page_url or "/overview/" in page_url:
            # On forum/overview pages, only click explicit apply/employer site buttons
            labels = (
                "Apply on employer site",
                "Apply on company site",
                "Continue to employer site",
                "Continue to company site",
                "Continue to application",
                "Apply now",
            )
            for label in labels:
                if await self._click_exact_button_like(page, label):
                    logger.info("Clicked priority portal handoff action on community page: %s", label)
                    return True
            return False

        priority_labels = (
            "Apply on employer site",
            "Apply on company site",
            "Continue to employer site",
            "Continue to company site",
            "Continue to application",
            "Continue to apply",
            "Start my application",
            "Start My Application",
            "Start application",
        )
        for label in priority_labels:
            if await self._click_exact_button_like(page, label):
                logger.info("Clicked priority source portal handoff action: %s", label)
                return True

        secondary_labels = (
            "Accept Terms and continue",
            "Accept Terms and Continue",
            "Accept and continue",
            "Accept and Continue",
            "Accept Terms",
            "Agree and continue",
            "Agree and Continue",
            "Proceed to employer site",
            "Proceed to application",
        )
        for label in secondary_labels:
            if await self._click_exact_button_like(page, label):
                logger.info("Clicked source portal handoff action: %s", label)
                return True
        return False

    async def _click_glassdoor_handoff_action(self, page) -> bool:
        return await self._click_source_handoff_action(page)

    async def _click_exact_button_like(self, page, label: str) -> bool:
        roots = [page]
        try:
            roots.extend(frame for frame in page.frames if frame not in roots)
        except Exception:
            pass

        for root in roots:
            dialog_scope = await self._visible_dialog_scope(root)
            if dialog_scope and await self._click_exact_button_like_in_scope(page, dialog_scope, label):
                return True

        for root in roots:
            if await self._click_exact_button_like_in_scope(page, root, label):
                return True

        return False

    async def _click_exact_button_like_in_scope(self, page, scope, label: str) -> bool:
        pattern = re.compile(rf"^\s*{re.escape(label)}\s*$", re.IGNORECASE)
        for role in ("button", "link"):
            try:
                if await self._click_first_visible_locator(page, scope.get_by_role(role, name=pattern), label):
                    return True
            except Exception:
                continue
        try:
            if await self._click_first_visible_locator(page, scope.get_by_text(pattern), label):
                return True
        except Exception:
            pass
        return False

    async def _visible_dialog_scope(self, page):
        selectors = (
            '[role="dialog"]',
            '[aria-modal="true"]',
            '.modal',
            '[class*="modal" i]',
            '[data-test*="modal" i]',
        )
        roots = [page]
        try:
            roots.extend(frame for frame in page.frames if frame not in roots)
        except Exception:
            pass
        for root in roots:
            for selector in selectors:
                try:
                    dialogs = root.locator(selector)
                    count = await dialogs.count()
                    for index in range(min(count, 6)):
                        dialog = dialogs.nth(index)
                        if await dialog.is_visible(timeout=500):
                            return dialog
                except Exception:
                    continue
        return None

    async def _click_first_visible_locator(
        self,
        page,
        locator,
        action_name: str,
        *,
        timeout_ms: int = 1000,
        max_matches: int = 8,
    ) -> bool:
        try:
            count = await locator.count()
        except Exception:
            count = 0

        for index in range(min(count, max_matches)):
            control = locator.nth(index)
            try:
                if not await control.is_visible(timeout=timeout_ms):
                    continue
                disabled = await control.get_attribute("disabled")
                aria_disabled = await control.get_attribute("aria-disabled")
                if disabled is not None or aria_disabled == "true":
                    continue
                await self._click_control_and_wait(page, control, action_name)
                return True
            except Exception:
                continue

        return False

    async def _click_control_and_wait(self, page, control, action_name: str) -> None:
        popup_task = None
        if self._context:
            popup_task = asyncio.create_task(self._context.wait_for_event("page", timeout=5000))

        try:
            await control.scroll_into_view_if_needed(timeout=2000)
            await control.click(timeout=5000)
        except Exception:
            try:
                await control.click(timeout=3000, force=True)
            except Exception:
                if popup_task:
                    popup_task.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await popup_task
                raise

        popup = None
        if popup_task:
            try:
                popup = await popup_task
            except Exception:
                popup = None

        if popup:
            try:
                await popup.wait_for_load_state("domcontentloaded", timeout=10000)
                logger.info("Action '%s' opened a new tab: %s", action_name, popup.url)
            except Exception:
                pass
            return

        await self._wait_for_application_ui(page, short=True)

    def _is_glassdoor_job(self, page, job: Job) -> bool:
        value = f"{job.platform} {job.url} {page.url}".lower()
        return "glassdoor" in value

    def _external_redirect_complete(self, current_url: str, source_url: str) -> bool:
        current_host = _host(current_url)
        source_host = _host(source_url)
        if not current_host:
            return False
        return self._is_external_application_host(current_host, source_host)

    def _is_external_application_host(self, candidate_host: str, source_host: str) -> bool:
        if not candidate_host or candidate_host == source_host:
            return False
        if _is_source_portal_host(candidate_host) and _is_source_portal_host(source_host):
            return False
        return True

    @staticmethod
    def _is_glassdoor_handoff_text(body_text: str) -> bool:
        text = _normalize_control_text(body_text).replace("'", "")
        indicators = (
            "youre on your way to apply",
            "apply on employer site",
            "let other companies",
            "continue to application",
            "continue to employer site",
            "create an account",
        )
        return any(indicator in text for indicator in indicators)

    @staticmethod
    def _portal_requires_manual_verification_text(body_text: str) -> bool:
        text = _normalize_control_text(body_text)
        indicators = (
            "verification code",
            "one-time code",
            "one time code",
            "otp",
            "check your email",
            "code sent to",
            "verify your identity",
            "multi-factor",
            "multifactor",
        )
        return any(indicator in text for indicator in indicators)

    @staticmethod
    def _source_redirected_without_destination_text(body_text: str) -> bool:
        text = _normalize_control_text(body_text)
        indicators = (
            "you were redirected to the company website",
            "redirected to the company website",
            "for completing your job application process",
            "we opened a new tab",
            "continue on the company website",
        )
        return any(indicator in text for indicator in indicators)

    async def _fast_batch_fill_js(self, page, job: Job) -> int:
        """Fast client-side single-pass batch DOM filler for standard candidate profile fields.

        Executes directly inside Chrome in <10ms and dispatches native React/Angular/Vue input events.
        """
        p = self.form_filler.profile
        first_name = getattr(p, "first_name", "Yash")
        last_name = getattr(p, "last_name", "Daga")
        linkedin_url = p.linkedin if p.linkedin.startswith("http") else f"https://{p.linkedin}"
        github_url = p.github if p.github.startswith("http") else f"https://{p.github}"
        portfolio_url = p.portfolio if p.portfolio.startswith("http") else f"https://{p.portfolio}"

        profile_map = {
            "first_name": first_name,
            "last_name": last_name,
            "full_name": p.full_name,
            "email": p.email,
            "phone": p.phone,
            "phone_with_code": f"+91{p.phone}",
            "linkedin": linkedin_url,
            "github": github_url,
            "portfolio": portfolio_url,
            "location": "Bengaluru, India",
            "city": "Bengaluru",
            "state": "Karnataka",
            "country": "India",
            "company": p.current_company,
            "title": p.current_role,
            "experience": getattr(p, "total_experience_years", "1.3"),
            "notice": getattr(p, "notice_period_days", "0"),
            "current_ctc": getattr(p, "current_ctc_lpa", "4"),
            "expected_ctc": getattr(p, "expected_ctc_lpa", "7"),
            "university": "Vellore Institute of Technology",
            "degree": "Bachelor's Degree",
            "discipline": "Computer Science",
            "graduation": "2024",
        }

        js_code = """
        (profile) => {
            let filledCount = 0;
            const elements = Array.from(document.querySelectorAll('input:not([type="hidden"]):not([type="submit"]):not([type="button"]):not([type="file"]):not([type="radio"]):not([type="checkbox"]), textarea'));

            for (const el of elements) {
                if (!el.offsetParent && el.offsetWidth === 0 && el.offsetHeight === 0) continue;
                if (el.value && el.value.trim().length > 0) continue;

                let labelText = '';
                if (el.labels && el.labels[0]) {
                    labelText = el.labels[0].innerText || '';
                }
                if (!labelText) {
                    labelText = el.getAttribute('aria-label') || el.getAttribute('data-field-name') || el.getAttribute('data-qa') || '';
                }
                if (!labelText) {
                    let parent = el.parentElement;
                    for (let d = 0; d < 4 && parent; d++) {
                        const heading = parent.querySelector('label, [class*="label" i], [class*="title" i], [class*="heading" i], span, p, h1, h2, h3, h4, h5, h6');
                        if (heading && heading !== el && heading.innerText && heading.innerText.trim().length > 0 && heading.innerText.trim().length < 80) {
                            labelText = heading.innerText;
                            break;
                        }
                        if (parent.previousElementSibling && parent.previousElementSibling.innerText && parent.previousElementSibling.innerText.trim().length < 80) {
                            labelText = parent.previousElementSibling.innerText;
                            break;
                        }
                        parent = parent.parentElement;
                    }
                }
                if (!labelText) {
                    labelText = (el.placeholder || '') + ' ' + (el.name || '') + ' ' + (el.id || '');
                }
                labelText = labelText.toLowerCase().trim();

                if (!labelText) continue;
                if (/ssn|aadhaar|pan\\s*card|passport|credit\\s*card|bank\\s*account/i.test(labelText)) continue;

                let matchedVal = null;
                if (/\\b(first\\s*name|given\\s*name)\\b/i.test(labelText) && profile.first_name) {
                    matchedVal = profile.first_name;
                } else if (/\\b(last\\s*name|surname|family\\s*name)\\b/i.test(labelText) && profile.last_name) {
                    matchedVal = profile.last_name;
                } else if (/\\b(full\\s*name|candidate\\s*name|your\\s*name|legal\\s*name|name)\\b/i.test(labelText) && !/company|file|user_name|username|project/i.test(labelText) && profile.full_name) {
                    matchedVal = profile.full_name;
                } else if ((/\\be-?mail\\b/i.test(labelText) || /hello@example\\.com/i.test(labelText)) && profile.email) {
                    matchedVal = profile.email;
                } else if (/\\b(country\\s*code|dialing\\s*code)\\b/i.test(labelText)) {
                    matchedVal = "+91";
                } else if (/\\b(phone|mobile|cell|contact\\s*number|phone\\s*number)\\b/i.test(labelText) && profile.phone) {
                    matchedVal = profile.phone;
                } else if (/linkedin|profile\\s*url|professional\\s*profile/i.test(labelText) && profile.linkedin) {
                    matchedVal = profile.linkedin;
                } else if (/github/i.test(labelText) && profile.github) {
                    matchedVal = profile.github;
                } else if (/\\b(portfolio|personal\\s*website|website|url)\\b/i.test(labelText) && profile.portfolio) {
                    matchedVal = profile.portfolio;
                } else if (/\\b(current\\s*company|current\\s*employer|employer)\\b/i.test(labelText) && profile.company) {
                    matchedVal = profile.company;
                } else if (/\\b(current\\s*title|job\\s*title|current\\s*role)\\b/i.test(labelText) && profile.title) {
                    matchedVal = profile.title;
                } else if (/\\b(years\\s*of\\s*experience|total\\s*experience)\\b/i.test(labelText) && profile.experience) {
                    matchedVal = profile.experience;
                } else if (/\\b(notice\\s*period)\\b/i.test(labelText) && profile.notice) {
                    matchedVal = profile.notice;
                } else if (/\\b(current\\s*(?:ctc|salary|compensation))\\b/i.test(labelText) && profile.current_ctc) {
                    matchedVal = profile.current_ctc;
                } else if (/\\b(expected\\s*(?:ctc|salary|compensation))\\b/i.test(labelText) && profile.expected_ctc) {
                    matchedVal = profile.expected_ctc;
                } else if (/\\b(graduation\\s*year|year\\s*of\\s*completion)\\b/i.test(labelText) && profile.graduation) {
                    matchedVal = profile.graduation;
                }

                if (matchedVal) {
                    try {
                        el.focus();
                        const prototype = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
                        const descriptor = Object.getOwnPropertyDescriptor(prototype, 'value');
                        if (descriptor && descriptor.set) {
                            descriptor.set.call(el, matchedVal);
                        } else {
                            el.value = matchedVal;
                        }
                        el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
                        el.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
                        el.dispatchEvent(new Event('blur', { bubbles: true, composed: true }));
                        filledCount++;
                    } catch (e) {
                        el.value = matchedVal;
                        filledCount++;
                    }
                }
            }
            return filledCount;
        }
        """
        total_filled = 0
        try:
            total_filled += await page.evaluate(js_code, profile_map)
        except Exception as e:
            logger.debug("Fast batch JS fill skipped: %s", e)

        for frame in getattr(page, "frames", []):
            if frame == getattr(page, "main_frame", None):
                continue
            try:
                total_filled += await frame.evaluate(js_code, profile_map)
            except Exception:
                pass

        return total_filled

    async def _inject_review_hud(self, page, job: Job, status: str = "needs-review", filled_count: int = 0) -> None:
        """No-op: review HUD disabled per user preference."""
        return

    async def _fill_form(self, page, job: Job, *, scope=None) -> int:
        """Fill visible form fields using the form filler.

        Returns:
            Tuple of (number of fields filled, FormFillStats).
        """
        filled = 0
        filled_radio_groups = set()
        stats = rlog.new_form_stats()

        # ── Fast Client-Side Batch Fill (0.5ms single-pass DOM injector) ──
        try:
            fast_count = await self._fast_batch_fill_js(page, job)
            if fast_count > 0:
                filled += fast_count
                stats.filled_profile += fast_count
                logger.info("Fast batch JS filled %d profile fields instantly", fast_count)
        except Exception as e:
            logger.debug("Fast batch fill initial run error: %s", e)

        roots = [scope] if scope else [page] + [f for f in getattr(page, "frames", []) if f != getattr(page, "main_frame", None)]

        for root in roots:
            try:
                inputs = root.locator("input:visible, textarea:visible, select:visible")
                count = await inputs.count()
                stats.total_scanned += count
                logger.debug("Found %d visible form fields to process in root", count)

                for i in range(count):
                    element = inputs.nth(i)
                    try:
                        metadata = await self._field_metadata(element)
                        tag_name = metadata.get("tag_name", "input")
                        field_type = metadata.get("type") or "text"
                        if tag_name == "select":
                            field_type = "select"

                        if field_type in ("hidden", "submit", "button", "file"):
                            continue

                        label = self._field_descriptor(metadata)

                        if not label:
                            continue

                        # If text/textarea already filled by fast batch fill, skip immediately
                        if field_type in ("text", "textarea", "email", "tel", "url"):
                            try:
                                cur_val = await element.input_value()
                                if cur_val and len(cur_val.strip()) > 0:
                                    stats.skipped_has_value += 1
                                    continue
                            except Exception:
                                pass

                        # ── Password fields ──
                        if field_type == "password" or self._is_password_field(label, metadata):
                            pw_filled = await self._fill_password_field(element)
                            if pw_filled:
                                filled += 1
                                stats.password_filled = True
                            rlog.password_field(pw_filled)
                            continue

                        # ── Radio buttons ──
                        if field_type == "radio":
                            name_attr = metadata.get("name") or ""
                            if name_attr and name_attr in filled_radio_groups:
                                continue

                            question_text, options = await self._get_radio_group_info(element, page)
                            if options:
                                matched_opt = None
                                # Match using profile details first
                                field_key, answer = self.form_filler.match_field(question_text, include_empty=True)
                                field_key, answer = self._resolve_contextual_answer(question_text, field_key, answer, job)

                                if answer == "__SENSITIVE__":
                                    rlog.field_sensitive(question_text)
                                    stats.skipped_sensitive += 1
                                    if name_attr:
                                        filled_radio_groups.add(name_attr)
                                    continue

                                source = "profile"
                                if answer:
                                    for opt in options:
                                        if self._option_matches_answer(opt["label"], answer, field_key):
                                            matched_opt = opt
                                            break

                                # AI choice selection fallback (only for genuine application questions, not search filters)
                                q_clean = question_text.lower().strip()
                                is_search_filter = any(w in q_clean for w in ("all departments", "all locations", "all offices", "filter by", "sort by", "keyword", "search jobs", "browse jobs"))
                                if not matched_opt and not is_search_filter and self.form_filler.router and self.form_filler.router.has_ai:
                                    opt_labels = [o["label"] for o in options]
                                    chosen_idx = self.form_filler.router.select_choice(
                                        question_text, opt_labels, self.form_filler._profile_summary
                                    )
                                    if 0 <= chosen_idx < len(options):
                                        matched_opt = options[chosen_idx]
                                        source = "AI"

                                if matched_opt:
                                    await matched_opt["element"].check()
                                    filled += 1
                                    stats.radio_selected += 1
                                    rlog.radio_selected(question_text, matched_opt["label"], source)
                                else:
                                    rlog.field_skipped(question_text, "no matching radio option", key=field_key or "")
                                    stats.skipped_no_answer += 1

                                if name_attr:
                                    filled_radio_groups.add(name_attr)
                            continue

                        # ── Dropdowns ──
                        if field_type == "select":
                            field_key, answer = self.form_filler.match_field(label, include_empty=True)
                            field_key, answer = self._resolve_contextual_answer(label, field_key, answer, job)

                            if answer == "__SENSITIVE__":
                                rlog.field_sensitive(label)
                                stats.skipped_sensitive += 1
                                continue

                            # Try deterministic match
                            success = False
                            source = "profile"
                            if answer:
                                success = await self._select_best_option(element, answer, field_key)
                                if success:
                                    filled += 1
                                    stats.dropdowns_selected += 1
                                    rlog.dropdown_selected(label, answer, source)

                            # AI choice selection fallback for custom dropdowns (skip search filters)
                            label_clean = label.lower().strip()
                            is_search_filter = any(w in label_clean for w in ("all departments", "all locations", "all offices", "filter by", "sort by", "keyword", "search jobs", "browse jobs"))
                            if not success and not is_search_filter and self.form_filler.router and self.form_filler.router.has_ai:
                                options = await self._extract_select_options(element)
                                usable_options = [
                                    opt for opt in options
                                    if not self._is_placeholder_option(opt)
                                ]
                                if usable_options:
                                    opt_labels = [o["label"] for o in usable_options]
                                    chosen_idx = self.form_filler.router.select_choice(
                                        label, opt_labels, self.form_filler._profile_summary
                                    )
                                    if 0 <= chosen_idx < len(usable_options):
                                        best_opt = usable_options[chosen_idx]
                                        await element.select_option(index=best_opt["index"])
                                        filled += 1
                                        stats.dropdowns_selected += 1
                                        rlog.dropdown_selected(label, best_opt["label"], "AI")
                                        rlog.ai_choice(label, best_opt["label"])

                            if not success:
                                rlog.field_skipped(label, "no matching dropdown option", key=field_key or "")
                                stats.skipped_no_answer += 1
                            continue

                        # ── Checkboxes (inline in field scan) ──
                        if field_type == "checkbox":
                            decision = self._checkbox_decision(label, metadata)
                            if decision is True:
                                if await self._check_if_needed(element):
                                    filled += 1
                                    stats.checkboxes_checked += 1
                                    rlog.checkbox_decision(label, True, "standard consent")
                                continue
                            if decision is False:
                                stats.checkboxes_skipped += 1
                                rlog.checkbox_decision(label, False, "marketing opt-in")
                                continue

                        # ── Text / Textarea fields ──
                        # Ignore search bars, newsletter boxes, and directory filter inputs
                        is_search_or_filter = (
                            field_type == "search"
                            or any(k in label.lower() for k in ("search", "find a job", "filter by", "keyword", "newsletter", "subscribe", "did not find"))
                            or any(k in metadata.get("name", "").lower() for k in ("search", "filter", "query", "q"))
                            or any(k in metadata.get("id", "").lower() for k in ("search", "filter", "query"))
                        )
                        if is_search_or_filter:
                            continue

                        field_key, answer = self.form_filler.match_field(label, include_empty=True)
                        field_key, answer = self._resolve_contextual_answer(label, field_key, answer, job)

                        if answer == "__SENSITIVE__":
                            rlog.field_sensitive(label)
                            stats.skipped_sensitive += 1
                            continue

                        ai_generated = False
                        # Only invoke AI for explicit textarea questions or long descriptive questions
                        is_descriptive_q = (
                            field_type == "textarea"
                            or (len(label) > 25 and any(q in label.lower() for q in ("?", "why", "describe", "experience with", "tell us", "explain", "projects", "cover letter", "salary expectation", "reason")))
                        )
                        if not answer and is_descriptive_q:
                            answer = self.form_filler.generate_answer(label) or ""
                            if answer:
                                field_key = field_key or "custom_answer"
                                ai_generated = True

                        if answer and not self._is_safe_answer_for_control(field_key, answer, field_type):
                            rlog.field_skipped(label, "unsafe answer/control combination", key=field_key or "")
                            stats.skipped_unsafe += 1
                            continue

                        if answer:
                            if field_type == "checkbox":
                                if self._is_yes(answer):
                                    if await self._check_if_needed(element):
                                        filled += 1
                                        stats.checkboxes_checked += 1
                                        rlog.checkbox_decision(label, True, f"matched key: {field_key}")
                            else:
                                if (
                                    field_key in ("location", "city", "university", "degree")
                                    or any(k in label.lower() for k in ("location", "city", "school", "university", "college", "degree", "major"))
                                ):
                                    try:
                                        await element.click()
                                        await element.fill("")
                                        type_text = "Bengaluru" if (field_key in ("location", "city") or "location" in label.lower() or "city" in label.lower()) else answer
                                        await element.press_sequentially(type_text, delay=35)
                                        await page.wait_for_timeout(600)

                                        sugg_selectors = [
                                            '[role="listbox"] [role="option"]:has-text("Bengaluru"):visible',
                                            '[role="listbox"] [role="option"]:has-text("Bangalore"):visible',
                                            '[role="listbox"] [role="option"]:has-text("Karnataka"):visible',
                                            '[role="listbox"] [role="option"]:has-text("India"):visible',
                                            '[role="option"]:has-text("Bengaluru"):visible',
                                            '[role="option"]:has-text("Bangalore"):visible',
                                            '[role="option"]:has-text("Vellore"):visible',
                                            'li:has-text("Bengaluru"):visible',
                                            'li:has-text("Bangalore"):visible',
                                            'div[class*="option" i]:has-text("Bengaluru"):visible',
                                            'div[class*="option" i]:has-text("Bangalore"):visible',
                                            'div[class*="suggestion" i]:has-text("Bengaluru"):visible',
                                            '[role="listbox"] [role="option"]:visible',
                                            '[class*="autocomplete" i] li:visible',
                                            '.location-option:visible',
                                            '.select2-results li:visible',
                                            '[role="option"]:visible',
                                        ]
                                        clicked = False
                                        for s_sel in sugg_selectors:
                                            sugg = page.locator(s_sel)
                                            if await sugg.count() > 0 and await sugg.first.is_visible():
                                                await sugg.first.click()
                                                clicked = True
                                                break

                                        if not clicked:
                                            await element.press("ArrowDown")
                                            await page.wait_for_timeout(150)
                                            await element.press("Enter")
                                    except Exception:
                                        pass
                                else:
                                    current = await element.input_value()
                                    if current and current.strip() == answer.strip():
                                        rlog.field_skipped(label, "already has value", key=field_key or "")
                                        stats.skipped_has_value += 1
                                        continue

                                    await element.fill(answer)
                                    await element.evaluate("""el => {
                                        el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
                                        el.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
                                        el.dispatchEvent(new Event('blur', { bubbles: true, composed: true }));
                                    }""")

                                filled += 1
                                if ai_generated:
                                    stats.filled_ai += 1
                                    rlog.field_filled(label, field_key or "", answer, "AI")
                                else:
                                    stats.filled_profile += 1
                                    rlog.field_filled(label, field_key or "", answer, "profile")
                        else:
                            if field_key:
                                rlog.field_skipped(label, "matched but no value in profile", key=field_key)
                            else:
                                rlog.field_skipped(label, "no profile match, no AI answer")
                            stats.skipped_no_answer += 1

                    except Exception:
                        continue

            except Exception:
                logger.exception("Error filling form in root")

        # Process custom toggle buttons, checkboxes, and country selectors (Ashby, Lever, Greenhouse)
        try:
            custom_filled = await self._fill_custom_controls(page, job, stats, scope=scope)
            filled += custom_filled
        except Exception:
            logger.debug("Error in _fill_custom_controls", exc_info=True)

        return filled, stats

    async def _field_metadata(self, element) -> dict:
        """Collect nearby labels and attributes without grabbing the whole form."""
        return await element.evaluate(
            """el => {
                const labels = [];
                const addText = node => {
                    if (!node) return;
                    const text = (node.innerText || node.textContent || '').replace(/\\s+/g, ' ').trim();
                    if (text && text.length <= 500) labels.push(text);
                };
                if (el.labels) {
                    for (const label of Array.from(el.labels)) {
                        addText(label);
                    }
                }
                const closestLabel = el.closest('label');
                addText(closestLabel);
                const by = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
                for (const id of by) {
                    const labelled = document.getElementById(id);
                    addText(labelled);
                }
                addText(el.previousElementSibling);
                addText(el.nextElementSibling);
                if (el.parentElement) {
                    addText(el.parentElement);
                    addText(el.parentElement.previousElementSibling);
                    addText(el.parentElement.nextElementSibling);
                    if (el.parentElement.parentElement) {
                        const p2 = el.parentElement.parentElement;
                        const heading = p2.querySelector('label, [class*="label" i], [class*="title" i], [class*="heading" i], span, p, h1, h2, h3, h4, h5, h6');
                        if (heading && heading !== el) addText(heading);
                    }
                }
                const field = el.closest(
                    '[data-automation-id*="formField"], [data-automation-id*="checkbox"], ' +
                    '[data-automation-id*="FormField"], [role="group"], fieldset, label, [class*="field" i], [class*="container" i]'
                );
                addText(field);
                const describedBy = (el.getAttribute('aria-describedby') || '').split(/\\s+/).filter(Boolean);
                for (const id of describedBy) {
                    const described = document.getElementById(id);
                    addText(described);
                }
                return {
                    tag_name: el.tagName.toLowerCase(),
                    type: (el.getAttribute('type') || '').toLowerCase(),
                    labels,
                    placeholder: el.getAttribute('placeholder') || '',
                    name: el.getAttribute('name') || '',
                    id: el.getAttribute('id') || '',
                    aria_label: el.getAttribute('aria-label') || el.getAttribute('data-field-name') || el.getAttribute('data-qa') || el.getAttribute('data-testid') || '',
                    autocomplete: el.getAttribute('autocomplete') || '',
                    title: el.getAttribute('title') || '',
                    required: Boolean(el.required || el.getAttribute('aria-required') === 'true'),
                    checked: Boolean(el.checked),
                    value: el.getAttribute('value') || ''
                };
            }"""
        )

    def _field_descriptor(self, metadata: dict) -> str:
        pieces: list[str] = []
        for label in metadata.get("labels", []) or []:
            if label:
                pieces.append(label)
        for key in ("placeholder", "aria_label", "name", "id", "autocomplete", "title"):
            value = str(metadata.get(key) or "").strip()
            if value:
                pieces.append(value)

        seen: set[str] = set()
        clean: list[str] = []
        for piece in pieces:
            compact = _WHITESPACE_RE.sub(" ", piece).strip()
            if compact and compact.lower() not in seen:
                clean.append(compact)
                seen.add(compact.lower())
        return " ".join(clean)

    async def _fill_password_field(self, element) -> bool:
        password = self._get_account_password()
        if not password:
            logger.info("Password field requires ATS account credentials; no configured password is available")
            return False

        try:
            current = await element.input_value()
            if current:
                return False
            await element.fill(password)
            return True
        except Exception:
            return False

    def _get_account_password(self) -> str | None:
        if self._account_password is not None:
            return self._account_password

        self._account_password = get_application_account_password(
            self.form_filler.profile.email,
            self.config.account,
        )
        return self._account_password

    async def _check_if_needed(self, element) -> bool:
        try:
            if await element.is_checked():
                return False
            await element.check()
            return True
        except Exception:
            try:
                await element.check(force=True)
                return True
            except Exception:
                pass
            try:
                await element.click()
                return True
            except Exception:
                return False

    def _checkbox_decision(self, label: str, metadata: dict) -> bool | None:
        """Decide whether automation may safely set a checkbox."""
        text = _normalize_control_text(label)

        if self._is_marketing_opt_in(text):
            logger.info("Leaving optional marketing/news checkbox unchecked: %s", label[:120])
            return False

        if self._is_standard_application_consent(text):
            return True

        if "privacy statement" in text and "agree" in text:
            return True

        return None

    def _is_required_field(self, label: str, metadata: dict) -> bool:
        if metadata.get("required"):
            return True
        return "*" in label or "required" in label.lower()

    @staticmethod
    def _is_password_field(label: str, metadata: dict) -> bool:
        text = _normalize_control_text(
            " ".join(
                [
                    label,
                    str(metadata.get("name") or ""),
                    str(metadata.get("id") or ""),
                    str(metadata.get("autocomplete") or ""),
                ]
            )
        )
        return "password" in text

    @staticmethod
    def _is_marketing_opt_in(text: str) -> bool:
        marketing_terms = (
            "keep me up to date",
            "career opportunities",
            "company news",
            "job alert",
            "talent community",
            "subscribe",
            "subscription",
            "newsletter",
            "marketing",
            "promotional",
            "let other companies",
            "companies find you",
            "job recommendations",
            "sms text",
            "text message",
            "send me email",
        )
        return any(term in text for term in marketing_terms)

    @staticmethod
    def _is_standard_application_consent(text: str) -> bool:
        agreement_terms = ("agree", "acknowledge", "certify", "confirm", "consent", "accept")
        application_terms = (
            "privacy statement",
            "privacy notice",
            "privacy policy",
            "terms and conditions",
            "terms of use",
            "application terms",
            "conditions",
            "data processing",
            "personal data",
            "information is true",
            "information is accurate",
            "read and agree",
        )
        return any(term in text for term in agreement_terms) and any(term in text for term in application_terms)

    def _resolve_job_answer(self, field_key: str | None, answer: str, job: Job) -> str:
        if field_key == "position_applying_for":
            return job.title
        return answer

    def _resolve_contextual_answer(
        self,
        label: str,
        field_key: str | None,
        answer: str,
        job: Job,
    ) -> tuple[str | None, str]:
        if answer == "__SENSITIVE__":
            contextual = self._contextual_legal_answer(label, job)
            if contextual:
                return contextual
            return field_key, answer
        return field_key, self._resolve_job_answer(field_key, answer, job)

    def _contextual_legal_answer(self, label: str, job: Job) -> tuple[str, str] | None:
        label_lower = label.lower()
        location_lower = (job.location or "").lower()
        india_locations = (
            "india", "bengaluru", "bangalore", "hyderabad", "chennai",
            "pune", "mumbai", "gurugram", "noida", "delhi", "kochi",
            "kolkata", "ahmedabad", "chandigarh", "jaipur",
        )
        asks_visa_or_sponsorship = any(
            term in label_lower
            for term in ("visa", "sponsor", "sponsorship", "work authorization", "right to work")
        )
        if not asks_visa_or_sponsorship:
            return None

        is_in_india = any(term in location_lower for term in india_locations) or "india" in label_lower
        foreign_locations = ("united states", "usa", "us", "uk", "canada", "germany", "singapore", "europe", "australia", "london", "berlin", "san francisco", "new york")
        is_foreign = any(term in location_lower for term in foreign_locations) and not is_in_india

        if is_in_india:
            if "sponsor" in label_lower or "visa" in label_lower:
                return "india_visa", "No"
            if "authorization" in label_lower or "authorized" in label_lower or "right to work" in label_lower:
                return "india_work_auth", "Yes"

        if is_foreign:
            if "sponsor" in label_lower or "visa" in label_lower:
                return "us_sponsorship", "Yes"
            if "authorization" in label_lower or "authorized" in label_lower or "right to work" in label_lower:
                return "us_work_auth", "No"

        # Ambiguous (e.g. Remote with no country): do not guess, return None for manual review
        return None

    def _is_safe_answer_for_control(self, field_key: str | None, answer: str, field_type: str) -> bool:
        normalized = answer.strip().lower()
        safe_keys = {
            "us_work_auth", "us_sponsorship", "india_visa", "visa_sponsorship", "work_auth",
            "gender", "race_ethnicity", "veteran_status", "disability_status", "salary_budget_ack",
            "pronouns", "age_range", "target_compensation", "monthly_expected_ctc", "monthly_current_ctc",
            "contractor", "us_latam_based", "react_typescript_prod", "frontend_exp_us_latam",
            "take_home_assessment", "languages", "ai_tools_daily", "relocation",
        }
        if field_type in ("checkbox", "radio"):
            return field_key in safe_keys or normalized not in {"yes", "no"}
        if field_type == "select":
            return True
        if normalized in {"yes", "no", "true", "false", "1", "0"}:
            return field_key in safe_keys
        return True

    async def _select_best_option(self, element, answer: str, field_key: str | None) -> bool:
        options = await self._extract_select_options(element)
        if not options:
            return False

        aliases = self._answer_aliases(answer, field_key)
        usable = [
            opt for opt in options
            if not opt.get("disabled")
            and not opt.get("hidden")
            and not self._is_placeholder_option(opt)
        ]

        best = self._find_matching_option(usable, aliases, exact=True)
        if best is None:
            best = self._find_matching_option(usable, aliases, exact=False)
        if best is None:
            logger.info("No dropdown option matched answer '%s'", answer)
            return False

        try:
            await element.select_option(index=best["index"])
            logger.debug("Selected option '%s' for answer '%s'", best.get("label") or best.get("value"), answer)
            return True
        except Exception:
            try:
                if best.get("label"):
                    await element.select_option(label=best["label"])
                    return True
            except Exception:
                try:
                    if best.get("value"):
                        await element.select_option(value=best["value"])
                        return True
                except Exception:
                    pass

        # Fallback for custom select wrappers (e.g. Lever custom dropdown divs)
        try:
            await element.click()
            target_label = best.get("label") or answer
            opt_locator = element.page.locator(f'option:has-text("{target_label}"), [role="option"]:has-text("{target_label}"), .option:has-text("{target_label}"), li:has-text("{target_label}")')
            if await opt_locator.count() > 0:
                await opt_locator.first.click()
                return True
        except Exception:
            pass

        return False

        normalized_aliases = [self._normalize_option(alias) for alias in aliases if alias.strip()]
        for opt in options:
            raw_label = str(opt.get("label") or "")
            raw_value = str(opt.get("value") or "")
            values = [
                self._normalize_option(raw_label),
                self._normalize_option(raw_value),
            ]
            if exact:
                if any(alias == value for alias in normalized_aliases for value in values if value):
                    return opt
            else:
                for alias in normalized_aliases:
                    if not alias:
                        continue
                    if alias.isdigit():
                        for raw in (raw_label, raw_value):
                            if re.search(rf"\b{re.escape(alias)}\b", raw):
                                return opt
                    elif len(alias) >= 2:
                        if any(alias in value or value in alias for value in values if value and len(value) >= 2):
                            return opt
        return None

    def _answer_aliases(self, answer: str, field_key: str | None) -> list[str]:
        aliases = [answer]
        answer_lower = answer.lower()
        if field_key == "country":
            aliases.extend(["India", "IN", "IND", "+91", "India (+91)"])
        elif field_key == "city":
            aliases.extend(["Bengaluru", "Bangalore"])
        elif field_key == "state":
            aliases.extend(["Karnataka", "KA"])
        elif field_key == "location":
            aliases.extend(["Bengaluru", "Bangalore", "Karnataka", "India"])
        elif field_key == "notice_period" and ("0" in answer_lower or "immediate" in answer_lower):
            aliases.extend(["Immediate", "Immediately", "0", "0 days", "No notice period"])
        elif field_key == "experience":
            aliases.extend(["1", "1.3", "1 year", "1+ years", "1-2 years", "1 to 2 years", "0-2 years"])
        elif field_key in {"current_ctc", "expected_ctc"}:
            digits = re.sub(r"\D", "", answer)
            if digits:
                aliases.append(digits)
            if "lpa" in answer_lower:
                lpa = re.sub(r"[^0-9.]", "", answer)
                if lpa:
                    aliases.extend([lpa, f"{lpa} LPA", f"{lpa} lakhs"])
        elif field_key == "pronouns":
            aliases.extend(["He/him", "He/Him", "he/him", "He", "him", "He / Him"])
        elif field_key == "age_range":
            aliases.extend(["21-25", "21 to 25", "21 - 25", "21-25 years"])
        elif field_key == "target_compensation":
            aliases.extend(["7 LPA", "7LPA", "7.0 LPA", "7", "700000"])
        elif field_key == "monthly_expected_ctc":
            aliases.extend(["58333", "58,333", "58333 INR", "58,333 INR", "58000", "58,000", "58333/month"])
        elif field_key == "monthly_current_ctc":
            aliases.extend(["33333", "33,333", "33333 INR", "33,333 INR", "33000", "33,000", "33333/month"])
        elif field_key == "visa_sponsorship":
            if answer.lower() == "yes":
                aliases.extend(["Yes", "True", "Required"])
            else:
                aliases.extend(["No", "False", "Not required"])
        elif field_key == "gender":
            aliases.extend(["Male", "Man", "Decline to self-identify", "I prefer not to say", "Prefer not to say"])
        elif field_key == "race_ethnicity":
            aliases.extend(["Decline to self-identify", "I do not wish to answer", "Prefer not to say", "Asian", "Asian (Not Hispanic or Latino)"])
        elif field_key == "veteran_status":
            aliases.extend(["I am not a protected veteran", "No", "Decline to self-identify", "I prefer not to answer", "I am not a veteran"])
        elif field_key == "disability_status":
            aliases.extend(["No, I do not have a disability", "No", "Decline to self-identify", "I prefer not to answer", "I do not have a disability"])
        elif field_key == "salary_budget_ack":
            aliases.extend(["Yes", "I acknowledge", "Agree", "Yes, I acknowledge"])
        elif field_key == "relocation":
            aliases.extend(["Yes", "Open to relocate", "Willing to relocate", "Yes, immediately", "True"])
        elif field_key == "contractor":
            aliases.extend(["Yes", "Yes, I am able to work as a contractor", "True", "Contractor", "Contract"])
        elif field_key == "us_latam_based":
            aliases.extend(["No", "False", "No, I am not based in US/Canada/LATAM"])
        elif field_key == "react_typescript_prod":
            aliases.extend(["Yes", "True", "Yes, I have built production applications"])
        elif field_key == "frontend_exp_us_latam":
            aliases.extend(["Yes", "True", "1+ years", "1 year", "1.3 years"])
        elif field_key == "take_home_assessment":
            aliases.extend(["Yes", "True", "Yes, I am comfortable", "Agree", "Yes, I am comfortable completing a frontend take-home assessment"])
        elif field_key == "languages":
            aliases.extend(["English", "Fluent English", "English (Fluent)", "Hindi"])
        elif field_key == "graduation_year":
            aliases.extend(["2024", "2023-2024", "May 2024"])
        elif field_key == "degree":
            aliases.extend(["B.Tech", "Bachelor", "B.E. / B.Tech", "Bachelor of Technology", "Undergraduate", "Bachelor's Degree", "Computer Science", "B.Tech in Computer Science"])
        elif field_key == "remote_preference":
            aliases.extend(["Remote", "Hybrid", "Open to Remote", "Work from home", "Any"])
        elif field_key == "immediate_joining":
            aliases.extend(["Immediate", "Immediately", "0 days", "15 days or less", "Within 15 days"])
        return aliases

    def _is_placeholder_option(self, option: dict) -> bool:
        label = self._normalize_option(str(option.get("label") or option.get("value") or ""))
        return not label or label in {"select", "selectone", "choose", "chooseone", "pleasechoose", "none"}

    async def _extract_select_options(self, element) -> list[dict]:
        try:
            return await element.evaluate(
                """el => {
                    const opts = (el.options && el.options.length > 0) ? el.options : el.querySelectorAll('option, [role="option"], .option, li');
                    return Array.from(opts).map((option, index) => ({
                        index,
                        label: (option.label || option.innerText || option.textContent || '').trim(),
                        value: (option.value || option.getAttribute('data-value') || option.innerText || '').trim(),
                        disabled: !!option.disabled,
                        hidden: !!option.hidden
                    }));
                }"""
            )
        except Exception:
            return []

    async def _get_radio_group_info(self, element, page) -> tuple[str, list[dict]]:
        try:
            name = await element.get_attribute("name")
            if not name:
                option_text = await self._radio_option_text(element)
                return "Choose an option", [{"index": 0, "label": option_text, "element": element}]

            group_elements = page.locator(f'input[type="radio"][name="{name}"]')
            count = await group_elements.count()

            options = []
            for i in range(count):
                el = group_elements.nth(i)
                option_text = await self._radio_option_text(el)
                options.append({
                    "index": i,
                    "label": option_text,
                    "element": el
                })

            question = await element.evaluate(
                """el => {
                    const container = el.closest('fieldset, [role="group"], .application-question, [class*="question" i], [class*="group" i]') || el.parentElement;
                    if (!container) return "";
                    const labelEl = container.querySelector('legend, [class*="label" i], [class*="title" i], h1, h2, h3, h4, h5, h6, p');
                    return labelEl ? (labelEl.innerText || labelEl.textContent || '').replace(/\\s+/g, ' ').trim() : "";
                }"""
            )
            if not question:
                metadata = await self._field_metadata(element)
                question = self._field_descriptor(metadata)

            return question, options
        except Exception:
            return "Choose an option", []

    async def _radio_option_text(self, element) -> str:
        try:
            return await element.evaluate(
                """el => {
                    const bits = [el.value || ''];
                    if (el.id) {
                        const label = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                        if (label) bits.push(label.innerText || label.textContent || '');
                    }
                    const closestLabel = el.closest('label');
                    if (closestLabel) bits.push(closestLabel.innerText || closestLabel.textContent || '');
                    return bits.join(' ');
                }"""
            )
        except Exception:
            return await element.get_attribute("value") or ""

    @staticmethod
    def _normalize_option(value: str) -> str:
        return _NON_ALPHANUM_RE.sub("", value.lower())

    @staticmethod
    def _is_yes(value: str) -> bool:
        return value.strip().lower() in {"yes", "true", "1", "y"}

    @staticmethod
    def _is_no(value: str) -> bool:
        return value.strip().lower() in {"no", "false", "0", "n"}

    async def _fill_custom_controls(self, page, job: Job, stats: FormFillStats, *, scope=None) -> int:
        """Fill custom UI components like Ashby/Lever toggle pills, custom checkboxes, and country selectors."""
        filled = 0
        root = scope or page

        # 1. Custom Country Code / Phone Helper (e.g. Ashby/Lever phone flag dropdown)
        try:
            country_buttons = root.locator('button[class*="country" i], [aria-label*="country code" i], [class*="phone-input" i] button:visible')
            if await country_buttons.count() > 0:
                c_btn = country_buttons.first
                btn_text = (await c_btn.inner_text()).strip()
                if "+91" not in btn_text and "india" not in btn_text.lower():
                    await c_btn.click()
                    await page.wait_for_timeout(400)
                    in_opt = page.locator('[role="option"]:has-text("India"), li:has-text("India"), [class*="option"]:has-text("India")')
                    if await in_opt.count() > 0:
                        await in_opt.first.click()
                        filled += 1
                        stats.dropdowns_selected += 1
                        rlog.dropdown_selected("Phone Country Code", "India (+91)", "profile")
        except Exception:
            pass

        # 2. Custom Button / Pill Groups & Custom Checkboxes (e.g. Yes/No toggles in Ashby, Lever, Greenhouse)
        try:
            containers = root.locator(
                'fieldset:visible, [role="radiogroup"]:visible, [data-qa*="question"]:visible, '
                '[class*="question" i]:visible, [class*="FieldContainer" i]:visible, '
                '[class*="form-group" i]:visible'
            )
            count = await containers.count()
            logger.debug("Found %d question containers to check for custom controls", count)

            for i in range(count):
                container = containers.nth(i)
                try:
                    # Extract the question text
                    q_text = await container.evaluate("""el => {
                        const labelEl = el.querySelector('legend, label, h3, h4, [class*="label" i], [class*="title" i], [data-qa*="label" i]');
                        if (labelEl) {
                            return (labelEl.innerText || labelEl.textContent || '').trim();
                        }
                        const firstChild = el.firstElementChild;
                        if (firstChild && firstChild.tagName !== 'BUTTON' && firstChild.getAttribute('role') !== 'group') {
                            return (firstChild.innerText || firstChild.textContent || '').trim();
                        }
                        return '';
                    }""")
                    q_text = _WHITESPACE_RE.sub(" ", q_text).strip()
                    if not q_text or len(q_text) < 3:
                        continue

                    # Filter out search / filter UI
                    q_clean = q_text.lower()
                    if any(w in q_clean for w in ("all departments", "all locations", "all offices", "filter by", "sort by", "keyword", "search jobs", "browse jobs")):
                        continue

                    # Check for button choices within container
                    buttons = container.locator('button:visible, [role="radio"]:visible, [role="button"]:visible, [class*="pill" i]:visible')
                    btn_count = await buttons.count()

                    if btn_count >= 2:
                        btn_info = []
                        has_active = False
                        for b_idx in range(btn_count):
                            b_el = buttons.nth(b_idx)
                            b_text = (await b_el.inner_text()).strip()
                            b_aria_pressed = await b_el.get_attribute("aria-pressed")
                            b_aria_checked = await b_el.get_attribute("aria-checked")
                            b_data_state = await b_el.get_attribute("data-state")
                            b_class = (await b_el.get_attribute("class") or "").lower()
                            is_active = (
                                b_aria_pressed == "true"
                                or b_aria_checked == "true"
                                or b_data_state in ("checked", "on")
                                or "selected" in b_class
                                or "active" in b_class
                                or "checked" in b_class
                            )
                            if is_active:
                                has_active = True
                            btn_info.append({"text": b_text, "element": b_el, "active": is_active})

                        if not has_active and btn_info:
                            btn_texts = [b["text"].lower() for b in btn_info if b["text"]]

                            # Case A: Yes / No button toggle
                            if "yes" in btn_texts and "no" in btn_texts:
                                field_key, answer = self.form_filler.match_field(q_text, include_empty=True)
                                field_key, answer = self._resolve_contextual_answer(q_text, field_key, answer, job)

                                if answer == "__SENSITIVE__":
                                    rlog.field_sensitive(q_text)
                                    stats.skipped_sensitive += 1
                                    continue

                                target_is_yes = None
                                source = "profile"
                                if answer:
                                    if self._is_yes(answer):
                                        target_is_yes = True
                                    elif self._is_no(answer):
                                        target_is_yes = False

                                if target_is_yes is None and self.form_filler.router and self.form_filler.router.has_ai:
                                    chosen_idx = self.form_filler.router.select_choice(
                                        q_text, [b["text"] for b in btn_info], self.form_filler._profile_summary
                                    )
                                    if 0 <= chosen_idx < len(btn_info):
                                        target_is_yes = ("yes" in btn_info[chosen_idx]["text"].lower())
                                        source = "AI"

                                if target_is_yes is not None:
                                    for b in btn_info:
                                        if (target_is_yes and "yes" in b["text"].lower()) or (not target_is_yes and "no" in b["text"].lower()):
                                            await b["element"].click()
                                            filled += 1
                                            stats.radio_selected += 1
                                            rlog.radio_selected(q_text, b["text"], source)
                                            break

                            # Case B: Multi-choice buttons (e.g. Notice period, Experience, Degree, etc.)
                            elif len(btn_texts) > 1:
                                field_key, answer = self.form_filler.match_field(q_text, include_empty=True)
                                field_key, answer = self._resolve_contextual_answer(q_text, field_key, answer, job)
                                matched_btn = None
                                source = "profile"

                                if answer and answer != "__SENSITIVE__":
                                    aliases = self._answer_aliases(answer, field_key)
                                    for b in btn_info:
                                        if any(self._normalize_option(alias) == self._normalize_option(b["text"]) for alias in aliases):
                                            matched_btn = b
                                            break

                                if not matched_btn and self.form_filler.router and self.form_filler.router.has_ai:
                                    chosen_idx = self.form_filler.router.select_choice(
                                        q_text, [b["text"] for b in btn_info], self.form_filler._profile_summary
                                    )
                                    if 0 <= chosen_idx < len(btn_info):
                                        matched_btn = btn_info[chosen_idx]
                                        source = "AI"

                                if matched_btn:
                                    await matched_btn["element"].click()
                                    filled += 1
                                    stats.radio_selected += 1
                                    rlog.radio_selected(q_text, matched_btn["text"], source)

                    # 3. Custom Checkbox Lists within question container (e.g. Languages: English, Russian, Spanish)
                    checkboxes = container.locator('[role="checkbox"]:visible, input[type="checkbox"]:visible')
                    cb_count = await checkboxes.count()
                    if cb_count > 0 and ("language" in q_clean or "speak" in q_clean):
                        for c_idx in range(cb_count):
                            cb_el = checkboxes.nth(c_idx)
                            cb_text = await cb_el.evaluate("""el => {
                                const parent = el.closest('label') || el.parentElement;
                                return (parent ? parent.innerText || parent.textContent : el.innerText || el.textContent || '').trim();
                            }""")
                            cb_checked = await cb_el.evaluate("""el => {
                                return el.checked || el.getAttribute('aria-checked') === 'true' || el.getAttribute('data-state') === 'checked';
                            }""")

                            # For languages: English should be checked
                            if "english" in cb_text.lower() and not cb_checked:
                                await cb_el.click()
                                filled += 1
                                stats.checkboxes_checked += 1
                                rlog.checkbox_decision(f"{q_text} ({cb_text})", True, "profile match: English")

                except Exception:
                    continue
        except Exception:
            logger.debug("Custom controls scanning completed with error")

        return filled

    async def _handle_chatbot(self, page, job: Job) -> str:
        """Handle chat-based application interfaces (like Naukri chatbot)."""
        # Standard ATS platforms (Ashby, Lever, Greenhouse, Workable, BambooHR) do NOT use chatbots
        non_chatbot_domains = (
            "ashbyhq.com", "lever.co", "greenhouse.io", "workable.com",
            "bamboohr.com", "recruitee.com", "breezy.hr", "jazzhr.com",
            "myworkdayjobs.com", "workday.com", "smartrecruiters.com",
            "icims.com", "taleo.net",
        )
        non_chatbot_platforms = {
            "lever", "greenhouse", "ashby", "workable", "bamboohr",
            "workday", "smartrecruiters", "icims", "taleo",
        }
        platform_lower = (job.platform or "").lower()
        if any(dom in page.url.lower() for dom in non_chatbot_domains) or platform_lower in non_chatbot_platforms:
            return "not-chatbot"

        try:
            # Stricter check: must have a chatbot container or explicit chat widget unless it's Naukri
            is_naukri = "naukri.com" in page.url.lower() or "naukri" in job.platform.lower()
            if not is_naukri:
                chat_container = page.locator(
                    '.chat-container, .chatbot, [class*="chat-window" i], [class*="chat-box" i], '
                    'iframe[src*="chat" i], iframe[title*="chat" i], .custom-chatbot, #chatbot-container'
                )
                if await chat_container.count() == 0:
                    return "not-chatbot"

            chat_input = page.locator('input[placeholder*="message" i], input[placeholder*="Type here" i], textarea[placeholder*="message" i]')
            try:
                await chat_input.first.wait_for(state="visible", timeout=2000)
            except Exception:
                frames = page.frames
                for frame in frames:
                    try:
                        f_input = frame.locator('input[placeholder*="message" i], input[placeholder*="Type here" i], textarea[placeholder*="message" i]')
                        if await f_input.count() > 0:
                            chat_input = f_input
                            break
                    except Exception:
                        pass

            rlog.phase("CHATBOT", "Chatbot / slide-in drawer interface detected — starting profile-backed interaction")

            last_qa = None
            for _ in range(15):
                await page.wait_for_timeout(2500)
                body_text = await page.inner_text("body")

                if self._chatbot_success_detected(body_text):
                    return "submitted"

                last_question = self._extract_chatbot_question(body_text)
                if not last_question:
                    # Check if there is an active drawer with options to click
                    if await self._click_chatbot_option(page, "Yes", None):
                        await page.wait_for_timeout(2000)
                        continue
                    return "needs-input"

                field_key, answer = self._answer_chatbot_question(last_question, job)
                if not answer:
                    # Try clicking Yes or drawer actions for unmapped confirmation prompts
                    if await self._click_chatbot_option(page, "Yes", None):
                        await page.wait_for_timeout(2000)
                        continue
                    rlog.chatbot_stuck(last_question)
                    return "needs-input"

                # Infinite loop safeguard: if the Q&A pair hasn't changed, the bot didn't advance
                if (last_question, answer) == last_qa:
                    logger.warning("Chatbot loop detected (same Q&A repeated: '%s'). Trying option click fallback.", last_question[:40])
                    if await self._click_chatbot_option(page, answer, field_key):
                        await page.wait_for_timeout(2000)
                        continue
                    return "not-chatbot"
                last_qa = (last_question, answer)

                rlog.chatbot_exchange(last_question, answer, key=field_key or "")

                input_visible = await chat_input.count() > 0 and await chat_input.first.is_visible()

                if not input_visible:
                    if await self._click_chatbot_option(page, answer, field_key):
                        await page.wait_for_timeout(2000)
                        continue
                    return "needs-input"

                await chat_input.first.fill(answer)
                await page.keyboard.press("Enter")

            body_text = await page.inner_text("body")
            if self._chatbot_success_detected(body_text):
                return "submitted"
            return "needs-input"
        except Exception:
            logger.exception("Error handling chatbot")
            return "needs-input"

    def _extract_chatbot_question(self, body_text: str) -> str:
        lines = [line.strip() for line in body_text.splitlines() if line.strip()]
        question_terms = (
            "?", "experience", "salary", "ctc", "skills", "technology",
            "notice period", "location", "city", "state", "residing",
            "authorized", "sponsor", "visa", "name", "email", "phone",
            "f2f", "interview", "relocate", "joining",
        )
        for line in reversed(lines[-20:]):
            lower = line.lower()
            if any(term in lower for term in question_terms):
                return line
        return lines[-1] if lines else ""

    def _answer_chatbot_question(self, question: str, job: Job) -> tuple[str | None, str]:
        field_key, answer = self.form_filler.match_field(question)
        field_key, answer = self._resolve_contextual_answer(question, field_key, answer, job)
        if answer == "__SENSITIVE__":
            return None, ""
        if answer:
            return field_key, answer

        lower_q = question.lower()
        if "position" in lower_q and "applying" in lower_q:
            return "position_applying_for", job.title
        if "experience" in lower_q:
            return "experience", self.form_filler._get_profile_answer("experience")
        if "notice period" in lower_q:
            return "notice_period", self.form_filler._get_profile_answer("notice_period")
        if "current" in lower_q and ("salary" in lower_q or "ctc" in lower_q):
            return "current_ctc", self.form_filler._get_profile_answer("current_ctc")
        if "expected" in lower_q and ("salary" in lower_q or "ctc" in lower_q):
            return "expected_ctc", self.form_filler._get_profile_answer("expected_ctc")
        if "skills" in lower_q or "technologies" in lower_q:
            skills = ", ".join(self.form_filler.profile.primary_skills[:10])
            return "skills", skills
        if any(phrase in lower_q for phrase in ("residing in", "located in", "currently in")):
            known_places = ("bengaluru", "bangalore", "karnataka", "india")
            if any(place in lower_q for place in known_places):
                return "location_confirmation", "Yes"
            return "location_confirmation", "No"
        if any(term in lower_q for term in ("relocate", "face to face", "f2f", "in-person", "interview", "joining", "available")):
            return "confirmation_question", "Yes"
        return None, ""

    async def _click_chatbot_option(self, page, answer: str, field_key: str | None) -> bool:
        roots = [page]
        with contextlib.suppress(Exception):
            roots.extend(page.frames)

        for alias in self._answer_aliases(answer, field_key):
            for root in roots:
                try:
                    # Strategy 1: Look for radio buttons or radio labels matching text
                    radio_label = root.locator(f'label:has-text("{alias}"), div:has-text("{alias}"), span:has-text("{alias}")').last
                    if await radio_label.count() > 0 and await radio_label.is_visible():
                        await radio_label.click(timeout=1500)
                        logger.info("Clicked chatbot option label: %s", alias)
                        await self._click_chatbot_drawer_action(root)
                        return True

                    # Strategy 2: Exact text element
                    option = root.get_by_text(alias, exact=True).last
                    if await option.count() > 0 and await option.is_visible():
                        await option.click(timeout=1500)
                        logger.info("Clicked chatbot option text: %s", alias)
                        await self._click_chatbot_drawer_action(root)
                        return True
                except Exception:
                    continue

        for root in roots:
            if await self._click_chatbot_drawer_action(root):
                return True

        return False

    async def _click_chatbot_drawer_action(self, root) -> bool:
        """Click submit/save/apply/next action buttons inside Naukri drawer or chatbot container."""
        action_labels = ("Save", "Save & Apply", "Submit", "Apply", "Next", "Continue", "Confirm")
        for label in action_labels:
            try:
                btn = root.locator(f'button:has-text("{label}"), a:has-text("{label}"), input[value="{label}"]')
                if await btn.count() > 0 and await btn.first.is_visible():
                    await btn.first.click(timeout=1500)
                    logger.info("Clicked chatbot drawer action button: %s", label)
                    return True
            except Exception:
                continue
        return False

    @staticmethod
    def _chatbot_success_detected(body_text: str) -> bool:
        content = body_text.lower()
        success_indicators = (
            "applied to ",
            "apply confirmation",
            "start your interview preparation",
            "application submitted",
            "successfully submitted",
            "thanks for applying",
            "thank you for applying",
            "application received",
            "saveapply",
        )
        return any(indicator in content for indicator in success_indicators)

    async def _upload_resume(self, page) -> bool:
        """Upload resume file if a file input or upload trigger is found."""
        if not self.resume_path or not self.resume_path.is_file():
            return False

        try:
            roots = [page] + [f for f in getattr(page, "frames", []) if f != getattr(page, "main_frame", None)]

            for root in roots:
                try:
                    file_inputs = root.locator('input[type="file"]')
                    count = await file_inputs.count()
                    if count > 0:
                        target_input = None
                        for i in range(count):
                            fi = file_inputs.nth(i)
                            name = (await fi.get_attribute("name") or "").lower()
                            id_attr = (await fi.get_attribute("id") or "").lower()
                            aria_label = (await fi.get_attribute("aria-label") or "").lower()

                            is_resume = any(
                                term in name or term in id_attr or term in aria_label
                                for term in ("resume", "cv", "curriculum", "attachment", "file")
                            )
                            if is_resume:
                                target_input = fi
                                break

                        if target_input is None:
                            target_input = file_inputs.first

                        if target_input:
                            await target_input.set_input_files(str(self.resume_path))
                            await target_input.evaluate("""el => {
                                el.dispatchEvent(new Event('change', { bubbles: true }));
                                el.dispatchEvent(new Event('input', { bubbles: true }));
                            }""")
                            rlog.resume_upload(self.resume_path.name, True)
                            return True
                except Exception:
                    continue

            # Fallback: Check for custom upload buttons with file chooser
            upload_buttons = page.locator(
                'button:has-text("Upload file"), button:has-text("Upload File"), '
                'button:has-text("Upload resume"), button:has-text("Upload Resume"), '
                'button:has-text("Attach"), button:has-text("Upload CV"), '
                'button:has-text("Upload"), button:has-text("Autofill from resume"), '
                '[data-qa*="upload"]:visible, label:has-text("Attach"):visible, '
                'label:has-text("Upload"):visible, [class*="upload" i] button:visible'
            )
            if await upload_buttons.count() > 0:
                try:
                    async with page.expect_file_chooser(timeout=2500) as fc_info:
                        await upload_buttons.first.click()
                    file_chooser = await fc_info.value
                    await file_chooser.set_files(str(self.resume_path))
                    rlog.resume_upload(self.resume_path.name, True)
                    return True
                except Exception:
                    pass

        except Exception:
            pass

        rlog.resume_upload(self.resume_path.name if self.resume_path else "(none)", False)
        return False

    async def _handle_consent_checkboxes(self, page, *, scope=None) -> int:
        """Handle native and custom checkboxes using consent safety rules."""
        filled = 0
        try:
            root = scope or page
            checkboxes = root.locator('input[type="checkbox"], [role="checkbox"], [aria-checked]')
            count = await checkboxes.count()
            for i in range(count):
                element = checkboxes.nth(i)
                try:
                    metadata = await self._field_metadata(element)
                    label = self._field_descriptor(metadata)
                    if not label:
                        continue

                    decision = self._checkbox_decision(label, metadata)
                    if decision is True:
                        if await self._check_if_needed(element):
                            filled += 1
                            rlog.checkbox_decision(label, True, "standard consent")
                    elif decision is False:
                        rlog.checkbox_decision(label, False, "marketing opt-in")
                        continue
                except Exception:
                    continue
        except Exception:
            logger.exception("Error handling consent checkboxes")

        return filled

    def _is_cutshort_job(self, page, job: Job) -> bool:
        value = f"{job.url} {page.url} {job.platform}".lower()
        return "cutshort.io" in value or "cutshort" in value

    async def _complete_cutshort_flow(self, page, job: Job) -> tuple[str, str]:
        """Apply to a job on Cutshort.io with custom pitch message and form filling."""
        # 1. Check if login is required
        try:
            body_text = (await self._safe_body_text(page)).lower()
            current_url = page.url.lower()
            if "cutshort.io/register" in current_url or "cutshort.io/login" in current_url:
                return "needs-input", "Cutshort requires login in Chrome profile"
            if "sign in with google" in body_text and "sign up" in body_text and len(body_text) < 1500:
                return "needs-input", "Cutshort requires user login in Chrome profile"
        except Exception:
            pass

        # 2. Check if already applied
        if await self._detect_already_applied(page):
            return "skipped", "Already applied on Cutshort"

        try:
            body_text = (await self._safe_body_text(page)).lower()
            if any(term in body_text for term in ("you have already applied", "you applied on", "application submitted", "applied to this job", "already applied")):
                return "skipped", "Already applied on Cutshort"
        except Exception:
            pass

        # 3. Look for Apply / Apply Now / Send Message / Contact Recruiter button
        apply_selectors = [
            'button:has-text("Apply Now")',
            'button:has-text("Apply now")',
            'button:has-text("Apply")',
            'a:has-text("Apply Now")',
            'a:has-text("Apply now")',
            'a:has-text("Apply")',
            'button:has-text("Quick Apply")',
            'button:has-text("Send Message")',
            'button:has-text("Send message")',
            'button:has-text("Contact Recruiter")',
            '[data-test*="apply" i]',
            '[class*="apply-btn" i]',
            '[class*="applyButton" i]',
        ]

        has_message_box = False
        try:
            has_message_box = (await page.locator('textarea, [contenteditable="true"]').count()) > 0
        except Exception:
            pass

        if not has_message_box:
            clicked = False
            for selector in apply_selectors:
                try:
                    btn = page.locator(selector).first
                    if await btn.count() > 0 and await btn.is_visible():
                        text = (await btn.inner_text()).strip().lower()
                        if text in ("applied", "already applied"):
                            return "skipped", "Already applied on Cutshort"
                        await btn.click(timeout=3000)
                        clicked = True
                        logger.info("Clicked Cutshort Apply button: %s", selector)
                        break
                except Exception:
                    continue

            if clicked:
                await page.wait_for_timeout(2000)

        # Re-check login redirect after click
        if "cutshort.io/register" in page.url.lower() or "cutshort.io/login" in page.url.lower():
            return "needs-input", "Cutshort requires user login in Chrome profile"

        # 4. Check if an application modal, drawer, or side panel opened
        modal = page.locator('[role="dialog"], .modal, [class*="modal" i], [class*="drawer" i], [class*="sidebar" i], [class*="apply-modal" i], [class*="dialog" i]')
        scope = modal.first if await modal.count() > 0 and await modal.first.is_visible() else page

        # 5. Fill the custom Cutshort pitch/message
        message_selectors = [
            'textarea[placeholder*="message" i]',
            'textarea[placeholder*="note" i]',
            'textarea[placeholder*="pitch" i]',
            'textarea[placeholder*="introduce" i]',
            'textarea[placeholder*="write" i]',
            'textarea[placeholder*="say" i]',
            'textarea[name*="message" i]',
            'textarea[name*="note" i]',
            'textarea[name*="pitch" i]',
            'textarea',
            '[contenteditable="true"]',
        ]
        message_filled = False
        for m_sel in message_selectors:
            try:
                msg_box = scope.locator(m_sel).first
                if await msg_box.count() > 0 and await msg_box.is_visible():
                    tag = await msg_box.evaluate("el => el.tagName.toLowerCase()")
                    if tag in ("textarea", "input"):
                        await msg_box.fill(CUTSHORT_PITCH_MESSAGE)
                        await msg_box.evaluate("""el => {
                            el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
                            el.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
                            el.dispatchEvent(new Event('blur', { bubbles: true, composed: true }));
                        }""")
                    else:
                        await msg_box.evaluate("""(el, val) => {
                            el.innerText = val;
                            el.dispatchEvent(new Event('input', { bubbles: true, composed: true }));
                            el.dispatchEvent(new Event('change', { bubbles: true, composed: true }));
                        }""", CUTSHORT_PITCH_MESSAGE)

                    message_filled = True
                    rlog.field_filled("Recruiter Message", "custom_pitch", CUTSHORT_PITCH_MESSAGE[:50] + "...", "Cutshort")
                    logger.info("Filled Cutshort recruiter message/pitch")
                    break
            except Exception:
                continue

        # 6. Fill any other screening questions or form fields in the modal
        try:
            await self._fill_form(page, job, scope=scope)
        except Exception:
            pass

        try:
            await self._handle_consent_checkboxes(page, scope=scope)
        except Exception:
            pass

        # 7. Click Send Message / Submit / Apply button
        send_selectors = [
            'button:has-text("Send Message")',
            'button:has-text("Send message")',
            'button:has-text("Send")',
            'button:has-text("Send Application")',
            'button:has-text("Send application")',
            'button:has-text("Submit Application")',
            'button:has-text("Submit application")',
            'button:has-text("Submit")',
            'button:has-text("Apply Now")',
            'button:has-text("Apply now")',
            'button:has-text("Apply")',
            '[data-test*="send" i]',
            '[data-test*="submit" i]',
            '[data-test*="apply" i]',
        ]
        submitted = False
        for s_sel in send_selectors:
            try:
                submit_btn = scope.locator(s_sel).first
                if await submit_btn.count() > 0 and await submit_btn.is_visible():
                    btn_text = (await submit_btn.inner_text()).strip()
                    await submit_btn.click(timeout=3000)
                    logger.info("Clicked Cutshort send/submit action: %s (%s)", s_sel, btn_text)
                    submitted = True
                    break
            except Exception:
                continue

        if not submitted:
            for s_sel in send_selectors:
                try:
                    submit_btn = page.locator(s_sel).first
                    if await submit_btn.count() > 0 and await submit_btn.is_visible():
                        btn_text = (await submit_btn.inner_text()).strip()
                        await submit_btn.click(timeout=3000)
                        logger.info("Clicked Cutshort page send/submit action: %s (%s)", s_sel, btn_text)
                        submitted = True
                        break
                except Exception:
                    continue

        if not submitted and not message_filled:
            return "needs-input", "Could not locate Cutshort message box or submit button"

        await page.wait_for_timeout(2500)

        # 8. Check for success confirmation
        try:
            body_text = (await self._safe_body_text(page)).lower()
            if any(w in body_text for w in ("application sent", "message sent", "applied!", "your application was sent", "application submitted", "successfully applied")):
                return "success", ""
        except Exception:
            pass

        if submitted:
            return "success", ""

        return "needs-input", "Cutshort form filled — manual review and submit required"

    def _is_wellfound_job(self, page, job: Job) -> bool:
        value = f"{job.url} {page.url} {job.platform}".lower()
        return "wellfound.com" in value or "wellfound" in value

    async def _complete_wellfound_flow(self, page, job: Job) -> tuple[str, str]:
        """Apply to a job on Wellfound (AngelList)."""
        # 1. Check if login is required
        try:
            body_text = (await self._safe_body_text(page)).lower()
            if "log in" in body_text and "sign up" in body_text and len(body_text) < 1500:
                return "needs-input", "Wellfound requires user login in Chrome profile"
            login_btn = page.locator('a:has-text("Log In"), button:has-text("Log In"), a[href*="/login"]')
            if await login_btn.count() > 0 and await login_btn.first.is_visible():
                return "needs-input", "Wellfound requires user login in Chrome profile"
        except Exception:
            pass

        # 2. Check if already applied
        if await self._detect_already_applied(page):
            return "skipped", "Already applied on Wellfound"

        try:
            body_text = (await self._safe_body_text(page)).lower()
            if any(term in body_text for term in ("you applied on", "application submitted", "applied to this job", "you have applied")):
                return "skipped", "Already applied on Wellfound"
        except Exception:
            pass

        # 3. Look for the Wellfound Apply button
        apply_selectors = [
            '[data-test="JobApplyButton"]',
            'button:has-text("Apply")',
            'button:has-text("Quick Apply")',
            'a:has-text("Apply Now")',
            'button:has-text("Apply Now")',
        ]
        clicked = False
        for selector in apply_selectors:
            try:
                btn = page.locator(selector).first
                if await btn.count() > 0 and await btn.is_visible():
                    text = (await btn.inner_text()).strip().lower()
                    if text in ("applied", "already applied"):
                        return "skipped", "Already applied on Wellfound"
                    await btn.click(timeout=3000)
                    clicked = True
                    logger.info("Clicked Wellfound Apply button: %s", selector)
                    break
            except Exception:
                continue

        if not clicked:
            return "needs-input", "Could not find Wellfound Apply button on job posting"

        await page.wait_for_timeout(3000)

        # 4. Check if an application modal or drawer opened
        modal = page.locator('[role="dialog"], .modal, [class*="modal" i], [class*="drawer" i], [data-test*="Modal"]')
        scope = modal.first if await modal.count() > 0 and await modal.first.is_visible() else page

        # 5. Fill pitch / note to recruiter if present
        pitch_box = scope.locator('textarea[name*="note" i], textarea[placeholder*="pitch" i], textarea[placeholder*="note" i], textarea[placeholder*="introduce" i], textarea[placeholder*="why" i], textarea')
        if await pitch_box.count() > 0 and await pitch_box.first.is_visible():
            skills = ", ".join(self.form_filler.profile.primary_skills[:6])
            pitch = (
                f"Hi,\n\n"
                f"I am an {self.form_filler.profile.current_role} with {self.form_filler.profile.total_experience} of experience, specializing in {skills}. "
                f"I have built scalable full-stack and AI applications and would love to contribute to your engineering team.\n\n"
                f"Best regards,\n{self.form_filler.profile.full_name}\n{self.form_filler.profile.portfolio}"
            )
            try:
                await pitch_box.first.fill(pitch)
                logger.info("Filled Wellfound candidate pitch note")
            except Exception:
                pass

        # 6. Fill any other screening questions / form inputs in the modal
        await self._fill_form(page, job, scope=scope)
        await self._handle_consent_checkboxes(page, scope=scope)

        # 7. Click Send Application / Submit
        send_selectors = [
            'button:has-text("Send Application")',
            'button:has-text("Submit Application")',
            'button:has-text("Send application")',
            'button:has-text("Submit application")',
            '[data-test="SubmitApplicationButton"]',
            'button:has-text("Submit")',
            'button:has-text("Send")',
        ]
        submitted = False
        for s_sel in send_selectors:
            try:
                submit_btn = scope.locator(s_sel).first
                if await submit_btn.count() > 0 and await submit_btn.is_visible():
                    await submit_btn.click(timeout=3000)
                    logger.info("Clicked Wellfound submit action: %s", s_sel)
                    submitted = True
                    break
            except Exception:
                continue

        if not submitted:
            for s_sel in send_selectors:
                try:
                    submit_btn = page.locator(s_sel).first
                    if await submit_btn.count() > 0 and await submit_btn.is_visible():
                        await submit_btn.click(timeout=3000)
                        submitted = True
                        break
                except Exception:
                    continue

        if not submitted:
            return "needs-input", "Wellfound application modal opened but submit button could not be clicked safely"

        await page.wait_for_timeout(3000)

        # 8. Check for success confirmation
        body_text = (await self._safe_body_text(page)).lower()
        if any(w in body_text for w in ("application sent", "applied!", "your application was sent", "application submitted")):
            return "success", ""

        return "success", ""

    def _is_workday_job(self, page, job: Job) -> bool:
        value = f"{job.url} {page.url} {job.platform}".lower()
        return "myworkdayjobs.com" in value or "workdayjobs.com" in value or "/workday/" in value or "workday" in value

    async def _complete_workday_flow(self, page, job: Job, *, max_steps: int = 10) -> tuple[str, str]:
        """Progress through a Workday application wizard when possible."""
        last_reason = "Workday flow did not reach a confirmation page"

        for step in range(max_steps):
            if await self._detect_blocking(page):
                return "needs-input", "CAPTCHA or bot detection triggered"
            if await self._workday_requires_manual_verification(page):
                return "needs-input", "Workday requires a manual email or identity verification code"
            if await self._success_detected(page):
                return "success", ""

            filled, _ = await self._fill_form(page, job)
            filled += await self._handle_consent_checkboxes(page)
            if self.resume_path and self.resume_path.is_file():
                await self._upload_resume(page)

            if await self._click_workday_progress_button(page):
                await page.wait_for_timeout(2500)
                continue

            submit_result = await self._try_submit(page)
            if submit_result == "success":
                return "success", ""
            if submit_result == "needs-input":
                if await self._workday_requires_manual_verification(page):
                    return "needs-input", "Workday requires a manual email or identity verification code"
                if filled == 0:
                    return "needs-input", "Workday has required fields that automation could not answer safely"

            if await self._required_error_detected(page):
                return "needs-input", "Workday has required fields that automation could not answer safely"

            last_reason = f"Workday stopped after step {step + 1} without a usable next action"
            break

        return "error", last_reason

    async def _click_workday_progress_button(self, page) -> bool:
        labels = (
            "Apply",
            "Apply Manually",
            "Use My Last Application",
            "Apply with Resume",
            "Quick Apply",
            "Create Account",
            "Sign In",
            "Save and Continue",
            "Continue",
            "Next",
            "Review",
            "Review Application",
            "Submit",
        )
        for label in labels:
            if await self._click_button_like(page, label):
                logger.info("Clicked Workday progress action: %s", label)
                return True
        return False

    async def _click_button_like(self, page, label: str) -> bool:
        selectors = [
            f'button:has-text("{label}")',
            f'a:has-text("{label}")',
            f'[role="button"]:has-text("{label}")',
            f'input[type="button"][value*="{label}" i]',
            f'input[type="submit"][value*="{label}" i]',
        ]
        for selector in selectors:
            try:
                if await self._click_first_visible_locator(page, page.locator(selector), label):
                    return True
            except Exception:
                continue
        return False

    async def _workday_requires_manual_verification(self, page) -> bool:
        try:
            text = (await page.inner_text("body")).lower()
        except Exception:
            return False
        indicators = (
            "verification code",
            "one-time code",
            "one time code",
            "otp",
            "check your email",
            "code sent to",
            "multi-factor",
            "multifactor",
        )
        return any(indicator in text for indicator in indicators)

    def _is_naukri_job(self, page, job: Job) -> bool:
        value = f"{job.url} {page.url} {job.platform}".lower()
        return "naukri.com" in value or "naukri" in value

    async def _complete_naukri_flow(self, page, job: Job) -> tuple[str, str, object]:
        """Apply to a job on Naukri.com using 1-click apply, drawer chatbot, or external ATS redirection."""
        # 1. Check if already applied
        if await self._detect_already_applied(page):
            return "skipped", "Already applied on Naukri", page

        try:
            body_text = (await self._safe_body_text(page)).lower()
            if any(term in body_text for term in ("already applied", "you have applied", "applied to this job", "applied on")):
                return "skipped", "Already applied on Naukri", page
        except Exception:
            pass

        # 2. Check if login is required
        try:
            login_btn = page.locator('a:has-text("Login"), button:has-text("Login"), a[href*="naukri.com/nlogin/login"]')
            if await login_btn.count() > 0 and await login_btn.first.is_visible():
                profile_elem = page.locator('.nI-gNb-drawer, .user-name, [title*="profile" i]')
                if await profile_elem.count() == 0:
                    return "needs-input", "Naukri requires user login in Chrome profile", page
        except Exception:
            pass

        # 3. Check for Apply button on Naukri page
        # Strategy A: Check for "Apply on Company Site" / "Apply on Employer Website"
        ext_selectors = [
            'button:has-text("Apply on Company Site")',
            'a:has-text("Apply on Company Site")',
            'button:has-text("Apply on Employer Website")',
            'a:has-text("Apply on Employer Website")',
            'button:has-text("Apply on employer website")',
            '[class*="apply-button"]:has-text("Company Site")',
        ]
        for sel in ext_selectors:
            try:
                ext_btn = page.locator(sel).first
                if await ext_btn.count() > 0 and await ext_btn.is_visible():
                    logger.info("Found Naukri external employer apply button: %s", sel)
                    async with page.expect_popup(timeout=5000) as popup_info:
                        await ext_btn.click()
                    new_page = await popup_info.value
                    await new_page.wait_for_load_state("domcontentloaded", timeout=15000)
                    return "redirected", "", new_page
            except Exception:
                pass

        # Strategy B: Quick Apply / Direct Apply on Naukri
        apply_selectors = [
            '#apply-button',
            'button:has-text("Apply")',
            'button:has-text("Apply on Naukri")',
            'button:has-text("Quick Apply")',
            '.apply-button',
            '[class*="apply-button"]',
        ]
        clicked = False
        for sel in apply_selectors:
            try:
                btn = page.locator(sel).first
                if await btn.count() > 0 and await btn.is_visible():
                    btn_text = (await btn.inner_text()).strip().lower()
                    if "applied" in btn_text:
                        return "skipped", "Already applied on Naukri", page
                    await btn.click(timeout=3000)
                    logger.info("Clicked Naukri Apply button: %s", sel)
                    clicked = True
                    break
            except Exception:
                continue

        await page.wait_for_timeout(2500)

        # 4. Check if we reached success immediately (1-click apply without questions)
        if await self._success_detected(page):
            return "success", "", page

        body_text = (await self._safe_body_text(page)).lower()
        if any(term in body_text for term in ("applied to", "application submitted", "successfully applied", "start your interview preparation")):
            return "success", "", page

        # 5. Check for Naukri Chatbot / Slide-in Drawer Questionnaire
        drawer = page.locator('.chatbot_Drawer, [class*="drawer" i], [class*="chatbot" i], [class*="apply-message" i], [role="dialog"]')
        if await drawer.count() > 0 and await drawer.first.is_visible():
            drawer_scope = drawer.first
            logger.info("Naukri application drawer detected. Starting structured profile-backed questionnaire...")

            last_q = None
            for step in range(8):
                await page.wait_for_timeout(2000)

                # Check for success within drawer
                drawer_text = (await drawer_scope.inner_text()).lower()
                if any(ind in drawer_text for ind in ("applied to", "application submitted", "thanks for applying", "preparation", "successfully")):
                    return "success", "", page

                # Extract latest question inside drawer
                lines = [l.strip() for l in drawer_text.splitlines() if l.strip()]
                current_q = lines[-1] if lines else ""
                for l in reversed(lines[-15:]):
                    if any(w in l.lower() for w in ("?", "ctc", "salary", "experience", "notice", "location", "skills", "relocate", "f2f")):
                        current_q = l
                        break

                if current_q == last_q and step > 0:
                    drawer_btn = drawer_scope.locator('button:has-text("Save & Apply"), button:has-text("Save"), button:has-text("Submit"), button:has-text("Next"), button:has-text("Apply")').first
                    if await drawer_btn.count() > 0 and await drawer_btn.is_visible():
                        await drawer_btn.click(timeout=2000)
                        await page.wait_for_timeout(2000)
                        continue
                    return "needs-input", f"Naukri questionnaire stalled on: {current_q[:60]}", page
                last_q = current_q

                field_key, answer = self._answer_chatbot_question(current_q, job)
                if not answer:
                    options = drawer_scope.locator('input[type="radio"], label, [class*="chip" i], [class*="option" i], [role="radio"]')
                    if await options.count() > 0:
                        for opt_idx in range(min(await options.count(), 3)):
                            opt = options.nth(opt_idx)
                            if await opt.is_visible():
                                opt_text = (await opt.inner_text()).strip()
                                if opt_text.lower() in ("yes", "immediate", "1 year", "1-2 years"):
                                    await opt.click()
                                    break
                    else:
                        return "needs-input", f"Naukri question requires user input: {current_q[:60]}", page

                text_input = drawer_scope.locator('input[type="text"], input:not([type="radio"]):not([type="checkbox"]), textarea')
                if await text_input.count() > 0 and await text_input.first.is_visible():
                    await text_input.first.fill(answer)
                    await page.keyboard.press("Enter")
                    logger.info("Filled Naukri drawer input with '%s' for '%s'", answer, current_q[:40])
                else:
                    matched = False
                    for alias in self._answer_aliases(answer, field_key):
                        opt = drawer_scope.locator(f'label:has-text("{alias}"), div:has-text("{alias}"), span:has-text("{alias}"), button:has-text("{alias}")').last
                        if await opt.count() > 0 and await opt.is_visible():
                            await opt.click(timeout=1500)
                            logger.info("Clicked Naukri drawer option: '%s'", alias)
                            matched = True
                            break
                    if not matched and answer.lower() == "yes":
                        yes_opt = drawer_scope.locator('label:has-text("Yes"), span:has-text("Yes"), button:has-text("Yes")').first
                        if await yes_opt.count() > 0 and await yes_opt.is_visible():
                            await yes_opt.click(timeout=1500)

                drawer_btn = drawer_scope.locator('button:has-text("Save & Apply"), button:has-text("Save"), button:has-text("Submit"), button:has-text("Next"), button:has-text("Apply")').first
                if await drawer_btn.count() > 0 and await drawer_btn.is_visible():
                    await drawer_btn.click(timeout=2000)

            body_text = (await self._safe_body_text(page)).lower()
            if any(term in body_text for term in ("applied to", "application submitted", "successfully applied", "start your interview preparation")):
                return "success", "", page

            return "needs-input", "Naukri questionnaire completed but final confirmation not detected", page

        # 6. Check if external tab opened during apply click
        page = await self._select_application_page(page, job.url)
        if page.url != job.url and "naukri.com" not in page.url:
            return "redirected", "", page

        return "success", "", page

    async def _required_error_detected(self, page) -> bool:
        try:
            text = (await page.inner_text("body")).lower()
        except Exception:
            return False
        indicators = (
            "required field",
            "please fill",
            "this field is required",
            "missing required",
            "verify your email address",
            "enter your email",
        )
        return any(indicator in text for indicator in indicators)

    async def _success_detected(self, page) -> bool:
        url_lower = page.url.lower()

        # Reject aggregator domains from triggering submission confirmation
        if any(agg in url_lower for agg in ("glassdoor.", "indeed.", "bebee.", "linkedin.", "jooble.", "neuvoo.")):
            return False

        # 1. URL-based confirmation detection (e.g. naukri.com/myapply/saveApply, lever.co/thanks, ashbyhq.com/confirmation)
        confirmation_url_patterns = (
            "/saveapply", "/myapply/saveapply", "/thanks", "/thank-you",
            "/confirmation", "/applied", "/application-received",
            "/application_received", "/submission-success", "/application-submitted",
            "/success", "saveapply"
        )
        if any(ind in url_lower for ind in confirmation_url_patterns):
            logger.info("[CONFIRMATION] Detected confirmation URL: %s", page.url)
            return True

        try:
            content = (await page.inner_text("body")).lower()
        except Exception:
            content = ""

        try:
            title_text = (await page.title()).lower()
        except Exception:
            title_text = ""

        # 2. Tab Title confirmation (e.g., 'Application Submitted', 'Thank You for Applying')
        title_confirmations = (
            "apply confirmation", "application submitted", "thank you for applying",
            "thank you for your application", "application received", "submission received"
        )
        if any(ind in title_text for ind in title_confirmations):
            logger.info("[CONFIRMATION] Detected confirmation tab title: %s", title_text)
            return True

        # 3. Body text confirmation indicators (strict phrases only)
        success_indicators = (
            "applied to ",
            "apply confirmation",
            "start your interview preparation",
            "application submitted",
            "application submitted!",
            "successfully submitted",
            "application received",
            "we received your application",
            "we've received your application",
            "thanks for applying",
            "thank you for applying",
            "thank you for your application",
            "your application has been submitted",
            "your application was submitted",
            "your application has been received",
            "submission received",
            "application complete",
        )

        for ind in success_indicators:
            if ind in content:
                logger.info("[CONFIRMATION] Detected confirmation text indicator: '%s'", ind)
                return True

        # 4. Confirmation DOM container detection
        confirmation_selectors = (
            ".application-confirmation:visible",
            ".submitted-message:visible",
            '[class*="success-message"]:visible',
            '[class*="confirmation-message"]:visible',
            '[data-qa*="success"]:visible',
            '[data-qa*="confirmation"]:visible',
        )
        for conf_sel in confirmation_selectors:
            try:
                if await page.locator(conf_sel).count() > 0:
                    logger.info("[CONFIRMATION] Detected confirmation element: %s", conf_sel)
                    return True
            except Exception:
                continue

        return False

    async def _try_submit(self, page) -> str:
        """Try to submit the application form.

        Returns:
            'success', 'error', or 'needs-input'.
        """
        submit_selectors = [
            'button#submit_app',
            'button[data-qa="btn-submit"]',
            'button:has-text("Submit Application")',
            'button:has-text("Submit application")',
            'button[type="submit"]:has-text("Submit")',
            'button#btn-submit',
            'button:has-text("Submit")',
            'button:has-text("Send Application")',
            'input[type="submit"][value*="Submit" i]',
            'input[type="submit"][value*="Apply" i]',
        ]

        for selector in submit_selectors:
            try:
                button = page.locator(selector)
                if await self._click_first_visible_locator(page, button, selector, timeout_ms=2000):
                    rlog.submit_attempt(selector)
                    await page.wait_for_timeout(6000)  # Wait for submission processing

                    # Check success first
                    if await self._success_detected(page):
                        rlog.submit_result("success", "confirmation detected")
                        return "success"

                    # Additional wait if still on same page
                    await page.wait_for_timeout(2500)
                    if await self._success_detected(page):
                        rlog.submit_result("success", "confirmation detected after delay")
                        return "success"

                    # Check visible text only (not raw HTML which has 'error' in scripts/CSS)
                    try:
                        visible_text = (await page.inner_text("body")).lower()
                    except Exception:
                        visible_text = ""

                    # Check for error indicators in visible text
                    error_indicators = [
                        "required field", "please fill", "this field is required",
                        "missing required", "please complete", "can't be blank",
                        "is required", "must be completed", "please enter",
                        "invalid email", "invalid phone",
                    ]
                    if any(ind in visible_text for ind in error_indicators):
                        rlog.submit_result("needs-input", "required fields detected after submit")
                        return "needs-input"

                    # DOM-based error detection — Lever, Greenhouse, and common ATS patterns (VISIBLE ONLY)
                    error_selectors = [
                        '.application-error:visible',
                        '.error-message:visible',
                        '.field-error:visible',
                        '[role="alert"]:visible',
                        '.application-form .error:visible',
                        '.invalid-feedback:visible',
                    ]
                    for err_sel in error_selectors:
                        try:
                            err_locator = page.locator(err_sel)
                            err_count = await err_locator.count()
                            for idx in range(err_count):
                                err_text = (await err_locator.nth(idx).inner_text()).strip()
                                if err_text and len(err_text) > 3:
                                    rlog.submit_result("needs-input", f"DOM error text found: '{err_text[:60]}' ({err_sel})")
                                    return "needs-input"
                        except Exception:
                            continue

                    # If URL changed significantly, might be a redirect to success
                    if "thank" in page.url.lower() or "success" in page.url.lower() or "submitted" in page.url.lower():
                        rlog.submit_result("success", "URL redirect to success page")
                        return "success"

                    rlog.submit_result("error", "no confirmation or error detected after submit")
                    return "error"
            except Exception:
                continue

        return "error"

    async def _save_screenshot(self, page, screenshot_dir: Path, job: Job, suffix: str) -> None:
        """Save a screenshot for debugging."""
        screenshot_dir.mkdir(parents=True, exist_ok=True)
        company_slug = _SLUG_RE.sub("_", job.company.lower())[:30]
        filename = f"{company_slug}_{suffix}_{int(time.time())}.png"
        path = screenshot_dir / filename
        try:
            await page.screenshot(path=str(path), full_page=True)
            logger.info("Screenshot saved: %s", path)
        except Exception:
            logger.warning("Failed to save screenshot: %s", path)


async def run_applications(
    jobs: list[Job],
    config: Config,
    form_filler: FormFiller,
    *,
    resume_path: Path | None = None,
    submit_cap: int = 15,
    screenshot_dir: Path | None = None,
    tracker=None,  # Optional TrackerManager to save incrementally
    ready_queue_path: Path | None = None,
    manual_queue_path: Path | None = None,
    keep_tabs: int = 0,
    no_pause: bool = False,
) -> list[ApplicationResult]:
    """Run browser-based applications for a batch of jobs.

    Args:
        jobs: Jobs to apply to (pre-scored and filtered).
        config: Pipeline configuration.
        form_filler: FormFiller instance with profile data.
        resume_path: Path to resume PDF.
        submit_cap: Maximum number of submissions.
        screenshot_dir: Directory for failure screenshots.
        tracker: Optional TrackerManager instance.
        ready_queue_path: Ready queue file to advance after each processed job.
        manual_queue_path: Manual handoff queue file for blocked jobs.
        keep_tabs: Number of failed-to-submit tabs to keep open for manual review (0 = close all).
        no_pause: If True, do not pause for stdin ENTER prompt at the end of the batch.

    Returns:
        List of ApplicationResult objects.
    """
    results: list[ApplicationResult] = []
    submitted = 0

    automation = BrowserAutomation(config, form_filler, resume_path, keep_tabs=keep_tabs)
    await automation._ensure_browser()

    try:
        for i, job in enumerate(jobs):
            if submitted >= submit_cap:
                rlog.phase("CAP", f"Submit cap reached ({submit_cap}). Remaining jobs stay in the ready queue.")
                break

            rlog.job_header(i + 1, len(jobs), job)

            result = await automation.apply_to_job(
                job,
                screenshot_dir=screenshot_dir,
            )
            results.append(result)

            rlog.job_result(i + 1, len(jobs), result)
            
            if tracker:
                tracker.merge_results([result])
            record_result_state(
                config.job_pipeline_dir,
                result,
                ready_queue_path=ready_queue_path,
                manual_queue_path=manual_queue_path,
            )

            if result.status == JobStatus.SUBMITTED.value:
                submitted += 1

            # Delay between applications (fast pacing: 2s if submitted, 0s if skipped/blocked)
            if i < len(jobs) - 1:
                delay = max(0, min(config.pipeline.apply_delay_seconds, 2)) if result.status == JobStatus.SUBMITTED.value else 0
                if delay > 0:
                    rlog.phase("WAIT", f"Waiting {delay}s before next application...")
                    await asyncio.sleep(delay)

    finally:
        kept = automation._kept_pages
        if kept:
            rlog.kept_tabs_summary(kept)
            logger.info("Keeping %d tab(s) open for manual review in Chrome.", len(kept))
            if not no_pause and sys.stdin and sys.stdin.isatty():
                try:
                    input()  # Blocks until user presses Enter
                except (EOFError, KeyboardInterrupt):
                    pass
            # If review tabs were kept open, DO NOT kill the Chrome browser window!
            if keep_tabs == 0 or len(kept) == 0:
                await automation.close(force=True)
            else:
                logger.info("Chrome remains open with your %d review tab(s).", len(kept))
        else:
            await automation.close(force=True)

    rlog.batch_summary(results)
    return results


def _normalize_control_text(value: str) -> str:
    """Normalize UI control text for checkbox/password classification."""
    text = (value or "").replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u2013", "-").replace("\u2014", "-")
    return re.sub(r"\s+", " ", text).strip().lower()


def _host(url: str) -> str:
    try:
        return urlparse(url if "://" in url else f"https://{url}").netloc.lower()
    except Exception:
        return ""


def _is_source_portal_host(host: str) -> bool:
    portal_tokens = (
        "glassdoor.",
        "indeed.",
        "to.indeed.",
        "naukri.",
        "linkedin.",
        "wellfound.",
    )
    return any(token in host for token in portal_tokens)
