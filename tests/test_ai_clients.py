import unittest

from pipeline.ai_clients import ModelRouter


class FakeAnswerClient:
    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.calls = 0

    def generate_answer(self, question: str, profile_summary: str, answer_bank: str) -> str:
        self.calls += 1
        return self.answer


class ModelRouterAnswerTests(unittest.TestCase):
    def test_generate_answer_prefers_openai_over_gemini(self):
        router = ModelRouter.__new__(ModelRouter)
        router._openai = FakeAnswerClient("OpenAI drafted answer")
        router._gemini = FakeAnswerClient("Gemini drafted answer")

        answer = router.generate_answer("Why this role?", "Profile", "Answer bank")

        self.assertEqual(answer, "OpenAI drafted answer")
        self.assertEqual(router._openai.calls, 1)
        self.assertEqual(router._gemini.calls, 0)

    def test_openai_needs_user_input_sentinel_is_not_auto_filled(self):
        router = ModelRouter.__new__(ModelRouter)
        router._openai = FakeAnswerClient("NEEDS_USER_INPUT")
        router._gemini = FakeAnswerClient("Gemini fallback should not guess")

        answer = router.generate_answer("Unsupported legal question?", "Profile", "")

        self.assertEqual(answer, "")
        self.assertEqual(router._openai.calls, 1)
        self.assertEqual(router._gemini.calls, 0)

    def test_select_choice_english_proficiency_picks_fluent_or_native(self):
        router = ModelRouter.__new__(ModelRouter)
        router._choice_cache = {}
        options = ["Beginner", "Intermediate", "Advanced", "Fluent", "Native"]
        idx = router.select_choice("What is your English proficiency?", options, "Profile")
        self.assertEqual(options[idx], "Fluent")

    def test_select_choice_past_us_company_picks_no(self):
        router = ModelRouter.__new__(ModelRouter)
        router._choice_cache = {}
        options = ["Yes", "No"]
        idx = router.select_choice("Have you worked at a US based company before?", options, "Profile")
        self.assertEqual(options[idx], "No")

    def test_select_choice_enterprise_infrastructure_picks_intermediate(self):
        router = ModelRouter.__new__(ModelRouter)
        router._choice_cache = {}
        options = ["None", "Beginner", "Intermediate", "Expert"]
        idx = router.select_choice("What is your understanding of enterprise infrastructure (hybrid cloud)?", options, "Profile")
        self.assertEqual(options[idx], "Intermediate")

    def test_select_choice_contractor_picks_yes(self):
        router = ModelRouter.__new__(ModelRouter)
        router._choice_cache = {}
        options = ["Yes", "No"]
        idx = router.select_choice("Are you open to working as an independent contractor?", options, "Profile")
        self.assertEqual(options[idx], "Yes")

    def test_select_choice_assessment_picks_yes(self):
        router = ModelRouter.__new__(ModelRouter)
        router._choice_cache = {}
        options = ["Yes", "No"]
        idx = router.select_choice("Are you comfortable completing a take-home assessment or CodeSignal test?", options, "Profile")
        self.assertEqual(options[idx], "Yes")


if __name__ == "__main__":
    unittest.main()
