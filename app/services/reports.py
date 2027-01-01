"""Business logic for reports: saving datapoints, completeness, derived metrics, checks, export."""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import emissions, vsme
from ..models import Datapoint, Draft, Report
from . import template_lists

PROMPT_VERSION = "draft-v3"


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
        if field.kind == "country":
            name = template_lists.country(text)
            return (name, None, None) if name else (None, f"{field.label}: '{text[:40]}' is not in the list of countries", None)
        if field.kind == "waste":
            code = template_lists.waste(text)
            return (code, None, None) if code else (None, f"{field.label}: '{text[:40]}' is not a six-digit code in the European List of Waste", None)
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
    if field.maximum is not None and number > field.maximum:
        return None, f"{field.label}: cannot be more than {format_number(field.maximum)}", None
    return plain_number(number), None, note


# ----------------------------------------------------------------------------- tables

Row = dict[str, str]


def rows(report_values: Mapping[str, str], key: str) -> list[Row]:
    """The rows of a table field. Text from before the field became a table comes back as one row."""
    stored = report_values.get(key, "")
    if not stored:
        return []
    try:
        table = json.loads(stored)
    except ValueError:
        table = None
    if isinstance(table, list):
        return [row for row in table if isinstance(row, dict)]
    code, _, name = key.partition(".")
    field = next(f for f in vsme.get(code).fields if f.key == name)
    column = next((c.key for c in field.columns if c.kind == "text"), None)
    return [{column: stored}] if column else []


def typed_rows(field: vsme.Field, form: Mapping[str, object]) -> list[dict[str, object]]:
    """The rows of a table as they were sent: a list from the API, or 'waste.0.amount' fields from the form."""
    sent = form.get(field.key)
    if isinstance(sent, list):
        return [row if isinstance(row, dict) else {} for row in sent]
    found: dict[int, dict[str, object]] = {}
    columns = {c.key for c in field.columns}
    for name, value in form.items():
        match = re.fullmatch(rf"{re.escape(field.key)}\.(\d{{1,4}})\.(\w+)", name)
        if match and match.group(2) in columns:
            found.setdefault(int(match.group(1)), {})[match.group(2)] = value
    return [found[n] for n in sorted(found) if not all(_is_blank(v) for v in found[n].values())]


def _is_blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def read_rows(field: vsme.Field, sent: list[dict[str, object]], stored: list[Row]) -> tuple[list[Row], str | None, str | None]:
    """Validate a table. Returns (rows, error, note); empty rows are dropped."""
    result, errors, notes = [], [], []
    for n, raw in enumerate((r for r in sent if not all(_is_blank(v) for v in r.values())), start=1):
        row: Row = {}
        for column in field.columns:
            typed = raw.get(column.key)
            if isinstance(typed, str) and typed.strip() and typed.strip() in {r.get(column.key) for r in stored}:
                row[column.key] = typed.strip()  # as the form showed it: 12.375 must not come back as 12375
                continue
            value, error, note = read_value(column, typed)
            if error:
                errors.append(f"Row {n}, {error}")
            elif value is not None:
                row[column.key] = value
            elif column.required:
                errors.append(f"Row {n}, {column.label}: fill this in")
            if note:
                notes.append(f"Row {n}, {column.label}: {note}")
        result.append(row)
    if len(result) > vsme.MAX_ROWS:
        errors.append(f"{field.label}: at most {vsme.MAX_ROWS} rows")
    if not errors:
        errors += TABLE_CHECKS.get(field.key, lambda _: [])(result)
    return result, "; ".join(errors[:5]) or None, "; ".join(notes[:5]) or None


def _check_waste(table: list[Row]) -> list[str]:
    errors = [f"Row {n}: recycled and prepared for reuse add up to more than 100%" for n, r in enumerate(table, start=1) if float(r["recycled_pct"]) + float(r["reuse_pct"]) > 100]
    codes = [r["type"] for r in table]
    return errors + [f"Waste code {code} occurs twice; add the amounts up in one row" for code in sorted({c for c in codes if codes.count(c) > 1})]


