"""Fill EFRAG's official Voluntary Standard (VS) Digital Template with a report's datapoints.

EFRAG publishes the Digital Template and its Excel-to-XBRL converter under the MIT licence
(github.com/EFRAG-EU/Digital-Template-to-XBRL-Converter). The converter reads Excel named
ranges whose names are the local names of the XBRL elements, so filling the right input cells
is what makes a report convertible to Inline XBRL, the format banks and data hubs can ingest.

Values are written straight into the sheet XML instead of round-tripping the workbook through
openpyxl: openpyxl drops the template's data-validation and conditional-formatting extensions,
which would break its dropdowns and checks. Only input cells are written (a formula cell raises
TemplateError), every other part of the file is copied byte for byte, and the workbook is flagged
to recalculate when Excel opens it, so the template's totals and checks update on first open.
"""

from __future__ import annotations

import io
import re
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from . import reports

TEMPLATE_VERSION = "2.0.1"
TEMPLATE = Path(__file__).resolve().parent.parent / "data" / "efrag" / f"VS-Digital-Template-{TEMPLATE_VERSION}.xlsx"

NS = {
    "m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "rel": "http://schemas.openxmlformats.org/package/2006/relationships",
}

GENERAL = "General Information"


class TemplateError(Exception):
    pass


# ----------------------------------------------------------------------------- mapping


@dataclass
class Plan:
    """What goes into the template: cell targets, a readable list of what was filled, and what is left."""

    cells: dict[str, object] = field(default_factory=dict)
    filled: list[tuple[str, str, object]] = field(default_factory=list)  # (disclosure, label, value)
    to_complete: list[str] = field(default_factory=list)

    def put(self, target: str, value: object, disclosure: str | None = None, label: str | None = None) -> None:
        if value is None:
            return
        self.cells[target] = value
        if disclosure and label:
            self.filled.append((disclosure, label, value))


BASIS_FOR_PREPARATION = {
    "A: Basic Module": "Option A (Basic Module only)",
    "B: Basic and Comprehensive Module": "Option B (Basic Module and Comprehensive Module)",
}
BASIS_FOR_REPORTING = {
    "Individual": "Sustainability report prepared on an individual basis",
    "Consolidated": "Sustainability report prepared on a consolidated basis",
}
OTHER_LEGAL_FORM = "other (please specify the legal form in the row below)"
LEGAL_FORMS = {  # lower-case aliases -> the template's enumeration
    "private limited liability undertaking": ("bv", "b.v.", "besloten vennootschap", "private limited", "ltd", "gmbh", "sarl", "srl"),
    "sole proprietorship": ("eenmanszaak", "sole proprietorship", "sole trader", "zzp"),
    "partnership": ("vof", "v.o.f.", "cv", "c.v.", "maatschap", "partnership"),
    "cooperative": ("cooperatie", "coöperatie", "cooperative", "u.a.", "coop"),
}


def legal_form(raw: str) -> tuple[str, str | None]:
    """Map a free-text legal form to the template's list; anything else becomes 'other' plus the text."""
    text = raw.strip().lower()
    for option, aliases in LEGAL_FORMS.items():
        if text == option or text in aliases:
            return option, None
    return OTHER_LEGAL_FORM, raw.strip()


def _plain(text: str) -> str:
    letters = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.findall(r"[a-z0-9]+", letters))


def read_cells(archive: zipfile.ZipFile, part: str) -> dict[str, str]:
    """Cell reference -> stored value of one sheet; for a formula, the result it had when the file was saved."""
    main = f"{{{NS['m']}}}"
    shared = []
    if "xl/sharedStrings.xml" in archive.namelist():
        shared = ["".join(t.text or "" for t in item.iter(f"{main}t")) for item in ET.fromstring(archive.read("xl/sharedStrings.xml"))]
    cells = {}
    for cell in ET.fromstring(archive.read(part)).iter(f"{main}c"):
        value = cell.find("m:v", NS)
        if value is not None and value.text:
            cells[cell.get("r", "")] = shared[int(value.text)] if cell.get("t") == "s" else value.text
    return cells


