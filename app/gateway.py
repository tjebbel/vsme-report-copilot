"""The API gateway layer: authentication, rate limits, request ids and timing.

Every request passes through here before it reaches the business logic, AI or billing.
"""
from __future__ import annotations

import logging
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from fastapi import Depends, HTTPException, Request
from sqlalchemy.orm import Session
from starlette.middleware.base import BaseHTTPMiddleware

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
    except VerifyMismatchError:
        return False


def create_token(user_id: int) -> str:
    expires = datetime.now(timezone.utc) + timedelta(hours=settings.session_hours)
    return jwt.encode({"sub": str(user_id), "exp": expires}, settings.secret_key, algorithm="HS256")


def user_id_from_token(token: str) -> int | None:
    try:
        return int(jwt.decode(token, settings.secret_key, algorithms=["HS256"])["sub"])
    except (jwt.PyJWTError, KeyError, ValueError):
        return None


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
    user_id = user_id_from_token(token) if token else None
    return db.get(User, user_id) if user_id else None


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


class MemoryRateLimiter:
    """Fixed one-minute windows per key, in process memory (one app instance)."""

    def __init__(self) -> None:
        self._counts: dict[tuple[str, int], int] = {}
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> None:
        window = int(time.time() // 60)
        with self._lock:
            count = self._counts.get((key, window), 0) + 1
            self._counts[(key, window)] = count
            if len(self._counts) > 10_000:
                self._counts = {k: v for k, v in self._counts.items() if k[1] == window}
        if count > limit:
            raise RateLimited(60 - int(time.time() % 60))


class RedisRateLimiter:
    """The same windows in Redis, shared by every app instance."""

    def __init__(self, url: str):
        import redis

        self._redis = redis.Redis.from_url(url)

    def hit(self, key: str, limit: int) -> None:
        window = int(time.time() // 60)
        name = f"rl:{key}:{window}"
        pipe = self._redis.pipeline()
        pipe.incr(name)
        pipe.expire(name, 120)
        count, _ = pipe.execute()
        if count > limit:
            raise RateLimited(60 - int(time.time() % 60))


def make_limiter():
    return RedisRateLimiter(settings.redis_url) if settings.redis_url else MemoryRateLimiter()


def _client_key(request: Request, user: User | None) -> str:
    return f"user:{user.id}" if user else f"ip:{request.client.host if request.client else 'unknown'}"


def limit_api(request: Request, user: User | None = Depends(optional_user)) -> None:
    request.app.state.limiter.hit(f"api:{_client_key(request, user)}", settings.rate_limit_api)


def limit_ai(request: Request, user: User = Depends(api_user)) -> None:
    request.app.state.limiter.hit(f"ai:{_client_key(request, user)}", settings.rate_limit_ai)


# ----------------------------------------------------------------------------- middleware


class RequestContext(BaseHTTPMiddleware):
    """Adds an X-Request-ID header and logs method, path, status and duration."""

    async def dispatch(self, request: Request, call_next):
        request_id = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
        started = time.perf_counter()
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        log.info("%s %s %s %.0fms id=%s", request.method, request.url.path, response.status_code, (time.perf_counter() - started) * 1000, request_id)
        return response
