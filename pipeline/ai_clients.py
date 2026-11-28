"""AI client manager with unified interface for Gemini, OpenAI, and model routing.

Implements the model routing strategy from model_routing_config.md:
- Deterministic: dedupe, filtering, already-applied checks
- Cheap model (Gemini Flash): bulk fit scoring, short form answers
- Strong model (GPT-4o / Gemini Pro): cover letters, long custom answers

Safety features:
- Fallback routing: OpenAI failures fall back to Gemini and vice-versa
- Per-run AI call cap to prevent runaway API costs
- PII-redacted prompt logging
"""

from __future__ import annotations

import json
import logging
from enum import Enum

from pipeline.config import AIConfig

logger = logging.getLogger(__name__)

# Default maximum AI calls per pipeline run (overridable via AI_CALL_LIMIT env)
_DEFAULT_CALL_LIMIT = 200


class TaskType(str, Enum):
    """Types of work the pipeline routes to different models."""

    FIT_SCORING = "fit_scoring"
    SHORT_ANSWER = "short_answer"
    LONG_ANSWER = "long_answer"
    COVER_LETTER = "cover_letter"
    RESUME_REWRITE = "resume_rewrite"
    JOB_ANALYSIS = "job_analysis"
    FORM_FIELD_MATCH = "form_field_match"


# Map task types to model tiers
_CHEAP_TASKS = {TaskType.FIT_SCORING, TaskType.SHORT_ANSWER, TaskType.FORM_FIELD_MATCH, TaskType.JOB_ANALYSIS}
_STRONG_TASKS = {TaskType.LONG_ANSWER, TaskType.COVER_LETTER, TaskType.RESUME_REWRITE}


