"""The API gateway layer: authentication, rate limits, request ids and timing.

Every request passes through here before it reaches the business logic, AI or billing.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlsplit

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, Response

from .config import settings
from .models import User

log = logging.getLogger("copilot")
_hasher = PasswordHasher()
COOKIE = "session"


# ----------------------------------------------------------------------------- passwords and tokens


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerificationError, InvalidHashError):
        return False


@lru_cache(maxsize=1)
def _dummy_hash() -> str:
    return _hasher.hash("nobody has this password")


def verify_login(user: User | None, password: str) -> bool:
    """Check a password in the same time whether or not the account exists, so timing tells nothing."""
    ok = verify_password(password, user.password_hash if user else _dummy_hash())
    return ok and user is not None


def _password_mark(user: User) -> str:
    """Changes with the password, so a password change ends every session, and so does a deleted account."""
    return hashlib.sha256(user.password_hash.encode()).hexdigest()[:16]


def create_token(user: User) -> str:
    expires = datetime.now(UTC) + timedelta(hours=settings.session_hours)
    return jwt.encode({"sub": str(user.id), "exp": expires, "pwd": _password_mark(user)}, settings.secret_key, algorithm="HS256")


def create_reset_token(user: User) -> str:
    """For a password reset by email: half an hour, and spent as soon as the password changes."""
    claims = {"sub": str(user.id), "exp": datetime.now(UTC) + timedelta(minutes=30), "pwd": _password_mark(user), "use": "reset"}
    return jwt.encode(claims, settings.secret_key, algorithm="HS256")


def user_from_token(db: Session, token: str, use: str | None = None) -> User | None:
    try:
        claims = jwt.decode(token, settings.secret_key, algorithms=["HS256"], options={"require": ["exp", "sub"]})
        user = db.get(User, int(claims["sub"]))
    except (jwt.PyJWTError, KeyError, ValueError):
        return None
    if claims.get("use") != use:  # a reset link does not log anyone in, and a session cannot reset a password
        return None
    return user if user and hmac.compare_digest(str(claims.get("pwd", "")), _password_mark(user)) else None


def set_session_cookie(request: Request, response: Response, user: User) -> None:
    response.set_cookie(COOKIE, create_token(user), max_age=settings.session_hours * 3600, **_cookie_flags(request))


def clear_session_cookie(request: Request, response: Response) -> None:
    response.delete_cookie(COOKIE, **_cookie_flags(request))


def _cookie_flags(request: Request) -> dict:
    return {"httponly": True, "samesite": "lax", "secure": settings.cookie_secure or request.url.scheme == "https"}


# ----------------------------------------------------------------------------- dependencies


def get_db(request: Request) -> Iterator[Session]:
    yield from request.app.state.db.session()


class NotAuthenticated(Exception):
    """Raised for web pages; the app turns it into a redirect to /login."""


def _token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        return header[7:]
    return request.cookies.get(COOKIE)


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    token = _token(request)
    return user_from_token(db, token) if token else None


def api_user(user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise HTTPException(401, "Not logged in.", headers={"WWW-Authenticate": "Bearer"})
    return user


def web_user(user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise NotAuthenticated()
    return user


# ----------------------------------------------------------------------------- rate limits


class RateLimited(Exception):
    def __init__(self, retry_after: int):
        self.retry_after = retry_after


def _check(before: int, now: int, limit: int, moment: float) -> None:
    """A sliding minute: the last window counts for the part of it that is still within the past 60 seconds.

    With fixed windows alone, someone who starts at the end of a minute gets twice the limit in a few seconds.
    """
    passed = moment % 60
    if now + before * (60 - passed) / 60 > limit:
        raise RateLimited(max(1, 60 - int(passed)))


class MemoryRateLimiter:
    """Counts per key and minute, in process memory (one app instance)."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, int], int] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> None:
        moment = time.time()
        window = int(moment // 60)
        with self._lock:
            count = self._counts.get((key, window), 0) + 1
            self._counts[(key, window)] = count
            before = self._counts.get((key, window - 1), 0)
            if len(self._counts) > 10_000:
                self._counts = {k: v for k, v in self._counts.items() if k[1] >= window - 1}
        _check(before, count, limit, moment)


class RedisRateLimiter:
    """The same counts in Redis, shared by every app instance."""

    def __init__(self, url: str):
        import redis

        self._redis = redis.Redis.from_url(url)

    def hit(self, key: str, limit: int) -> None:
        moment = time.time()
        window = int(moment // 60)
        name = f"rl:{key}:{window}"
        pipe = self._redis.pipeline()
        pipe.incr(name)
        pipe.expire(name, 180)
        pipe.get(f"rl:{key}:{window - 1}")
        count, _, before = pipe.execute()
        _check(int(before or 0), count, limit, moment)


def make_limiter():
    return RedisRateLimiter(settings.redis_url) if settings.redis_url else MemoryRateLimiter()


def _client_key(request: Request, user: User | None) -> str:
    return f"user:{user.id}" if user else f"ip:{request.client.host if request.client else 'unknown'}"


def limit_api(request: Request, user: User | None = Depends(optional_user)) -> None:
    request.app.state.limiter.hit(f"api:{_client_key(request, user)}", settings.rate_limit_api)


def limit_ai(request: Request, user: User | None = Depends(optional_user)) -> None:
    request.app.state.limiter.hit(f"ai:{_client_key(request, user)}", settings.rate_limit_ai)


def limit_login(request: Request) -> None:
    """Password guesses and sign-ups per IP address, whether or not a session is sent along."""
    request.app.state.limiter.hit(f"login:{_client_key(request, None)}", settings.rate_limit_login)


def limit_account(request: Request, email: str) -> None:
    """Password guesses per account, from any number of addresses."""
    digest = hashlib.sha256(email.strip().lower().encode()).hexdigest()[:32]
    request.app.state.limiter.hit(f"account:{digest}", settings.rate_limit_login)


# ----------------------------------------------------------------------------- middleware


_REQUEST_ID = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS", "TRACE"}
WEBHOOK_PATH = "/api/billing/webhook"  # signed by Stripe, sent without a browser

_STRIPE_PAGES = "https://checkout.stripe.com https://billing.stripe.com"
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; "
    f"base-uri 'none'; frame-ancestors 'none'; form-action 'self' {_STRIPE_PAGES}"
)
# FastAPI's API documentation loads Swagger UI from a CDN and starts it with an inline script.
_CSP_DOCS = (
    "default-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; img-src 'self' data: https://fastapi.tiangolo.com; "
    "worker-src blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)


def is_cross_site(request: Request) -> bool:
    """A state-changing request that another website made the browser send.

    Browsers say where a request comes from in Sec-Fetch-Site, and older ones in Origin; a page cannot
    forge either. Requests with a bearer token, webhooks and non-browser clients carry no cookie that
    another site could abuse.
    """
    if request.method in _SAFE_METHODS or request.url.path == WEBHOOK_PATH or request.headers.get("authorization"):
        return False
    site = request.headers.get("sec-fetch-site")
    if site:
        return site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    return bool(origin) and urlsplit(origin).netloc != request.headers.get("host", "")


def add_security_headers(request: Request, response: Response) -> None:
    path = request.url.path
    headers = {
        "Content-Security-Policy": _CSP_DOCS if path in ("/docs", "/redoc") else _CSP,
        "X-Content-Type-Options": "nosniff",
        "X-Frame-Options": "DENY",
        "Referrer-Policy": "no-referrer" if path.startswith(("/shared/", "/reset/")) else "same-origin",  # the address is the key
        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    }
    if settings.cookie_secure or request.url.scheme == "https":
        headers["Strict-Transport-Security"] = "max-age=31536000"
    if path.startswith(("/shared/", "/reset/")):
        headers["X-Robots-Tag"] = "noindex, nofollow"
    if not path.startswith("/static/"):
        headers["Cache-Control"] = "no-store"  # company data stays out of shared and browser caches
    for name, value in headers.items():
        response.headers.setdefault(name, value)


class RequestContext(BaseHTTPMiddleware):
    """Refuses cross-site posts, sets security headers and an X-Request-ID, and logs status and duration."""

    async def dispatch(self, request: Request, call_next):
        given = request.headers.get("x-request-id", "")
        request_id = given if _REQUEST_ID.fullmatch(given) else uuid.uuid4().hex[:12]
        started = time.perf_counter()
        if is_cross_site(request):
            response: Response = JSONResponse({"detail": "This request came from another website and was refused."}, status_code=403)
        else:
            response = await call_next(request)
        add_security_headers(request, response)
        response.headers["X-Request-ID"] = request_id
        shown = re.sub(r"^/(shared|reset)/[^/]+", r"/\1/...", request.url.path)  # links are keys and stay out of the log
        log.info("%s %s %s %.0fms id=%s", request.method, shown, response.status_code, (time.perf_counter() - started) * 1000, request_id)
        return response
