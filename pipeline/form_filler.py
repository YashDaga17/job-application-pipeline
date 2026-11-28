"""Intelligent form filling for job application pages.

Loads answers from job_answer_bank.md and profile_details.md,
matches form fields to known answers, and uses AI for unknown questions.

Security: PII (email, phone) is masked in text sent to AI providers.
Full values are only used for deterministic field matching.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from pipeline.ai_clients import ModelRouter
from pipeline.models import ProfileDetails
from pipeline.run_logger import rlog

logger = logging.getLogger(__name__)


def _mask_email(email: str) -> str:
    """Mask an email for AI context: 'user@example.com' -> 'u***@example.com'."""
    if not email or "@" not in email:
        return email
    local, domain = email.rsplit("@", 1)
    if len(local) <= 1:
        return f"*@{domain}"
    return f"{local[0]}***@{domain}"


def _mask_phone(phone: str) -> str:
    """Mask a phone number for AI context: '9535417493' -> '***7493'."""
    digits = re.sub(r"\D", "", phone or "")
    if len(digits) <= 4:
        return phone
    return "***" + digits[-4:]

REVIEW_SENTINEL = "__SENSITIVE__"


# Common form field patterns -> profile field mapping.
FIELD_PATTERNS: dict[str, list[str]] = {
    "first_name": [r"\bfirst\s*name\b", r"\bgiven\s*name\b"],
    "last_name": [r"\blast\s*name\b", r"\bfamily\s*name\b", r"\bsurname\b"],
    "full_name": [
        r"\bfull\s*name\b",
        r"\byour\s*name\b",
        r"\bapplicant\s*name\b",
        r"\bcandidate\s*name\b",
        r"\blegal\s*name\b",
        r"\bfirst\s*name\b.*\blast\s*name\b",
        r"\bname\b",
    ],
    "email": [
        r"^(?:your\s*)?e-?mail(?:\s*address)?(?:\s*\*)?$",
        r"\be-?mail\s*address\b",
        r"\bprimary\s*e-?mail\b",
        r"\bverify\s*(?:your\s*)?e-?mail\b",
        r"\bconfirm\s*(?:your\s*)?e-?mail\b",
        r"\benter\s*(?:your\s*)?e-?mail\b",
        r"\be-?mail\s*id\b",
        r"\bcontact\s*e-?mail\b",
        r"(?<!an\s)(?<!via\s)(?<!by\s)(?<!receive\s)\be-?mail\b(?!.*(?:codesignal|assessment|challenge))",
    ],
    "phone": [
        r"\bphone\b", r"\bmobile\b", r"\bcontact\s*number\b", r"\bcell\b",
        r"\btelephone\b",
    ],
    "linkedin": [
        r"\blinkedin\b", r"\blinked\s*in\b",
        r"\bprofessional\s*profile\b", r"\bprofile\s*url\b",
        r"\bprofessional\s*url\b", r"\bsocial\s*profile\b",
    ],
    "github": [r"\bgithub\b", r"\bgit\s*hub\b"],
    "portfolio": [r"\bportfolio\b", r"\bpersonal\s*website\b", r"\bwebsite\s*url\b", r"\bwebsite\b"],
    "country": [r"\bcountry(?:\s*/\s*region)?\b", r"\bcountry\s*of\s*residence\b"],
    "city": [
        r"\bcity\b",
        r"\blocation\s*\(\s*city\s*\)",
        r"\bcurrent\s*city\b",
        r"\bresidential\s*city\b",
    ],
    "state": [
        r"\b(?:current\s*)?(?:state|province|region)(?:\s*/\s*territory)?\b",
        r"\bcurrent\s*state\b",
    ],
    "postal_code": [r"\bpin\s*code\b", r"\bpostal\s*code\b", r"\bzip\s*code\b", r"\bzip\b"],
    "address": [r"\bstreet\s*address\b", r"\baddress\b"],
    "location": [
        r"\blocation\b",
        r"\bcurrent\s*location\b",
        r"\bwhere\s*are\s*you\s*located\b",
        r"\bcurrent\s*residence\b",
    ],
    "position_applying_for": [
        r"\bposition\s*applying\s*for\b",
        r"\brole\s*applying\s*for\b",
        r"\bjob\s*appl(?:ied|ying)\s*for\b",
    ],
    "current_company": [r"\bcurrent\s*company\b", r"\bcurrent\s*employer\b"],
    "current_role": [r"\bcurrent\s*role\b", r"\bcurrent\s*title\b", r"\bcurrent\s*job\s*title\b"],
    "education": [
        r"\beducation\b",
        r"\bhighest\s*(?:educational\s*)?qualification\b",
        r"\beducational\s*background\b",
        r"\bhighest\s*level\s*of\s*education\b",
        r"\bqualification\b",
    ],
    "university": [
        r"\buniversity\b", r"\bcollege\b", r"\bschool\b", r"\binstitute\b",
        r"\beducational\s*institution\b", r"\balma\s*mater\b",
    ],
    "graduation_date": [r"\bgraduation\s*date\b", r"\bgraduated\b", r"\bpassing\s*year\b"],
    "experience": [
        r"\byears?\s*of\s*experience\b", r"\btotal\s*experience\b",
        r"\bwork\s*experience\b", r"\bprofessional\s*experience\b",
        r"\boverall\s*experience\b",
    ],
    "monthly_expected_ctc": [
        r"\bmonthly\s*(?:expected\s*)?(?:ctc|salary|compensation|pay|expectation)\b",
        r"\bexpected\s*monthly\s*(?:ctc|salary|compensation|pay|expectation)\b",
        r"\bexpected\s*(?:ctc|salary|compensation|pay|expectation)\s*per\s*month\b",
    ],
    "monthly_current_ctc": [
        r"\bmonthly\s*(?:current\s*)?(?:ctc|salary|compensation|pay)\b",
        r"\bcurrent\s*monthly\s*(?:ctc|salary|compensation|pay)\b",
        r"\bcurrent\s*(?:ctc|salary|compensation|pay)\s*per\s*month\b",
    ],
    "current_ctc": [
        r"\bcurrent\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay)\b",
        r"\blast\s*drawn\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay)\b",
        r"\bdrawn\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay)\b",
        r"\bprevious\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay)\b",
        r"\blast\s*(?:ctc|salary|compensation|package|pay)\b",
        r"\bpresent\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay)\b",
    ],
    "expected_salary_usd": [
        r"\b(?:expected|desired|target)\s*(?:annual\s*)?(?:salary|compensation|ctc|pay)?\s*(?:in\s*)?(?:usd|\$|dollars?)\b",
        r"\b(?:salary|compensation|pay|ctc)\s*(?:in\s*)?(?:usd|\$|dollars?)\b",
        r"\b(?:usd|\$)\s*(?:salary|compensation|pay|ctc|expectation)s?\b",
        r"\bannual\s*salary\s*in\s*usd\b",
        r"\bexpected\s*(?:annual\s*)?salary\s*in\s*usd\b",
    ],
    "expected_ctc": [
        r"\bexpected\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay|expectation)s?\b",
        r"\bdesired\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay|expectation)s?\b",
        r"\btarget\s*(?:annual\s*)?(?:ctc|salary|compensation|package|pay|expectation)s?\b",
        r"\bannual\s*compensation\s*expectations?\b",
        r"\bannual\s*salary\s*expectations?\b",
        r"\bannual\s*ctc\s*expectations?\b",
        r"\bcompensation\s*expectations?\b",
        r"\bsalary\s*expectations?\b",
    ],
    "nationality": [r"\bnationality\b", r"\bcitizenship\b"],
    "india_visa": [
        r"\bindia\b.*\bwork\s*(?:visa|permit)\b",
        r"\bwork\s*(?:visa|permit)\b.*\bindia\b",
        r"\bdo\s*you\s*need\b.*\bvisa\b.*\bindia\b",
        r"\brequire\b.*\bindian?\s*work\s*(?:visa|permit)\b",
    ],
    "us_work_auth": [
        r"(?:legally\s*)?authorized\s*to\s*work\s*in\s*(?:the\s*)?(?:u\.?s\.?a?\.?|united\s*states)",
        r"\bus\s*work\s*auth",
        r"\bu\.?s\.?\s*work\s*authorization\b",
    ],
    "us_sponsorship": [
        r"\b(?:u\.?s\.?a?\.?|united\s*states)\b.*\b(?:sponsor|sponsorship|employment\s*visa)\b",
        r"\b(?:sponsor|sponsorship|employment\s*visa)\b.*\b(?:u\.?s\.?a?\.?|united\s*states)\b",
        r"\bh-?1b\b",
    ],
    "canada_work_auth": [
        r"(?:legally\s*)?authorized\s*to\s*work\s*in\s*canada",
        r"\bcanada\s*work\s*(?:auth|authorization|permit)\b",
    ],
    "canada_sponsorship": [
        r"\bcanada\b.*\b(?:sponsor|sponsorship|employment\s*visa)\b",
        r"\b(?:sponsor|sponsorship|employment\s*visa)\b.*\bcanada\b",
    ],
    "us_travel_visa": [
        r"\bdo\s*you\s*require\s*a\s*visa\s*to\s*travel\s*to\s*(?:the\s*)?(?:us|usa|united\s*states)\b",
        r"\bvisa\s*to\s*travel\s*to\s*(?:the\s*)?(?:us|usa|united\s*states)\b",
        r"\btravel\s*to\s*the\s*us\b.*\bvisa\b",
    ],
    "gender": [
        r"\bgender\b", r"\bsex\b",
    ],
    "pronouns": [
        r"\bpronouns?\b", r"\bpreferred\s*pronouns?\b",
    ],
    "age_range": [
        r"\bage\b", r"\bage\s*range\b", r"\bage\s*group\b",
    ],
    "target_compensation": [
        r"\bcompensation\s*range\b",
        r"\btargeting\s*compensation\b",
        r"\bsalary\s*expectation\b",
        r"\bdesired\s*(?:compensation|pay|salary)\b",
        r"\bsalary\s*requirement\b",
        r"\bpay\s*expectation\b",
    ],
    "race_ethnicity": [
        r"\brace\b", r"\bethnicity\b", r"\brace\s*/?\s*ethnicity\b",
    ],
    "veteran_status": [
        r"\bveteran\b", r"\bveteran\s*status\b", r"\bprotected\s*veteran\b",
    ],
    "disability_status": [
        r"\bdisability\b", r"\bdisability\s*status\b", r"\bhandicap\b",
    ],
    "relocation": [
        r"\brelocat(?:e|ion|ing)\b",
        r"\bwilling\s*to\s*relocate\b",
        r"\bopen\s*to\s*relocat\w*\b",
        r"\bcomfortable\s*relocating\b",
    ],
    "graduation_year": [
        r"\bgraduation\s*year\b",
        r"\byear\s*of\s*graduation\b",
        r"\byear\s*of\s*passing\b",
        r"\bpassing\s*year\b",
        r"\bgraduated\s*in\b",
    ],
    "degree": [
        r"\bdegree\b",
        r"\bhighest\s*degree\b",
        r"\bmajor\b",
        r"\bdiscipline\b",
        r"\bfield\s*of\s*study\b",
        r"\bdegree\s*type\b",
        r"\beducation\s*level\b",
    ],
    "skills": [
        r"^skills(?:\s*\*)?$",
        r"\bprimary\s*skills\b",
        r"\bkey\s*skills\b",
        r"\btechnical\s*skills\b",
        r"\bcore\s*skills\b",
        r"^technologies(?:\s*\*)?$",
        r"\bprimary\s*technologies\b",
        r"\bkey\s*technologies\b",
        r"\blist\s*technologies\b",
    ],
    "immediate_joining": [
        r"\bhow\s*soon\s*can\s*you\s*join\b",
        r"\bjoining\s*time\b",
        r"\bearliest\s*start\s*date\b",
        r"\bstart\s*date\b",
        r"\bavailable\s*to\s*start\b",
    ],
    "remote_preference": [
        r"\bwork\s*mode\s*preference\b",
        r"\bpreferred\s*work\s*mode\b",
        r"\bopen\s*to\s*remote\b",
        r"\bwork\s*from\s*home\b",
    ],
    "contractor": [
        r"\bcontractor\b",
        r"\bwork\s*as\s*(?:a\s*)?contractor\b",
        r"\bindependent\s*contractor\b",
        r"\bcontract\s*(?:basis|work|role)\b",
    ],
    "languages": [
        r"\blanguages?\s*(?:do\s*you\s*)?speak\b",
        r"\bspoken\s*languages?\b",
        r"\blanguage\s*proficiency\b",
        r"\blanguages?\s*fluent\b",
        r"\bwhat\s*languages\b",
    ],
    "us_latam_based": [
        r"\bbased\s*in\s*(?:the\s*)?(?:u\.?s\.?|united\s*states|canada|latam)\b",
        r"\bcurrently\s*based\s*in\s*(?:the\s*)?(?:u\.?s\.?|canada|latam)\b",
        r"\blive\s*in\s*(?:the\s*)?(?:u\.?s\.?|canada|latam)\b",
        r"\bcurrently\s*authorized\s*to\s*work\s*in\s*one\s*of\s*these\s*locations\b",
    ],
    "react_typescript_prod": [
        r"\bbuilt\s*(?:and\s*deployed\s*)?production.*(?:react|typescript|javascript)\b",
        r"\bproduction.*(?:level\s*)?applications?.*(?:react|typescript|javascript)\b",
        r"\bexperience\s*with\s*react\b",
        r"\breact.*typescript.*production\b",
    ],
    "frontend_exp_us_latam": [
        r"\bprofessional\s*frontend\s*(?:engineering\s*)?experience\b",
        r"\bfrontend.*experience\s*in\s*(?:the\s*)?(?:u\.?s\.?|canada|latam)\b",
        r"\byears?\s*of\s*(?:professional\s*)?frontend\b",
    ],
    "take_home_assessment": [
        r"\btake-?home\s*assessment\b",
        r"\bcodesignal\b",
        r"\bcoding\s*challenge\b",
        r"\btechnical\s*assessment\b",
        r"\bcomplete\s*(?:a\s*)?(?:frontend\s*)?assessment\b",
        r"\bcomfortable\s*(?:completing|taking).*assessment\b",
        r"\bchallenge\s*details\b",
    ],
    "notice_period": [
        r"^(?:current\s*)?notice\s*period(?:\s*\(.*?\))?(?:\s*\*)?$",
        r"\bnotice\s*period\s*(?:in\s*)?(?:days|months|weeks)?\b",
        r"\bhow\s*much\s*notice\b",
        r"\bnotice\s*required\b",
        r"\bavailability\s*(?:to\s*join)?\b",
    ],
    "currently_employed": [
        r"\bcurrently\s*(?:employed|working)\b",
        r"\bare\s*you\s*currently\s*(?:employed|working)\b",
    ],
    "work_location_ack": [
        r"\bwilling\s*to\s*work\s*in\b",
        r"\bcomfortable\s*working\s*(?:in|from)\b",
        r"\bcomfortable\s*with\s*(?:the\s*)?job\s*location\b",
    ],
    "ai_tools_daily": [
        r"\buse\s*of\s*ai\s*tools\b",
        r"\bai\s*tools\s*in\s*(?:your\s*)?daily\s*coding\b",
        r"\btools\s*or\s*models\s*do\s*you\s*use\b",
    ],
}

# Fields that need boolean-like answers.
BOOLEAN_FIELDS = {
    "us_work_auth",
    "us_sponsorship",
    "canada_work_auth",
    "canada_sponsorship",
    "us_travel_visa",
    "general_work_auth",
    "general_sponsorship",
    "india_visa",
    "salary_budget_ack",
    "relocation",
    "contractor",
    "us_latam_based",
    "react_typescript_prod",
    "frontend_exp_us_latam",
    "take_home_assessment",
    "currently_employed",
    "work_location_ack",
}

# Fields that MUST NEVER be auto-filled by automation to protect candidate privacy and security.
SENSITIVE_PATTERNS = [
    # Demographic / protected classes & legal records
    r"sexual\s*orientation", r"marital\s*status", r"religion",
    r"criminal", r"felony", r"arrest", r"conviction",
    r"government\s*clearance", r"security\s*clearance",

    # Financial data & anti-phishing protection
    r"\bcredit\s*card\b", r"\bdebit\s*card\b", r"\bcard\s*number\b", r"\bcvv\b", r"\bcvc\b",
    r"\bbank\s*account\b", r"\brouting\s*number\b", r"\baccount\s*number\b",
    r"\bwire\s*transfer\b", r"\bcrypto\b", r"\bwallet\s*address\b",

    # Sensitive national identity identifiers
    r"\bsocial\s*security\b", r"\bssn\b",
    r"\baadhaar\b", r"\baadhar\b", r"\bpan\s*card\b", r"\bpan\s*number\b",
    r"\bpassport\s*number\b", r"\bdriver'?s\s*licen[sc]e\s*number\b",
    r"\bnational\s*id\b", r"\btax\s*id\b",

    # Sensitive personal security items
    r"mother'?s\s*maiden\s*name", r"secret\s*question",
]

LEGAL_REVIEW_PATTERNS = [
    r"\bwork\s*authorization\b",
    r"\blegally\s*authorized\b",
    r"\bwork\s*(?:visa|permit)\b",
    r"\bvisa\b",
    r"\bsponsor(?:ship)?\b",
    r"\bright\s*to\s*work\b",
]

LONG_ANSWER_PATTERNS = [
    r"\bwhy\b",
    r"\bdescribe\b",
    r"\btell\s+us\b",
    r"\bwhat\s+makes\s+you\b",
    r"\bwhat\s+interests\s+you\b",
    r"\bcover\s+letter\b",
    r"\bsummary\b",
    r"\bachievement\b",
    r"\bproject\b",
    r"\bchallenge\b",
    r"\bexperience\s+with\b",
    r"\bin\s+\d+[-–]\d+\s+sentences\b",
    r"\bin\s+a\s+few\s+sentences\b",
    r"\bexact\s+role\b",
    r"\bexplain\b",
    r"\bshare\s+an\s+example\b",
]

# Pre-compile regexes for high performance during form processing
_COMPILED_FIELD_PATTERNS: dict[str, list[re.Pattern]] = {
    key: [re.compile(pat, re.IGNORECASE) for pat in pats]
    for key, pats in FIELD_PATTERNS.items()
}
_COMPILED_SENSITIVE_PATTERNS: list[re.Pattern] = [
    re.compile(pat, re.IGNORECASE) for pat in SENSITIVE_PATTERNS
]
_COMPILED_LEGAL_PATTERNS: list[re.Pattern] = [
    re.compile(pat, re.IGNORECASE) for pat in LEGAL_REVIEW_PATTERNS
]
_COMPILED_LONG_ANSWER_PATTERNS: list[re.Pattern] = [
    re.compile(pat, re.IGNORECASE) for pat in LONG_ANSWER_PATTERNS
]


class FormFiller:
    """Fills job application forms using profile data and AI."""

    def __init__(
        self,
        profile: ProfileDetails,
        answer_bank_path: Path | None = None,
        router: ModelRouter | None = None,
    ) -> None:
        self.profile = profile
        self.router = router
        self._answer_bank = ""
        self._profile_summary = ""

        if answer_bank_path and answer_bank_path.is_file():
            self._answer_bank = answer_bank_path.read_text(errors="ignore")

        self._build_profile_summary()

    def _build_profile_summary(self) -> None:
        """Build a compact profile summary for AI prompts.

        PII (email, phone) is masked so external AI providers never
        receive raw contact information. The full values are still
        available through _get_profile_answer() for deterministic
        form filling.
        """
        p = self.profile
        self._profile_summary = f"""Name: {p.full_name}