def _check_countries(table: list[Row]) -> list[str]:
    names = [r["country"] for r in table]
    return [f"{name} occurs twice; use one row per country" for name in sorted({c for c in names if names.count(c) > 1})]


OTHER_POLLUTANTS = 11  # rows in the template for pollutants that are not on the European list
POLLUTANT_AMOUNTS = ("air_kg", "water_kg", "soil_kg")


def _check_pollutants(table: list[Row]) -> list[str]:
    for row in table:
        row["name"] = template_lists.pollutant(row["name"]) or row["name"]
    errors = [f"Row {n}: enter the amount to air, water or soil" for n, r in enumerate(table, start=1) if not any(key in r for key in POLLUTANT_AMOUNTS)]
    names = [r["name"] for r in table]
    errors += [f"{name} occurs twice; use one row per pollutant" for name in sorted({c for c in names if names.count(c) > 1})]
    if (others := sum(template_lists.pollutant(name) is None for name in names)) > OTHER_POLLUTANTS:
        errors.append(f"{others} pollutants are not on the European list; the template has room for {OTHER_POLLUTANTS}. Check their spelling against the suggestions")
    return errors


TABLE_CHECKS = {"pollutants": _check_pollutants, "waste": _check_waste, "by_country": _check_countries}


def row_text(field: vsme.Field, row: Row) -> str:
    """One row as text for a draft, an export or a reader: 'Waste code: 20 01 08 (Biodegradable ...); Amount: 14 tonnes; ...'."""
    parts = []
    for column in field.columns:
        value = row.get(column.key)
        if value is None or column.key == "unit":
            continue
        if column.kind == "number":
            value = with_unit(format_number(float(value)), column.unit or (row.get("unit", "") if column.key == "amount" else ""))
        elif column.kind == "waste":
            value = f"{value} ({template_lists.waste_name(value)}, {'hazardous' if template_lists.wastes()[value][1] else 'non-hazardous'})"
        parts.append(f"{column.label}: {value}")
    return "; ".join(parts)


def values(report: Report) -> dict[str, str]:
    return {dp.key: dp.value for dp in report.datapoints}


def data(report: Report) -> dict[str, object]:
    """The datapoints for a machine to read: tables as lists instead of the text they are stored as."""
    v = values(report)
    tables = {f"{d.code}.{f.key}" for d in vsme.BASIC_MODULE for f in d.fields if f.kind == "table"}
    return {key: rows(v, key) if key in tables else value for key, value in v.items()}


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
        if field.kind == "table" and not isinstance(raw, list) and not _is_blank(raw):
            value, error, note = None, f"{field.label}: send a list with one object per row", None
        elif field.kind == "table":
            table, error, note = read_rows(field, typed_rows(field, form), rows({key: existing[key].value} if key in existing else {}, key))
            value = json.dumps(table, ensure_ascii=False) if table else None
        elif key in existing and isinstance(raw, str) and raw.strip() == existing[key].value:
            continue  # untouched: a stored 12.375 must not come back as 12375 on the next save
        else:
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


def headcount(report_values: dict[str, str]) -> int | None:
    employees = number(report_values, "B1.employees")
    return None if employees is None else int(employees)


def omitted_sections(report_values: Mapping[str, str]) -> list[str]:
    """The sections the company leaves out as confidential."""
    chosen = [row.get("section", "") for row in rows(report_values, "B1.omitted")]
    return [section for section in vsme.OMITTABLE if section in chosen]


def omitted_keys(report_values: Mapping[str, str]) -> set[str]:
    return {key for section in omitted_sections(report_values) for key in vsme.OMITTABLE[section][0]}


def profile_is_confidential(report: Report) -> bool:
    """Then the country and sector the company was registered with stay out of shared pages and drafts too."""
    return "B1.country" in omitted_keys(values(report))


