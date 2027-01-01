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
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .. import vsme
from . import reports
from .template_lists import (
    TEMPLATE,
    TEMPLATE_VERSION,
    TemplateError,
    country,
    enumeration,
    nace,
    plain,
    pollutant,
    read_cells,
    split_ref,
    wastes,
    workbook_maps,
)

__all__ = ["TEMPLATE", "TEMPLATE_VERSION", "TemplateError", "country", "enumeration", "nace", "workbook_maps"]

GENERAL, ENVIRONMENT, SOCIAL = "General Information", "Environmental Disclosures", "Social Disclosures"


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


def unfinished_sections(workbook: Path) -> list[str]:
    """What the template itself marks as incomplete, read from a workbook with calculated formulas."""
    with zipfile.ZipFile(workbook) as archive:
        sheets, _ = workbook_maps(archive)
        cells = read_cells(archive, sheets["Table of Contents & Validation"])
    return [cells.get(f"B{row}", f"row {row}") for row in range(5, 80) if cells.get(f"C{row}", "").strip().upper() not in ("", "-", "OK", "✅ OK", "CLASSIFIED OR SENSITIVE INFORMATION") and f"C{row}" in cells]


def _something(text: str | None) -> str | None:
    """None for an empty answer and for 'none', 'geen' and the like, which describe nothing."""
    return None if text is None or plain(text) in ("", "none", "no", "nothing", "n a", "na", "nvt", "geen", "nee", "niet van toepassing", "not applicable") else text


def _pollution(plan: Plan, pollutants: list[dict[str, str]], link: str | None) -> None:
    """A link to a public report, or the amounts: pollutants on the European list in the first hundred rows, others below."""
    amounts = [row for row in pollutants if any(key in row for key in reports.POLLUTANT_AMOUNTS)]
    plan.put(f"{ENVIRONMENT}!G68", True, "B4", "Already reports pollutant emissions")
    if link and reports.is_link(link):
        plan.put("PubliclyAvailableDisclosure", True)
        plan.put("URLOrLinkToThePubliclyAvailableDisclosure", link, "B4", "Link to the public report on pollutants")
        return
    plan.put("PubliclyAvailableDisclosure", False)
    if len(amounts) < len(pollutants) or not amounts:
        plan.to_complete.append("B4 pollution: enter the pollutants with their amounts, or a link to the public report, under B4")
    if amounts:
        plan.put(f"{ENVIRONMENT}!C72", vsme.UNITS["kg"])
    listed, other = 74, 174
    for row in amounts:
        name = pollutant(row["name"])
        n = listed if name else other
        listed, other = listed + bool(name), other + (not name)
        plan.put(f"{ENVIRONMENT}!D{n}", name or row["name"], "B4", f"Pollutant: {row['name'][:60]}")
        for column, key in (("G", "air_kg"), ("J", "water_kg"), ("K", "soil_kg")):
            if key in row:
                plan.put(f"{ENVIRONMENT}!{column}{n}", float(row[key]))


