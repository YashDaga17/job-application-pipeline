import unittest

from pipeline.browser import BrowserAutomation
from pipeline.config import Config
from pipeline.form_filler import FormFiller
from pipeline.models import Job, ProfileDetails


class BrowserAnswerTests(unittest.TestCase):
    def setUp(self) -> None:
        filler = FormFiller(ProfileDetails())
        self.automation = BrowserAutomation(Config(), filler)

    def test_generic_visa_question_uses_india_rule_for_india_jobs(self):
        job = Job(company="Capco", title="AI Engineer", location="Bengaluru", url="https://example.com")

        self.assertEqual(
            self.automation._contextual_legal_answer("Will you require visa sponsorship?", job),
            ("india_visa", "No"),
        )

    def test_generic_visa_question_stays_unanswered_for_ambiguous_remote_jobs(self):
        job = Job(company="RemoteCo", title="AI Engineer", location="Remote", url="https://example.com")

        self.assertIsNone(
            self.automation._contextual_legal_answer("Will you require visa sponsorship?", job)
        )


if __name__ == "__main__":
    unittest.main()