def published(report_values: dict[str, str]) -> dict[str, str]:
    """What may leave the app: everything except the confidential sections."""
    hidden = omitted_keys(report_values)
    return {key: value for key, value in report_values.items() if key not in hidden} if hidden else report_values


def required_fields(disclosure: vsme.Disclosure, report_values: Mapping[str, str]) -> list[vsme.Field]:
    """Some datapoints are voluntary for very small companies. As long as the headcount is unknown, all count.
    A section that is left out as confidential is not missing."""
    employees, hidden = headcount(report_values), omitted_keys(report_values)
    return [f for f in disclosure.fields if f.required and (employees is None or employees >= f.min_employees) and f"{disclosure.code}.{f.key}" not in hidden]


def missing(report_values: dict[str, str], disclosure: vsme.Disclosure) -> list[vsme.Field]:
    return [f for f in required_fields(disclosure, report_values) if f"{disclosure.code}.{f.key}" not in report_values]


def completeness(report: Report) -> dict[str, tuple[int, int]]:
    """Per disclosure: (required fields filled, required fields)."""
    report_values = values(report)
    result = {}
    for disclosure in vsme.BASIC_MODULE:
        required = required_fields(disclosure, report_values)
        filled = sum(1 for f in required if f"{disclosure.code}.{f.key}" in report_values)
        result[disclosure.code] = (filled, len(required))
    return result


def overall_completeness(report: Report) -> int:
    parts = completeness(report).values()
    total = sum(t for _, t in parts)
    return round(100 * sum(f for f, _ in parts) / total) if total else 0


def derived_metrics(report: Report) -> dict[str, Metric]:
    return metrics(values(report))


def metrics(v: dict[str, str]) -> dict[str, Metric]:
    result: dict[str, Metric] = {}
    electricity, fuels = number(v, "B3.electricity_mwh"), number(v, "B3.fuels_mwh")
    if electricity is not None and fuels is not None:
        total = electricity + fuels
        result["energy_total"] = Metric("Total energy consumption", total, "MWh")
        renewable = (number(v, "B3.electricity_renewable_mwh") or 0) + (number(v, "B3.fuels_renewable_mwh") or 0)
        if total and ("B3.electricity_renewable_mwh" in v or "B3.fuels_renewable_mwh" in v):
            result["energy_renewable"] = Metric("Renewable energy", renewable, "MWh")
            result["renewable_share"] = Metric("Renewable share of energy", round(100 * renewable / total, 1), "%")
    scope1, scope2 = number(v, "B3.scope1_tco2e"), number(v, "B3.scope2_location_tco2e")
    if scope1 is not None and scope2 is not None:
        gross = scope1 + scope2
        result["ghg_total"] = Metric("Gross Scope 1 and 2 emissions", gross, "tCO2e")
        turnover = number(v, "B1.turnover_eur")
        if turnover:
            result["ghg_intensity"] = Metric("GHG intensity (extra, the standard does not ask for it)", round(gross / (turnover / 1_000_000), 2), "tCO2e per million EUR turnover")
    female, male = number(v, "B8.employees_female"), number(v, "B8.employees_male")
    if female is not None and male is not None:
        people = female + male + (number(v, "B8.employees_other") or 0)
        result["workforce_total"] = Metric("Employees counted in B8", people, "headcount")
        if people:
            result["female_share"] = Metric("Share of women in the workforce", round(100 * female / people, 1), "%")
    result |= _waste_metrics(rows(v, "B7.waste"))
    employees, accidents, basis = number(v, "B1.employees"), number(v, "B9.recordable_accidents"), number(v, "B9.accident_rate_basis")
    if employees and accidents is not None and basis:  # the template's formula: its hours per full-time worker cancel out
        result["accident_rate"] = Metric(f"Rate of recordable accidents per {basis:.0f} full-time workers", round(accidents / employees * basis, 2), "")
    male_pay, female_pay = number(v, "B10.hourly_pay_male_eur"), number(v, "B10.hourly_pay_female_eur")
    if male_pay and female_pay is not None:
        result["pay_gap"] = Metric("Gender pay gap (men minus women, as a share of men's pay)", round(100 * (male_pay - female_pay) / male_pay, 1), "%")
    covered, hours = number(v, "B10.employees_covered"), number(v, "B10.training_hours")
    if employees and covered is not None:
        result["coverage"] = Metric("Employees covered by collective agreements", round(100 * covered / employees, 1), "%")
    if employees and hours is not None:
        result["training"] = Metric("Average training hours", round(hours / employees, 1), "hours per employee")
    return result


