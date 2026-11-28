import unittest

from pipeline.form_filler import REVIEW_SENTINEL, FormFiller
from pipeline.models import ProfileDetails


class FormFillerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.filler = FormFiller(ProfileDetails())

    def test_exact_identity_and_location_fields_are_profile_backed(self):
        self.assertEqual(self.filler.match_field("First Name *"), ("first_name", "Yash"))
        self.assertEqual(self.filler.match_field("Last Name *"), ("last_name", "Daga"))
        self.assertEqual(self.filler.match_field("Country *"), ("country", "India"))
        self.assertEqual(self.filler.match_field("Location (City) *"), ("city", "Bengaluru"))
        self.assertEqual(self.filler.match_field("State *"), ("state", "Karnataka"))
        self.assertEqual(self.filler.match_field("Verify your email address *"), ("email", "dagayash7@gmail.com"))

    def test_known_country_specific_legal_answers_are_allowed(self):
        self.assertEqual(
            self.filler.match_field("Are you legally authorized to work in the United States?"),
            ("us_work_auth", "Yes"),
        )
        self.assertEqual(self.filler.match_field("Do you need a work visa in India?"), ("india_visa", "No"))

    def test_generic_legal_questions_are_not_guessed(self):
        self.assertEqual(
            self.filler.match_field("Will you now or in the future require visa sponsorship?"),
            (None, REVIEW_SENTINEL),
        )
        self.assertIsNone(self.filler.generate_answer("Will you now or in the future require visa sponsorship?"))

    def test_enriched_profile_fields_match_accurately(self):
        self.assertEqual(self.filler.match_field("Are you willing to relocate?"), ("relocation", "Yes"))
        self.assertEqual(self.filler.match_field("Year of Graduation *"), ("graduation_year", "2024"))
        self.assertEqual(self.filler.match_field("Highest Degree *"), ("degree", "B.Tech Computer Science and Engineering"))
        self.assertEqual(self.filler.match_field("How soon can you join?"), ("immediate_joining", "Immediate"))
        self.assertEqual(self.filler.match_field("Preferred Work Mode *"), ("remote_preference", "Remote"))

    def test_screening_and_assessment_questions(self):
        self.assertEqual(self.filler.match_field("Are you able to work as a contractor?*"), ("contractor", "Yes"))
        self.assertEqual(self.filler.match_field("What languages do you speak?*"), ("languages", "English"))
        self.assertEqual(
            self.filler.match_field("Are you currently based in the U.S., Canada, LATAM, and/or currently authorized to work in one of these locations?*"),
            ("us_latam_based", "No"),
        )
        self.assertEqual(
            self.filler.match_field("Have you built and deployed production-level applications using React, TypeScript (or JavaScript), and other modern front-end technologies?*"),
            ("react_typescript_prod", "Yes"),
        )
        self.assertEqual(
            self.filler.match_field("Do you have at least 1 year of professional frontend engineering experience in the U.S., Canada, or LATAM?*"),
            ("frontend_exp_us_latam", "Yes"),
        )
        self.assertEqual(
            self.filler.match_field("Are you comfortable completing a frontend take-home assessment? You'll receive an email from CodeSignal with the challenge details.*"),
            ("take_home_assessment", "Yes"),
        )


if __name__ == "__main__":
    unittest.main()