@cache
def enumeration(name: str, template: Path = TEMPLATE) -> tuple[str, ...]:
    """The values of one of the template's lists. A cell outside its list is an error for the converter."""
    with zipfile.ZipFile(template) as archive:
        sheets, names = workbook_maps(archive)
        sheet, ref = names[name]
        (column, top), (_, bottom) = (_split(part) for part in ref.split(":"))
        cells = read_cells(archive, sheets[sheet])
    return tuple(cells[f"{column}{row}"] for row in range(top, bottom + 1) if f"{column}{row}" in cells)


def unfinished_sections(workbook: Path) -> list[str]:
    """What the template itself marks as incomplete, read from a workbook with calculated formulas."""
    with zipfile.ZipFile(workbook) as archive:
        sheets, _ = workbook_maps(archive)
        cells = read_cells(archive, sheets["Table of Contents & Validation"])
    return [cells.get(f"B{row}", f"row {row}") for row in range(5, 80) if cells.get(f"C{row}", "").strip().upper() not in ("", "-", "OK", "✅ OK") and f"C{row}" in cells]


# What people type, against the template's own spelling: 'Netherlands (Kingdom of the)'.
_COUNTRY_ALIASES = {
    "nederland": "netherlands", "nl": "netherlands", "holland": "netherlands", "the netherlands": "netherlands", "belgie": "belgium", "be": "belgium",
    "duitsland": "germany", "deutschland": "germany", "de": "germany", "frankrijk": "france", "fr": "france", "luxemburg": "luxembourg",
    "czech republic": "czechia", "uk": "united kingdom of great britain and northern ireland", "united kingdom": "united kingdom of great britain and northern ireland",
}


def country(raw: str) -> str | None:
    wanted = _COUNTRY_ALIASES.get(_plain(raw), _plain(raw))
    for name in enumeration("enum_ListCountriesName"):
        if wanted in (_plain(name), _plain(name.split("(")[0])):
            return name
    return None


def _something(text: str | None) -> str | None:
    """None for an empty answer and for 'none', 'geen' and the like, which describe nothing."""
    return None if text is None or _plain(text) in ("", "none", "no", "nothing", "n a", "na", "nvt", "geen", "nee", "niet van toepassing", "not applicable") else text


def nace(raw: str) -> tuple[list[str], list[str]]:
    """(the template's names for the sector codes in a text, codes it does not know).

    Reads 'C10.71', '10.71 and 47.24' and a Dutch SBI code such as '10711', whose first four digits are the
    NACE class. Only four-digit classes count: the template refuses broader categories.
    """
    listed = {m.group(2): (m.group(1), name) for name in enumeration("enum_ListNACETechnicalName") if (m := re.match(r"NACE ([A-Z]) - (\d\d\.\d\d) ", name))}
    found, unknown = [], []
    for letter, digits in re.findall(r"\b([A-Za-z]?)[\s.]?(\d{2}\.?\d{0,3})(?![\d])", raw):
        plain = digits.replace(".", "")
        section, name = listed.get(f"{plain[:2]}.{plain[2:4]}", ("", ""))
        if name and (not letter or letter.upper() == section):
            found += [name] if name not in found else []
        else:
            unknown.append(letter + digits)
    return found, unknown


