import unittest
from types import SimpleNamespace

from pipeline.account_password import generate_strong_password
from pipeline.browser import BrowserAutomation, _is_source_portal_host
from pipeline.config import Config
from pipeline.form_filler import FormFiller
from pipeline.models import Job, ProfileDetails


class BrowserControlRulesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.automation = BrowserAutomation(Config(), FormFiller(ProfileDetails()))

    def test_required_privacy_statement_is_safe_to_accept(self):
        decision = self.automation._checkbox_decision(
            "I have read and agree to the content in the privacy statement *",
            {"required": True},
        )

        self.assertTrue(decision)

    def test_terms_of_use_consent_is_safe_to_accept_even_without_required_flag(self):
        decision = self.automation._checkbox_decision(
            "I agree to the Terms of Use and acknowledge the Privacy Policy",
            {"required": False},
        )

        self.assertTrue(decision)

    def test_marketing_news_checkbox_stays_unchecked(self):
        decision = self.automation._checkbox_decision(
            "Keep me up to date via email and SMS text regarding Virtusa career opportunities and company news",
            {"required": False},
        )

        self.assertFalse(decision)

    def test_glassdoor_company_discovery_checkbox_stays_unchecked(self):
        decision = self.automation._checkbox_decision(
            "Let other companies like Quantiphi find you with job recommendations",
            {"required": False},
        )

        self.assertFalse(decision)

    def test_unknown_required_checkbox_is_not_guessed(self):
        decision = self.automation._checkbox_decision(
            "I agree to additional terms *",
            {"required": True},
        )

        self.assertIsNone(decision)

    def test_password_fields_are_detected_without_hardcoding_a_password(self):
        self.assertTrue(
            self.automation._is_password_field(
                "Create Password",
                {"name": "password", "id": "newPassword", "autocomplete": "new-password"},
            )
        )

    def test_workday_urls_route_to_workday_flow(self):
        job = Job(
            company="Genpact",
            title="Lead AI Engineer",
            url="https://genpact.wd108.myworkdayjobs.com/External_Careers/job/abc",
        )
        page = SimpleNamespace(url="https://genpact.wd108.myworkdayjobs.com/External_Careers/job/abc")

        self.assertTrue(self.automation._is_workday_job(page, job))

    def test_glassdoor_urls_route_to_handoff(self):
        job = Job(
            company="Quantiphi",
            title="Senior Machine Learning Engineer",
            platform="Glassdoor",
            url="https://www.glassdoor.com/job-listing/j?jl=1010198346111",
        )
        page = SimpleNamespace(url="https://www.glassdoor.com/job-listing/j?jl=1010198346111")

        self.assertTrue(self.automation._is_glassdoor_job(page, job))

    def test_glassdoor_handoff_text_is_detected(self):
        body_text = "You're on your way to apply - let other companies like Quantiphi find you"

        self.assertTrue(self.automation._is_glassdoor_handoff_text(body_text))

    def test_glassdoor_redirect_to_employer_is_complete(self):
        source_url = "https://www.glassdoor.com/job-listing/j?jl=1010198346111"
        employer_url = "https://quantiphi.ai/careers/apply"

        self.assertTrue(self.automation._external_redirect_complete(employer_url, source_url))

    def test_source_portal_hosts_are_not_treated_as_employer_destinations(self):
        self.assertTrue(_is_source_portal_host("www.naukri.com"))
        self.assertFalse(
            self.automation._is_external_application_host(
                "www.naukri.com",
                "www.naukri.com",
            )
        )
        self.assertTrue(
            self.automation._is_external_application_host(
                "artpark.in",
                "to.indeed.com",
            )
        )

    def test_glassdoor_verification_text_pauses_for_manual_input(self):
        body_text = "Enter the verification code sent to your email"

        self.assertTrue(self.automation._portal_requires_manual_verification_text(body_text))

    def test_source_redirect_banner_is_not_treated_as_application_complete(self):
        body_text = "You were redirected to the company website for completing your job application process."

        self.assertTrue(self.automation._source_redirected_without_destination_text(body_text))

    def test_existing_account_identity_provider_requires_manual_sign_in(self):
        self.assertTrue(
            self.automation._requires_existing_account_login_url(
                "https://idmsa.apple.com/IDMSWebAuth/signin?path=%2Fapp%2Fen-in%2Fapply%2F200674511-1052"
            )
        )
        self.assertFalse(
            self.automation._requires_existing_account_login_url(
                "https://genpact.wd108.myworkdayjobs.com/External_Careers/job/123"
            )
        )

    def test_generated_password_meets_common_ats_rules(self):
        password = generate_strong_password()

        self.assertGreaterEqual(len(password), 16)
        self.assertRegex(password, r"[a-z]")
        self.assertRegex(password, r"[A-Z]")
        self.assertRegex(password, r"\d")
        self.assertRegex(password, r"[!@#$%^&*]")


    def test_safe_answers_include_screening_fields(self):
        self.assertTrue(self.automation._is_safe_answer_for_control("contractor", "Yes", "radio"))
        self.assertTrue(self.automation._is_safe_answer_for_control("us_latam_based", "No", "radio"))
        self.assertTrue(self.automation._is_safe_answer_for_control("react_typescript_prod", "Yes", "radio"))
        self.assertTrue(self.automation._is_safe_answer_for_control("take_home_assessment", "Yes", "radio"))
        self.assertTrue(self.automation._is_yes("Yes"))
        self.assertTrue(self.automation._is_no("No"))


class BrowserAsyncControlRulesTests(unittest.IsolatedAsyncioTestCase):
    async def test_manual_verification_code_is_detected(self):
        automation = BrowserAutomation(Config(), FormFiller(ProfileDetails()))

        class FakePage:
            async def inner_text(self, selector: str) -> str:
                return "Enter the verification code we sent to your email"

        self.assertTrue(await automation._workday_requires_manual_verification(FakePage()))

    async def test_lever_and_ashby_success_detection(self):
        automation = BrowserAutomation(Config(), FormFiller(ProfileDetails()))

        class FakePageSubmitted:
            url = "https://jobs.lever.co/salvohealth/applied"
            async def inner_text(self, selector: str) -> str:
                return "Application submitted!\nRETURN TO THE MAIN PAGE"
            async def title(self) -> str:
                return "SalvoHealth - Application Submitted"
            def locator(self, sel: str):
                class FakeLocator:
                    async def count(self):
                        return 0
                return FakeLocator()

        self.assertTrue(await automation._success_detected(FakePageSubmitted()))


if __name__ == "__main__":
    unittest.main()
