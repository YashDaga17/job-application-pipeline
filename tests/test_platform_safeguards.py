"""Unit tests for platform safeguards, LinkedIn exclusion, URL filtering, and adapter routing."""

from __future__ import annotations

import unittest
from unittest.mock import AsyncMock, MagicMock, patch

from pipeline.config import Config
from pipeline.discovery import is_valid_individual_job_url
from pipeline.models import Job, JobStatus, Platform, ProfileDetails
from pipeline.normalize import filter_linkedin, infer_apply_mode, infer_platform


class TestPlatformSafeguards(unittest.TestCase):
    def test_linkedin_url_exclusion(self):
        """LinkedIn URLs must be 100% rejected by URL validator."""
        linkedin_urls = [
            "https://www.linkedin.com/jobs/view/1234567890",
            "https://in.linkedin.com/jobs/react-developer-jobs",
            "https://linkedin.com/jobs/search?keywords=frontend",
            "http://www.linkedin.com/feed",
        ]
        for url in linkedin_urls:
            self.assertFalse(
                is_valid_individual_job_url(url),
                f"LinkedIn URL was not blocked: {url}"
            )

    def test_wellfound_url_validation(self):
        """Wellfound directory pages rejected; individual jobs accepted."""
        bad_urls = [
            "https://wellfound.com/role/full-stack-engineer",
            "https://wellfound.com/location/india",
            "https://wellfound.com/remote",
            "https://wellfound.com/role/l/ai-engineer/india",
            "https://wellfound.com/salaries",
            "https://wellfound.com/hiring-data",
        ]
        for url in bad_urls:
            self.assertFalse(
                is_valid_individual_job_url(url),
                f"Wellfound directory page should be rejected: {url}"
            )

        good_urls = [
            "https://wellfound.com/jobs/4335661-full-stack-ai-intern",
            "https://wellfound.com/l/founding-ai-engineer-remote",
            "https://wellfound.com/company/acme-ai/jobs/123456",
        ]
        for url in good_urls:
            self.assertTrue(
                is_valid_individual_job_url(url),
                f"Valid Wellfound job should be accepted: {url}"
            )

    def test_naukri_url_validation(self):
        """Naukri search listings rejected; /job-listings accepted."""
        bad_urls = [
            "https://www.naukri.com/ai-developer-jobs-in-india",
            "https://www.naukri.com/front-end-engineer-jobs-in-bengaluru",
            "https://www.naukri.com/ui-engineer-jobs",
            "https://www.naukri.com/top-jobs-in-bangalore",
        ]
        for url in bad_urls:
            self.assertFalse(
                is_valid_individual_job_url(url),
                f"Naukri search page should be rejected: {url}"
            )

        good_url = "https://www.naukri.com/job-listings-artificial-intelligence-developer-hyderabad-pune-chennai-gurugram-bengaluru-5-to-10-years-160726936879"
        self.assertTrue(is_valid_individual_job_url(good_url))

    def test_workday_url_validation(self):
        """Workday career indices rejected; /job/ URLs accepted."""
        bad_urls = [
            "https://genpact.wd108.myworkdayjobs.com/External_Careers/jobs",
            "https://myworkdayjobs.com/company/careers",
            "https://adobe.wd5.myworkdayjobs.com/external",
        ]
        for url in bad_urls:
            self.assertFalse(
                is_valid_individual_job_url(url),
                f"Workday index should be rejected: {url}"
            )

        good_url = "https://genpact.wd108.myworkdayjobs.com/External_Careers/job/1401-GIPL-Bangalore/Sr-Data-Engineer_JR10015239"
        self.assertTrue(is_valid_individual_job_url(good_url))

    def test_infer_platform(self):
        """infer_platform correctly detects host domain."""
        self.assertEqual(
            infer_platform("https://genpact.wd108.myworkdayjobs.com/job/123"),
            Platform.WORKDAY.value,
        )
        self.assertEqual(
            infer_platform("https://wellfound.com/jobs/123"),
            Platform.WELLFOUND.value,
        )
        self.assertEqual(
            infer_platform("https://www.naukri.com/job-listings-123"),
            Platform.NAUKRI.value,
        )
        self.assertEqual(
            infer_platform("https://jobs.lever.co/company/abc-123"),
            Platform.LEVER.value,
        )
        self.assertEqual(
            infer_platform("https://boards.greenhouse.io/company/jobs/123"),
            Platform.GREENHOUSE.value,
        )
        self.assertEqual(
            infer_platform("https://jobs.ashbyhq.com/company/123"),
            Platform.ASHBY.value,
        )
        self.assertEqual(
            infer_platform("https://www.linkedin.com/jobs/view/123"),
            Platform.LINKEDIN.value,
        )

    def test_infer_apply_mode(self):
        """Workday is classified as direct-ats and Wellfound/Naukri as portal-quick-apply."""
        self.assertEqual(infer_apply_mode(Platform.WORKDAY.value), "direct-ats")
        self.assertEqual(infer_apply_mode(Platform.WELLFOUND.value), "portal-quick-apply")
        self.assertEqual(infer_apply_mode(Platform.NAUKRI.value), "portal-quick-apply")
        self.assertEqual(infer_apply_mode(Platform.LEVER.value), "direct-ats")

    def test_filter_linkedin(self):
        """filter_linkedin strips LinkedIn jobs by platform or URL."""
        jobs = [
            Job(title="Dev 1", company="A", url="https://jobs.lever.co/a/1", platform="Lever"),
            Job(title="Dev 2", company="B", url="https://in.linkedin.com/jobs/view/2", platform="Company site"),
            Job(title="Dev 3", company="C", url="https://wellfound.com/jobs/3", platform="Wellfound"),
            Job(title="Dev 4", company="D", url="https://company.com/job/4", platform="LinkedIn"),
        ]
        kept, removed = filter_linkedin(jobs, include=False)
        self.assertEqual(len(kept), 2)
        self.assertEqual(removed, 2)
        self.assertEqual(kept[0].company, "A")
        self.assertEqual(kept[1].company, "C")

    def test_aggregator_rejection(self):
        """Spam aggregators and redirect loops must be blocked."""
        spam_urls = [
            "https://bebee.com/in/jobs/ai-full-stack-engineer-typescript-nodejs-up-to-70lpa-coderound-ai--t7xk-792483558",
            "https://jooble.org/desc/12345",
            "https://neuvoo.com/view/67890",
            "https://talent.com/view?id=112233",
            "https://jobted.com/job/445566",
            "https://jobrapid.com/job/778899",
        ]
        for url in spam_urls:
            self.assertFalse(
                is_valid_individual_job_url(url),
                f"Aggregator URL was not blocked: {url}"
            )

    def test_landing_page_rejection(self):
        """General career/internship landing pages without specific job IDs must be blocked."""
        landing_urls = [
            "https://www.atlassian.com/company/careers/earlycareers",
            "https://www.okta.com/company/careers/",
            "https://careers.google.com/students",
            "https://company.com/university-recruiting",
            "https://company.com/all-jobs",
            "https://company.com/search-results",
        ]
        for url in landing_urls:
            self.assertFalse(
                is_valid_individual_job_url(url),
                f"Landing page URL was not blocked: {url}"
            )

    def test_role_and_experience_filtering(self):
        """Verify role and experience filters specifically allow 1 YOE target roles and reject senior/unrelated roles."""
        from pipeline.discovery import _is_matching_role, _is_matching_experience

        # Target roles
        self.assertTrue(_is_matching_role("Software Developer"))
        self.assertTrue(_is_matching_role("Frontend Engineer (React/Next.js)"))
        self.assertTrue(_is_matching_role("Full Stack Developer"))
        self.assertTrue(_is_matching_role("Backend Developer (Python)"))
        self.assertTrue(_is_matching_role("AI Engineer"))
        self.assertTrue(_is_matching_role("SDE 1"))

        # Unrelated roles
        self.assertFalse(_is_matching_role("Sales Manager"))
        self.assertFalse(_is_matching_role("HR Specialist"))
        self.assertFalse(_is_matching_role("Graphic Designer"))
        self.assertFalse(_is_matching_role("Account Executive"))

        # Experience matching (Title + Content + URL)
        self.assertTrue(_is_matching_experience("Software Developer", "1 year experience in React"))
        self.assertTrue(_is_matching_experience("SDE 1", "0-2 years of experience"))
        self.assertTrue(_is_matching_experience("Frontend Engineer", "1-3 YOE", url="https://naukri.com/job-listings-dev-1-to-2-years-123"))
        self.assertFalse(_is_matching_experience("Senior Software Engineer", "5+ years of experience"))
        self.assertFalse(_is_matching_experience("Lead Frontend Developer", "8+ years"))
        self.assertFalse(_is_matching_experience("Principal AI Scientist", "10+ years"))
        self.assertFalse(_is_matching_experience("AI Engineer", "great role", url="https://naukri.com/job-listings-ai-6-to-11-years-123"))
        self.assertFalse(_is_matching_experience("Python Developer", "great role", url="https://naukri.com/job-listings-dev-3-to-6-years-456"))

    def test_india_location_filtering(self):
        """Verify strict India location filtering rules and anti-false-positive checks (e.g. Indiana)."""
        from pipeline.normalize import is_india_job

        # Native Indian platform jobs (Naukri, Cutshort, Instahyre)
        j_naukri = Job(title="React Dev", company="A", url="https://naukri.com/123", platform="Naukri")
        j_cutshort = Job(title="AI Dev", company="B", url="https://cutshort.io/123", platform="Cutshort")
        self.assertTrue(is_india_job(j_naukri))
        self.assertTrue(is_india_job(j_cutshort))

        # Explicit India hubs on global ATS
        j_blr = Job(title="SDE 1", company="Hevo", location="Bangalore, India", platform="Lever", url="https://jobs.lever.co/hevo/123")
        j_hyd = Job(title="Frontend Dev", company="Acme", location="Hyderabad Remote", platform="Greenhouse", url="https://boards.greenhouse.io/acme/123")
        self.assertTrue(is_india_job(j_blr))
        self.assertTrue(is_india_job(j_hyd))

        # 'Indiana, United States' MUST NOT match India
        j_indiana = Job(
            title="Frontend Developer",
            company="US Corp",
            location="Remote",
            notes="On-siteNebraska, Indiana, United States",
            platform="Workable",
            url="https://apply.workable.com/uscorp/j/123"
        )
        self.assertFalse(is_india_job(j_indiana))

        # Foreign country exclusions
        j_brazil = Job(title="Dev", company="C", location="Remote", notes="Remote in Brazil @ Anyone AI", platform="Ashby", url="https://jobs.ashbyhq.com/c/123")
        j_germany = Job(title="Dev", company="D", location="Berlin, Germany", platform="Lever", url="https://jobs.lever.co/d/123")
        self.assertFalse(is_india_job(j_brazil))
        self.assertFalse(is_india_job(j_germany))

        # Vague/blank remote on overseas ATS without India mention must be rejected
        j_vague = Job(title="Software Engineer", company="Handshake", location="Remote", platform="Ashby", url="https://jobs.ashbyhq.com/handshake/123")
        self.assertFalse(is_india_job(j_vague))


