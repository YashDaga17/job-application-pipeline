"""Unit tests for security checks, sensitive data guardrails, and input validations."""

import io
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from dashboard.app import app
from pipeline.discovery import is_valid_individual_job_url
from pipeline.form_filler import FormFiller, REVIEW_SENTINEL, _mask_email, _mask_phone
from pipeline.models import Job, ProfileDetails


class SecurityGuardrailsTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.profile = ProfileDetails()
        self.filler = FormFiller(self.profile)

    # -----------------------------------------------------------------------
    # 1. URL Scheme & Protocol Security Checks
    # -----------------------------------------------------------------------

    def test_rejects_dangerous_url_schemes(self):
        dangerous_urls = [
            "javascript:alert(1)",
            "file:///etc/passwd",
            "data:text/html,<script>alert(1)</script>",
            "about:blank",
            "blob:https://example.com/uuid",
            "ftp://ftp.example.com/job",
            "chrome://settings",
        ]
        for url in dangerous_urls:
            with self.subTest(url=url):
                self.assertFalse(is_valid_individual_job_url(url))

    def test_rejects_ssrf_and_loopback_hosts(self):
        ssrf_urls = [
            "http://127.0.0.1/jobs/123",
            "http://localhost:8000/jobs/123",
            "http://169.254.169.254/latest/meta-data/",
            "http://0.0.0.0/jobs/123",
            "http://192.168.1.50/jobs/123",
            "http://10.0.0.1/jobs/123",
        ]
        for url in ssrf_urls:
            with self.subTest(url=url):
                self.assertFalse(is_valid_individual_job_url(url))

    def test_rejects_linkedin_urls_strictly(self):
        linkedin_urls = [
            "https://www.linkedin.com/jobs/view/123456",
            "https://linkedin.com/jobs/collections/recommended",
        ]
        for url in linkedin_urls:
            with self.subTest(url=url):
                self.assertFalse(is_valid_individual_job_url(url))

    def test_accepts_legitimate_ats_job_urls(self):
        valid_urls = [
            "https://jobs.ashbyhq.com/talkiatry/b3484fca-2f5a-4712-87ad-774fbe8e1f0e",
            "https://jobs.lever.co/salvohealth/6207ee83-3636-4dd8-aeb4-5fa7b04fc494",
            "https://job-boards.greenhouse.io/applytoaktos/jobs/4597407008",
            "https://wellfound.com/jobs/2958102-senior-frontend-engineer",
            "https://www.naukri.com/job-listings-ai-engineer-12345",
        ]
        for url in valid_urls:
            with self.subTest(url=url):
                self.assertTrue(is_valid_individual_job_url(url))

    # -----------------------------------------------------------------------
    # 2. Sensitive Financial & National ID Data Guardrails
    # -----------------------------------------------------------------------

    def test_blocks_financial_data_fields(self):
        financial_labels = [
            "Credit Card Number",
            "Debit Card Number",
            "Card CVV / CVC",
            "Bank Account Number",
            "Routing Number",
            "Wire Transfer Details",
            "Crypto Wallet Address",
        ]
        for label in financial_labels:
            with self.subTest(label=label):
                key, answer = self.filler.match_field(label)
                self.assertEqual(answer, REVIEW_SENTINEL)
                self.assertIsNone(key)

    def test_blocks_sensitive_national_id_fields(self):
        id_labels = [
            "Social Security Number (SSN)",
            "Enter your SSN",
            "Aadhaar Number",
            "Aadhar Card Number",
            "PAN Card Number",
            "Passport Number",
            "Driver's License Number",
            "National ID",
            "Mother's Maiden Name",
        ]
        for label in id_labels:
            with self.subTest(label=label):
                key, answer = self.filler.match_field(label)
                self.assertEqual(answer, REVIEW_SENTINEL)
                self.assertIsNone(key)

    def test_pii_masking_helpers(self):
        self.assertEqual(_mask_email("dagayash7@gmail.com"), "d***@gmail.com")
        self.assertEqual(_mask_email("a@b.com"), "*@b.com")
        self.assertEqual(_mask_phone("9535417493"), "***7493")
        self.assertEqual(_mask_phone("+91 95354 17493"), "***7493")

    # -----------------------------------------------------------------------
    # 3. Dashboard Web Security Headers & CORS
    # -----------------------------------------------------------------------

    def test_security_headers_present_on_endpoints(self):
        response = self.client.get("/api/config")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("x-content-type-options"), "nosniff")
        self.assertEqual(response.headers.get("x-frame-options"), "DENY")
        self.assertEqual(response.headers.get("referrer-policy"), "no-referrer")
        self.assertIn("no-store", response.headers.get("cache-control", ""))

    def test_upload_rejects_unsupported_extensions(self):
        file_data = io.BytesIO(b"malicious script content")
        response = self.client.post(
            "/api/upload",
            files={"file": ("exploit.exe", file_data, "application/octet-stream")},
        )
        self.assertEqual(response.status_code, 400)
        self.assertIn("Unsupported file type", response.json()["detail"])

    def test_upload_rejects_oversized_files(self):
        # Create 16 MB payload
        oversized_data = io.BytesIO(b"0" * (16 * 1024 * 1024))
        response = self.client.post(
            "/api/upload",
            files={"file": ("large_jobs.csv", oversized_data, "text/csv")},
        )
        self.assertEqual(response.status_code, 413)
        self.assertIn("exceeds maximum allowed limit", response.json()["detail"])

    # -----------------------------------------------------------------------
    # 4. Model Bounds & Sanitization
    # -----------------------------------------------------------------------

    def test_job_model_sanitizes_newlines_and_bounds_length(self):
        job = Job(
            company="  Acme Corp\r\n\t  ",
            title="Senior Engineer\0\n",
            url="  https://jobs.lever.co/acme/123\n  ",
            fit_score=150,  # exceeds 100
        )
        self.assertEqual(job.company, "Acme Corp")
        self.assertEqual(job.title, "Senior Engineer")
        self.assertEqual(job.url, "https://jobs.lever.co/acme/123")
        self.assertEqual(job.fit_score, 100)


if __name__ == "__main__":
    unittest.main()