def build_plan(report_values: dict[str, str], company_name: str, year: int) -> Plan:
    """Map the copilot's Basic Module datapoints to the template's input cells."""
    plan = Plan()

    def num(key: str) -> float | None:
        return reports.number(report_values, key)

    def text(key: str) -> str | None:
        value = report_values.get(key, "").strip()
        return value or None

    # Report metadata the converter needs (General Information sheet, rows 3-12).
    plan.put(f"{GENERAL}!D3", company_name)
    plan.put("template_currency", "EUR")
    for cell, value in (("D6", year), ("D7", 1), ("D8", 1), ("D10", year), ("D11", 12), ("D12", 31)):
        plan.put(f"{GENERAL}!{cell}", value)
    scheme, identifier = text("B1.identifier_scheme"), text("B1.identifier")
    if scheme and identifier:
        plan.put(f"{GENERAL}!D4", scheme, "B1", "Kind of company identifier")
        plan.put(f"{GENERAL}!E4", identifier, "B1", "Company identifier")
    else:
        plan.to_complete.append("Entity identifier (LEI, DUNS, EU ID or PermID): fill it in under B1, or at the top of General Information")

    # B1 basis for preparation
    module = BASIS_FOR_PREPARATION.get(text("B1.reporting_option") or "")
    plan.put("BasisForPreparation", module, "B1", "Reporting option")
    plan.put("BasisForReporting", BASIS_FOR_REPORTING.get(text("B1.basis") or ""), "B1", "Basis of the report")
    if form := text("B1.legal_form"):
        option, other = legal_form(form)
        plan.put("UndertakingsLegalForm", option, "B1", "Legal form")
        plan.put("OtherUndertakingsLegalForm", other)
    plan.put("Assets", num("B1.balance_sheet_total_eur"), "B1", "Balance sheet total (EUR)")
    plan.put("Turnover", num("B1.turnover_eur"), "B1", "Turnover (EUR)")
    if (employees := num("B1.employees")) is not None:
        plan.put("NumberOfEmployees", employees, "B1", "Number of employees")
        plan.put("TypeOfNumberOfEmployees", "Headcount")
        counting = text("B1.employee_counting")
        plan.put("EmployeeCountingMethodology", counting, "B1", "How employees were counted")
        if not counting:
            plan.to_complete.append("Employee counting method (end of period or average): choose it under B1")
    if raw := text("B1.country"):
        name = country(raw)
        plan.put("CountryOfPrimaryOperationsAndLocationOfSignificantAssets", name, "B1", "Country of main operations")
        if name is None:
            plan.to_complete.append(f"Country of main operations: '{raw[:40]}' is not in the template's list, pick it there")
    if raw := text("B1.nace_code"):
        sectors, unknown = nace(raw)
        for row, sector in enumerate(sectors, start=178):
            plan.put(f"{GENERAL}!E{row}", sector, "B1", "NACE sector")
        if unknown or not sectors:
            plan.to_complete.append(f"NACE sector code: {', '.join(unknown) or raw[:40]} is not a four-digit code in the template's list, pick it there")
    if text("B1.sites"):
        plan.to_complete.append("B1 list of sites: enter each site in the template's site table")
    statement = text("B1.compliance_statement")
    plan.put("ExplicitStatementOfCompliance", statement, "B1", "Statement of compliance")
    if module and not statement:
        plan.to_complete.append("Statement of compliance: write it under B1; the template asks for it and the app does not make it up")
    if certifications := _something(text("B1.certifications")):
        plan.put(f"{GENERAL}!E392", True)
        plan.put("DescriptionOfSustainabilityRelatedCertificationsOrLabels", certifications, "B1", "Certifications or labels")

    if text("B2.measures") or text("B2.targets"):
        plan.to_complete.append("B2 practices, policies and future initiatives: copy your text into the B2 table")

    # B3 energy and greenhouse gas emissions (MWh, tCO2e)
    electricity, renewable = num("B3.electricity_mwh"), num("B3.electricity_renewable_mwh")
    if electricity is not None and renewable is not None and 0 <= renewable <= electricity:
        plan.put("EnergyConsumptionFromElectricity_RenewableEnergyMember", renewable, "B3", "Electricity, renewable (MWh)")
        plan.put("EnergyConsumptionFromElectricity_NonRenewableEnergyMember", electricity - renewable, "B3", "Electricity, non-renewable (MWh)")
    elif electricity is not None:
        plan.to_complete.append("B3 electricity: split it into renewable and non-renewable MWh")
    fuels = num("B3.fuels_mwh")
    if electricity is not None and fuels is not None:
        plan.put("TotalEnergyConsumption", electricity + fuels, "B3", "Total energy consumption (MWh)")
    if fuels is not None:
        plan.to_complete.append("B3 fuels: enter fuel quantities in the template's Fuel Converter sheet, which converts them to MWh")
    plan.put("GrossScope1GreenhouseGasEmissions", num("B3.scope1_tco2e"), "B3", "Gross Scope 1 emissions (tCO2e)")
    plan.put("GrossLocationBasedScope2GreenhouseGasEmissions", num("B3.scope2_location_tco2e"), "B3", "Gross location-based Scope 2 emissions (tCO2e)")

    if report_values.get("B4.pollution_reporting_required") == "yes":
        plan.to_complete.append("B4 pollution: enter pollutants and amounts in the template's pollution table")
    if num("B5.sensitive_sites"):
        plan.to_complete.append("B5 biodiversity: list the sites in or near sensitive areas in the B5 table")

    # B6 water (m3). The template derives consumption as withdrawal minus discharge.
    withdrawal, consumption = num("B6.water_withdrawal_m3"), num("B6.water_consumption_m3")
    plan.put("TotalAmountOfWaterWithdrawnFromAllSites", withdrawal, "B6", "Total water withdrawal (m3)")
    if withdrawal is not None and consumption is not None and 0 <= consumption <= withdrawal:
        plan.put("WaterDischargeFromUndertakingProductionProcesses", withdrawal - consumption, "B6", "Water discharge (withdrawal minus consumption, m3)")
    plan.put("AmountOfWaterConsumedAtSitesLocatedInAreasWithWaterStress", num("B6.water_consumption_stress_m3"), "B6",
             "Water consumed at sites in water-stress areas (m3)")

    if practices := text("B7.circular_practices"):
        applied = _something(practices)
        plan.put("UndertakingAppliesCircularEconomyPrinciples", "YES" if applied else "NO", "B7", "Applies circular economy principles")
        plan.put("DescriptionOfHowCircularEconomyPrinciplesAreApplied", applied, "B7", "How it applies them")
    if any(num(k) is not None for k in ("B7.waste_hazardous_t", "B7.waste_non_hazardous_t", "B7.waste_recycled_t")):
        plan.to_complete.append("B7 waste: enter waste by type (EU waste list codes) in the template's waste table")

    # B8 workforce. The template computes temporary contracts and the turnover rate itself.
    plan.put("NumberOfPermanentContractEmployees", num("B8.employees_permanent"), "B8", "Employees, permanent contract")
    plan.put("NumberOfFemaleEmployees", num("B8.employees_female"), "B8", "Female employees")
    plan.put("NumberOfMaleEmployees", num("B8.employees_male"), "B8", "Male employees")
    other = num("B8.employees_other")
    if other == 0:
        plan.put("NumberOfOtherGenderEmployees", 0)
        plan.put("NumberOfNonReportedGenderEmployees", 0)
    elif other is not None:
        plan.to_complete.append("B8 gender: split 'other or not reported' into the template's two rows")
    if num("B8.turnover_rate_pct") is not None:
        plan.to_complete.append("B8 turnover rate: the template computes it from leavers and average headcount")

    # B9 health and safety. The accident rate is computed from hours worked in the template.
    plan.put("NumberOfRecordableWorkRelatedAccidentsInTheReportingPeriod", num("B9.recordable_accidents"), "B9", "Recordable work-related accidents")
    plan.put("SumOfFatalitiesAsAResultOfRecordableWorkRelatedAccidentsAndRecordableWorkRelatedIllHealth", num("B9.fatalities"), "B9", "Fatalities")
    if num("B9.accident_rate") is not None:
        plan.to_complete.append("B9 accident rate: the template computes it from hours worked")

    # B10 remuneration. Pay gap, collective bargaining and training are computed from inputs in the template.
    wage = report_values.get("B10.minimum_wage_met")
    if wage in ("yes", "no"):
        plan.put(
            "EmployeesReceivePayEqualOrAboveMinimumWageDeterminedByNationalLawOrCollectiveAgreement",
            wage.upper(), "B10", "All employees paid at or above minimum wage",
        )
    if any(num(f"B10.{k}") is not None for k in ("gender_pay_gap_pct", "collective_bargaining_pct", "training_hours_female", "training_hours_male")):
        plan.to_complete.append("B10 pay gap, collective bargaining and training hours: the template computes them from its input rows")

    # B11 corruption and bribery
    plan.put("TotalNumberOfConvictionsForTheViolationOfAntiCorruptionAndAntiBriberyLaws", num("B11.convictions"), "B11", "Convictions")
    plan.put("TotalAmountOfFinesForTheViolationOfAnticorruptionAndAntibriberyLaws", num("B11.fines_eur"), "B11", "Fines (EUR)")
    return plan


