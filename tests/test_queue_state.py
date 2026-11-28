import tempfile
import unittest
from pathlib import Path

from pipeline.models import ApplicationResult, Job, JobStatus
from pipeline.queue_state import record_result_state, sync_ready_queue_with_tracker


class QueueStateTests(unittest.TestCase):
    def test_record_result_state_removes_ready_job_and_writes_manual_handoff(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pipeline_dir = Path(temp_dir)
            queue_path = pipeline_dir / "ready_to_apply_queue.md"
            manual_path = pipeline_dir / "manual_apply_queue.md"
            queue_path.write_text(
                "\n".join(
                    [
                        "# Ready To Apply Queue",
                        "",
                        "| Rank | Company | Role | Location | Platform | URL | Apply Mode | Score | AI Score | Status |",
                        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
                        "| 1 | Capco | AI Engineer | Bengaluru | Naukri | https://example.com/capco | portal | 56 | 56 | ready |",
                        "| 2 | NetApp | Frontend Engineer | India | Greenhouse | https://example.com/netapp | direct | 72 | 72 | ready |",
                    ]
                )
                + "\n"
            )

            result = ApplicationResult(
                job=Job(
                    company="Capco",
                    title="AI Engineer",
                    location="Bengaluru",
                    platform="Naukri",
                    url="https://example.com/capco",
                ),
                status=JobStatus.NEEDS_USER_INPUT.value,
                error_reason="Unsupported application question",
                manual_next_step="Answer the question manually.",
            )

            record_result_state(
                pipeline_dir,
                result,
                ready_queue_path=queue_path,
                manual_queue_path=manual_path,
            )

            queue_text = queue_path.read_text()
            self.assertNotIn("Capco", queue_text)
            self.assertIn("| 1 | NetApp | Frontend Engineer |", queue_text)

            manual_text = manual_path.read_text()
            self.assertIn("needs-answer", manual_text)
            self.assertIn("Capco", manual_text)
            self.assertIn("Unsupported application question", manual_text)

    def test_submitted_result_removes_ready_job_without_manual_handoff(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pipeline_dir = Path(temp_dir)
            queue_path = pipeline_dir / "ready_to_apply_queue.md"
            manual_path = pipeline_dir / "manual_apply_queue.md"
            queue_path.write_text(
                "\n".join(
                    [
                        "# Ready To Apply Queue",
                        "",
                        "| Rank | Company | Role | Location | Platform | URL | Apply Mode | Score | AI Score | Status |",
                        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
                        "| 1 | NetApp | Frontend Engineer | India | Greenhouse | https://example.com/netapp | direct | 72 | 72 | ready |",
                    ]
                )
                + "\n"
            )

            result = ApplicationResult(
                job=Job(
                    company="NetApp",
                    title="Frontend Engineer",
                    location="India",
                    platform="Greenhouse",
                    url="https://example.com/netapp",
                ),
                status=JobStatus.SUBMITTED.value,
            )

            record_result_state(
                pipeline_dir,
                result,
                ready_queue_path=queue_path,
                manual_queue_path=manual_path,
            )

            self.assertNotIn("NetApp", queue_path.read_text())
            self.assertFalse(manual_path.exists())

    def test_sync_ready_queue_with_tracker_removes_existing_tracker_entries(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            pipeline_dir = Path(temp_dir)
            queue_path = pipeline_dir / "ready_to_apply_queue.md"
            tracker_path = pipeline_dir / "application_tracker.md"
            queue_path.write_text(
                "\n".join(
                    [
                        "# Ready To Apply Queue",
                        "",
                        "| Rank | Company | Role | Location | Platform | URL | Apply Mode | Score | AI Score | Status |",
                        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
                        "| 1 | Capco | AI Engineer | Bengaluru | Naukri | https://example.com/capco | portal | 56 | 56 | ready |",
                        "| 2 | NetApp | Frontend Engineer | India | Greenhouse | https://example.com/netapp | direct | 72 | 72 | ready |",
                    ]
                )
                + "\n"
            )
            tracker_path.write_text(
                "\n".join(
                    [
                        "# Application Tracker",
                        "",
                        "## Submitted Applications",
                        "",
                        "1. Capco - AI Engineer",
                        "   - Link: https://example.com/capco",
                        "   - Status: submitted",
                    ]
                )
                + "\n"
            )

            removed = sync_ready_queue_with_tracker(queue_path, tracker_path)

            self.assertEqual(removed, 1)
            queue_text = queue_path.read_text()
            self.assertNotIn("Capco", queue_text)
            self.assertIn("| 1 | NetApp | Frontend Engineer |", queue_text)


if __name__ == "__main__":
    unittest.main()
