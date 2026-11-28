"""Password handling for ATS account creation.

Passwords are never hardcoded or written to markdown files. The automation uses
APPLICATION_ACCOUNT_PASSWORD when provided, otherwise it generates a strong
password and stores it in the OS keychain through the open-source keyring
library when account creation is enabled.
"""

from __future__ import annotations

import logging
import os
import secrets
import string

from pipeline.config import AccountConfig

logger = logging.getLogger(__name__)


def get_application_account_password(email: str, config: AccountConfig) -> str | None:
    """Return a password for ATS account creation without exposing it in logs."""
    if not config.allow_account_creation:
        return None

    env_password = os.getenv("APPLICATION_ACCOUNT_PASSWORD", "").strip()
    if env_password:
        return env_password

    if not config.auto_generate_password:
        return None

    try:
        import keyring
    except Exception:
        logger.warning("keyring is unavailable; cannot auto-generate ATS account password")
        return None

    account = email.strip().lower()
    if not account:
        return None

    try:
        existing = keyring.get_password(config.keyring_service, account)
        if existing:
            return existing

        password = generate_strong_password()
        keyring.set_password(config.keyring_service, account, password)
        logger.info("Generated ATS account password and stored it in the OS keychain")
        return password
    except Exception:
        logger.exception("Unable to read or write ATS account password in keychain")
        return None


def generate_strong_password(length: int = 24) -> str:
    """Generate a password compatible with common ATS account forms."""
    if length < 16:
        raise ValueError("Password length must be at least 16")

    required = [
        secrets.choice(string.ascii_lowercase),
        secrets.choice(string.ascii_uppercase),
        secrets.choice(string.digits),
        secrets.choice("!@#$%^&*"),
    ]
    alphabet = string.ascii_letters + string.digits + "!@#$%^&*"
    remaining = [secrets.choice(alphabet) for _ in range(length - len(required))]
    chars = required + remaining
    secrets.SystemRandom().shuffle(chars)
    return "".join(chars)