def export(report, template: Path = TEMPLATE) -> tuple[bytes, Plan]:
    plan = build_plan(reports.values(report), report.company.name, report.year)
    return fill(template, plan.cells), plan


# ----------------------------------------------------------------------------- XLSX writing

_CELL = re.compile(r"^([A-Z]{1,3})(\d+)$")
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _split(ref: str) -> tuple[str, int]:
    match = _CELL.match(ref)
    if match is None:
        raise TemplateError(f"not a cell reference: {ref}")
    return match.group(1), int(match.group(2))


def _col_index(col: str) -> int:
    index = 0
    for ch in col:
        index = index * 26 + (ord(ch) - 64)
    return index


def _escape(text: str) -> str:
    text = _ILLEGAL_XML.sub("", text)
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")


def _number(value: float) -> str:
    value = float(value)
    return str(int(value)) if value.is_integer() else repr(value)


def _cell_xml(ref: str, style: str | None, value: object) -> str:
    s = f' s="{style}"' if style else ""
    if isinstance(value, bool):
        return f'<c r="{ref}"{s} t="b"><v>{int(value)}</v></c>'
    if isinstance(value, (int, float)):
        return f'<c r="{ref}"{s}><v>{_number(value)}</v></c>'
    return f'<c r="{ref}"{s} t="inlineStr"><is><t xml:space="preserve">{_escape(str(value))}</t></is></c>'


