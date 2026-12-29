"""Settings from environment variables (and .env)."""
from __future__ import annotations

import os
import secrets
import warnings
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()


def _secret_key() -> str:
    key = os.environ.get("SECRET_KEY")
    if not key:
        warnings.warn("SECRET_KEY is not set: using a random key, so everyone is logged out when the app restarts.", stacklevel=2)
        key = secrets.token_urlsafe(32)
    elif len(key) < 32:
        warnings.warn("SECRET_KEY is short: anyone who guesses it can log in as any user. Use 32 characters or more.", stacklevel=2)
    return key


@dataclass
class Settings:
    database_url: str = field(default_factory=lambda: os.environ.get("DATABASE_URL", "sqlite:///./copilot.db"))
    redis_url: str | None = field(default_factory=lambda: os.environ.get("REDIS_URL") or None)
    secret_key: str = field(default_factory=_secret_key)
    cookie_secure: bool = field(default_factory=lambda: os.environ.get("COOKIE_SECURE", "false").lower() == "true")
    session_hours: int = 12
    # the address in emailed links; never taken from the request, which the sender controls
    public_base_url: str = field(default_factory=lambda: os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"))
    # requests per minute per user (or per IP when logged out)
    rate_limit_api: int = field(default_factory=lambda: int(os.environ.get("RATE_LIMIT_API", "120")))
    # password guesses and sign-ups per minute, per IP address and per account
    rate_limit_login: int = field(default_factory=lambda: int(os.environ.get("RATE_LIMIT_LOGIN", "10")))
    rate_limit_ai: int = field(default_factory=lambda: int(os.environ.get("RATE_LIMIT_AI", "10")))


settings = Settings()
