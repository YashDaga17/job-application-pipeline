"""Unit & integration tests for production upgrade modules:
- UserProfile & UserStore isolation
- ResumeParser (deterministic + PDF stream + mocked AI)
- ResumeJobMatcher (pure-Python cosine similarity + skill explanation)
- BatchManager (lifecycle, open tabs, manual completion, retryable jobs)
- NotificationManager (desktop & webhook dispatch)
- Dashboard /api/profile, /api/batches, /api/match endpoints
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from pipeline.batch_manager import BatchManager, BatchStatus, JobInBatchStatus
from pipeline.matcher import ResumeJobMatcher, cosine_similarity
from pipeline.models import Job
from pipeline.notifications import NotificationManager
from pipeline.resume_parser import ResumeParser, extract_text_from_pdf
from pipeline.user_profile import UserProfile, UserStore


class TestUserProfileAndStore(unittest.TestCase):
    def test_user_store_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = UserStore(Path(tmp))
            p1 = UserProfile(user_id="alice", full_name="Alice Smith", email="alice@example.com", primary_skills=["Python"])
            p2 = UserProfile(user_id="bob", full_name="Bob Jones", email="bob@example.com", primary_skills=["React"])

            store.save_profile(p1)
            store.save_profile(p2)

            loaded_a = store.load_profile("alice")
            loaded_b = store.load_profile("bob")

            self.assertIsNotNone(loaded_a)
            self.assertIsNotNone(loaded_b)
            self.assertEqual(loaded_a.full_name, "Alice Smith")
            self.assertEqual(loaded_b.full_name, "Bob Jones")
            self.assertEqual(store.list_users(), ["alice", "bob"])
            self.assertNotEqual(store.get_user_db_path("alice"), store.get_user_db_path("bob"))


class TestResumeParser(unittest.TestCase):
    def test_deterministic_parse_and_pdf_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            # Minimal valid PDF with a literal text stream
            pdf_bytes = (
                b"%PDF-1.4\n"
                b"1 0 obj << /Length 44 >> stream\n"
                b"BT (Jane Doe jane@example.com Python FastAPI) Tj ET\n"
                b"endstream endobj\n%%EOF"
            )
            pdf_path = Path(tmp) / "resume.pdf"
            pdf_path.write_bytes(pdf_bytes)

            extracted = extract_text_from_pdf(pdf_path)
            self.assertIn("Jane Doe", extracted)

            parser = ResumeParser()
            profile = parser.parse_to_profile(
                pdf_path,
                user_id="jane",
                raw_text="Jane Doe\njane@example.com\n+1 555-123-4567\n2 years of experience\nSkills: Python, FastAPI, Docker, React",
            )
            self.assertEqual(profile.full_name, "Jane Doe")
            self.assertEqual(profile.email, "jane@example.com")
            self.assertEqual(profile.total_experience_years, 2.0)
            self.assertIn("Python", profile.primary_skills)
            self.assertIn("FastAPI", profile.primary_skills)
            self.assertTrue(len(profile.resume_embedding) > 0)

    def test_ai_extraction_overrides_deterministic(self):
        mock_gemini = MagicMock()
        mock_gemini.generate.return_value = '{"full_name": "AI Parsed Name", "primary_skills": ["Python", "Docker"]}'
        with tempfile.TemporaryDirectory() as tmp:
            pdf_path = Path(tmp) / "r.pdf"
            pdf_path.write_bytes(b"%PDF-1.4\n%%EOF")
            parser = ResumeParser(gemini_client=mock_gemini)
            profile = parser.parse_to_profile(pdf_path, raw_text="Some resume text")
            self.assertEqual(profile.full_name, "AI Parsed Name")
            self.assertEqual(profile.primary_skills, ["Python", "Docker"])


class TestSemanticMatcher(unittest.TestCase):
    def test_cosine_similarity_bounds(self):
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [1.0, 0.0]), 1.0)
        self.assertAlmostEqual(cosine_similarity([1.0, 0.0], [0.0, 1.0]), 0.0)
        self.assertEqual(cosine_similarity([], []), 0.0)

    def test_explain_match_deterministic(self):
        matcher = ResumeJobMatcher()
        res = matcher.explain_match(
            resume_text="Experienced Python FastAPI Docker engineer building AI agents with LangChain.",
            jd_text="Looking for a Python FastAPI developer with Docker and Kubernetes experience.",
            candidate_skills=["Python", "FastAPI", "Docker", "LangChain"],
        )
        self.assertIn("Python", res["matching_skills"])
        self.assertIn("Kubernetes", res["missing_skills"])
        self.assertGreaterEqual(res["match_score"], 50)
        self.assertIn(res["recommendation"], ("apply", "stretch", "skip"))


class TestBatchManager(unittest.TestCase):
    def test_batch_lifecycle_and_open_tabs(self):
        with tempfile.TemporaryDirectory() as tmp:
            bm = BatchManager(db_path=Path(tmp) / "test.db", user_id="u1")
            jobs = [
                Job(company="Acme", title="SDE 1", url="https://jobs.lever.co/acme/1"),
                Job(company="Beta", title="AI Eng", url="https://jobs.ashbyhq.com/beta/2"),
                Job(company="Gamma", title="FE Dev", url="https://boards.greenhouse.io/gamma/3"),
            ]
            batch = bm.create_batch(jobs)
            self.assertEqual(batch.status, BatchStatus.PENDING.value)
            self.assertEqual(len(batch.jobs), 3)

            bm.set_batch_status(batch.batch_id, BatchStatus.RUNNING.value, chrome_window_id="win-1")
            bm.record_job_result(batch.batch_id, jobs[0].url, JobInBatchStatus.SUBMITTED.value)
            bm.record_job_result(
                batch.batch_id,
                jobs[1].url,
                JobInBatchStatus.NEEDS_MANUAL.value,
                tab_id="tab-2",
                error_reason="Custom question",
            )
            bm.record_job_result(
                batch.batch_id,
                jobs[2].url,
                JobInBatchStatus.BLOCKED.value,
                tab_id="tab-3",
                error_reason="CAPTCHA",
            )

            finalized = bm.finalize_batch(batch.batch_id)
            self.assertIsNotNone(finalized)
            self.assertEqual(finalized.status, BatchStatus.PARTIAL.value)
            self.assertEqual(finalized.open_tab_count, 2)
            self.assertEqual(len(bm.get_open_tabs(batch.batch_id)), 2)

            # Mark both manual tabs complete -> batch transitions to COMPLETED
            self.assertTrue(bm.mark_manually_applied(batch.batch_id, jobs[1].url))
            self.assertTrue(bm.mark_manually_applied(batch.batch_id, jobs[2].url))
            completed = bm.get_batch(batch.batch_id)
            self.assertEqual(completed.status, BatchStatus.COMPLETED.value)
            self.assertEqual(completed.open_tab_count, 0)


class TestNotificationManager(unittest.TestCase):
    @patch("pipeline.notifications.subprocess.run")
    def test_notify_batch_complete(self, mock_run):
        nm = NotificationManager(desktop_enabled=True)
        nm.notify_batch_complete({"total": 5, "submitted": 3, "needs_manual": 2, "blocked": 0}, batch_id="b1")
        mock_run.assert_called_once()


class TestDashboardUpgradeEndpoints(unittest.TestCase):
    def test_profile_batches_and_match_endpoints(self):
        from fastapi.testclient import TestClient
        from dashboard.app import app

        client = TestClient(app)

        res_prof = client.get("/api/profile")
        self.assertEqual(res_prof.status_code, 200)
        self.assertIn("profile", res_prof.json())

        res_batches = client.get("/api/batches")
        self.assertEqual(res_batches.status_code, 200)
        self.assertIn("batches", res_batches.json())

        res_match = client.post(
            "/api/match",
            json={"jd_text": "Seeking Python FastAPI engineer with Docker and React experience."},
        )
        self.assertEqual(res_match.status_code, 200)
        self.assertIn("match_score", res_match.json())
        self.assertIn("recommendation", res_match.json())


if __name__ == "__main__":
    unittest.main()
