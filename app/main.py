"""App factory.

    uvicorn app.main:create_app --factory --reload
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy import text
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import settings
from .db import Database
from .gateway import NotAuthenticated, RateLimited, RequestContext, make_limiter
from .llm import LLM, get_llm
from .services.ai import AIService
from .services.billing import QuotaExceeded
from .services.ixbrl import Conversions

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
    app.state.conversions = Conversions()
    app.state.templates = Jinja2Templates(directory=str(HERE / "templates"))

    def failure(request: Request, status: int, detail: object, headers: dict | None = None) -> Response:
        """JSON for the API and for HTMX (app.js shows the detail), a readable page for everyone else."""
        if request.url.path.startswith("/api/") or request.headers.get("hx-request") or "text/html" not in request.headers.get("accept", ""):
            return JSONResponse({"detail": detail}, status_code=status, headers=headers)
        text_detail = detail if isinstance(detail, str) else "Check the form and try again."
        context = {"user": None, "plan_name": "", "status": status, "detail": text_detail}
        return app.state.templates.TemplateResponse(request, "error.html", context, status_code=status, headers=headers)

    app.add_middleware(RequestContext)
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    from .routers import api, web, webhooks

    app.include_router(api.router)
    app.include_router(webhooks.router)
    app.include_router(web.router)

    @app.exception_handler(NotAuthenticated)
    async def to_login(request: Request, exc: NotAuthenticated):
        if request.headers.get("hx-request"):  # HTMX would paste the login page into the card
            return JSONResponse({"detail": "Your session has ended. Log in again."}, status_code=401, headers={"HX-Redirect": "/login"})
        return RedirectResponse("/login", status_code=303)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request: Request, exc: StarletteHTTPException):
        return failure(request, exc.status_code, exc.detail, getattr(exc, "headers", None))

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        problems = [{"loc": list(e["loc"]), "msg": e["msg"], "type": e["type"]} for e in exc.errors()]  # not the input: it can hold a password
        return failure(request, 422, problems)

    @app.exception_handler(Exception)
    async def crash(request: Request, exc: Exception):
        return failure(request, 500, "Something went wrong on our side. Please try again.")

    @app.exception_handler(QuotaExceeded)
    async def quota(request: Request, exc: QuotaExceeded):
        return failure(request, 402, str(exc))

    @app.exception_handler(RateLimited)
    async def rate_limited(request: Request, exc: RateLimited):
        return failure(request, 429, f"Too many requests. Try again in {exc.retry_after} seconds.", {"Retry-After": str(exc.retry_after)})

    @app.get("/healthz", include_in_schema=False)
    def health():
        with app.state.db.engine.connect() as connection:  # the app is only healthy when it can reach its data
            connection.execute(text("SELECT 1"))
        return {"status": "ok"}

    return app
