"""Business logic for reports: saving datapoints, completeness, derived metrics, checks, export."""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import vsme
from ..models import Datapoint, Draft, Report

PROMPT_VERSION = "draft-v2"


@dataclass
class Metric:
    label: str
    value: float
    unit: str

    def text(self) -> str:
        return f"{self.label}: {with_unit(format_number(self.value), self.unit)}"


def format_number(value: float) -> str:
    """Thousands separators, at most two decimals, no trailing zeros: 2,400,000 / 420.5 / 54.17."""
    text = f"{value:,.2f}"
    return text.rstrip("0").rstrip(".")


def with_unit(value: str, unit: str) -> str:
    if not unit:
        return value
    return f"{value}{unit}" if unit == "%" else f"{value} {unit}"


# ----------------------------------------------------------------------------- values


def parse_value(field: vsme.Field, raw: str | None) -> tuple[str | None, str | None]:
    """Normalise a form value. Returns (value or None if empty, error message or None)."""
    raw = (raw or "").strip()
    if field.kind == "bool":
        return ("yes" if raw.lower() in ("yes", "true", "on", "1", "ja") else "no" if raw else None), None
    if not raw:
        return None, None
    if field.kind == "number":
        text = raw.replace(" ", "").replace("\u00a0", "")
        if re.fullmatch(r"-?\d{1,3}(\.\d{3})+(,\d+)?", text):  # Dutch style 1.234,5
            text = text.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"-?\d+,\d+", text):  # 12,5
            text = text.replace(",", ".")
        else:
            text = text.replace(",", "")  # 1,234.5
        try:
            number = float(text)
        except ValueError:
            return None, f"{field.label}: '{raw}' is not a number"
        if number < 0:
            return None, f"{field.label}: cannot be negative"
        return (str(int(number)) if number.is_integer() else str(number)), None
    if field.kind == "choice" and raw not in field.choices:
        return None, f"{field.label}: choose one of {', '.join(field.choices)}"
    return raw[:4000], None


def values(report: Report) -> dict[str, str]:
    return {dp.key: dp.value for dp in report.datapoints}


def number(report_values: dict[str, str], key: str) -> float | None:
    try:
        return float(report_values[key])
    except (KeyError, ValueError):
        return None


def save_disclosure(session: Session, report: Report, code: str, form: dict[str, str]) -> dict[str, str]:
    """Validate and store the fields of one disclosure. Returns errors per field key."""
    disclosure = vsme.get(code)
    existing = {dp.key: dp for dp in report.datapoints}
    errors: dict[str, str] = {}
    for field in disclosure.fields:
        key = f"{disclosure.code}.{field.key}"
        value, error = parse_value(field, form.get(field.key))
        if error:
            errors[field.key] = error
            continue
        if value is None:
            if key in existing:
                session.delete(existing[key])
                report.datapoints.remove(existing[key])
        elif key in existing:
            existing[key].value = value
        else:
            report.datapoints.append(Datapoint(key=key, value=value))
    session.commit()
    session.refresh(report)
    return errors


# ----------------------------------------------------------------------------- analysis


def headcount(report_values: dict[str, str]) -> int:
    return int(number(report_values, "B1.employees") or 0)


def required_fields(disclosure: vsme.Disclosure, employees: int) -> list[vsme.Field]:
    return [f for f in disclosure.fields if f.required and employees >= f.min_employees]


def missing(report_values: dict[str, str], disclosure: vsme.Disclosure) -> list[vsme.Field]:
    employees = headcount(report_values)
    return [f for f in required_fields(disclosure, employees) if f"{disclosure.code}.{f.key}" not in report_values]


def completeness(report: Report) -> dict[str, tuple[int, int]]:
    """Per disclosure: (required fields filled, required fields)."""
    report_values = values(report)
    employees = headcount(report_values)
    result = {}
    for disclosure in vsme.BASIC_MODULE:
        required = required_fields(disclosure, employees)
        filled = sum(1 for f in required if f"{disclosure.code}.{f.key}" in report_values)
        result[disclosure.code] = (filled, len(required))
    return result


def overall_completeness(report: Report) -> int:
    parts = completeness(report).values()
    total = sum(t for _, t in parts)
    return round(100 * sum(f for f, _ in parts) / total) if total else 0


def derived_metrics(report: Report) -> dict[str, Metric]:
    v = values(report)
    metrics: dict[str, Metric] = {}
    electricity, fuels = number(v, "B3.electricity_mwh"), number(v, "B3.fuels_mwh")
    if electricity is not None and fuels is not None:
        total = electricity + fuels
        metrics["energy_total"] = Metric("Total energy consumption", total, "MWh")
        renewable = (number(v, "B3.electricity_renewable_mwh") or 0) + (number(v, "B3.fuels_renewable_mwh") or 0)
        if total and ("B3.electricity_renewable_mwh" in v or "B3.fuels_renewable_mwh" in v):
            metrics["energy_renewable"] = Metric("Renewable energy", renewable, "MWh")
            metrics["renewable_share"] = Metric("Renewable share of energy", round(100 * renewable / total, 1), "%")
    scope1, scope2 = number(v, "B3.scope1_tco2e"), number(v, "B3.scope2_location_tco2e")
    if scope1 is not None and scope2 is not None:
        gross = scope1 + scope2
        metrics["ghg_total"] = Metric("Gross Scope 1 and 2 emissions", gross, "tCO2e")
        turnover = number(v, "B1.turnover_eur")
        if turnover:
            metrics["ghg_intensity"] = Metric("GHG intensity", round(gross / (turnover / 1_000_000), 2), "tCO2e per million EUR turnover")
    female, male = number(v, "B8.employees_female"), number(v, "B8.employees_male")
    if female is not None and male is not None:
        people = female + male + (number(v, "B8.employees_other") or 0)
        metrics["workforce_total"] = Metric("Employees counted in B8", people, "headcount")
        if people:
            metrics["female_share"] = Metric("Share of women in the workforce", round(100 * female / people, 1), "%")
    return metrics