class GeminiClient:
    """Wrapper around Google GenAI SDK for Gemini models."""

    def __init__(self, api_key: str, default_model: str = "gemini-3.5-flash-lite") -> None:
        from google import genai

        self._client = genai.Client(api_key=api_key)
        self._default_model = self._normalize_model_name(default_model)
        logger.info("Gemini client initialized with model: %s", self._default_model)

    def _normalize_model_name(self, model_name: str) -> str:
        if model_name in {"gemini-3.5-flash-lite", "gemini-3.5-flash"}:
            return model_name
        return "gemini-3.5-flash-lite"

    def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        system_prompt: str | None = None,
        **kwargs,
    ) -> str:
        """Generate text from a prompt.

        Args:
            prompt: The input prompt.
            model: Override model name. Uses default if not specified.
            temperature: Sampling temperature (0.0-2.0).
            max_tokens: Maximum output tokens.
            system_prompt: Optional system instruction.

        Returns:
            Generated text response.
        """
        model_name = self._normalize_model_name(model or self._default_model)
        config_dict = {
            "temperature": temperature,
            "max_output_tokens": max_tokens,
        }
        if system_prompt:
            config_dict["system_instruction"] = system_prompt

        try:
            response = self._client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=config_dict,
            )
            return response.text or ""
        except Exception as exc:
            err_str = str(exc)
            if ("RESOURCE_EXHAUSTED" in err_str or "429" in err_str) and model_name != "gemini-3.5-flash-lite":
                try:
                    logger.info("Retrying with gemini-3.5-flash-lite...")
                    response = self._client.models.generate_content(
                        model="gemini-3.5-flash-lite",
                        contents=prompt,
                        config=config_dict,
                    )
                    return response.text or ""
                except Exception:
                    pass
            if "RESOURCE_EXHAUSTED" in err_str or "429" in err_str:
                logger.warning("Gemini API rate limit (429) reached for model %s — trying fallback", model_name)
            else:
                logger.warning("Gemini generation error for model %s: %.120s", model_name, err_str)
            raise

    def score_job(self, job_title: str, job_description: str, profile_summary: str) -> dict:
        """Score a job for fit using structured output.

        Returns:
            Dict with 'score' (0-100) and 'reason' string.
        """
        prompt = f"""You are a job fit evaluator. Score this job 0-100 for the candidate below.

JOB:
Title: {job_title}
Description: {job_description}

CANDIDATE:
{profile_summary}

Return ONLY a JSON object with two fields:
- "score": integer 0-100
- "reason": one-sentence explanation

Score higher for:
- Frontend/full-stack/AI/founding engineer roles
- TypeScript, React, Next.js, Python, FastAPI, Firebase, LangChain, Gemini
- India-based or remote-from-India positions
- 0-3 years experience required

Score lower for:
- 5+ years hard requirement
- US/Canada-only without sponsorship
- Unrelated tech stacks (SAP, Salesforce, AUTOSAR, embedded)
- Staff/principal/director level

JSON response:"""

        raw = self.generate(prompt, temperature=0.1, max_tokens=200)
        try:
            # Handle markdown-wrapped JSON
            text = raw.strip()
            if text.startswith("```"):
                text = text.split("\n", 1)[1] if "\n" in text else text
                text = text.rsplit("```", 1)[0]
            return json.loads(text)
        except (json.JSONDecodeError, IndexError):
            logger.warning("Failed to parse Gemini score response: %s", raw[:200])
            return {"score": 50, "reason": "AI scoring parse error - using default"}

    def generate_answer(self, question: str, profile_summary: str, answer_bank: str) -> str:
        """Generate an authentic, first-person application answer based on profile data."""
        prompt = f"""Write a professional, authentic, first-person ("I") job application response to the question below.

STRICT WRITING DIRECTIVES:
1. PERSPECTIVE: Write strictly in FIRST-PERSON ("I", "my", "me"). NEVER use third-person names or pronouns like "Yash", "He", "His", or "the candidate".
2. TONE: Write like an experienced software engineer speaking directly to a recruiter — authentic, confident, clear, and human (avoid generic corporate fluff).
3. LENGTH & STRUCTURE:
   - For open-ended or technical questions: Write a concise 100-150 word response stating:
     * Problem / Context: What challenge or system I worked on.
     * Action / Tech Stack: What technical solutions and tools (Python, Docker, Gemini, LangChain, Langfuse, React, etc.) I built.
     * Impact / Result: What outcome or performance boost was achieved.
   - For short direct queries: Provide a clear 1-2 sentence response.
4. TRUTHFULNESS: Use ONLY facts from the profile and answer bank. Do NOT invent details.

QUESTION:
{question}

CANDIDATE PROFILE:
{profile_summary}

KNOWN ANSWERS & EXPERIENCE:
{answer_bank}

FIRST-PERSON ANSWER ("I", authentic, professional, ~100-150 words):"""

        return self.generate(
            prompt,
            temperature=0.2,
            max_tokens=400,
            system_prompt="You write authentic, first-person ('I') professional job application answers.",
        ).strip()


class OpenAIClient:
    """Wrapper around OpenAI SDK for GPT models."""

    def __init__(self, api_key: str, default_model: str = "gpt-4o") -> None:
        from openai import OpenAI

        self._client = OpenAI(api_key=api_key)
        self._default_model = default_model
        logger.info("OpenAI client initialized with model: %s", default_model)

    def generate(
        self,
        prompt: str,
        *,
        model: str | None = None,
        temperature: float = 0.3,
        max_tokens: int = 1024,
        system_prompt: str = "You are a helpful assistant for job applications.",
    ) -> str:
        """Generate text from a prompt."""
        model_name = model or self._default_model
        try:
            response = self._client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": prompt},
                ],
                temperature=temperature,
                max_tokens=max_tokens,
            )
            return response.choices[0].message.content or ""
        except Exception:
            logger.exception("OpenAI generation failed for model %s", model_name)
            raise

    def generate_cover_letter(
        self,
        company: str,
        role: str,
        job_description: str,
        profile_summary: str,
        template: str,
    ) -> str:
        """Generate a tailored cover letter."""
        prompt = f"""Rewrite this cover letter template for a specific job application.
Make it personal, specific to the company and role, and highlight matching skills.
Keep it under 250 words. Be professional but genuine.

COMPANY: {company}
ROLE: {role}
JOB DESCRIPTION: {job_description[:1500]}

CANDIDATE PROFILE:
{profile_summary}

TEMPLATE:
{template}

Personalized cover letter:"""

        return self.generate(
            prompt,
            temperature=0.5,
            max_tokens=600,
            system_prompt="You are an expert career advisor writing compelling cover letters.",
        ).strip()

    def generate_answer(self, question: str, profile_summary: str, answer_bank: str) -> str:
        """Generate a profile-backed application answer."""
        prompt = f"""Write a professional, authentic, first-person ("I") job application response to the question below.

STRICT WRITING DIRECTIVES:
1. PERSPECTIVE: Write strictly in FIRST-PERSON ("I", "my", "me"). NEVER use third-person names or pronouns like "Yash", "He", "His", or "the candidate".
2. TONE: Write like an experienced software engineer speaking directly to a recruiter — authentic, confident, clear, and human (avoid generic corporate fluff).
3. LENGTH & STRUCTURE:
   - For open-ended or technical questions: Write a concise 100-150 word response stating:
     * Problem / Context: What challenge or system I worked on.
     * Action / Tech Stack: What technical solutions and tools (Python, Docker, Gemini, LangChain, Langfuse, React, etc.) I built.
     * Impact / Result: What outcome or performance boost was achieved.
   - For short direct queries: Provide a clear 1-2 sentence response.
4. TRUTHFULNESS: Use ONLY facts from the profile and answer bank. Do NOT invent details.

QUESTION:
{question}

CANDIDATE PROFILE:
{profile_summary}

KNOWN ANSWERS & EXPERIENCE:
{answer_bank}

FIRST-PERSON ANSWER ("I", authentic, professional, ~100-150 words):"""

        return self.generate(
            prompt,
            temperature=0.2,
            max_tokens=400,
            system_prompt="You write authentic, first-person ('I') professional job application answers.",
        ).strip()


