"""Pure-Python semantic resume-to-job-description matcher.

Computes cosine similarity between embeddings without requiring numpy,
identifies matching/missing skills, and generates explainable fit summaries.
"""

from __future__ import annotations

import json
import logging
import math
import re
from typing import Any

from pipeline.resume_parser import _KNOWN_SKILLS, _hashed_embedding

logger = logging.getLogger(__name__)


def cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    """Compute cosine similarity between two equal-length vectors in pure Python."""
    if not vec_a or not vec_b or len(vec_a) != len(vec_b):
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))


class ResumeJobMatcher:
    """Semantic and skill-based matcher between a candidate resume and a job description."""

    def __init__(self, gemini_client: Any = None) -> None:
        self.gemini = gemini_client

    def compute_match_score(
        self,
        resume_embedding: list[float],
        jd_embedding: list[float],
    ) -> float:
        """Return normalized 0.0–1.0 similarity score."""
        sim = cosine_similarity(resume_embedding, jd_embedding)
        return max(0.0, min(1.0, (sim + 1.0) / 2.0 if sim < 0 else sim))

    def explain_match(
        self,
        resume_text: str,
        jd_text: str,
        candidate_skills: list[str] | None = None,
        resume_embedding: list[float] | None = None,
    ) -> dict[str, Any]:
        """Score a resume against a job description and explain matching/missing skills."""
        jd_lower = jd_text.lower()
        skills = candidate_skills or [
            s for s in _KNOWN_SKILLS if re.search(rf"(?<!\w){re.escape(s.lower())}(?!\w)", resume_text.lower())
        ]

        jd_skills = [
            s for s in _KNOWN_SKILLS if re.search(rf"(?<!\w){re.escape(s.lower())}(?!\w)", jd_lower)
        ]

        matching_skills = [s for s in skills if s.lower() in jd_lower]
        missing_skills = [s for s in jd_skills if s.lower() not in {m.lower() for m in matching_skills}]

        if self.gemini is not None and jd_text.strip() and resume_text.strip():
            ai_res = self._explain_with_ai(resume_text, jd_text)
            if ai_res:
                return ai_res

        # Deterministic score combining skill overlap and embedding similarity
        res_vec = resume_embedding or _hashed_embedding(resume_text)
        jd_vec = _hashed_embedding(jd_text)
        sim = self.compute_match_score(res_vec, jd_vec)

        if jd_skills:
            skill_ratio = len(matching_skills) / len(jd_skills)
            score = int(round((skill_ratio * 0.65 + sim * 0.35) * 100))
        else:
            score = int(round(sim * 100))

        score = max(0, min(100, score))
        if score >= 70:
            recommendation = "apply"
        elif score >= 45:
            recommendation = "stretch"
        else:
            recommendation = "skip"

        matched_str = ", ".join(matching_skills[:6]) if matching_skills else "general engineering background"
        missing_str = ", ".join(missing_skills[:4]) if missing_skills else "none detected"
        explanation = f"Matches on {matched_str}. Missing/unmentioned skills: {missing_str}."

        return {
            "match_score": score,
            "matching_skills": matching_skills,
            "missing_skills": missing_skills,
            "recommendation": recommendation,
            "explanation": explanation,
        }

    def _explain_with_ai(self, resume_text: str, jd_text: str) -> dict[str, Any] | None:
        prompt = (
            "Compare this resume against the job description and return strict JSON with keys:\n"
            "match_score (0-100 int), matching_skills (list), missing_skills (list), "
            "recommendation ('apply'|'stretch'|'skip'), explanation (1-2 sentences).\n\n"
            f"Resume:\n{resume_text[:3000]}\n\nJob Description:\n{jd_text[:3000]}"
        )
        try:
            raw = self.gemini.generate(prompt, temperature=0.2, max_tokens=512)
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw.strip(), flags=re.I)
            data = json.loads(cleaned)
            if isinstance(data, dict) and "match_score" in data:
                data["match_score"] = max(0, min(100, int(data["match_score"])))
                return data
        except Exception as exc:
            logger.debug("AI match explanation fallback triggered: %s", exc)
        return None
