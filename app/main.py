"""App factory.

    uvicorn app.main:create_app --factory --reload
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from .config import settings
from .db import Database
from .gateway import NotAuthenticated, RateLimited, RequestContext, make_limiter
from .llm import LLM, get_llm
from .services.ai import AIService
from .services.billing import QuotaExceeded

HERE = Path(__file__).resolve().parent


def create_app(database_url: str | None = None, llm_factory: Callable[[], LLM] | None = None) -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    app = FastAPI(
        title="VSME Report Copilot",
        version="0.1.0",
        description="Drafts the Basic Module of an EU Voluntary Standard (VSME) sustainability report from a company's data.",
    )
    app.state.db = Database(database_url or settings.database_url)
    app.state.db.create_all()
    app.state.ai = AIService(llm_factory or get_llm)
    app.state.limiter = make_limiter()
    app.state.templates = Jinja2Templates(directory=str(HERE / "templates"))

    app.add_middleware(RequestContext)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    from .routers import api, web, webhooks

    app.include_router(api.router)
    app.include_router(webhooks.router)
    app.include_router(web.router)

    @app.exception_handler(NotAuthenticated)
    async def to_login(request: Request, exc: NotAuthenticated):
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(QuotaExceeded)
    async def quota(request: Request, exc: QuotaExceeded):
        return JSONResponse({"detail": str(exc)}, status_code=402)

    @app.exception_handler(RateLimited)
    async def rate_limited(request: Request, exc: RateLimited):
        return JSONResponse(
            {"detail": f"Too many requests. Try again in {exc.retry_after} seconds."},
            status_code=429,
            headers={"Retry-After": str(exc.retry_after)},
        )

    @app.get("/healthz", include_in_schema=False)
    def health():
        return {"status": "ok"}

    return app
