"""JSON API (documented at /docs) and the streaming draft endpoint."""
from __future__ import annotations

import json
import re
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import vsme
from ..gateway import api_user, create_token, get_db, hash_password, limit_ai, limit_api, verify_password
from ..llm import LLMConfigError
from ..models import Company, Draft, Report, UsageEvent, User
from ..services import billing, efrag_template, payments, reports
from ..services.ai import AIService, DraftRequest, describe_for_review

router = APIRouter(prefix="/api", dependencies=[Depends(limit_api)])
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Credentials(BaseModel):
    email: str
    password: str = Field(min_length=10, description="At least 10 characters")


class CompanyIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    country: str = "Netherlands"
    sector: str = ""


class ReportIn(BaseModel):
    year: int = Field(ge=2020, le=2100)


class DisclosureIn(BaseModel):
    values: dict[str, str]


class PlanIn(BaseModel):
    plan: str


# ----------------------------------------------------------------------------- helpers (also used by the web pages)


def register_user(db: Session, email: str, password: str) -> User:
    email = email.strip().lower()
    if not EMAIL.match(email):
        raise HTTPException(422, "Enter a valid email address.")
    if len(password) < 10:
        raise HTTPException(422, "Use a password of at least 10 characters.")
    user = User(email=email, password_hash=hash_password(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "An account with this email already exists.") from None
    return user


def authenticate(db: Session, email: str, password: str) -> User | None:
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    return user if user and verify_password(password, user.password_hash) else None


def owned_company(db: Session, user: User, company_id: int) -> Company:
    company = db.get(Company, company_id)
    if company is None or company.owner_id != user.id:
        raise HTTPException(404, "Company not found.")
    return company


def owned_report(db: Session, user: User, report_id: int) -> Report:
    report = db.get(Report, report_id)
    if report is None or report.company.owner_id != user.id:  # someone else's report looks like no report
        raise HTTPException(404, "Report not found.")
    return report


def create_company(db: Session, user: User, data: CompanyIn) -> Company:
    if not billing.can_add_company(db, user):
        raise billing.QuotaExceeded(f"The {billing.plan_of(user).name} plan allows {billing.plan_of(user).companies} company. Upgrade to Pro for more.")
    company = Company(owner_id=user.id, name=data.name.strip(), country=data.country.strip(), sector=data.sector.strip())
    db.add(company)
    db.commit()
    return company


def create_report(db: Session, company: Company, year: int) -> Report:
    report = Report(company_id=company.id, year=year)
    db.add(report)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, f"{company.name} already has a report for {year}.") from None
    return report


def report_view(db: Session, report: Report) -> dict:
    drafts = reports.latest_drafts(db, report)
    return {
        "id": report.id,
        "company": report.company.name,
        "year": report.year,
        "completeness_pct": reports.overall_completeness(report),
        "completeness": {code: {"filled": f, "required": t} for code, (f, t) in reports.completeness(report).items()},
        "datapoints": reports.values(report),
        "derived": {k: {"label": m.label, "value": m.value, "unit": m.unit} for k, m in reports.derived_metrics(report).items()},
        "checks": reports.rule_checks(report),
        "drafts": {code: {"id": d.id, "text": d.text, "unverified_numbers": d.unverified} for code, d in drafts.items()},
    }


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


# ----------------------------------------------------------------------------- auth


@router.post("/auth/register", status_code=201)
def api_register(body: Credentials, db: Session = Depends(get_db)):
    user = register_user(db, body.email, body.password)
    return {"id": user.id, "email": user.email, "plan": user.plan}


@router.post("/auth/token")
def api_token(body: Credentials, db: Session = Depends(get_db)):
    user = authenticate(db, body.email, body.password)
    if user is None:
        raise HTTPException(401, "Wrong email or password.")
    return {"access_token": create_token(user.id), "token_type": "bearer"}


@router.get("/me")
def me(user: User = Depends(api_user), db: Session = Depends(get_db)):
    return {"id": user.id, "email": user.email, "usage": billing.usage_summary(db, user)}


