"""Pure-Python & AI-assisted resume PDF parser.

Extracts raw text from uploaded PDFs (using pdfplumber/pypdf if installed,
with a pure-Python FlateDecode PDF stream fallback) and populates a
structured UserProfile using Gemini or deterministic regex extraction.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import zlib
from pathlib import Path
from typing import Any

from pipeline.user_profile import UserProfile

logger = logging.getLogger(__name__)

_KNOWN_SKILLS = [
    "Python", "TypeScript", "JavaScript", "React", "React.js", "Next.js",
    "Node.js", "FastAPI", "Django", "Flask", "Tailwind CSS", "HTML", "CSS",
    "PostgreSQL", "MySQL", "SQLite", "MongoDB", "Redis", "Supabase", "Firebase",
    "Docker", "Kubernetes", "AWS", "GCP", "Azure", "Git", "Linux",
    "LangChain", "Langfuse", "Gemini", "OpenAI", "Playwright", "Selenium",
    "PyTorch", "TensorFlow", "Scikit-learn", "Java", "Go", "Rust", "C++",
    "GraphQL", "REST", "CI/CD", "Jest", "Pytest",
]


def extract_text_from_pdf(pdf_path: Path) -> str:
    """Extract text from a PDF file using available libraries or pure-Python fallback."""
    if not pdf_path.is_file():
        raise FileNotFoundError(f"Resume PDF not found: {pdf_path}")

    # 1. Try pdfplumber if installed
    try:
        import pdfplumber  # type: ignore

        with pdfplumber.open(pdf_path) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages).strip()
            if text:
                return text
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("pdfplumber extraction failed, trying fallback: %s", exc)

    # 2. Try pypdf if installed
    try:
        import pypdf  # type: ignore

        reader = pypdf.PdfReader(str(pdf_path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
        if text:
            return text
    except ImportError:
        pass
    except Exception as exc:
        logger.debug("pypdf extraction failed, trying fallback: %s", exc)

    # 3. Pure-Python PDF stream fallback (handles uncompressed & FlateDecode text streams)
    raw = pdf_path.read_bytes()
    chunks: list[str] = []

    for match in re.finditer(rb"stream[\r\n]+(.*?)[\r\n]+endstream", raw, re.DOTALL):
        stream_data = match.group(1)
        decoded = stream_data
        try:
            decoded = zlib.decompress(stream_data)
        except zlib.error:
            pass

        # Extract text inside (...) Tj operators
        for tj in re.finditer(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", decoded):
            token = tj.group(1).decode("latin-1", errors="ignore")
            token = token.replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
            if token.strip():
                chunks.append(token)

        # Extract text inside [...] TJ arrays
        for tj_arr in re.finditer(rb"\[(.*?)\]\s*TJ", decoded, re.DOTALL):
            parts = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", tj_arr.group(1))
            joined = "".join(
                p.decode("latin-1", errors="ignore").replace(r"\(", "(").replace(r"\)", ")").replace(r"\\", "\\")
                for p in parts
            )
            if joined.strip():
                chunks.append(joined)

    return " ".join(chunks).strip()


def _deterministic_extract(text: str) -> dict[str, Any]:
    """Extract common profile fields from resume text without an LLM."""
    email_match = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", text)
    phone_match = re.search(r"(?:\+?\d{1,3}[\s-]?)?\(?\d{3,5}\)?[\s.-]?\d{3,5}[\s.-]?\d{3,5}", text)
    linkedin_match = re.search(r"(?:https?://)?(?:www\.)?linkedin\.com/in/[A-Za-z0-9_-]+/?", text, re.I)
    github_match = re.search(r"(?:https?://)?(?:www\.)?github\.com/[A-Za-z0-9_-]+/?", text, re.I)
    exp_match = re.search(r"(\d+(?:\.\d+)?)\s*\+?\s*(?:years?|yrs?)\s*(?:of)?\s*experience", text, re.I)

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    full_name = ""
    if lines and len(lines[0].split()) <= 5 and "@" not in lines[0] and not any(c.isdigit() for c in lines[0]):
        full_name = lines[0]

    text_lower = text.lower()
    skills = [s for s in _KNOWN_SKILLS if re.search(rf"(?<!\w){re.escape(s.lower())}(?!\w)", text_lower)]

    return {
        "full_name": full_name,
        "email": email_match.group(0) if email_match else "",
        "phone": phone_match.group(0).strip() if phone_match else "",
        "linkedin": linkedin_match.group(0) if linkedin_match else "",
        "github": github_match.group(0) if github_match else "",
        "total_experience_years": float(exp_match.group(1)) if exp_match else 0.0,
        "primary_skills": skills,
    }


def _hashed_embedding(text: str, dims: int = 64) -> list[float]:
    """Deterministic lightweight fallback embedding when Gemini embedding API is unavailable."""
    vec = [0.0] * dims
    tokens = re.findall(r"[a-z0-9+#.]{2,}", text.lower())
    if not tokens:
        return vec
    for tok in tokens:
        digest = hashlib.blake2b(tok.encode("utf-8"), digest_size=8).digest()
        idx = int.from_bytes(digest[:4], "little") % dims
        sign = 1.0 if (digest[4] & 1) == 0 else -1.0
        vec[idx] += sign
    norm = sum(v * v for v in vec) ** 0.5
    return [v / norm for v in vec] if norm > 0 else vec


class ResumeParser:
    """Parse resume PDFs into structured UserProfile instances."""

    def __init__(self, gemini_client: Any = None) -> None:
        self.gemini = gemini_client

    def parse_to_profile(
        self,
        pdf_path: Path,
        *,
        user_id: str = "default",
        raw_text: str | None = None,
    ) -> UserProfile:
        """Extract text from a resume PDF and return a populated UserProfile."""
        text = raw_text if raw_text is not None else extract_text_from_pdf(pdf_path)
        extracted = _deterministic_extract(text) if text.strip() else {}

        if self.gemini is not None:
            if len(text.strip()) >= 100 or (raw_text is not None and text.strip()):
                ai_data = self._extract_with_ai(text)
            elif raw_text is None and pdf_path.is_file():
                ai_data = self._extract_from_pdf_bytes_with_ai(pdf_path)
            else:
                ai_data = {}
            for key, val in ai_data.items():
                if val not in (None, "", [], {}):
                    extracted[key] = val

        # Build searchable resume_text even if local PDF text extraction was sparse
        if len(text.strip()) < 50 and extracted:
            parts = [
                str(extracted.get("full_name", "")),
                str(extracted.get("current_role", "")),
                str(extracted.get("current_company", "")),
                " ".join(extracted.get("primary_skills") or []),
            ]
            text = " ".join(p for p in parts if p).strip()

        embedding = self.generate_embedding(text)

        return UserProfile(
            user_id=user_id,
            full_name=str(extracted.get("full_name", "") or ""),
            email=str(extracted.get("email", "") or ""),
            phone=str(extracted.get("phone", "") or ""),
            location=str(extracted.get("location", "") or ""),
            current_company=str(extracted.get("current_company", "") or ""),
            current_role=str(extracted.get("current_role", "") or ""),
            total_experience_years=float(extracted.get("total_experience_years") or 0.0),
            university=str(extracted.get("university", "") or ""),
            degree=str(extracted.get("degree", "") or ""),
            graduation_year=str(extracted.get("graduation_year", "") or ""),
            linkedin=str(extracted.get("linkedin", "") or ""),
            github=str(extracted.get("github", "") or ""),
            portfolio=str(extracted.get("portfolio", "") or ""),
            primary_skills=list(extracted.get("primary_skills") or []),
            work_experience=list(extracted.get("work_experience") or []),
            resume_path=str(pdf_path),
            resume_text=text,
            resume_embedding=embedding,
        )

    def _extract_with_ai(self, text: str) -> dict[str, Any]:
        """Use Gemini to extract structured JSON fields from resume text."""
        prompt = (
            "Extract candidate profile fields from this resume as strict JSON with keys:\n"
            "full_name, email, phone, location, current_company, current_role, "
            "total_experience_years (number), university, degree, graduation_year, "
            "linkedin, github, portfolio, primary_skills (list of strings), "
            "work_experience (list of {company, role, duration, stack}).\n\n"
            f"Resume:\n{text[:6000]}"
        )
        try:
            raw = self.gemini.generate(prompt, temperature=0.1, max_tokens=1024)
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.warning("AI resume parsing failed, using deterministic fallback: %s", exc)
            return {}

    def _extract_from_pdf_bytes_with_ai(self, pdf_path: Path) -> dict[str, Any]:
        """Send PDF bytes directly to Gemini when local text extraction is sparse."""
        if not hasattr(self.gemini, "_client"):
            return {}
        try:
            from google.genai import types

            prompt = (
                "Extract candidate profile fields from this resume PDF as strict JSON with keys:\n"
                "full_name, email, phone, location, current_company, current_role, "
                "total_experience_years (number), university, degree, graduation_year, "
                "linkedin, github, portfolio, primary_skills (list of strings), "
                "work_experience (list of {company, role, duration, stack})."
            )
            pdf_part = types.Part.from_bytes(data=pdf_path.read_bytes(), mime_type="application/pdf")
            model_name = getattr(self.gemini, "_default_model", "gemini-3.5-flash-lite")
            response = self.gemini._client.models.generate_content(
                model=model_name,
                contents=[pdf_part, prompt],
                config={"temperature": 0.1, "max_output_tokens": 1024},
            )
            raw = response.text or ""
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
            parsed = json.loads(cleaned)
            return parsed if isinstance(parsed, dict) else {}
        except Exception as exc:
            logger.warning("Gemini native PDF parsing failed: %s", exc)
            return {}

    def generate_embedding(self, text: str) -> list[float]:
        """Generate an embedding vector using Gemini if available, else deterministic fallback."""
        if not text.strip():
            return []
        if self.gemini is not None and hasattr(self.gemini, "_client"):
            try:
                res = self.gemini._client.models.embed_content(
                    model="text-embedding-004",
                    contents=text[:8000],
                )
                if hasattr(res, "embeddings") and res.embeddings:
                    return list(res.embeddings[0].values)
                if hasattr(res, "embedding") and res.embedding:
                    return list(res.embedding.values)
            except Exception as exc:
                logger.debug("Gemini embedding fallback triggered: %s", exc)
        return _hashed_embedding(text)
