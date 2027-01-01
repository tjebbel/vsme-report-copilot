"""JSON API (documented at /docs) and the streaming draft endpoint."""
from __future__ import annotations

import json
import logging
from collections.abc import Iterator

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import PlainTextResponse, Response, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import vsme
from ..config import settings
from ..gateway import api_user, create_token, get_db, limit_ai, limit_api, limit_login
from ..llm import LLMConfigError
from ..models import Company, Draft, Report, UsageEvent, User
from ..services import accounts, billing, efrag_template, ixbrl, payments, reports, sharing
from ..services.ai import AIService, DraftRequest, describe_for_review

log = logging.getLogger("copilot")
router = APIRouter(prefix="/api", dependencies=[Depends(limit_api)])
MAX_ID = 2**31 - 1  # the largest id PostgreSQL's integer column can hold; a larger one is an error, not a miss


class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=accounts.MIN_PASSWORD, max_length=accounts.MAX_PASSWORD, description="At least 10 characters")


class PasswordChange(BaseModel):
    current: str
    new: str = Field(min_length=accounts.MIN_PASSWORD, max_length=accounts.MAX_PASSWORD)


class Confirmation(BaseModel):
    password: str


class CompanyIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=200)
    country: str = Field("Netherlands", max_length=80)
    sector: str = Field("", max_length=200)


class ReportIn(BaseModel):
    year: int = Field(ge=2020, le=2100)


Scalar = str | int | float | bool | None


class DisclosureIn(BaseModel):
    # Text is read the way a person types it (Dutch or English notation); JSON numbers are taken as they are.
    # A table, such as the waste in B7, is a list with one object per row.
    values: dict[str, Scalar | list[dict[str, Scalar]]]


class PlanIn(BaseModel):
    plan: str


# ----------------------------------------------------------------------------- helpers (also used by the web pages)


def owned_company(db: Session, user: User, company_id: int) -> Company:
    company = db.get(Company, company_id) if 0 < company_id <= MAX_ID else None
    if company is None or company.owner_id != user.id:
        raise HTTPException(404, "Company not found.")
    return company


def owned_report(db: Session, user: User, report_id: int) -> Report:
    report = db.get(Report, report_id) if 0 < report_id <= MAX_ID else None
    if report is None or report.company.owner_id != user.id:  # someone else's report looks like no report
        raise HTTPException(404, "Report not found.")
    return report


def create_company(db: Session, user: User, data: CompanyIn) -> Company:
    billing.lock_account(db, user)
    if not billing.can_add_company(db, user):
        db.rollback()
        raise billing.QuotaExceeded(billing.company_limit_message(user))
    company = Company(owner_id=user.id, name=data.name, country=data.country, sector=data.sector)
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
        "datapoints": reports.data(report),
        "derived": {k: {"label": m.label, "value": m.value, "unit": m.unit} for k, m in reports.derived_metrics(report).items()},
        "checks": reports.rule_checks(report),
        "drafts": {code: {"id": d.id, "text": d.text, "unverified_numbers": d.unverified} for code, d in drafts.items()},
    }


AI_FAILED = "The AI service did not answer. This attempt does not count towards your plan; please try again."


def sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


# ----------------------------------------------------------------------------- auth


@router.post("/auth/register", status_code=201, dependencies=[Depends(limit_login)])
def api_register(body: Credentials, db: Session = Depends(get_db)):
    user = accounts.register(db, body.email, body.password)
    return {"id": user.id, "email": user.email, "plan": user.plan}


@router.post("/auth/token", dependencies=[Depends(limit_login)])
def api_token(body: Credentials, request: Request, db: Session = Depends(get_db)):
    user = accounts.authenticate(request, db, body.email, body.password)
    if user is None:
        raise HTTPException(401, "Wrong email or password.")
    return {"access_token": create_token(user), "token_type": "bearer"}


@router.get("/me")
def me(user: User = Depends(api_user), db: Session = Depends(get_db)):
    return {"id": user.id, "email": user.email, "usage": billing.usage_summary(db, user)}


