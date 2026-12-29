"""Business logic for reports: saving datapoints, completeness, derived metrics, checks, export."""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import emissions, vsme
from ..models import Datapoint, Draft, Report

PROMPT_VERSION = "draft-v2"


@dataclass
class Metric:
    label: str
    value: float
    unit: str

    def text(self) -> str:
        return f"{self.label}: {with_unit(format_number(self.value), self.unit)}"


def plain_number(value: float) -> str:
    """The shortest plain notation that reads back as the same number: 24, 420.5, 0.00001 (never 1e-05)."""
    text = format(Decimal(repr(float(value))), "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def format_number(value: float) -> str:
    """Thousands separators, at most two decimals, no trailing zeros: 2,400,000 / 420.5 / 54.17.

    Below 1, three significant digits are kept, so 0.125 stays 0.125 and 0.004 does not turn into 0.
    """
    if 0 < abs(value) < 1:
        return plain_number(float(f"{value:.3g}"))
    text = f"{value:,.2f}"
    return text.rstrip("0").rstrip(".")


def with_unit(value: str, unit: str) -> str:
    if not unit:
        return value
    return f"{value}{unit}" if unit == "%" else f"{value} {unit}"


# ----------------------------------------------------------------------------- values


MAX_NUMBER = 1e15
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_GROUPED = {",": re.compile(r"\d{1,3}(,\d{3})+"), ".": re.compile(r"\d{1,3}(\.\d{3})+")}


class NotANumber(ValueError):
    pass


def read_number(raw: str) -> tuple[float, str | None]:
    """Read a typed number in Dutch or English notation. Returns (number, note on how it was read).

    With both separators, the last one is the decimal mark: 1.234,5 and 1,234.5. A separator that occurs
    twice marks thousands: 2.400.000. One separator marks decimals, 420,5 or 0.125, except in front of
    exactly three digits, where the two notations clash. The app is made for Dutch companies, so 1.250 is
    read as 1250, and the form says so. 180,000 is refused: it is 180 in Dutch and 180000 in English, and a
    factor of a thousand is too much to guess.
    """
    text = re.sub(r"[\s\u00a0\u202f'’]", "", raw)
    if not re.fullmatch(r"\d[\d.,]*|[.,]\d+", text):
        raise NotANumber("is not a number")
    marks = [ch for ch in text if ch in ".,"]
    if not marks:
        return float(text), None
    last, other = marks[-1], "." if marks[-1] == "," else ","
    if other in marks:  # both kinds: the other one has to form proper groups of three
        whole, _, decimals = text.rpartition(last)
        if marks.count(last) > 1 or not _GROUPED[other].fullmatch(whole):
            raise NotANumber("is not a number")
        return float(f"{whole.replace(other, '')}.{decimals or '0'}"), None
    if len(marks) > 1:
        if not _GROUPED[last].fullmatch(text):
            raise NotANumber("is not a number")
        return float(text.replace(last, "")), None
    whole, _, decimals = text.partition(last)
    if len(decimals) == 3 and 1 <= len(whole) <= 3 and not whole.startswith("0"):
        if last == ",":
            small = whole if decimals == "000" else f"{whole},{decimals}0"
            raise NotANumber(f"can mean two things. Type {whole}{decimals} or {small}")
        return float(whole + decimals), f"Read as {whole}{decimals}. For a decimal number, type {whole},{decimals.rstrip('0') or '0'}."
    return float(f"{whole or '0'}.{decimals or '0'}"), None


def parse_value(field: vsme.Field, raw: object) -> tuple[str | None, str | None]:
    """Normalise a form value. Returns (value or None if empty, error message or None)."""
    value, error, _ = read_value(field, raw)
    return value, error


def read_value(field: vsme.Field, raw: object) -> tuple[str | None, str | None, str | None]:
    """Like parse_value, plus a note on how an ambiguous number was read.

    Text is read the way a person types it. A JSON number or boolean from the API is taken as it is.
    """
    if isinstance(raw, bool):
        raw = "yes" if raw else "no"
    if field.kind == "number" and isinstance(raw, (int, float)):
        try:
            number, note = float(raw), None
        except OverflowError:  # a JSON integer of hundreds of digits
            return None, f"{field.label}: this number is too large", None
    else:
        text = _CONTROL.sub("", str(raw if raw is not None else "")).strip()
        if not text:
            return None, None, None
        if field.kind == "bool":
            answer = {"yes": "yes", "true": "yes", "on": "yes", "1": "yes", "ja": "yes", "no": "no", "false": "no", "off": "no", "0": "no", "nee": "no"}
            if text.lower() not in answer:
                return None, f"{field.label}: answer yes or no", None
            return answer[text.lower()], None, None
        if field.kind == "choice":
            return (text, None, None) if text in field.choices else (None, f"{field.label}: choose one of {', '.join(field.choices)}", None)
        if field.kind == "text":
            return text[:4000], None, None
        if re.match(r"[-−–]\s*[\d.,]", text):
            return None, f"{field.label}: cannot be negative", None
        try:
            number, note = read_number(text)
        except NotANumber as exc:
            return None, f"{field.label}: '{text[:40]}' {exc}", None
    if not math.isfinite(number) or number > MAX_NUMBER:
        return None, f"{field.label}: this number is too large", None
    if number < 0:
        return None, f"{field.label}: cannot be negative", None
    return plain_number(number), None, note


def values(report: Report) -> dict[str, str]:
    return {dp.key: dp.value for dp in report.datapoints}


def number(report_values: dict[str, str], key: str) -> float | None:
    try:
        return float(report_values[key])
    except (KeyError, ValueError):
        return None


@dataclass
class Saved:
    errors: dict[str, str]  # per field key: not saved, and why
    notes: dict[str, str]  # per field key: saved, and how an ambiguous number was read


def save_disclosure(session: Session, report: Report, code: str, form: Mapping[str, object]) -> Saved:
    """Validate and store the fields of one disclosure."""
    disclosure = vsme.get(code)
    existing = {dp.key: dp for dp in report.datapoints}
    saved = Saved({}, {})
    for field in disclosure.fields:
        key = f"{disclosure.code}.{field.key}"
        raw = form.get(field.key)
        if key in existing and isinstance(raw, str) and raw.strip() == existing[key].value:
            continue  # untouched: a stored 12.375 must not come back as 12375 on the next save
        value, error, note = read_value(field, raw)
        if error:
            saved.errors[field.key] = error
            continue
        if note:
            saved.notes[field.key] = note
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
    return saved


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
    issues += unit_checks(v)
    if v.get("B1.identifier_scheme") == "LEI" and "B1.identifier" in v and not valid_lei(v["B1.identifier"]):
        issues.append("B1: the LEI is not valid. It has 20 characters, and its last two check the rest; compare it with your registration.")
    for key, label in (("B8.turnover_rate_pct", "Employee turnover rate"), ("B10.collective_bargaining_pct", "Collective bargaining coverage")):
        value = number(v, key)
        if value is not None and value > 100:
            issues.append(f"{key.split('.')[0]}: {label} is above 100%.")
    return issues


def valid_lei(code: str) -> bool:
    """ISO 17442: 18 characters and two check digits, modulo 97 over the letters as numbers (A = 10)."""
    code = code.replace(" ", "").upper()
    return re.fullmatch(r"[A-Z0-9]{18}\d{2}", code) is not None and int("".join(str(int(ch, 36)) for ch in code)) % 97 == 1


# Emissions per MWh that no common fuel or European grid reaches. For comparison: the calculator's own
# factors give about 0.20 t/MWh for natural gas, 0.25 for diesel and 0.22 for the Dutch grid.
MAX_FUEL_T_PER_MWH = 0.5
MAX_GRID_T_PER_MWH = 1.2


def unit_checks(v: dict[str, str]) -> list[str]:
    """Mistakes of a factor of a thousand: kWh typed as MWh, kilograms as tonnes, turnover in thousands."""
    issues = []
    fuels, scope1 = number(v, "B3.fuels_mwh"), number(v, "B3.scope1_tco2e")
    if fuels and scope1 is not None:
        intensity = scope1 / fuels
        if intensity > MAX_FUEL_T_PER_MWH:
            issues.append(f"B3: Scope 1 is {format_number(intensity)} tCO2e per MWh of fuel; natural gas gives about {_factor('gas_m3')}. "
                          "Check the units, or explain other sources such as refrigerants or processes.")
        elif 0 < intensity < 0.02 and not number(v, "B3.fuels_renewable_mwh"):
            issues.append(f"B3: Scope 1 is only {format_number(intensity)} tCO2e per MWh of fuel; natural gas gives about {_factor('gas_m3')}. "
                          "Check whether fuel use was entered in kWh, or whether most of it is purchased heat.")
    electricity, scope2 = number(v, "B3.electricity_mwh"), number(v, "B3.scope2_location_tco2e")
    if electricity and scope2 is not None and scope2 / electricity > MAX_GRID_T_PER_MWH:
        issues.append(f"B3: Scope 2 is {format_number(scope2 / electricity)} tCO2e per MWh of electricity; the Dutch grid average is {_factor('electricity_kwh')}. "
                      "Check whether emissions were entered in kilograms.")
    turnover, employees = number(v, "B1.turnover_eur"), number(v, "B1.employees")
    if turnover and employees and turnover / employees < 1000:
        issues.append(f"B1: turnover is EUR {format_number(turnover / employees)} per employee. Enter the full amount in euros, not in thousands.")
    return issues


def _factor(key: str) -> str:
    carrier = next(c for c in emissions.CARRIERS if c.key == key)
    return format_number(round(carrier.kg_co2e_per_unit / (carrier.mj_per_unit / 3.6), 2))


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


def file_slug(name: str) -> str:
    """A company name as part of a file name, in plain ASCII: 'Łódź "BV"' -> 'odz-bv'."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:80] or "company"


def _cell(text: str) -> str:
    """One Markdown table cell: no line breaks and no bare pipes."""
    return re.sub(r"\s*\n\s*", "<br>", text.strip()).replace("|", "\\|")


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
            out += ["| {} | {} |".format(*map(_cell, line.split(": ", 1))) for line in lines + derived]
            out.append("")
        if gaps:
            out += [f"*Not yet reported: {', '.join(gaps)}.*", ""]
    out.append("*Draft texts were written with AI assistance from the data above and should be reviewed before publication.*")
    return "\n".join(out)