Email: {_mask_email(p.email)} | Phone: {_mask_phone(p.phone)}
Location: {p.location}
Current: {p.current_role} at {p.current_company}
Experience: {p.total_experience} | Notice: {p.notice_period}
Education: {p.education}
Skills: {', '.join(p.primary_skills[:10])}
LinkedIn: {p.linkedin} | GitHub: {p.github}
Portfolio: {p.portfolio}
Nationality: {p.nationality}
US Work Auth: {p.us_work_auth} | US Sponsorship: {p.us_sponsorship}"""

    def match_field(self, label: str, *, include_empty: bool = False) -> tuple[str | None, str]:
        """Match a form field label to a known answer.

        Args:
            label: The form field label text.
            include_empty: Return matched field keys even if the answer is job-specific.

        Returns:
            Tuple of (field_key, answer). field_key is None if no match.
        """
        label_lower = _clean_label(label)
        is_long_narrative = _looks_like_long_answer_prompt(label)

        # Demographic and background-check fields should not receive inferred answers.
        for pattern in _COMPILED_SENSITIVE_PATTERNS:
            if pattern.search(label_lower):
                logger.debug("[MATCH] '%s' → SENSITIVE (demographic/legal pattern matched)", label[:60])
                return None, REVIEW_SENTINEL

        # For long narrative/open-ended questions, DO NOT match simple single-word/boolean profile fields.
        # Instead, allow AI drafting from profile details and answer bank.
        for field_key, patterns in _COMPILED_FIELD_PATTERNS.items():
            if is_long_narrative and (
                field_key in BOOLEAN_FIELDS
                or field_key in (
                    "experience", "current_role", "current_company", "age_range", "gender", "pronouns",
                    "email", "phone", "first_name", "last_name", "full_name", "country", "city", "state", "skills",
                    "education", "degree", "university", "target_compensation", "expected_ctc", "current_ctc",
                    "monthly_current_ctc", "monthly_expected_ctc", "expected_salary_usd", "graduation_year",
                    "graduation_date", "postal_code", "address", "location", "nationality", "languages",
                )
            ):
                continue

            for pattern in patterns:
                if pattern.search(label_lower):
                    answer = self._get_profile_answer(field_key)

                    # Smart annual INR digit formatting when label explicitly requests (in INR) or annual compensation
                    if field_key == "current_ctc" and ("(in inr)" in label_lower or "in inr" in label_lower or "in rs" in label_lower or "annual compensation" in label_lower):
                        answer = "400000"
                    elif field_key in ("expected_ctc", "target_compensation") and any(k in label_lower for k in ("usd", "$", "dollar", "in usd", "(usd)", "in dollars")):
                        field_key = "expected_salary_usd"
                        answer = getattr(self.profile, "expected_salary_usd", "50000")
                    elif field_key == "expected_ctc" and ("(in inr)" in label_lower or "in inr" in label_lower or "in rs" in label_lower or "annual compensation" in label_lower):
                        answer = "700000"

                    if answer or include_empty:
                        logger.debug(
                            "[MATCH] '%s' → key: %s → %s",
                            label[:60], field_key,
                            f'"{answer[:40]}"' if answer else "(empty — job-specific)",
                        )
                        return field_key, answer

        # Legal/work-authorization questions are only safe when matched above to a
        # known country-specific rule.
        for pattern in _COMPILED_LEGAL_PATTERNS:
            if pattern.search(label_lower):
                logger.debug("[MATCH] '%s' → SENSITIVE (legal/work-auth pattern)", label[:60])
                return None, REVIEW_SENTINEL

        logger.debug("[MATCH] '%s' → no profile match", label[:60])
        return None, ""

    def _get_profile_answer(self, field_key: str) -> str:
        """Get the answer for a known field key from the profile."""
        p = self.profile
        location = self._location_parts()
        answers = {
            "full_name": p.full_name,
            "first_name": p.full_name.split()[0] if p.full_name else "",
            "last_name": p.full_name.split()[-1] if p.full_name else "",
            "email": p.email,
            "phone": p.phone,
            "linkedin": p.linkedin,
            "github": p.github,
            "portfolio": p.portfolio,
            "country": location["country"],
            "city": location["city"],
            "state": location["state"],
            "postal_code": location["postal_code"],
            "address": p.location,
            "location": "Bengaluru, India",
            "current_company": p.current_company,
            "current_role": p.current_role,
            "education": "B.Tech Computer Science and Engineering",
            "university": "Vellore Institute of Technology",
            "graduation_date": "May 2024",
            "experience": p.total_experience,
            "notice_period": p.notice_period,
            "current_ctc": p.current_ctc,
            "expected_ctc": p.expected_ctc,
            "expected_salary_usd": getattr(p, "expected_salary_usd", "50000"),
            "monthly_current_ctc": p.monthly_current_ctc,
            "monthly_expected_ctc": p.monthly_expected_ctc,
            "nationality": p.nationality,
            "us_work_auth": p.us_work_auth,
            "us_sponsorship": p.us_sponsorship,
            "canada_work_auth": p.us_work_auth,
            "canada_sponsorship": p.us_sponsorship,
            "us_travel_visa": "Yes",
            "general_work_auth": p.us_work_auth,
            "general_sponsorship": p.us_sponsorship,
            "india_visa": p.india_visa_required,
            "pronouns": p.pronouns,
            "age_range": p.age_range,
            "target_compensation": p.expected_ctc,
            "gender": p.gender,
            "race_ethnicity": p.race_ethnicity,
            "veteran_status": p.veteran_status,
            "disability_status": p.disability_status,
            "salary_budget_ack": "Yes",
            "relocation": "Yes",
            "graduation_year": "2024",
            "degree": "B.Tech Computer Science and Engineering",
            "skills": ", ".join(p.primary_skills[:10]),
            "immediate_joining": "Immediate",
            "remote_preference": "Remote",
            "contractor": "Yes",
            "languages": "English",
            "us_latam_based": "No",
            "react_typescript_prod": "Yes",
            "frontend_exp_us_latam": "Yes",
            "take_home_assessment": "Yes",
            "currently_employed": "Yes",
            "work_location_ack": "Yes",
            "ai_tools_daily": "Yes, I regularly use AI tools in my daily workflow including GitHub Copilot, Claude, and Google Gemini for code drafting, refactoring, and test generation.",
        }
        return answers.get(field_key, "")

    def _location_parts(self) -> dict[str, str]:
        """Derive city/state/postal/country from the saved location string."""
        raw = self.profile.location.strip()
        parts = [p.strip() for p in raw.split(",") if p.strip()]

        postal_match = re.search(r"\b(\d{5,6})\b", raw)
        postal_code = postal_match.group(1) if postal_match else ""

        state = ""
        if parts:
            state = re.sub(r"\b\d{5,6}\b", "", parts[-1]).strip()

        city = ""
        if len(parts) >= 2:
            city = parts[-2]
        elif parts:
            city = parts[0]

        return {
            "city": city or "Bengaluru",
            "state": state or "Karnataka",
            "postal_code": postal_code,
            "country": "India",
        }

    def generate_answer(self, question: str) -> str | None:
        """Use AI to generate an answer for an unknown question.

        Args:
            question: The form question text.

        Returns:
            Generated answer, or None if AI is unavailable.
        """
        field_key, exact_answer = self.match_field(question)
        if exact_answer == REVIEW_SENTINEL:
            return None
        if field_key and exact_answer:
            return exact_answer

        if not _looks_like_long_answer_prompt(question):
            logger.info("Skipping AI answer for short or ambiguous field: %s", question[:80])
            return None

        if not self.router or not self.router.has_ai:
            logger.warning("No AI available to generate answer for: %s", question[:80])
            return None

        try:
            rlog.ai_generating(question)
            answer = self.router.generate_answer(
                question=question,
                profile_summary=self._profile_summary,
                answer_bank=self._answer_bank[:3000],
            )
            rlog.ai_generated(question, len(answer) if answer else 0)
            return answer
        except Exception:
            logger.exception("Failed to generate answer for: %.80s", question)
            return None

    def should_flag_for_review(self, label: str) -> bool:
        """Check if a field should be flagged for user review.

        Args:
            label: Form field label.

        Returns:
            True if the field is sensitive or unknown.
        """
        label_lower = label.lower()

        # Sensitive fields always need review
        for pattern in SENSITIVE_PATTERNS:
            if re.search(pattern, label_lower, re.IGNORECASE):
                return True

        field_key, answer = self.match_field(label)
        if answer == REVIEW_SENTINEL:
            return True
        if field_key:
            return False

        # Check answer bank for explicit "needs user input" markers
        if self._answer_bank:
            for line in self._answer_bank.splitlines():
                if "needs user" in line.lower() or "user input" in line.lower():
                    # Check if the field is mentioned
                    if any(word in label_lower for word in line.lower().split()):
                        return True

        return False

    def get_cover_letter(
        self,
        company: str,
        role: str,
        job_description: str = "",
        template_path: Path | None = None,
    ) -> str:
        """Generate a tailored cover letter.

        Args:
            company: Target company.
            role: Job title.
            job_description: Job description text.
            template_path: Path to cover letter template.

        Returns:
            Generated cover letter text.
        """
        template = ""
        if template_path and template_path.is_file():
            template = template_path.read_text(errors="ignore")

        if self.router and self.router.has_ai:
            try:
                return self.router.generate_cover_letter(
                    company=company,
                    role=role,
                    job_description=job_description,
                    profile_summary=self._profile_summary,
                    template=template,
                )
            except Exception:
                logger.exception("Cover letter generation failed")

        # Fallback: return template with basic substitution
        if template:
            return template.replace("Hiring Team", f"the {company} Team")
        return f"Dear {company} Hiring Team,\n\n{self._profile_summary}\n\nBest regards,\n{self.profile.full_name}"


def _clean_label(label: str) -> str:
    """Normalize noisy form label text before regex matching."""
    text = re.sub(r"\s+", " ", label or "").strip().lower()
    text = re.sub(r"\s+\*", " *", text)
    return text


def _looks_like_long_answer_prompt(question: str) -> bool:
    """Return True when AI drafting is appropriate for a custom narrative answer."""
    text = _clean_label(question)
    # Yes/No, confirmation, and simple boolean inquiries are not long narrative prompts
    if re.search(r"^(?:are|do|will|have|is|can|would|should|did|was|were)\s+you\b", text):
        if not any(k in text for k in ("describe", "explain", "in 2-3 sentences", "in a few sentences", "tell us", "share an example")):
            return False
    return any(pattern.search(text) for pattern in _COMPILED_LONG_ANSWER_PATTERNS)