def _waste_metrics(table: list[Row]) -> dict[str, Metric]:
    """Totals by weight, as the standard asks. Waste measured in m3 is not converted: that needs its density."""
    tonnes = {"tonnes": 1.0, "kg": 0.001}
    weighed = [(float(r["amount"]) * tonnes[r["unit"]], template_lists.wastes()[r["type"]][1], (float(r["recycled_pct"]) + float(r["reuse_pct"])) / 100)
               for r in table if r["unit"] in tonnes]
    if not weighed:
        return {}
    hazardous, total = sum(t for t, danger, _ in weighed if danger), sum(t for t, _, _ in weighed)
    metrics = {
        "waste_hazardous": Metric("Hazardous waste", round(hazardous, 3), "tonnes"),
        "waste_non_hazardous": Metric("Non-hazardous waste", round(total - hazardous, 3), "tonnes"),
    }
    if total:
        metrics["waste_diverted"] = Metric("Waste recycled or prepared for reuse", round(100 * sum(t * share for t, _, share in weighed) / total, 1), "%")
    return metrics


METRICS_BY_DISCLOSURE = {
    "B3": ("energy_total", "energy_renewable", "renewable_share", "ghg_total", "ghg_intensity"),
    "B7": ("waste_hazardous", "waste_non_hazardous", "waste_diverted"),
    "B8": ("workforce_total", "female_share"),
    "B9": ("accident_rate",),
    "B10": ("pay_gap", "coverage", "training"),
}

# Values from B1 that a section needs as context, e.g. turnover behind the GHG intensity.
CONTEXT_FROM_B1 = {"B3": ("turnover_eur",), "B8": ("employees",), "B9": ("employees",), "B10": ("employees",)}


def _differs(a: float, b: float) -> bool:
    """Not the same number, apart from how a computer adds decimals: 0.1 + 0.2 is 0.3."""
    return not math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-9)


def is_link(text: str) -> bool:
    """The three beginnings the template accepts."""
    return text.lower().startswith(("https://", "http://", "www."))


