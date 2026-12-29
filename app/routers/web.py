"""Server-rendered pages (Jinja + HTMX). The draft stream itself comes from the JSON API."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from .. import emissions, vsme
from ..gateway import clear_session_cookie, get_db, limit_ai, limit_api, limit_login, optional_user, set_session_cookie, web_user
from ..llm import LLMConfigError
from ..models import Report, User
from ..services import accounts, billing, efrag_template, payments, reports
from .api import AIFailed, CompanyIn, ReportIn, create_company, create_report, owned_company, owned_report, run_review

router = APIRouter(dependencies=[Depends(limit_api)])


def render(request: Request, template: str, user: User | None, status_code: int = 200, **context) -> HTMLResponse:
    templates = request.app.state.templates
    plan_name = billing.plan_of(user).name if user else ""
    return templates.TemplateResponse(request, template, {"user": user, "plan_name": plan_name, **context}, status_code=status_code)


def login_response(request: Request, user: User, target: str = "/dashboard") -> RedirectResponse:
    response = RedirectResponse(target, status_code=303)
    set_session_cookie(request, response, user)
    return response


# Messages after a redirect. The address holds only the key, so a link cannot put its own text on the page.
MESSAGES = {
    "company": "Give the company a name of at most 200 characters; country and sector may not be much longer.",
    "company_limit": "Your plan does not allow another company.",
    "year": "Choose a reporting year between 2020 and 2100.",
    "year_exists": "This company already has a report for that year.",
    "report_deleted": "The report has been deleted.",
    "company_deleted": "The company and its reports have been deleted.",
    "password_changed": "Your password has been changed. Other devices have been logged out.",
}


def default_year(today: date | None = None) -> int:
    """Reports cover a finished year: until the summer that is last year, after it the current one."""
    today = today or date.today()
    return today.year if today.month >= 7 else today.year - 1


def card(report: Report, code: str, drafts: dict, saved: reports.Saved | None = None, form: dict | None = None) -> dict:
    disclosure = vsme.get(code)
    report_values = reports.values(report)
    employees = reports.headcount(report_values)
    filled, required = reports.completeness(report)[disclosure.code]
    errors, notes = (saved.errors, saved.notes) if saved else ({}, {})
    values = {f.key: report_values.get(f"{disclosure.code}.{f.key}", "") for f in disclosure.fields}
    values |= {key: (form or {}).get(key, "") for key in errors}  # a refused entry stays in the form, to correct it
    required_keys = {f.key for f in reports.required_fields(disclosure, employees)}
    return {
        "d": disclosure,
        "filled": filled,
        "required": required,
        "required_keys": required_keys,
        "values": values,
        "draft": drafts.get(disclosure.code),
        "errors": errors,
        "notes": notes,
        "opened": bool(errors or notes),
        "carriers": emissions.CARRIERS,
        "factor_year": emissions.FACTOR_YEAR,
        "factor_source": emissions.FACTOR_SOURCE,
    }


# ----------------------------------------------------------------------------- public pages and auth


@router.get("/", response_class=HTMLResponse)
def home(request: Request, user: User | None = Depends(optional_user)):
    if user:
        return RedirectResponse("/dashboard", status_code=303)
    return render(request, "landing.html", None, plans=billing.PLANS.values())


@router.get("/register", response_class=HTMLResponse)
def register_page(request: Request):
    return render(request, "auth.html", None, mode="register")


@router.post("/register", dependencies=[Depends(limit_login)])
def register(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    try:
        user = accounts.register(db, email, password)
    except HTTPException as exc:
        return render(request, "auth.html", None, status_code=exc.status_code, mode="register", error=exc.detail, email=email)
    return login_response(request, user)


@router.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    return render(request, "auth.html", None, mode="login")


@router.post("/login", dependencies=[Depends(limit_login)])
def login(request: Request, email: str = Form(...), password: str = Form(...), db: Session = Depends(get_db)):
    user = accounts.authenticate(request, db, email, password)
    if user is None:
        return render(request, "auth.html", None, status_code=401, mode="login", error="Wrong email or password.", email=email)
    return login_response(request, user)


@router.post("/logout")
def logout(request: Request):
    response = RedirectResponse("/", status_code=303)
    clear_session_cookie(request, response)
    return response


# ----------------------------------------------------------------------------- account


@router.get("/account", response_class=HTMLResponse)
def account_page(request: Request, message: str = "", user: User = Depends(web_user)):
    return render(request, "account.html", user, message=MESSAGES.get(message, ""))


@router.post("/account/password", dependencies=[Depends(limit_login)])
def account_password(request: Request, current: str = Form(...), new: str = Form(...), user: User = Depends(web_user), db: Session = Depends(get_db)):
    try:
        accounts.change_password(request, db, user, current, new)
    except HTTPException as exc:
        return render(request, "account.html", user, status_code=exc.status_code, password_error=exc.detail)
    return login_response(request, user, "/account?message=password_changed")  # a new session for this device


@router.post("/account/delete", dependencies=[Depends(limit_login)])
def account_delete(request: Request, password: str = Form(...), user: User = Depends(web_user), db: Session = Depends(get_db)):
    try:
        accounts.delete(request, db, user, password)
    except HTTPException as exc:
        return render(request, "account.html", user, status_code=exc.status_code, delete_error=exc.detail)
    response = RedirectResponse("/", status_code=303)
    clear_session_cookie(request, response)
    return response


# ----------------------------------------------------------------------------- dashboard


@router.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request, user: User = Depends(web_user), db: Session = Depends(get_db), message: str = ""):
    companies = [
        {"company": c, "reports": [{"report": r, "pct": reports.overall_completeness(r)} for r in sorted(c.reports, key=lambda r: -r.year)]}
        for c in user.companies
    ]
    return render(
        request,
        "dashboard.html",
        user,
        companies=companies,
        usage=billing.usage_summary(db, user),
        can_add_company=billing.can_add_company(db, user),
        message=MESSAGES.get(message, ""),
        default_year=default_year(),
    )


@router.post("/companies")
def add_company(name: str = Form(...), country: str = Form("Netherlands"), sector: str = Form(""), user: User = Depends(web_user), db: Session = Depends(get_db)):
    try:
        create_company(db, user, CompanyIn(name=name, country=country, sector=sector))
    except ValidationError:
        return RedirectResponse("/dashboard?message=company", status_code=303)
    except billing.QuotaExceeded:
        return RedirectResponse("/dashboard?message=company_limit", status_code=303)
    return RedirectResponse("/dashboard", status_code=303)


@router.post("/companies/{company_id}/reports")
def add_report(company_id: int, year: int = Form(...), user: User = Depends(web_user), db: Session = Depends(get_db)):
    try:
        report = create_report(db, owned_company(db, user, company_id), ReportIn(year=year).year)
    except ValidationError:
        return RedirectResponse("/dashboard?message=year", status_code=303)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return RedirectResponse("/dashboard?message=year_exists", status_code=303)
    return RedirectResponse(f"/reports/{report.id}", status_code=303)


@router.post("/companies/{company_id}/delete")
def remove_company(company_id: int, user: User = Depends(web_user), db: Session = Depends(get_db)):
    db.delete(owned_company(db, user, company_id))
    db.commit()
    return RedirectResponse("/dashboard?message=company_deleted", status_code=303)


@router.post("/reports/{report_id}/delete")
def remove_report(report_id: int, user: User = Depends(web_user), db: Session = Depends(get_db)):
    db.delete(owned_report(db, user, report_id))
    db.commit()
    return RedirectResponse("/dashboard?message=report_deleted", status_code=303)


# ----------------------------------------------------------------------------- report editor


@router.get("/reports/{report_id}", response_class=HTMLResponse)
def report_page(report_id: int, request: Request, user: User = Depends(web_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    drafts = reports.latest_drafts(db, report)
    return render(
        request,
        "report.html",
        user,
        report=report,
        cards=[card(report, d.code, drafts) for d in vsme.BASIC_MODULE],
        overall=reports.overall_completeness(report),
        checks=reports.rule_checks(report),
        usage=billing.usage_summary(db, user),
        efrag=efrag_template.build_plan(reports.values(report), report.company.name, report.year),
        efrag_version=efrag_template.TEMPLATE_VERSION,
    )


@router.post("/reports/{report_id}/language")
def report_language(report_id: int, language: str = Form(...), user: User = Depends(web_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    if language in ("en", "nl"):
        report.language = language
        db.commit()
    return RedirectResponse(f"/reports/{report_id}", status_code=303)


@router.post("/reports/{report_id}/disclosures/{code}", response_class=HTMLResponse)
async def save_card(report_id: int, code: str, request: Request, user: User = Depends(web_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    form = {k: str(v) for k, v in (await request.form()).items()}
    try:
        saved = reports.save_disclosure(db, report, code, form)
    except KeyError as exc:
        raise HTTPException(404, str(exc)) from None
    drafts = reports.latest_drafts(db, report)
    return render(
        request,
        "_card.html",
        user,
        report=report,
        c=card(report, code, drafts, saved, form),
        saved=not saved.errors,
        oob=True,
        overall=reports.overall_completeness(report),
        checks=reports.rule_checks(report),
    )


@router.post("/reports/{report_id}/energy-calculator", response_class=HTMLResponse)
async def energy_calculator(report_id: int, request: Request, user: User = Depends(web_user), db: Session = Depends(get_db)):
    """Bills to MWh and tCO2e. Shows the result; the user decides whether to use and save it."""
    report = owned_report(db, user, report_id)
    form = await request.form()
    quantities, errors = {}, []
    for carrier in emissions.CARRIERS:
        value, error = reports.parse_value(vsme.Field(carrier.key, carrier.label), str(form.get(carrier.key) or ""))
        if error:
            errors.append(error)
        elif value is not None:
            quantities[carrier.key] = float(value)
    if not errors and not quantities:
        errors.append("Fill in at least one quantity.")
    return render(
        request, "_calculator.html", user, report=report, error="; ".join(errors),
        result=None if errors else emissions.calculate(quantities), fmt=reports.format_number,
        factor_year=emissions.FACTOR_YEAR, factor_country=emissions.FACTOR_COUNTRY,
    )


@router.post("/reports/{report_id}/review", response_class=HTMLResponse, dependencies=[Depends(limit_ai)])
def review_panel(report_id: int, request: Request, user: User = Depends(web_user), db: Session = Depends(get_db)):
    report = owned_report(db, user, report_id)
    try:
        result, error = run_review(db, request, user, report), ""
    except (billing.QuotaExceeded, LLMConfigError, AIFailed) as exc:
        result, error = None, str(exc)
    return render(request, "_review.html", user, result=result, error=error)


# ----------------------------------------------------------------------------- billing


@router.get("/billing", response_class=HTMLResponse)
def billing_page(request: Request, checkout: str = "", user: User = Depends(web_user), db: Session = Depends(get_db)):
    return render(
        request,
        "billing.html",
        user,
        plans=billing.PLANS.values(),
        usage=billing.usage_summary(db, user),
        stripe=payments.StripeConfig.from_env() is not None,
        checkout=checkout,
    )


@router.post("/billing/plan")
def billing_change(plan: str = Form(...), user: User = Depends(web_user), db: Session = Depends(get_db)):
    if payments.StripeConfig.from_env() is None:  # demo mode only
        try:
            billing.change_plan(db, user, plan)
        except ValueError:
            pass
    return RedirectResponse("/billing", status_code=303)


@router.post("/billing/checkout")
def billing_checkout(user: User = Depends(web_user)):
    config = payments.StripeConfig.from_env()
    if config is None:
        return RedirectResponse("/billing", status_code=303)
    try:
        return RedirectResponse(payments.checkout_url(config, user), status_code=303)
    except payments.PaymentsError:
        return RedirectResponse("/billing?checkout=error", status_code=303)


@router.post("/billing/portal")
def billing_portal(user: User = Depends(web_user)):
    config = payments.StripeConfig.from_env()
    try:
        return RedirectResponse(payments.portal_url(config, user), status_code=303) if config else RedirectResponse("/billing", status_code=303)
    except payments.PaymentsError:
        return RedirectResponse("/billing?checkout=error", status_code=303)
