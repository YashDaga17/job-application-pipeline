"""Unit tests for speed, learning, and token optimizations."""

import unittest
from pathlib import Path

from pipeline.answer_learner import learn_answer, get_learned_answers
from pipeline.browser import BLOCKED_RESOURCE_TYPES, BLOCKED_HOST_PATTERNS
from pipeline.models import Job
from pipeline.scorer import score_deterministic, score_jobs


class FakeScoringRouter:
    def __init__(self) -> None:
        self.calls = 0

    @property
    def has_ai(self) -> bool:
        return True

    def score_job(self, job_title: str, job_description: str, profile_summary: str) -> dict:
        self.calls += 1
        return {"score": 90, "reason": "Great fit for React & TypeScript"}


class OptimizationTests(unittest.TestCase):
    def test_asset_blocker_patterns_cover_heavy_and_tracker_assets(self):
        self.assertIn("image", BLOCKED_RESOURCE_TYPES)
        self.assertIn("media", BLOCKED_RESOURCE_TYPES)
        self.assertIn("font", BLOCKED_RESOURCE_TYPES)

        tracker_samples = [
            "https://www.google-analytics.com/analytics.js",
            "https://www.googletagmanager.com/gtm.js",
            "https://static.hotjar.com/c/hotjar-123.js",
            "https://cdn.segment.com/analytics.js/v1/123/analytics.min.js",
            "https://widget.intercom.io/widget/123",
        ]
        for url in tracker_samples:
            url_lower = url.lower()
            matched = any(pat in url_lower for pat in BLOCKED_HOST_PATTERNS)
            self.assertTrue(matched, f"URL {url} should be matched by BLOCKED_HOST_PATTERNS")

    def test_answer_learner_saves_and_retrieves_answers(self):
        res = learn_answer(
            question="Do you have GraphQL experience?",
            answer="Yes, 1.3+ years experience with Apollo Client and GraphQL",
            field_key="graphql_exp",
            source="test",
        )
        self.assertEqual(res["status"], "learned")
        self.assertEqual(res["question"], "Do you have GraphQL experience?")

        all_learned = get_learned_answers()
        self.assertTrue(any(item["question"] == "Do you have GraphQL experience?" for item in all_learned))

    def test_token_efficient_parallel_scoring_skips_disqualified_jobs(self):
        router = FakeScoringRouter()

        good_job = Job(
            company="Modern Startup",
            title="Frontend Engineer (React, TypeScript)",
            location="Bengaluru, India (Remote)",
            fit_score=50,
        )

        disqualified_job = Job(
            company="Legacy Enterprise",
            title="Director of Engineering (15+ years experience, Salesforce only)",
            location="Chicago, US (Onsite)",
            fit_score=50,
        )

        jobs = [good_job, disqualified_job]
        scored_jobs = score_jobs(jobs, router=router, use_ai=True, max_workers=2)

        self.assertEqual(len(scored_jobs), 2)
        # Disqualified job was filtered in Stage 1 and did not invoke AI
        self.assertLess(disqualified_job.fit_score, 40)
        self.assertIsNone(disqualified_job.ai_score)

        # Good job was scored by AI in Stage 2
        self.assertIsNotNone(good_job.ai_score)
        self.assertEqual(good_job.ai_score, 90)
        self.assertEqual(router.calls, 1)  # Only 1 AI call instead of 2!


if __name__ == "__main__":
    unittest.main()
