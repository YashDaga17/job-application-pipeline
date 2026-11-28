"""Unit tests for background multi-tab pipelining."""

import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from pipeline.browser import BrowserAutomation, run_applications
from pipeline.config import load_config
from pipeline.form_filler import FormFiller
from pipeline.models import Job, ProfileDetails


class PipeliningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.config = load_config()
        self.profile = ProfileDetails()
        self.filler = FormFiller(self.profile)
        self.automation = BrowserAutomation(self.config, self.filler)
        self.automation._ensure_browser = AsyncMock()

    async def test_preload_job_page_rejects_excluded_urls(self):
        # 1. Reject LinkedIn URL
        linkedin_job = Job(
            company="LinkedIn Co",
            title="Frontend Engineer",
            url="https://www.linkedin.com/jobs/view/12345",
        )
        res = await self.automation.preload_job_page(linkedin_job)
        self.assertIsNone(res)

        # 2. Reject search / directory listing URL
        directory_job = Job(
            company="Wellfound Directory",
            title="Search Category",
            url="https://wellfound.com/location/india",
        )
        res = await self.automation.preload_job_page(directory_job)
        self.assertIsNone(res)

    async def test_preload_cache_dictionary_initialization(self):
        self.assertIsInstance(self.automation._preloaded_pages, dict)
        self.assertEqual(len(self.automation._preloaded_pages), 0)

    @patch("pipeline.browser.asyncio.sleep", new_callable=AsyncMock)
    @patch.object(BrowserAutomation, "close", new_callable=AsyncMock)
    @patch.object(BrowserAutomation, "_ensure_browser", new_callable=AsyncMock)
    @patch.object(BrowserAutomation, "preload_job_page", new_callable=AsyncMock)
    @patch.object(BrowserAutomation, "apply_to_job")
    async def test_run_applications_executes_batch_sequentially(self, mock_apply, mock_preload, mock_ensure, mock_close, mock_sleep):
        from pipeline.models import ApplicationResult, JobStatus

        job1 = Job(company="Co 1", title="Role 1", url="https://jobs.ashbyhq.com/co1/123")
        job2 = Job(company="Co 2", title="Role 2", url="https://jobs.lever.co/co2/456")

        res1 = ApplicationResult(job=job1, status=JobStatus.SUBMITTED.value)
        res2 = ApplicationResult(job=job2, status=JobStatus.SUBMITTED.value)

        mock_apply.side_effect = [res1, res2]

        results = await run_applications(
            jobs=[job1, job2],
            config=self.config,
            form_filler=self.filler,
            submit_cap=5,
            no_pause=True,
        )

        self.assertEqual(len(results), 2)
        self.assertEqual(mock_apply.call_count, 2)


if __name__ == "__main__":
    unittest.main()