class ModelRouter:
    """Routes tasks to the appropriate AI model based on task type and availability.

    Implements the routing strategy from model_routing_config.md.
    Includes fallback logic: if the preferred provider fails, the other is tried.
    Includes a per-run call counter to prevent runaway API costs.
    """

    def __init__(self, config: AIConfig) -> None:
        self.config = config
        self._gemini: GeminiClient | None = None
        self._openai: OpenAIClient | None = None
        self._anthropic: AnthropicClient | None = None
        self._deepseek: DeepSeekClient | None = None

        self._call_count = 0
        self._call_limit = config.ai_call_limit or _DEFAULT_CALL_LIMIT
        self._answer_cache: dict[str, str] = {}
        self._choice_cache: dict[str, int] = {}

        if config.has_gemini:
            self._gemini = GeminiClient(
                api_key=config.gemini_api_key,
                default_model=config.scoring_model or "gemini-3.5-flash-lite",
            )

        if config.has_openai:
            self._openai = OpenAIClient(
                api_key=config.openai_api_key,
                default_model=config.drafting_model or "gpt-4o",
            )

        if config.has_anthropic:
            self._anthropic = AnthropicClient(
                api_key=config.anthropic_api_key,
            )

        providers = []
        if self._gemini:
            providers.append(f"Gemini ({config.scoring_model})")
        if self._openai:
            providers.append(f"OpenAI ({config.drafting_model})")
        if self._anthropic:
            providers.append("Anthropic (Claude)")
        if self._deepseek:
            providers.append("DeepSeek")

        logger.info(
            "ModelRouter initialized: providers=%s, call_limit=%d",
            providers,
            self._call_limit,
        )

    @property
    def answer_cache(self) -> dict[str, str]:
        if not hasattr(self, "_answer_cache"):
            self._answer_cache = {}
        return self._answer_cache

    @property
    def choice_cache(self) -> dict[str, int]:
        if not hasattr(self, "_choice_cache"):
            self._choice_cache = {}
        return self._choice_cache

    @property
    def has_ai(self) -> bool:
        """True if at least one AI provider is available."""
        return getattr(self, "_gemini", None) is not None or getattr(self, "_openai", None) is not None or getattr(self, "_anthropic", None) is not None or getattr(self, "_deepseek", None) is not None

    def _check_call_limit(self) -> None:
        """Enforce the per-run AI call cap."""
        count = getattr(self, "_call_count", 0)
        limit = getattr(self, "_call_limit", _DEFAULT_CALL_LIMIT)
        if count >= limit:
            raise RuntimeError(
                f"AI call limit reached ({count}/{limit}). "
                "Aborting AI calls to protect API budget. Override with AI_CALL_LIMIT env var."
            )

    def _record_call(self) -> None:
        """Increment the call counter."""
        self._call_count = getattr(self, "_call_count", 0) + 1
        logger.debug("AI call recorded (%d/%d)", self._call_count, getattr(self, "_call_limit", _DEFAULT_CALL_LIMIT))

    @property
    def call_count(self) -> int:
        return getattr(self, "_call_count", 0)

    @property
    def calls_remaining(self) -> int:
        return max(0, getattr(self, "_call_limit", _DEFAULT_CALL_LIMIT) - getattr(self, "_call_count", 0))

    def generate(self, prompt: str, task_type: TaskType, **kwargs) -> str:
        """Route a generation request to the appropriate model based on task type.

        Routing strategy:
        - CHEAP tasks (fit scoring, short answers) -> Gemini Flash (cheap, fast)
        - STRONG tasks (cover letters, long answers) -> GPT-4o / Claude (quality)
        - On failure -> Fallback to the other provider
        """
        self._check_call_limit()

        if task_type in _CHEAP_TASKS:
            # Prefer Gemini for cheap/bulk tasks
            if self._gemini:
                try:
                    result = self._gemini.generate(prompt, **kwargs)
                    self._record_call()
                    return result
                except Exception:
                    logger.warning("Gemini failed for cheap task '%s', trying OpenAI fallback", task_type)
            if self._openai:
                result = self._openai.generate(prompt, model="gpt-4o-mini", **kwargs)
                self._record_call()
                return result

        if task_type in _STRONG_TASKS:
            # Prefer OpenAI for quality-sensitive tasks
            if self._openai:
                try:
                    result = self._openai.generate(prompt, **kwargs)
                    self._record_call()
                    return result
                except Exception:
                    logger.warning("OpenAI failed for strong task '%s', trying Gemini fallback", task_type)
            if self._gemini:
                result = self._gemini.generate(prompt, **kwargs)
                self._record_call()
                return result

        # Fallback: try anything available
        if self._gemini:
            try:
                result = self._gemini.generate(prompt, **kwargs)
                self._record_call()
                return result
            except Exception:
                if self._openai:
                    logger.warning("Gemini fallback failed, trying OpenAI")
        if self._openai:
            result = self._openai.generate(prompt, **kwargs)
            self._record_call()
            return result

        raise RuntimeError(
            f"No AI provider available for task type '{task_type}'. "
            "Set GEMINI_API_KEY or OPENAI_API_KEY in .env."
        )

    def score_job(self, job_title: str, job_description: str, profile_summary: str) -> dict:
        """Score a job using the best available cheap model with fallback.

        Returns:
            Dict with 'score' and 'reason'.
        """
        self._check_call_limit()

        if self._gemini:
            try:
                result = self._gemini.score_job(job_title, job_description, profile_summary)
                self._record_call()
                return result
            except Exception:
                logger.warning("Gemini scoring failed for '%s', trying OpenAI fallback", job_title[:60])

        # Fallback to OpenAI with a cheaper model
        if self._openai:
            prompt = f"""Score this job 0-100 for the candidate. Return JSON: {{"score": N, "reason": "..."}}

Job: {job_title}
Candidate: {profile_summary[:500]}"""
            try:
                raw = self._openai.generate(prompt, model="gpt-4o-mini", temperature=0.1, max_tokens=200)
                self._record_call()
                text = raw.strip()
                if text.startswith("```"):
                    text = text.split("\n", 1)[1]
                    text = text.rsplit("```", 1)[0]
                return json.loads(text)
            except (json.JSONDecodeError, IndexError):
                return {"score": 50, "reason": "AI scoring parse error"}
            except Exception:
                logger.warning("OpenAI scoring fallback also failed for '%s'", job_title[:60])

        return {"score": 50, "reason": "No AI provider available"}

    def generate_answer(self, question: str, profile_summary: str, answer_bank: str) -> str:
        """Generate an application answer using OpenAI when available, with Gemini fallback and in-memory cache."""
        cache_key = question.strip().lower()
        if cache_key in self.answer_cache:
            logger.debug("Reusing cached answer for question: %.60s", question)
            return self.answer_cache[cache_key]

        self._check_call_limit()

        if self._openai:
            try:
                answer = self._openai.generate_answer(question, profile_summary, answer_bank)
                self._record_call()
                if answer.strip() == "NEEDS_USER_INPUT":
                    return ""
                self.answer_cache[cache_key] = answer
                return answer
            except Exception:
                logger.warning(
                    "OpenAI answer generation failed for question '%.60s', falling back to Gemini",
                    question,
                )

        if self._gemini:
            try:
                answer = self._gemini.generate_answer(question, profile_summary, answer_bank)
                self._record_call()
                self.answer_cache[cache_key] = answer
                return answer
            except Exception:
                logger.warning("Gemini answer generation also failed for question '%.60s'", question)

        return ""

    def generate_cover_letter(
        self,
        company: str,
        role: str,
        job_description: str,
        profile_summary: str,
        template: str,
    ) -> str:
        """Generate a tailored cover letter using the strong model with fallback."""
        self._check_call_limit()

        if self._openai:
            try:
                result = self._openai.generate_cover_letter(
                    company, role, job_description, profile_summary, template
                )
                self._record_call()
                return result
            except Exception:
                logger.warning("OpenAI cover letter generation failed for %s at %s, trying Gemini", role, company)

        # Fallback to Gemini
        result = self.generate(
            f"Write a 200-word cover letter for {role} at {company}.\nProfile: {profile_summary}\nTemplate: {template}",
            TaskType.COVER_LETTER,
            temperature=0.5,
        )
        return result

    def select_choice(self, question: str, options: list[str], profile_summary: str) -> int:
        """Use deterministic profile matching first, with AI fallback and in-memory caching."""
        if not options:
            return 0

        q_lower = question.lower()
        opt_lowers = [o.lower().strip() for o in options]

        # 1. Salary / Acknowledgment / Policy / Consent
        if any(term in q_lower for term in ("budget", "salary", "acknowledge", "confirm", "agree", "policy", "terms", "consent")):
            for idx, opt in enumerate(opt_lowers):
                if opt in {"yes", "agree", "i agree", "i acknowledge", "yes, i acknowledge", "yes, i agree", "i accept"}:
                    return idx

        # 2. Gender / Pronouns
        if "gender" in q_lower or "sex" in q_lower:
            for target in ("male", "man", "decline to self-identify", "i prefer not to say", "prefer not to say"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx
        if "pronoun" in q_lower:
            for target in ("he/him", "he / him", "he"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 3. Veteran Status
        if "veteran" in q_lower:
            for target in ("not a protected veteran", "not a veteran", "no", "decline to self-identify", "prefer not to say"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 4. Disability Status
        if "disability" in q_lower or "handicap" in q_lower:
            for target in ("do not have a disability", "no", "decline to self-identify", "prefer not to say"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 5. Race / Ethnicity
        if "race" in q_lower or "ethnicity" in q_lower:
            for target in ("asian", "decline to self-identify", "prefer not to say", "do not wish"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 6. Country / Location / Nationality
        if any(term in q_lower for term in ("country", "nationality", "citizenship", "residence")):
            for target in ("india", "indian", "in (india)", "ind"):
                for idx, opt in enumerate(opt_lowers):
                    if target == opt or f"({target})" in opt or f"{target} " in opt:
                        return idx
        if "city" in q_lower or "location" in q_lower:
            for target in ("bengaluru", "bangalore", "karnataka", "india", "remote"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 7. Work Authorization & Sponsorship
        if any(term in q_lower for term in ("authorized to work in india", "legally authorized to work")):
            for idx, opt in enumerate(opt_lowers):
                if opt in {"yes", "true", "authorized"}:
                    return idx
        if any(term in q_lower for term in ("visa sponsorship", "require sponsorship", "need sponsorship")):
            for idx, opt in enumerate(opt_lowers):
                if opt in {"no", "false", "not required", "do not require"}:
                    return idx

        # 8. Relocation / Work Mode
        if "relocat" in q_lower:
            for idx, opt in enumerate(opt_lowers):
                if opt in {"yes", "open to relocate", "willing to relocate", "true"}:
                    return idx
        if any(term in q_lower for term in ("work mode", "remote", "workplace")):
            for target in ("remote", "hybrid", "any", "open"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 9. Notice Period / Joining
        if any(term in q_lower for term in ("notice", "joining", "start date", "how soon")):
            for target in ("immediate", "immediately", "0", "0 days", "15 days", "1 month or less", "< 15 days"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 10. Experience
        if "experience" in q_lower or "years" in q_lower:
            for target in ("1-2 years", "1 to 2 years", "1+ years", "1 year", "0-2 years", "1-3 years", "1"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 11. English / Language Proficiency
        if any(term in q_lower for term in ("english", "language proficiency", "english proficiency", "spoken english", "level of english")):
            for target in ("fluent", "native", "advanced", "professional", "proficient", "fluent / native", "c2", "c1", "upper intermediate"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 12. Past US Company Employment
        if any(term in q_lower for term in ("worked at a us based company", "worked in a us company", "us company before", "previous us employer")):
            for idx, opt in enumerate(opt_lowers):
                if opt in {"no", "false"}:
                    return idx

        # 13. Enterprise Infrastructure / Cloud understanding
        if any(term in q_lower for term in ("enterprise infrastructure", "cloud infrastructure", "infrastructure knowledge")):
            for target in ("intermediate", "proficient", "advanced", "moderate", "good", "experienced", "working knowledge"):
                for idx, opt in enumerate(opt_lowers):
                    if target in opt:
                        return idx

        # 14. Contractor / Freelance
        if "contractor" in q_lower or "contract work" in q_lower:
            for idx, opt in enumerate(opt_lowers):
                if opt in {"yes", "true", "contractor", "agree"}:
                    return idx

        # 15. Take-Home Assessment / CodeSignal
        if any(term in q_lower for term in ("take-home", "take home", "assessment", "codesignal", "coding challenge")):
            for idx, opt in enumerate(opt_lowers):
                if opt in {"yes", "agree", "comfortable", "true"}:
                    return idx

        # Check in-memory cache
        cache_key = f"{q_lower}:::{'|||'.join(opt_lowers)}"
        if cache_key in self.choice_cache:
            return self.choice_cache[cache_key]

        # AI choice selection fallback
        self._check_call_limit()
        prompt = f"""You are a job application assistant. Select the best option for this candidate.

CANDIDATE PROFILE:
{profile_summary}

QUESTION:
{question}

OPTIONS (choose exactly one, return index only):
"""
        for idx, opt in enumerate(options):
            prompt += f"{idx}: {opt}\n"

        prompt += "\nSelected option index (integer only, return 0 if unsure):"

        try:
            result = self.generate(prompt, TaskType.FORM_FIELD_MATCH, temperature=0.0, max_tokens=100)
            self._record_call()
            match = re.search(r"\b(\d+)\b", result)
            if match:
                idx = int(match.group(1))
                if 0 <= idx < len(options):
                    self.choice_cache[cache_key] = idx
                    return idx
        except Exception:
            logger.warning("Failed to select choice via AI for question '%.60s'", question)

        # Smart Contextual Fallback
        # If options are Yes/No:
        has_yes = any(o in {"yes", "agree", "true"} for o in opt_lowers)
        has_no = any(o in {"no", "disagree", "false"} for o in opt_lowers)
        if has_yes and has_no:
            if any(term in q_lower for term in ("felony", "criminal", "based in the u.s", "live in the us", "require visa in india", "us company before", "based in u.s")):
                for idx, opt in enumerate(opt_lowers):
                    if opt in {"no", "false"}:
                        self.choice_cache[cache_key] = idx
                        return idx
            for idx, opt in enumerate(opt_lowers):
                if opt in {"yes", "agree", "true"}:
                    self.choice_cache[cache_key] = idx
                    return idx

        # If options are proficiency levels (Beginner -> Advanced -> Fluent)
        for target in ("fluent", "native", "advanced", "proficient", "intermediate"):
            for idx, opt in enumerate(opt_lowers):
                if target in opt:
                    self.choice_cache[cache_key] = idx
                    return idx

        self.choice_cache[cache_key] = 0
        return 0