def rule_checks(report: Report) -> list[str]:
    """Deterministic consistency checks, shown for free on the report page."""
    v = values(report)
    issues = []
    employees = number(v, "B1.employees")
    permanent, temporary = number(v, "B8.employees_permanent"), number(v, "B8.employees_temporary")
    if employees is not None and permanent is not None and temporary is not None and _differs(permanent + temporary, employees):
        issues.append(f"B8: permanent plus temporary employees ({format_number(permanent + temporary)}) differs from the headcount in B1 ({format_number(employees)}).")
    workforce = derived_metrics(report).get("workforce_total")
    if employees is not None and workforce and _differs(workforce.value, employees):
        issues.append(f"B8: employees by gender ({format_number(workforce.value)}) differs from the headcount in B1 ({format_number(employees)}).")
    for part in ("electricity", "fuels"):
        total, renewable = number(v, f"B3.{part}_mwh"), number(v, f"B3.{part}_renewable_mwh")
        if total is not None and renewable is not None and renewable > total:
            issues.append(f"B3: renewable {part} ({format_number(renewable)} MWh) is more than total {part} ({format_number(total)} MWh).")
    if number(v, "B3.fuels_mwh") == 0 and (number(v, "B3.scope1_tco2e") or 0) > 0:
        issues.append("B3: Scope 1 emissions without any fuel use; check refrigerant leaks or the fuel figure.")
    if (number(v, "B3.electricity_mwh") or 0) > 0 and number(v, "B3.scope2_location_tco2e") == 0:
        issues.append("B3: location-based Scope 2 is zero although electricity is used; it uses the grid average, also with a green contract.")
    issues += unit_checks(v, report.year)
    if v.get("B1.identifier_scheme") == "LEI" and "B1.identifier" in v and not valid_lei(v["B1.identifier"]):
        issues.append("B1: the LEI is not valid. It has 20 characters, and its last two check the rest; compare it with your registration.")
    issues += _workforce_checks(v, employees)
    issues += _water_checks(v)
    sites = len(rows(v, "B1.sites"))
    for row in rows(v, "B5.nature_sites"):
        if not 1 <= float(row["site"]) <= sites or not float(row["site"]).is_integer():
            issues.append(f"B5: site {format_number(float(row['site']))} is not a row in the list of sites in B1, which has {sites}.")
    if v.get("B1.basis") == "Consolidated" and not rows(v, "B1.subsidiaries") and "B1.subsidiaries" not in omitted_keys(v):
        issues.append("B1: a consolidated report lists the subsidiaries with their registered addresses.")
    if v.get("B1.basis") == "Individual" and rows(v, "B1.subsidiaries"):
        issues.append("B1: subsidiaries are listed, but the report is on an individual basis.")
    if omitted_sections(v) and (old := [code for code, draft in _latest(report.drafts).items() if _outdated(report, draft)]):
        issues.append(f"{', '.join(old)}: the text was written before the data or the confidential sections changed, so it stays out of the exports and shared links. Write it again.")
    pollutants, link = rows(v, "B4.pollutants"), v.get("B4.public_report")
    if v.get("B4.pollution_reporting_required") == "yes":
        if bool(pollutants) == bool(link):
            issues.append("B4: give either the pollutants with their amounts or a link to the public report" + (", not both." if link else "."))
        elif any(not any(key in row for key in POLLUTANT_AMOUNTS) for row in pollutants):
            issues.append("B4: enter each pollutant on its own row, with its amount to air, water or soil in kilograms.")
        if link and not is_link(link):
            issues.append("B4: the link to the public report has to start with https://, http:// or www.")
    elif pollutants or link:
        issues.append("B4: pollutants are filled in, but the first question is not answered with yes, so they stay out of EFRAG's template.")
    if v.get("B5.has_sensitive_sites") == "yes" and not rows(v, "B5.nature_sites"):
        issues.append("B5: name the sites in or near a biodiversity-sensitive area, and that area.")
    if v.get("B2.has_measures") == "yes" and not rows(v, "B2.measures"):
        issues.append("B2: choose the topics your practices, policies or initiatives are about.")
    return issues


def _workforce_checks(v: dict[str, str], employees: float | None) -> list[str]:
    issues = []
    covered = number(v, "B10.employees_covered")
    if employees is not None and covered is not None and covered > employees:
        issues.append(f"B10: more employees under a collective agreement ({format_number(covered)}) than the headcount in B1 ({format_number(employees)}).")
    abroad = rows(v, "B8.by_country")
    if employees is not None and abroad and _differs(total := sum(float(r["employees"]) for r in abroad), employees):
        issues.append(f"B8: employees by country ({format_number(total)}) differs from the headcount in B1 ({format_number(employees)}).")
    if number(v, "B9.recordable_accidents") and "B9.accident_rate_basis" not in v:
        issues.append("B9: choose whether to report the accident rate per 100 or per 500 full-time workers.")
    if v.get("B10.pay_gap_required") == "yes" and not {"B10.hourly_pay_male_eur", "B10.hourly_pay_female_eur"} <= v.keys():
        issues.append("B10: you are obliged to report the gender pay gap; enter the average hourly pay of men and women.")
    return issues