class TestBrowserSafeguards(unittest.IsolatedAsyncioTestCase):
    async def test_apply_to_job_skips_linkedin_without_browser(self):
        """apply_to_job must immediately skip LinkedIn jobs with zero browser navigation."""
        from pipeline.browser import BrowserAutomation
        from pipeline.form_filler import FormFiller

        config = Config()
        automation = BrowserAutomation(config, FormFiller(ProfileDetails()))

        # Mock ensure_browser to ensure it is never called
        automation._ensure_browser = AsyncMock()

        linkedin_job = Job(
            title="Frontend Engineer",
            company="Test Co",
            url="https://www.linkedin.com/jobs/view/9999999",
            platform="LinkedIn",
        )

        result = await automation.apply_to_job(linkedin_job)
        self.assertEqual(result.status, JobStatus.SKIPPED.value)
        self.assertIn("LinkedIn", result.error_reason)
        automation._ensure_browser.assert_not_called()

    async def test_success_detection_safeguards(self):
        """_success_detected must reject aggregator landing pages with loose 'thank you' text."""
        from pipeline.browser import BrowserAutomation
        from pipeline.form_filler import FormFiller

        config = Config()
        automation = BrowserAutomation(config, FormFiller(ProfileDetails()))

        # Mock page object for Glassdoor redirect
        page = AsyncMock()
        page.url = "https://www.glassdoor.co.in/job-listing/j?jl=1010215717579"
        page.inner_text = AsyncMock(return_value="Thank you for visiting Glassdoor. Search thousands of jobs.")
        page.title = AsyncMock(return_value="Glassdoor Job Search")

        self.assertFalse(await automation._success_detected(page))

        # Real confirmation page
        confirm_page = AsyncMock()
        confirm_page.url = "https://jobs.lever.co/company/abc-123/thanks"
        confirm_page.inner_text = AsyncMock(return_value="Your application has been submitted. Thank you for applying!")
        confirm_page.title = AsyncMock(return_value="Application Submitted")

    async def test_cutshort_detection_and_pitch_message(self):
        """Cutshort jobs must be detected and use the custom pitch message."""
        from pipeline.browser import BrowserAutomation, CUTSHORT_PITCH_MESSAGE
        from pipeline.form_filler import FormFiller

        config = Config()
        automation = BrowserAutomation(config, FormFiller(ProfileDetails()))

        cutshort_job = Job(
            title="Full Stack Developer",
            company="Incresco",
            url="https://cutshort.io/job/Frontend-Developer-Reactjs-React-Native-Nextjs-Bengaluru-Bangalore-Incresco-Technology-Solutions-Private-Limited-OXPKmyug",
            platform="Cutshort",
        )
        mock_page = AsyncMock()
        mock_page.url = "https://cutshort.io/job/Frontend-Developer"

        self.assertTrue(automation._is_cutshort_job(mock_page, cutshort_job))
        self.assertIn("Google Cloud hackathon", CUTSHORT_PITCH_MESSAGE)
        self.assertIn("Yash Daga", CUTSHORT_PITCH_MESSAGE)
        self.assertIn("Full Stack Developer with a strong focus on AI", CUTSHORT_PITCH_MESSAGE)


if __name__ == "__main__":
    unittest.main()