def _insert_row(xml: str, row: int, cell: str) -> str:
    new_row = f'<row r="{row}">{cell}</row>'
    empty = re.search(r"<sheetData\s*/>", xml)
    if empty:
        return xml[: empty.start()] + f"<sheetData>{new_row}</sheetData>" + xml[empty.end():]
    for match in re.finditer(r'<row\b[^>]*?\br="(\d+)"', xml):
        if int(match.group(1)) > row:
            return xml[: match.start()] + new_row + xml[match.start():]
    end = xml.rfind("</sheetData>")
    if end < 0:
        raise TemplateError("sheet has no sheetData")
    return xml[:end] + new_row + xml[end:]


def _insert_cell(row_xml: str, col: str, cell: str) -> str:
    row_xml = re.sub(r'^(<row\b[^>]*?)\sspans="[^"]*"', r"\1", row_xml, count=1)  # spans is only a hint
    if row_xml.endswith("/>"):
        return row_xml[:-2] + ">" + cell + "</row>"
    target = _col_index(col)
    for match in re.finditer(r'<c\b[^>]*?\br="([A-Z]{1,3})\d+"', row_xml):
        if _col_index(match.group(1)) > target:
            return row_xml[: match.start()] + cell + row_xml[match.start():]
    end = row_xml.rfind("</row>")
    return row_xml[:end] + cell + row_xml[end:]