def _water_checks(v: dict[str, str]) -> list[str]:
    withdrawal, consumption, stress = (number(v, f"B6.{k}") for k in ("water_withdrawal_m3", "water_consumption_m3", "water_consumption_stress_m3"))
    issues = []
    if withdrawal is not None and consumption is not None and consumption > withdrawal:
        issues.append(f"B6: water consumption ({format_number(consumption)} m3) is more than withdrawal ({format_number(withdrawal)} m3).")
    if consumption is not None and stress is not None and stress > consumption:
        issues.append(f"B6: consumption at sites with water stress ({format_number(stress)} m3) is more than total consumption ({format_number(consumption)} m3).")
    if v.get("B6.water_intensive") == "yes" and consumption is None:
        issues.append("B6: enter the water consumption of your water-intensive processes.")
    return issues


def valid_lei(code: str) -> bool:
    """ISO 17442: 18 characters and two check digits, modulo 97 over the letters as numbers (A = 10)."""
    code = code.replace(" ", "").upper()
    return re.fullmatch(r"[A-Z0-9]{18}\d{2}", code) is not None and int("".join(str(int(ch, 36)) for ch in code)) % 97 == 1


# Emissions per MWh that no common fuel or European grid reaches. For comparison: the calculator's own
# factors give about 0.20 t/MWh for natural gas, 0.25 for diesel and 0.22 for the Dutch grid.
MAX_FUEL_T_PER_MWH = 0.5
MAX_GRID_T_PER_MWH = 1.2


def unit_checks(v: dict[str, str], year: int = 2025) -> list[str]:
    """Mistakes of a factor of a thousand: kWh typed as MWh, kilograms as tonnes, turnover in thousands."""
    issues = []
    fuels, scope1 = number(v, "B3.fuels_mwh"), number(v, "B3.scope1_tco2e")
    if fuels and scope1 is not None:
        intensity = scope1 / fuels
        if intensity > MAX_FUEL_T_PER_MWH:
            issues.append(f"B3: Scope 1 is {format_number(intensity)} tCO2e per MWh of fuel; natural gas gives about {_factor('gas_m3', year)}. "
                          "Check the units, or explain other sources such as refrigerants or processes.")
        elif 0 < intensity < 0.02 and not number(v, "B3.fuels_renewable_mwh"):
            issues.append(f"B3: Scope 1 is only {format_number(intensity)} tCO2e per MWh of fuel; natural gas gives about {_factor('gas_m3', year)}. "
                          "Check whether fuel use was entered in kWh, or whether most of it is purchased heat.")
    electricity, scope2 = number(v, "B3.electricity_mwh"), number(v, "B3.scope2_location_tco2e")
    if electricity and scope2 is not None and scope2 / electricity > MAX_GRID_T_PER_MWH:
        issues.append(f"B3: Scope 2 is {format_number(scope2 / electricity)} tCO2e per MWh of electricity; the Dutch grid average is {_factor('electricity_kwh', year)}. "
                      "Check whether emissions were entered in kilograms.")
    turnover, employees = number(v, "B1.turnover_eur"), number(v, "B1.employees")
    if turnover and employees and turnover / employees < 1000:
        issues.append(f"B1: turnover is EUR {format_number(turnover / employees)} per employee. Enter the full amount in euros, not in thousands.")
    return issues


def _factor(key: str, year: int) -> str:
    carrier = next(c for c in emissions.carriers(year) if c.key == key)
    return format_number(round(carrier.kg_co2e_per_unit / (carrier.mj_per_unit / 3.6), 2))


# ----------------------------------------------------------------------------- AI inputs and export


@dataclass
class Line:
    key: str
    label: str
    value: str
    before: str = ""  # how this figure reads next to the figure of a later year; empty for what is not a figure

    @property
    def text(self) -> str:
        return f"{self.label}: {self.value}"


# Tables with amounts, which are compared with last year per pollutant, type of waste, material or country (their first column).
COMPARED_TABLES = ("pollutants", "waste", "materials", "by_country")


