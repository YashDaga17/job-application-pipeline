import tempfile
import unittest
from pathlib import Path

from dashboard.app import (
    _read_queue_jobs,
    _remove_from_ready_queue,
    _submitted_count_from_tracker_text,
)


class DashboardHelperTests(unittest.TestCase):
    def test_remove_from_ready_queue_removes_markdown_table_row_and_renumbers(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            queue_path = Path(temp_dir) / "ready_to_apply_queue.md"
            queue_path.write_text(
                "\n".join(
                    [
                        "# Ready To Apply Queue",
                        "",
                        "| Rank | Company | Role | Location | Platform | URL | Apply Mode | Score | AI Score | Status |",
                        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
                        "| 1 | MetLife | Software Engineer | India | Indeed | https://example.com/metlife | portal | 61 | 61 | ready |",
                        "| 2 | Capco | AI Engineer | Bengaluru | Naukri | https://example.com/capco | portal | 56 | 56 | ready |",
                        "| 3 | NetApp | AI Engineer | India | Glassdoor | https://example.com/netapp | portal | 53 | 53 | ready |",
                    ]
                )
                + "\n"
            )

            removed = _remove_from_ready_queue(
                queue_path,
                "Capco",
                "AI Engineer",
                "https://example.com/capco",
            )

            self.assertTrue(removed)
            jobs = _read_queue_jobs(queue_path)
            self.assertEqual([job["company"] for job in jobs], ["MetLife", "NetApp"])
            self.assertEqual([job["rank"] for job in jobs], ["1", "2"])

    def test_submitted_count_reads_only_submitted_section(self):
        tracker_text = """
# Application Tracker

## Submitted

1. One - Role
   - Link: https://example.com/1
2. Two - Role
   - Link: https://example.com/2

## Blocked

- Three - Role
  - Link: https://example.com/3
"""

        self.assertEqual(_submitted_count_from_tracker_text(tracker_text), 2)

    def test_learned_answers_crud_endpoints(self):
        from fastapi.testclient import TestClient
        from dashboard.app import app

        client = TestClient(app)

        # 1. Create / Memorize
        res_post = client.post(
            "/api/learn",
            json={
                "question": "Do you have experience with Redis caching?",
                "answer": "Yes, 1+ years with Redis cache invalidation and pub/sub.",
                "field_key": "redis_exp",
            },
        )
        self.assertEqual(res_post.status_code, 200)
        self.assertEqual(res_post.json()["status"], "learned")

        # 2. Get list
        res_get = client.get("/api/learned-answers")
        self.assertEqual(res_get.status_code, 200)
        answers = res_get.json()["answers"]
        self.assertTrue(any(a["question"] == "Do you have experience with Redis caching?" for a in answers))

        # 3. Delete
        res_del = client.post(
            "/api/learned-answers/delete",
            json={"question": "Do you have experience with Redis caching?"},
        )
        self.assertEqual(res_del.status_code, 200)
        self.assertTrue(res_del.json()["success"])

        # 4. Verify deleted
        res_get2 = client.get("/api/learned-answers")
        answers2 = res_get2.json()["answers"]
        self.assertFalse(any(a["question"] == "Do you have experience with Redis caching?" for a in answers2))


if __name__ == "__main__":
    unittest.main()