def set_cell(xml: str, ref: str, value: object) -> str:
    """Return sheet XML with one input cell set; keeps the cell's style, refuses formula cells."""
    col, row = _split(ref)
    row_match = re.search(rf'<row\b[^>]*?\br="{row}"[^>]*?(?:/>|>.*?</row>)', xml, flags=re.S)
    if row_match is None:
        return _insert_row(xml, row, _cell_xml(ref, None, value))
    row_xml = row_match.group(0)
    cell_match = re.search(rf'<c\b[^>]*?\br="{ref}"[^>]*?(?:/>|>.*?</c>)', row_xml, flags=re.S)
    if cell_match is None:
        new_row = _insert_cell(row_xml, col, _cell_xml(ref, None, value))
    else:
        old = cell_match.group(0)
        if re.search(r"<f[\s>/]", old):
            raise TemplateError(f"{ref} holds a formula and is not an input cell")
        style = re.search(r'\bs="(\d+)"', old.split(">", 1)[0])
        new_row = row_xml[: cell_match.start()] + _cell_xml(ref, style.group(1) if style else None, value) + row_xml[cell_match.end():]
    return xml[: row_match.start()] + new_row + xml[row_match.end():]


def _force_recalc(xml: str) -> str:
    match = re.search(r"<calcPr\b[^>]*?/?>", xml)
    if match is None:
        end = xml.find("</definedNames>")
        anchor = end + len("</definedNames>") if end >= 0 else xml.find("</sheets>") + len("</sheets>")
        return xml[:anchor] + '<calcPr fullCalcOnLoad="1"/>' + xml[anchor:]
    tag = match.group(0)
    if "fullCalcOnLoad" in tag:
        new = re.sub(r'fullCalcOnLoad="[^"]*"', 'fullCalcOnLoad="1"', tag)
    else:
        new = tag.replace("<calcPr", '<calcPr fullCalcOnLoad="1"', 1)
    return xml[: match.start()] + new + xml[match.end():]


def workbook_maps(archive: zipfile.ZipFile) -> tuple[dict[str, str], dict[str, tuple[str, str]]]:
    """Sheet name -> part path, and workbook-scoped named range -> (sheet, 'A1' or 'A1:A9')."""
    workbook = ET.fromstring(archive.read("xl/workbook.xml"))
    rels = ET.fromstring(archive.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target") for r in rels.findall("rel:Relationship", NS)}
    sheets = {}
    for sheet in workbook.find("m:sheets", NS):
        target = targets[sheet.get(f"{{{NS['r']}}}id")].lstrip("/")
        sheets[sheet.get("name")] = target if target.startswith("xl/") else f"xl/{target}"
    names: dict[str, tuple[str, str]] = {}
    defined = workbook.find("m:definedNames", NS)
    for name in defined if defined is not None else []:
        if name.get("localSheetId") is not None:
            continue
        match = re.fullmatch(r"'?(.+?)'?!(\$?[A-Z]{1,3}\$?\d+(?::\$?[A-Z]{1,3}\$?\d+)?)", (name.text or "").strip())
        if match:
            names[name.get("name")] = (match.group(1).replace("''", "'"), match.group(2).replace("$", ""))
    return sheets, names


def fill(template: Path, cells: dict[str, object]) -> bytes:
    """Copy the template with the given cells set. Targets are named ranges or 'Sheet name!A1'."""
    with zipfile.ZipFile(template) as archive:
        sheets, names = workbook_maps(archive)
        edits: dict[str, list[tuple[str, object]]] = {}
        for target, value in cells.items():
            if "!" in target:
                sheet, ref = target.rsplit("!", 1)
            elif target in names:
                sheet, ref = names[target]
            else:
                raise TemplateError(f"named range {target!r} is not in the template")
            if sheet not in sheets:
                raise TemplateError(f"sheet {sheet!r} is not in the template")
            edits.setdefault(sheets[sheet], []).append((ref, value))

        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as copy:
            for item in archive.infolist():
                data = archive.read(item.filename)
                if item.filename in edits:
                    xml = data.decode("utf-8")
                    for ref, value in edits[item.filename]:
                        xml = set_cell(xml, ref, value)
                    data = xml.encode("utf-8")
                elif item.filename == "xl/workbook.xml":
                    data = _force_recalc(data.decode("utf-8")).encode("utf-8")
                copy.writestr(item, data)
    return out.getvalue()