def build_plan(report_values: dict[str, str], company_name: str, year: int) -> Plan:
    """Map the copilot's Basic Module datapoints to the template's input cells."""
    plan = Plan()
    omitted = reports.omitted_sections(report_values)
    report_values = reports.published(report_values)
    for section in omitted:
        for box in vsme.OMITTABLE[section][1]:
            plan.put(f"template_checkbox_{box}", True, "B1", f"Left out as confidential: {section}")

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
    sites = reports.rows(report_values, "B1.sites")
    for n, site in enumerate(sites):
        if len(site) == 4:
            for column, key in (("D", "address"), ("E", "postal_code"), ("F", "city"), ("G", "country")):
                plan.put(f"{GENERAL}!{column}{402 + n}", site[key], *(("B1", f"Site {n + 1}") if key == "address" else ()))
        else:
            plan.to_complete.append(f"B1 site {n + 1}: enter the street, postal code, city and country under B1")
    if text("B1.basis") == "Consolidated":
        subsidiaries = reports.rows(report_values, "B1.subsidiaries")
        for n, subsidiary in enumerate(subsidiaries):
            plan.put(f"{GENERAL}!D{288 + n}", subsidiary.get("name"), "B1", f"Subsidiary {n + 1}")
            plan.put(f"{GENERAL}!E{288 + n}", subsidiary.get("address"))
        if not subsidiaries and "B1 Subsidiaries" not in omitted:
            plan.to_complete.append("B1 subsidiaries: list them with their registered addresses under B1")
    statement = text("B1.compliance_statement")
    plan.put("ExplicitStatementOfCompliance", statement, "B1", "Statement of compliance")
    if module and not statement:
        plan.to_complete.append("Statement of compliance: write it under B1; the template asks for it and the app does not make it up")
    if certifications := _something(text("B1.certifications")):
        plan.put(f"{GENERAL}!E392", True)
        plan.put("DescriptionOfSustainabilityRelatedCertificationsOrLabels", certifications, "B1", "Certifications or labels")

    # B2: the Basic Module only asks which topics; the descriptions belong to C2, in the Comprehensive Module.
    if report_values.get("B2.has_measures") == "yes":
        plan.put(f"{GENERAL}!C508", True, "B2", "Has practices, policies or future initiatives")
        topics = {row.get("topic") for row in reports.rows(report_values, "B2.measures")}
        for column, topic in zip("DEFGHIJKL", vsme.TOPICS, strict=True):
            if topic in topics:
                plan.put(f"{GENERAL}!{column}508", True, "B2", f"Topic: {topic}")
        if topics.isdisjoint(vsme.TOPICS):
            plan.to_complete.append("B2 topics: choose under B2 what your practices, policies or initiatives are about")
        if (public := report_values.get("B2.policies_public")) in ("yes", "no"):
            plan.put(f"{GENERAL}!M508", public == "yes", "B2", "Policies are publicly available")
        plan.put(f"{GENERAL}!N508", _something(text("B2.targets")) is not None, "B2", "Has a target")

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
    renewable = num("B3.fuels_renewable_mwh")
    if fuels == 0:
        renewable = 0
    if fuels is not None and renewable is not None and 0 <= renewable <= fuels:
        plan.put("EnergyConsumptionFromFuels_RenewableEnergyMember", renewable, "B3", "Fuels, renewable (MWh)")
        plan.put("EnergyConsumptionFromFuels_NonRenewableEnergyMember", fuels - renewable, "B3", "Fuels, non-renewable (MWh)")
    elif fuels is not None:
        plan.to_complete.append("B3 fuels: enter how much of the fuel is renewable, 0 if none")
    if any(target.startswith("EnergyConsumptionFrom") for target in plan.cells):
        plan.put(f"{ENVIRONMENT}!G10", True)  # has the information for the breakdown
    plan.put("GrossScope1GreenhouseGasEmissions", num("B3.scope1_tco2e"), "B3", "Gross Scope 1 emissions (tCO2e)")
    plan.put("GrossLocationBasedScope2GreenhouseGasEmissions", num("B3.scope2_location_tco2e"), "B3", "Gross location-based Scope 2 emissions (tCO2e)")

    if report_values.get("B4.pollution_reporting_required") == "yes":
        _pollution(plan, reports.rows(report_values, "B4.pollutants"), text("B4.public_report"))
    nature = reports.rows(report_values, "B5.nature_sites") if report_values.get("B5.has_sensitive_sites") == "yes" else []
    if report_values.get("B5.has_sensitive_sites") == "yes":
        plan.put(f"{ENVIRONMENT}!G189", True, "B5", "Has sites in or near a biodiversity-sensitive area")
        if not nature:
            plan.to_complete.append("B5 biodiversity: name the sites and the sensitive areas under B5")
    for n, row in enumerate(nature, start=191):
        if not 1 <= float(row["site"]) <= len(sites):
            plan.to_complete.append(f"B5 biodiversity: site {row['site']} is not in the list of sites in B1")
            continue
        plan.put(f"{ENVIRONMENT}!C{n}", int(float(row["site"])))
        plan.put(f"{ENVIRONMENT}!G{n}", row["area"], "B5", f"Site {row['site']}, sensitive area")
        plan.put(f"{ENVIRONMENT}!{'J' if row['location'] == 'In the area' else 'K'}{n}", True)

    # B6 water (m3). The template derives consumption as withdrawal minus discharge.
    withdrawal, consumption = num("B6.water_withdrawal_m3"), num("B6.water_consumption_m3")
    plan.put("TotalAmountOfWaterWithdrawnFromAllSites", withdrawal, "B6", "Total water withdrawal (m3)")
    if report_values.get("B6.water_intensive") == "yes":
        plan.put(f"{ENVIRONMENT}!D301", True, "B6", "Has processes that consume a significant amount of water")
        if consumption is None:
            plan.to_complete.append("B6 water consumption: enter it under B6, for your water-intensive processes")
    if withdrawal is not None and consumption is not None and 0 <= consumption <= withdrawal:
        plan.put("WaterDischargeFromUndertakingProductionProcesses", withdrawal - consumption, "B6", "Water discharge (withdrawal minus consumption, m3)")
    plan.put("AmountOfWaterConsumedAtSitesLocatedInAreasWithWaterStress", num("B6.water_consumption_stress_m3"), "B6",
             "Water consumed at sites in water-stress areas (m3)")

    if practices := text("B7.circular_practices"):
        applied = _something(practices)
        plan.put("UndertakingAppliesCircularEconomyPrinciples", "YES" if applied else "NO", "B7", "Applies circular economy principles")
        plan.put("DescriptionOfHowCircularEconomyPrinciplesAreApplied", applied, "B7", "How it applies them")
    waste = reports.rows(report_values, "B7.waste")
    for n, row in enumerate(waste, start=316):
        plan.put(f"{ENVIRONMENT}!D{n}", wastes()[row["type"]][0])
        plan.put(f"{ENVIRONMENT}!G{n}", vsme.UNITS[row["unit"]])
        plan.put(f"{ENVIRONMENT}!J{n}", float(row["amount"]), "B7", f"Waste {row['type']} ({row['unit']})")
        plan.put(f"{ENVIRONMENT}!K{n}", float(row["recycled_pct"]) / 100)
        plan.put(f"{ENVIRONMENT}!L{n}", float(row["reuse_pct"]) / 100)
    if waste:
        plan.put(f"{ENVIRONMENT}!G416", vsme.UNITS["tonnes"])  # the unit of the template's totals
    materials = reports.rows(report_values, "B7.materials")
    if materials:
        plan.put(f"{ENVIRONMENT}!G430", True, "B7", "Has significant material flows")
    for n, row in enumerate(materials, start=432):
        plan.put(f"{ENVIRONMENT}!D{n}", row["name"])
        plan.put(f"{ENVIRONMENT}!G{n}", float(row["amount"]), "B7", f"Material: {row['name'][:60]} ({row['unit']})")
        plan.put(f"{ENVIRONMENT}!J{n}", vsme.UNITS[row["unit"]])

    # B8 workforce. The template computes temporary contracts itself.
    plan.put("NumberOfPermanentContractEmployees", num("B8.employees_permanent"), "B8", "Employees, permanent contract")
    plan.put("NumberOfFemaleEmployees", num("B8.employees_female"), "B8", "Female employees")
    plan.put("NumberOfMaleEmployees", num("B8.employees_male"), "B8", "Male employees")
    other = num("B8.employees_other")
    if other == 0:
        plan.put("NumberOfOtherGenderEmployees", 0)
        plan.put("NumberOfNonReportedGenderEmployees", 0)
    elif other is not None:
        plan.to_complete.append("B8 gender: split 'other or not reported' into the template's two rows")
    countries = reports.rows(report_values, "B8.by_country")
    if countries:
        plan.put(f"{SOCIAL}!E27", True)
    for n, row in enumerate(countries, start=29):
        plan.put(f"{SOCIAL}!C{n}", row["country"])
        plan.put(f"{SOCIAL}!E{n}", float(row["employees"]), "B8", f"Employees with a contract in {row['country']}")

    # B9 health and safety. The template computes the accident rate from these.
    plan.put("NumberOfRecordableWorkRelatedAccidentsInTheReportingPeriod", num("B9.recordable_accidents"), "B9", "Recordable work-related accidents")
    plan.put("SumOfFatalitiesAsAResultOfRecordableWorkRelatedAccidentsAndRecordableWorkRelatedIllHealth", num("B9.fatalities"), "B9", "Fatalities")
    plan.put(f"{SOCIAL}!D136", num("B9.accident_rate_basis"), "B9", "Accident rate per this number of full-time workers")

    # B10 remuneration. Pay gap, collective bargaining and training are computed from inputs in the template.
    wage = report_values.get("B10.minimum_wage_met")
    if wage in ("yes", "no"):
        plan.put(
            "EmployeesReceivePayEqualOrAboveMinimumWageDeterminedByNationalLawOrCollectiveAgreement",
            wage.upper(), "B10", "All employees paid at or above minimum wage",
        )
    if report_values.get("B10.pay_gap_required") == "yes":
        plan.put(f"{SOCIAL}!D143", True, "B10", "Obliged to report the gender pay gap")
        if num("B10.hourly_pay_male_eur") is None or num("B10.hourly_pay_female_eur") is None:
            plan.to_complete.append("B10 pay gap: enter the average hourly pay of men and women under B10")
    plan.put(f"{SOCIAL}!D144", num("B10.hourly_pay_male_eur"), "B10", "Average gross hourly pay, men (EUR)")
    plan.put(f"{SOCIAL}!D145", num("B10.hourly_pay_female_eur"), "B10", "Average gross hourly pay, women (EUR)")
    plan.put(f"{SOCIAL}!D147", num("B10.employees_covered"), "B10", "Employees covered by collective agreements")
    if (hours := num("B10.training_hours")) is not None:
        plan.put(f"{SOCIAL}!D153", hours, "B10", "Training hours, all employees")
        plan.put(f"{SOCIAL}!D154", employees, "B10", "Employees, for the average training hours")

    # B11 corruption and bribery
    plan.put("TotalNumberOfConvictionsForTheViolationOfAntiCorruptionAndAntiBriberyLaws", num("B11.convictions"), "B11", "Convictions")
    plan.put("TotalAmountOfFinesForTheViolationOfAnticorruptionAndAntibriberyLaws", num("B11.fines_eur"), "B11", "Fines (EUR)")
    return plan