def disclosure_inputs(report: Report, code: str) -> tuple[list[str], list[str], list[str]]:
    """(data lines, derived metric lines, missing labels) for one disclosure. Confidential sections are not in it."""
    lines, derived = _lines(published(values(report)), code)
    return [line.text for line in lines], [line.text for line in derived], [f.label for f in missing(values(report), vsme.get(code))]


def _lines(v: dict[str, str], code: str) -> tuple[list[Line], list[Line]]:
    disclosure = vsme.get(code)
    lines = []
    for field in disclosure.fields:
        key = f"{disclosure.code}.{field.key}"
        if key in v:
            value = v[key]
            if field.kind == "table":
                lines += _table_lines(field, key, rows(v, key))
                continue
            if field.kind == "number":
                value = format_number(float(value))
            value = with_unit(value, field.unit)
            lines.append(Line(key, field.label, value, value if field.kind == "number" else ""))
    b1 = vsme.get("B1")
    for key in CONTEXT_FROM_B1.get(disclosure.code, ()):
        field = next(f for f in b1.fields if f.key == key)
        if f"B1.{key}" in v:
            value = with_unit(format_number(float(v[f"B1.{key}"])), field.unit)
            lines.append(Line(f"B1.{key}", f"{field.label} (from B1)", value, value))
    calculated = metrics(v)
    derived = []
    for key in METRICS_BY_DISCLOSURE.get(disclosure.code, ()):
        if key in calculated:
            label, value = calculated[key].text().split(": ", 1)
            derived.append(Line(key, label, value, value))
    return lines, derived


def _table_lines(field: vsme.Field, key: str, table: list[Row]) -> list[Line]:
    result, seen = [], {}
    for n, row in enumerate(table, start=1):
        line = Line(f"{key}.{n}", f"{field.label}, row {n}", row_text(field, row))
        if field.key in COMPARED_TABLES:  # last year this material may have been on another row
            name = row.get(field.columns[0].key, "").strip().casefold()
            seen[name] = seen.get(name, 0) + 1
            line.key, line.before = f"{key}.{name}.{seen[name]}", line.value
        result.append(line)
    return result


def with_previous_year(lines: list[Line], before: list[Line]) -> list[tuple[str, str, str]]:
    """(label, value, last year's value). The standard asks for comparatives of figures from the second report on."""
    known = {line.key: line for line in before}
    result = []
    for line in lines:
        old = known.pop(line.key, None)
        previous = "" if not line.before else old.before if old else "not reported"
        if old and line.before and old.label.split(", row ")[0] != line.label.split(", row ")[0]:  # e.g. accidents per 500 workers last year and per 100 this year
            previous += f" ({old.label})"
        result.append((line.label, line.value, previous))
    # What was reported last year and is not in this year's report, such as a type of waste that is gone.
    return result + [(line.label.split(", row ")[0], "not reported", line.before) for line in known.values() if line.before]


def compared_rows(report: Report, code: str) -> list[tuple[str, str, str]]:
    """The rows of one disclosure for a reader: (label, value, last year's value or nothing)."""
    now, before = _lines(published(values(report)), code), previous_values(report)
    if not before:
        return [(line.label, line.value, "") for part in now for line in part]
    if not any(now):
        return []
    return [row for part, old in zip(now, _lines(before, code), strict=True) for row in with_previous_year(part, old)]


def capped_sections(report: Report) -> list[tuple[vsme.Disclosure, list[tuple[str, str]]]]:
    """The report cut down to the datapoints of the value-chain cap: (disclosure, [(label, value)]).

    With an unknown headcount the company is treated as one with 10 employees or fewer, which shows least.
    """
    v = published(values(report))
    metrics_, employees = metrics(v), headcount(values(report))
    allowed = vsme.CAP_ALWAYS | (vsme.CAP_FROM_11 if employees is not None and employees >= vsme.FROM_11 else {})
    sections = []
    for disclosure in vsme.BASIC_MODULE:
        fields = {f.key: f for f in disclosure.fields}
        found = []
        for key in allowed.get(disclosure.code, ()):
            if key in metrics_:
                found.append(tuple(metrics_[key].text().split(": ", 1)))
            elif key in fields and (value := v.get(f"{disclosure.code}.{key}")) is not None:
                field = fields[key]
                found.append((field.label, with_unit(format_number(float(value)) if field.kind == "number" else value, field.unit)))
        if disclosure.code in allowed:
            sections.append((disclosure, found))
    return sections