@router.post("/auth/password")
def api_change_password(body: PasswordChange, request: Request, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """Change the password. Every existing token stops working; the new one is in the answer."""
    accounts.change_password(request, db, user, body.current, body.new)
    return {"access_token": create_token(user), "token_type": "bearer"}


@router.get("/me/export")
def export_account(user: User = Depends(api_user), db: Session = Depends(get_db)):
    """Everything stored about this account, as one JSON file."""
    return Response(
        json.dumps(accounts.export(db, user), indent=2, ensure_ascii=False),
        media_type="application/json",
        headers={"Content-Disposition": 'attachment; filename="vsme-copilot-account.json"'},
    )


@router.post("/me/delete", status_code=204)
def delete_account(body: Confirmation, request: Request, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """Delete the account with its companies, reports, drafts and usage. This cannot be undone."""
    accounts.delete(request, db, user, body.password)


# ----------------------------------------------------------------------------- companies and reports


@router.get("/companies")
def list_companies(user: User = Depends(api_user)):
    return [{"id": c.id, "name": c.name, "reports": [{"id": r.id, "year": r.year} for r in c.reports]} for c in user.companies]


@router.post("/companies", status_code=201)
def api_create_company(body: CompanyIn, user: User = Depends(api_user), db: Session = Depends(get_db)):
    company = create_company(db, user, body)
    return {"id": company.id, "name": company.name}


@router.delete("/companies/{company_id}", status_code=204)
def api_delete_company(company_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """Delete a company with its reports and drafts. AI use this month still counts."""
    db.delete(owned_company(db, user, company_id))
    db.commit()


@router.post("/companies/{company_id}/reports", status_code=201)
def api_create_report(company_id: int, body: ReportIn, user: User = Depends(api_user), db: Session = Depends(get_db)):
    report = create_report(db, owned_company(db, user, company_id), body.year)
    return {"id": report.id, "year": report.year}


@router.get("/reports/{report_id}")
def get_report(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    return report_view(db, owned_report(db, user, report_id))


@router.delete("/reports/{report_id}", status_code=204)
def api_delete_report(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    db.delete(owned_report(db, user, report_id))
    db.commit()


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
        saved = reports.save_disclosure(db, report, code, body.values)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from None
    filled, required = reports.completeness(report)[code.upper()]
    return {"errors": saved.errors, "notes": saved.notes, "filled": filled, "required": required, "checks": reports.rule_checks(report)}


@router.get("/reports/{report_id}/export.md", response_class=PlainTextResponse)
def export(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    filename = f"vsme-report-{reports.file_slug(report.company.name)}-{report.year}.md"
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
    filename = f"vs-digital-template-{reports.file_slug(report.company.name)}-{report.year}.xlsx"
    return Response(
        content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def xbrl_report(request: Request, report: Report) -> ixbrl.Converted:
    """Convert the report with EFRAG's converter, or raise ConversionFailed with a reason for the user."""
    converter = ixbrl.Converter.from_env()
    if converter is None:
        raise ixbrl.ConversionFailed("This installation has no XBRL converter. Download the Excel template and use EFRAG's free converter.")
    plan = efrag_template.build_plan(reports.values(report), report.company.name, report.year)
    if f"{efrag_template.GENERAL}!E4" not in plan.cells:
        raise ixbrl.ConversionFailed("An XBRL report has to name the company by an identifier. Fill in the kind and the number under B1.")
    before = efrag_template.previous_plan(report)
    return request.app.state.conversions.get(
        converter, efrag_template.fill(efrag_template.TEMPLATE, plan.cells), ixbrl.key_for(plan.cells, before and before.cells),
        prior=efrag_template.fill(efrag_template.TEMPLATE, before.cells) if before else None,
    )


@router.get("/reports/{report_id}/export.xbrl.zip", dependencies=[Depends(limit_ai)])
def export_xbrl(report_id: int, request: Request, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """An XBRL report package with the Inline XBRL report, made and validated by EFRAG's converter. Takes half a minute."""
    report = owned_report(db, user, report_id)
    try:
        result = xbrl_report(request, report)
    except ixbrl.ConversionFailed as exc:
        raise HTTPException(422, str(exc)) from None
    filename = f"xbrl-report-{reports.file_slug(report.company.name)}-{report.year}.zip"
    return Response(result.package, media_type="application/zip", headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "X-XBRL-Valid": "yes" if result.valid else "no"})


# ----------------------------------------------------------------------------- sharing


class ShareIn(BaseModel):
    recipient: str = Field("", max_length=100, description="Who gets the link, for your own overview")
    days: int = 30
    scope: str = Field("full", description="'full', or 'cap' for only the datapoints of the value-chain cap (Annex II)")


def share_view(link) -> dict:
    return {"id": link.id, "recipient": link.recipient, "scope": link.scope, "url": f"{settings.public_base_url}/shared/{sharing.token(link)}",
            "expires_at": link.expires_at.isoformat(), "visits": link.visits}


@router.get("/reports/{report_id}/shares")
def list_shares(report_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    return [share_view(link) for link in sharing.active(owned_report(db, user, report_id))]


@router.post("/reports/{report_id}/shares", status_code=201)
def create_share(report_id: int, body: ShareIn, user: User = Depends(api_user), db: Session = Depends(get_db)):
    """A read-only link to this report for someone without an account."""
    try:
        return share_view(sharing.create(db, owned_report(db, user, report_id), body.recipient, body.days, body.scope))
    except sharing.SharingError as exc:
        raise HTTPException(422, str(exc)) from None


@router.delete("/reports/{report_id}/shares/{link_id}", status_code=204)
def withdraw_share(report_id: int, link_id: int, user: User = Depends(api_user), db: Session = Depends(get_db)):
    if not sharing.withdraw(db, owned_report(db, user, report_id), link_id):
        raise HTTPException(404, "Link not found.")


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
    sector, country = ("", "country not given") if reports.profile_is_confidential(report) else (report.company.sector, report.company.country)
    draft_request = DraftRequest(
        report.company.name, sector, country, report.year, disclosure.code, lines, derived, gaps, report.language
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

    usage_id = billing.reserve(db, user, "draft").id
    sessions = request.app.state.db.sessions

    def generate() -> Iterator[str]:
        parts: list[str] = []
        try:
            for chunk in ai.stream_draft(draft_request):
                parts.append(chunk)
                yield sse({"type": "token", "text": chunk})
        except Exception:
            log.exception("draft %s of report %s failed", disclosure.code, report_id)
            with sessions() as session:
                billing.refund(session, usage_id)
            yield sse({"type": "error", "message": AI_FAILED})
            return
        text = "".join(parts).strip()
        if not text:  # an empty draft would be counted, stored and replayed from the cache on every retry
            log.warning("draft %s of report %s came back empty", disclosure.code, report_id)
            with sessions() as session:
                billing.refund(session, usage_id)
            yield sse({"type": "error", "message": AI_FAILED})
            return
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


class AIFailed(Exception):
    """The model provider did not answer. The details are in the log, not on the page."""


def run_review(db: Session, request: Request, user: User, report: Report) -> dict:
    ai: AIService = request.app.state.ai
    _ = ai.model  # a missing API key raises LLMConfigError here, before anything is counted
    usage_id = billing.reserve(db, user, "review").id

    def read(code: str) -> str:
        lines, derived, gaps = reports.disclosure_inputs(report, code)
        return describe_for_review(code, lines, derived, gaps)

    try:
        result = ai.review(read)
    except Exception as exc:
        log.exception("review of report %s failed", report.id)
        billing.refund(db, usage_id)
        raise AIFailed(AI_FAILED) from exc
    billing.set_usage(db.get(UsageEvent, usage_id), result.input_tokens, result.output_tokens)
    db.commit()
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
    except AIFailed as exc:
        raise HTTPException(502, str(exc)) from None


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
