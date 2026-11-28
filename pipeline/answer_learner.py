"""Self-learning answer memory subsystem for the job application pipeline.

Captures newly answered screening questions, saves them persistently into
job_materials/job_answer_bank.md and SQLite, and provides instant in-memory
caching for the FormFiller and ModelRouter.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

from pipeline.config import load_config
from pipeline.db import get_db_connection, init_db

logger = logging.getLogger(__name__)


def init_learner_db() -> None:
    """Ensure learned_answers table exists in SQLite database."""
    init_db()
    with get_db_connection() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS learned_answers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                question TEXT UNIQUE NOT NULL,
                answer TEXT NOT NULL,
                field_key TEXT DEFAULT '',
                source TEXT DEFAULT 'manual',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE INDEX IF NOT EXISTS idx_learned_q ON learned_answers(question);
            """
        )
        conn.commit()


def learn_answer(
    question: str,
    answer: str,
    field_key: str = "",
    source: str = "manual",
) -> dict[str, str]:
    """Record and memorize a new screening answer across markdown and database.

    Args:
        question: The exact question or label text.
        answer: The candidate's confirmed answer.
        field_key: Optional normalized field key name.
        source: Where the answer came from ('manual', 'cli', 'dashboard', 'ai_review').

    Returns:
        Dict with status and recorded answer details.
    """
    clean_q = re.sub(r"\s+", " ", str(question or "")).strip()
    clean_a = re.sub(r"\s+", " ", str(answer or "")).strip()

    if not clean_q or not clean_a:
        raise ValueError("Both question and answer must be non-empty strings")

    config = load_config()
    answer_bank_path = config.job_materials_dir / "job_answer_bank.md"

    # 1. Save into SQLite
    init_learner_db()
    with get_db_connection() as conn:
        conn.execute(
            """
            INSERT INTO learned_answers (question, answer, field_key, source, updated_at)
            VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(question) DO UPDATE SET
                answer = excluded.answer,
                field_key = CASE WHEN excluded.field_key != '' THEN excluded.field_key ELSE learned_answers.field_key END,
                source = excluded.source,
                updated_at = CURRENT_TIMESTAMP
            """,
            (clean_q, clean_a, field_key.strip().lower(), source),
        )
        conn.commit()

    # 2. Append/Update in job_answer_bank.md
    if answer_bank_path.is_file():
        content = answer_bank_path.read_text(errors="ignore")
    else:
        content = "# Job Application Answer Bank\n\n## Common Form Answers\n"

    # Check if question is already in markdown
    bullet_pattern = rf"^-\s*{re.escape(clean_q)}:\s*.*$"
    new_entry = f"- {clean_q}: {clean_a}"

    if re.search(bullet_pattern, content, re.MULTILINE | re.IGNORECASE):
        content = re.sub(bullet_pattern, new_entry, content, flags=re.MULTILINE | re.IGNORECASE)
    else:
        # Append under ## Common Form Answers or at end of file
        if "## Common Form Answers" in content:
            # Find next section or end
            parts = content.split("## Common Form Answers")
            sub_sections = parts[1].split("\n## ")
            sub_sections[0] = sub_sections[0].rstrip() + f"\n{new_entry}\n"
            content = parts[0] + "## Common Form Answers" + "\n## ".join(sub_sections)
        else:
            content = content.rstrip() + f"\n\n## Common Form Answers\n{new_entry}\n"

    answer_bank_path.write_text(content.strip() + "\n")
    logger.info("Learned new answer for '%s' -> '%s'", clean_q[:40], clean_a[:40])

    return {
        "status": "learned",
        "question": clean_q,
        "answer": clean_a,
        "field_key": field_key,
        "saved_to": str(answer_bank_path),
    }


def delete_learned_answer(question: str) -> bool:
    """Delete a learned question and answer from SQLite and answer bank markdown."""
    clean_q = re.sub(r"\s+", " ", str(question or "")).strip()
    if not clean_q:
        return False

    config = load_config()
    answer_bank_path = config.job_materials_dir / "job_answer_bank.md"

    init_learner_db()
    with get_db_connection() as conn:
        conn.execute("DELETE FROM learned_answers WHERE question = ?", (clean_q,))
        conn.commit()

    if answer_bank_path.is_file():
        content = answer_bank_path.read_text(errors="ignore")
        bullet_pattern = rf"^\s*-\s*{re.escape(clean_q)}:\s*.*$\n?"
        content = re.sub(bullet_pattern, "", content, flags=re.MULTILINE | re.IGNORECASE)
        answer_bank_path.write_text(content)

    return True


def get_learned_answers() -> list[dict[str, str]]:
    """Retrieve all learned answers from SQLite database."""
    init_learner_db()
    with get_db_connection() as conn:
        rows = conn.execute(
            "SELECT question, answer, field_key, source, created_at, updated_at FROM learned_answers ORDER BY id DESC"
        ).fetchall()

    return [
        {
            "question": r["question"],
            "answer": r["answer"],
            "field_key": r["field_key"],
            "source": r["source"],
            "created_at": str(r["created_at"]),
            "updated_at": str(r["updated_at"]),
        }
        for r in rows
    ]