# ----------------------------------------------------------------------------- companies and reports


@router.get("/companies")
def list_companies(user: User = Depends(api_user)):
    return [{"id": c.id, "name": c.name, "reports": [{"id": r.id, "year": r.year} for r in c.reports]} for c in user.companies]


@router.post("/companies", status_code=201)
def api_create_company(body: CompanyIn, user: User = Depends(api_user), db: Session = Depends(get_db)):
    company = create_company(db, user, body)
    return {"id": company.id, "name": company.name}


@router.post("/companies/{company_id}/reports", status_code=201)
def api_create_report(company_id: int, body: ReportIn, user: User = Depends(api_user), db: Session = Depends(get_db)):
    report = create_report(db, owned_company(db, user, company_id), body.year)
    return {"id": report.id, "year": report.year}


@router.get("/reports/{report_id}")
def get_report(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    return report_view(db, owned_report(db, user, report_id))


class ReportPatch(BaseModel):
    language: str = Field(pattern="^(en|nl)$")


@router.patch("/reports/{report_id}")
def patch_report(report_id: int, body: ReportPatch, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """Set the language of the AI drafts (en or nl)."""
    report = owned_report(db, user, report_id)
    report.language = body.language
    db.commit()
    return {"id": report.id, "language": report.language}


@router.put("/reports/{report_id}/disclosures/{code}")
def put_disclosure(report_id: int, code: str, body: DisclosureIn, user: User = Depends(api_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    try:
        errors = reports.save_disclosure(db, report, code, body.values)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from None
    filled, required = reports.completeness(report)[code.upper()]
    return {"errors": errors, "filled": filled, "required": required, "checks": reports.rule_checks(report)}


@router.get("/reports/{report_id}/export.md", response_class=PlainTextResponse)
def export(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    filename = f"vsme-report-{report.company.name.lower().replace(' ', '-')}-{report.year}.md"
    return PlainTextResponse(
        reports.export_markdown(db, report),
        media_type="text/markdown",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/reports/{report_id}/export/efrag")
def efrag_summary(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """What the EFRAG Digital Template export fills in, and what is left to enter in the template."""
    report = owned_report(db, user, report_id)
    plan = efrag_template.build_plan(reports.values(report), report.company.name, report.year)
    return {
        "template_version": efrag_template.TEMPLATE_VERSION,
        "filled": [{"disclosure": d, "datapoint": label, "value": value} for d, label, value in plan.filled],
        "to_complete": plan.to_complete,
    }


@router.get("/reports/{report_id}/export.xlsx")
def export_efrag(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """The report written into EFRAG's official VS Digital Template, ready for EFRAG's XBRL converter."""
    report = owned_report(db, user, report_id)
    content, _ = efrag_template.export(report)
    slug = re.sub(r"[^a-z0-9]+", "-", report.company.name.lower()).strip("-") or "company"
    filename = f"vs-digital-template-{slug}-{report.year}.xlsx"
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


# ----------------------------------------------------------------------------- AI


@router.post("/reports/{report_id}/disclosures/{code}/draft", dependencies=[Depends(limit_ai)])
def stream_draft(report_id: int, code: str, request: Request, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """Stream a draft of one disclosure as server-sent events: token... then done."""
    report = owned_report(db, user, report_id)
    try:
        disclosure = vsme.get(code)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from None
    ai: AIService = request.app.state.ai
    try:
        model = ai.model
    except LLMConfigError as exc:
        raise HTTPException(503, str(exc)) from None

    lines, derived, gaps = reports.disclosure_inputs(report, disclosure.code)
    draft_request = DraftRequest(
        report.company.name, report.company.sector, report.company.country, report.year, disclosure.code, lines, derived, gaps, report.language
    )
    digest = reports.input_hash(report, disclosure.code, model)
    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}

    cached = db.scalar(
        select(Draft).where(Draft.report_id == report.id, Draft.disclosure == disclosure.code, Draft.input_hash == digest).order_by(Draft.id.desc())
    )
    if cached:  # same inputs as before: replay for free
        def replay() -> Iterator[str]:
            yield sse({"type": "token", "text": cached.text})
            yield sse({"type": "done", "draft_id": cached.id, "cached": True, "unverified": cached.unverified})

        return StreamingResponse(replay(), media_type="text/event-stream", headers=headers)

    billing.check_quota(db, user, "draft")
    usage_id = billing.record(db, user, "draft").id
    sessions = request.app.state.db.sessions

    def generate() -> Iterator[str]:
        parts: list[str] = []
        try:
            for chunk in ai.stream_draft(draft_request):
                parts.append(chunk)
                yield sse({"type": "token", "text": chunk})
        except Exception as exc:  # refund the usage when the AI call fails
            with sessions() as session:
                event = session.get(UsageEvent, usage_id)
                if event:
                    session.delete(event)
                    session.commit()
            yield sse({"type": "error", "message": f"The AI service failed: {exc}"})
            return
        text = "".join(parts).strip()
        unverified = ai.check_numbers(text, draft_request)
        usage = getattr(ai.llm, "last_stream_usage", None)
        with sessions() as session:
            draft = Draft(
                report_id=report_id,
                disclosure=disclosure.code,
                text=text,
                input_hash=digest,
                model=model,
                unverified=unverified,
                input_tokens=getattr(usage, "input_tokens", 0),
                output_tokens=getattr(usage, "output_tokens", 0),
            )
            session.add(draft)
            event = session.get(UsageEvent, usage_id)
            if event:
                billing.set_usage(event, draft.input_tokens, draft.output_tokens)
            session.commit()
            draft_id = draft.id
        yield sse({"type": "done", "draft_id": draft_id, "cached": False, "unverified": unverified})

    return StreamingResponse(generate(), media_type="text/event-stream", headers=headers)


def run_review(db: Session, request: Request, user: User, report: Report) -> dict:
    billing.check_quota(db, user, "review")
    ai: AIService = request.app.state.ai

    def read(code: str) -> str:
        lines, derived, gaps = reports.disclosure_inputs(report, code)
        return describe_for_review(code, lines, derived, gaps)

    result = ai.review(read)
    billing.record(db, user, "review", result.input_tokens, result.output_tokens)
    return {
        "summary": result.summary,
        "issues": [{"disclosure": i.disclosure, "severity": i.severity, "message": i.message} for i in result.issues],
        "rule_checks": reports.rule_checks(report),
    }


@router.post("/reports/{report_id}/review", dependencies=[Depends(limit_ai)])
def review(report_id: int, request: Request, user: User = Depends(api_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    try:
        return run_review(db, request, user, report)
    except LLMConfigError as exc:
        raise HTTPException(503, str(exc)) from None


# ----------------------------------------------------------------------------- billing


@router.get("/billing/usage")
def usage(user: User = Depends(api_user), db: Session = Depends(get_db)):
    return billing.usage_summary(db, user)


@router.post("/billing/checkout")
def checkout(user: User = Depends(api_user)):
    """Start Stripe Checkout for Pro. The plan changes when the signed webhook arrives."""
    config = payments.StripeConfig.from_env()
    if config is None:
        raise HTTPException(409, "Stripe is not configured: billing runs in demo mode (POST /api/billing/plan).")
    try:
        return {"url": payments.checkout_url(config, user)}
    except payments.PaymentsError as exc:
        raise HTTPException(502, str(exc)) from None


@router.post("/billing/plan")
def set_plan(body: PlanIn, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """Demo billing: switches plan without payment. Disabled once Stripe is configured."""
    if payments.StripeConfig.from_env() is not None:
        raise HTTPException(409, "Stripe is configured: upgrade with POST /api/billing/checkout.")
    try:
        billing.change_plan(db, user, body.plan)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return billing.usage_summary(db, user)