METRICS_BY_DISCLOSURE = {"B3": ("energy_total", "energy_renewable", "renewable_share", "ghg_total", "ghg_intensity"), "B8": ("workforce_total", "female_share")}

# Values from B1 that a section needs as context, e.g. turnover behind the GHG intensity.
CONTEXT_FROM_B1 = {"B3": ("turnover_eur",), "B8": ("employees",), "B9": ("employees",), "B10": ("employees",)}


def rule_checks(report: Report) -> list[str]:
    """Deterministic consistency checks, shown for free on the report page."""
    v = values(report)
    issues = []
    employees = number(v, "B1.employees")
    permanent, temporary = number(v, "B8.employees_permanent"), number(v, "B8.employees_temporary")
    if employees is not None and permanent is not None and temporary is not None and permanent + temporary != employees:
        issues.append(f"B8: permanent plus temporary employees ({format_number(permanent + temporary)}) differs from the headcount in B1 ({format_number(employees)}).")
    workforce = derived_metrics(report).get("workforce_total")
    if employees is not None and workforce and workforce.value != employees:
        issues.append(f"B8: employees by gender ({format_number(workforce.value)}) differs from the headcount in B1 ({format_number(employees)}).")
    for part in ("electricity", "fuels"):
        total, renewable = number(v, f"B3.{part}_mwh"), number(v, f"B3.{part}_renewable_mwh")
        if total is not None and renewable is not None and renewable > total:
            issues.append(f"B3: renewable {part} ({format_number(renewable)} MWh) is more than total {part} ({format_number(total)} MWh).")
    if number(v, "B3.fuels_mwh") == 0 and (number(v, "B3.scope1_tco2e") or 0) > 0:
        issues.append("B3: Scope 1 emissions without any fuel use; check refrigerant leaks or the fuel figure.")
    if (number(v, "B3.electricity_mwh") or 0) > 0 and number(v, "B3.scope2_location_tco2e") == 0:
        issues.append("B3: location-based Scope 2 is zero although electricity is used; it uses the grid average, also with a green contract.")
    for key, label in (("B8.turnover_rate_pct", "Employee turnover rate"), ("B10.collective_bargaining_pct", "Collective bargaining coverage")):
        value = number(v, key)
        if value is not None and value > 100:
            issues.append(f"{key.split('.')[0]}: {label} is above 100%.")
    return issues


# ----------------------------------------------------------------------------- AI inputs and export


def disclosure_inputs(report: Report, code: str) -> tuple[list[str], list[str], list[str]]:
    """(data lines, derived metric lines, missing labels) for one disclosure."""
    disclosure = vsme.get(code)
    v = values(report)
    lines = []
    for field in disclosure.fields:
        key = f"{disclosure.code}.{field.key}"
        if key in v:
            value = v[key]
            if field.kind == "number":
                value = format_number(float(value))
            lines.append(f"{field.label}: {with_unit(value, field.unit)}")
    b1 = vsme.get("B1")
    for key in CONTEXT_FROM_B1.get(disclosure.code, ()):
        field = next(f for f in b1.fields if f.key == key)
        if f"B1.{key}" in v:
            lines.append(f"{field.label} (from B1): {with_unit(format_number(float(v[f'B1.{key}'])), field.unit)}")
    metrics = derived_metrics(report)
    derived = [metrics[k].text() for k in METRICS_BY_DISCLOSURE.get(disclosure.code, ()) if k in metrics]
    return lines, derived, [f.label for f in missing(v, disclosure)]


def input_hash(report: Report, code: str, model: str) -> str:
    lines, derived, gaps = disclosure_inputs(report, code)
    payload = json.dumps([PROMPT_VERSION, model, report.company.name, report.year, report.language, code, lines, derived, gaps])
    return hashlib.sha256(payload.encode()).hexdigest()


def latest_drafts(session: Session, report: Report) -> dict[str, Draft]:
    drafts = session.scalars(select(Draft).where(Draft.report_id == report.id).order_by(Draft.created_at)).all()
    return {d.disclosure: d for d in drafts}  # later drafts overwrite earlier ones


def export_markdown(session: Session, report: Report) -> str:
    company = report.company
    drafts = latest_drafts(session, report)
    out = [
        f"# Sustainability report {report.year}: {company.name}",
        "",
        "Prepared under the Basic Module of the EU Voluntary Standard for sustainability reporting (VSME).",
        f"Reporting completeness: {overall_completeness(report)}% of required datapoints.",
        "",
    ]
    for disclosure in vsme.BASIC_MODULE:
        out += [f"## {disclosure.code} {disclosure.title}", ""]
        draft = drafts.get(disclosure.code)
        if draft:
            out += [draft.text.strip(), ""]
        lines, derived, gaps = disclosure_inputs(report, disclosure.code)
        if lines or derived:
            out += ["| Datapoint | Value |", "|---|---|"]
            out += [f"| {line.split(': ', 1)[0]} | {line.split(': ', 1)[1]} |" for line in lines + derived]
            out.append("")
        if gaps:
            out += [f"*Not yet reported: {', '.join(gaps)}.*", ""]
    out.append("*Draft texts were written with AI assistance from the data above and should be reviewed before publication.*")
    return "\n".join(out)