def previous_plan(report) -> Plan | None:
    """Last year's workbook, for the comparatives in Inline XBRL. It names the company by this year's identifier."""
    before = reports.previous_values(report)
    if not before:
        return None
    now = reports.values(report)
    same = {key: now[key] for key in ("B1.identifier_scheme", "B1.identifier") if key in now}
    return build_plan(before | same, report.company.name, report.year - 1)


def export(report, template: Path = TEMPLATE) -> tuple[bytes, Plan]:
    plan = build_plan(reports.values(report), report.company.name, report.year)
    return fill(template, plan.cells), plan


# ----------------------------------------------------------------------------- XLSX writing

_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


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
    if value is None:
        return f'<c r="{ref}"{s}/>'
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


# The template fills these two from its Fuel Converter sheet, but leaves them unlocked: a company that knows its MWh
# may type them. That keeps the report equal to the app, whose heating values differ from the converter's typical ones.
OPEN_FORMULAS = {"EnergyConsumptionFromFuels_RenewableEnergyMember", "EnergyConsumptionFromFuels_NonRenewableEnergyMember"}


def set_cell(xml: str, ref: str, value: object, replace_formula: bool = False) -> str:
    """Return sheet XML with one input cell set; keeps the cell's style, refuses formula cells unless told otherwise."""
    col, row = split_ref(ref)
    row_match = re.search(rf'<row\b[^>]*?\br="{row}"[^>]*?(?:/>|>.*?</row>)', xml, flags=re.S)
    if row_match is None:
        return _insert_row(xml, row, _cell_xml(ref, None, value))
    row_xml = row_match.group(0)
    cell_match = re.search(rf'<c\b[^>]*?\br="{ref}"[^>]*?(?:/>|>.*?</c>)', row_xml, flags=re.S)
    if cell_match is None:
        new_row = _insert_cell(row_xml, col, _cell_xml(ref, None, value))
    else:
        old = cell_match.group(0)
        if re.search(r"<f[\s>/]", old) and not replace_formula:
            raise TemplateError(f"{ref} holds a formula and is not an input cell")
        style = re.search(r'\bs="(\d+)"', old.split(">", 1)[0])
        new_row = row_xml[: cell_match.start()] + _cell_xml(ref, style.group(1) if style else None, value) + row_xml[cell_match.end():]
    return xml[: row_match.start()] + new_row + xml[row_match.end():]