def capped_markdown(report: Report) -> str:
    out = [f"# Sustainability data {report.year}: {report.company.name}", "",
           "Limited to the datapoints a customer may ask a supplier for under the value-chain cap", "(Annex II of Delegated Regulation (EU) 2026/1560). Provided by the company, not audited.", ""]
    for disclosure, found in capped_sections(report):
        out += [f"## {disclosure.code} {disclosure.title}", ""]
        out += ["| Datapoint | Value |", "|---|---|", *(f"| {_cell(label)} | {_cell(value)} |" for label, value in found), ""] if found else ["*Not reported.*", ""]
    return "\n".join(out)


def input_hash(report: Report, code: str, model: str) -> str:
    lines, derived, gaps = disclosure_inputs(report, code)
    payload = json.dumps([PROMPT_VERSION, model, report.company.name, report.year, report.language, code, lines, derived, gaps]
                         + (["profile confidential"] if profile_is_confidential(report) else []))
    return hashlib.sha256(payload.encode()).hexdigest()


def latest_drafts(session: Session, report: Report) -> dict[str, Draft]:
    return _latest(session.scalars(select(Draft).where(Draft.report_id == report.id)))


def _latest(drafts: Iterable[Draft]) -> dict[str, Draft]:
    return {d.disclosure: d for d in sorted(drafts, key=lambda d: d.id)}  # later drafts overwrite earlier ones


def _outdated(report: Report, draft: Draft) -> bool:
    return draft.input_hash != input_hash(report, draft.disclosure, draft.model)


def published_drafts(session: Session, report: Report) -> dict[str, Draft]:
    """The drafts for an export or a shared link. With confidential sections, a text from before the last change
    stays out: it may still mention them."""
    drafts = latest_drafts(session, report)
    return {code: d for code, d in drafts.items() if not _outdated(report, d)} if omitted_sections(values(report)) else drafts


def previous_report(report: Report) -> Report | None:
    return next((r for r in report.company.reports if r.year == report.year - 1 and r.datapoints), None)


def previous_values(report: Report) -> dict[str, str]:
    """Last year's data for the comparatives, without what is confidential this year or was last year."""
    previous = previous_report(report)
    if previous is None:
        return {}
    hidden = omitted_keys(values(report))
    return {key: value for key, value in published(values(previous)).items() if key not in hidden}


def file_slug(name: str) -> str:
    """A company name as part of a file name, in plain ASCII: 'Łódź "BV"' -> 'odz-bv'."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_name.lower()).strip("-")[:80] or "company"


def _cell(text: str) -> str:
    """One Markdown table cell: no line breaks and no bare pipes."""
    return re.sub(r"\s*\n\s*", "<br>", text.strip()).replace("|", "\\|")


def export_markdown(session: Session, report: Report) -> str:
    company = report.company
    drafts = published_drafts(session, report)
    previous = previous_values(report)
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
        if previous and (lines or derived):
            out += [f"| Datapoint | {report.year} | {report.year - 1} |", "|---|---|---|"]
            out += ["| {} | {} | {} |".format(*map(_cell, row)) for row in compared_rows(report, disclosure.code)]
            out.append("")
        elif lines or derived:
            out += ["| Datapoint | Value |", "|---|---|"]
            out += ["| {} | {} |".format(*map(_cell, line.split(": ", 1))) for line in lines + derived]
            out.append("")
        if gaps:
            out += [f"*Not yet reported: {', '.join(gaps)}.*", ""]
    out.append("*Draft texts were written with AI assistance from the data above and should be reviewed before publication.*")
    return "\n".join(out)