def _without_formulas(chain: str, workbook: str, cells: list[tuple[str, str]]) -> str:
    """Take cells out of Excel's list of formulas; it calls the file damaged when a listed cell holds no formula."""
    for sheet, ref in cells:
        (number,) = re.findall(rf'<sheet name="{re.escape(sheet)}" sheetId="(\d+)"', workbook)
        chain, removed = re.subn(rf'<c r="{ref}" i="{number}"[^>]*/>', "", chain)
        if removed != 1:
            raise TemplateError(f"{sheet}!{ref} is not in the template's list of formulas")
    return chain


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


def fill(template: Path, cells: dict[str, object]) -> bytes:
    """Copy the template with the given cells set. Targets are named ranges or 'Sheet name!A1'."""
    with zipfile.ZipFile(template) as archive:
        sheets, names = workbook_maps(archive)
        edits: dict[str, list[tuple[str, object, bool]]] = {}
        no_longer_formulas = []
        workbook = archive.read("xl/workbook.xml").decode("utf-8")  # read before the copy: writing moves the entries
        for target, value in cells.items():
            if "!" in target:
                sheet, ref = target.rsplit("!", 1)
            elif target in names:
                sheet, ref = names[target]
            else:
                raise TemplateError(f"named range {target!r} is not in the template")
            if sheet not in sheets:
                raise TemplateError(f"sheet {sheet!r} is not in the template")
            if target in OPEN_FORMULAS:
                no_longer_formulas.append((sheet, ref.replace("$", "")))
            edits.setdefault(sheets[sheet], []).append((ref, value, target in OPEN_FORMULAS))

        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as copy:
            for item in archive.infolist():
                data = archive.read(item.filename)
                if item.filename in edits:
                    xml = data.decode("utf-8")
                    for ref, value, open_formula in edits[item.filename]:
                        xml = set_cell(xml, ref, value, open_formula)
                    data = xml.encode("utf-8")
                elif item.filename == "xl/workbook.xml":
                    data = _force_recalc(data.decode("utf-8")).encode("utf-8")
                elif item.filename == "xl/calcChain.xml" and no_longer_formulas:
                    data = _without_formulas(data.decode("utf-8"), workbook, no_longer_formulas).encode("utf-8")
                copy.writestr(item, data)
    return out.getvalue()
