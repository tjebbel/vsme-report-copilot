"""The Basic Module of the EU Voluntary Standard (VSME), as the forms and checks of this app.

A plain-language selection of the datapoints of disclosures B1 to B11, based on the VSME
standard (Commission Recommendation (EU) 2025/1710) that Delegated Regulation (EU) 2026/1560
turned into the Voluntary Standard. Check the official text before filing a report.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "number"  # number | text | bool | choice
    unit: str = ""
    required: bool = True
    min_employees: int = 0  # only required from this headcount
    choices: tuple[str, ...] = ()
    help: str = ""


@dataclass(frozen=True)
class Disclosure:
    code: str
    title: str
    summary: str
    fields: tuple[Field, ...] = field(default_factory=tuple)


# The wording of these choices is that of EFRAG's Digital Template, which only accepts its own lists.
EMPLOYEE_COUNTING = ("At the end of the reporting period", "As an average across the reporting period")
IDENTIFIERS = ("LEI", "EU ID", "DUNS", "PermID")

BASIC_MODULE: tuple[Disclosure, ...] = (
    Disclosure("B1", "Basis for preparation", "Reporting option, scope of the report and the company profile.", (
        Field("reporting_option", "Reporting option", "choice", choices=("A: Basic Module", "B: Basic and Comprehensive Module")),
        Field("basis", "Basis of the report", "choice", choices=("Individual", "Consolidated")),
        Field("legal_form", "Legal form", "text"),
        Field("nace_code", "NACE sector code(s)", "text", help="Four digits, e.g. 10.71 for a bakery. The first four digits of a Dutch SBI code are the same."),
        Field("balance_sheet_total_eur", "Balance sheet total", unit="EUR"),
        Field("turnover_eur", "Turnover", unit="EUR"),
        Field("employees", "Number of employees", unit="headcount"),
        Field("employee_counting", "How employees were counted", "choice", required=False, choices=EMPLOYEE_COUNTING),
        Field("country", "Country of main operations", "text"),
        Field("sites", "Sites (address or geolocation)", "text", required=False),
        Field("certifications", "Sustainability certifications or labels", "text", required=False),
        Field("compliance_statement", "Statement of compliance", "text", required=False,
              help="In your own words: that the report follows the Voluntary Standard, and which module. Only the company can state this."),
        Field("identifier_scheme", "Kind of company identifier", "choice", required=False, choices=IDENTIFIERS,
              help="An XBRL report must name the company by one of these."),
        Field("identifier", "Company identifier", "text", required=False, help="E.g. the 20 characters of your LEI. The EU ID (EUID) is in the business register."),
    )),
    Disclosure("B2", "Practices, policies and future initiatives", "Measures for the transition to a more sustainable economy.", (
        Field("has_measures", "Has practices, policies or future initiatives", "bool"),
        Field("measures", "Describe them per topic", "text", required=False),
        Field("policies_public", "Policies are publicly available", "bool", required=False),
        Field("targets", "Targets to monitor them", "text", required=False),
    )),
    Disclosure("B3", "Energy and greenhouse gas emissions", "Energy use in MWh, Scope 1 and location-based Scope 2 emissions, GHG intensity.", (
        Field("electricity_mwh", "Electricity consumption", unit="MWh"),
        Field("electricity_renewable_mwh", "of which renewable", unit="MWh", required=False),
        Field("fuels_mwh", "Fuel consumption", unit="MWh", help="Gas, diesel, petrol and heat, converted to MWh."),
        Field("fuels_renewable_mwh", "of which renewable", unit="MWh", required=False),
        Field("scope1_tco2e", "Scope 1 emissions", unit="tCO2e"),
        Field("scope2_location_tco2e", "Scope 2 emissions (location-based)", unit="tCO2e"),
    )),
    Disclosure("B4", "Pollution of air, water and soil", "Only when the company already reports pollutants by law or under an environmental management system.", (
        Field("pollution_reporting_required", "Already reports pollutant emissions by law or under an EMS", "bool"),
        Field("pollutants", "Pollutants and amounts (or a link to the public report)", "text", required=False),
    )),
    Disclosure("B5", "Biodiversity", "Sites in or near biodiversity-sensitive areas.", (
        Field("sensitive_sites", "Sites in or near biodiversity-sensitive areas", unit="sites"),
        Field("sensitive_area_ha", "Area of those sites", unit="ha", required=False),
    )),
    Disclosure("B6", "Water", "Water withdrawal, and consumption for water-intensive processes.", (
        Field("water_withdrawal_m3", "Total water withdrawal", unit="m3"),
        Field("water_consumption_stress_m3", "Water consumed at sites in areas with water stress", unit="m3", required=False,
              help="The delegated act asks for consumption here; the 2025 recommendation asked for withdrawal."),
        Field("water_consumption_m3", "Water consumption", unit="m3", required=False, help="Only with significant water-consuming processes."),
    )),
    Disclosure("B7", "Resource use, circular economy and waste", "Circular practices and waste by type.", (
        Field("circular_practices", "Circular economy principles applied", "text", required=False),
        Field("waste_hazardous_t", "Hazardous waste", unit="tonnes"),
        Field("waste_non_hazardous_t", "Non-hazardous waste", unit="tonnes"),
        Field("waste_recycled_t", "Waste sent to recycling or reuse", unit="tonnes", required=False),
    )),
    Disclosure("B8", "Workforce: general characteristics", "Employees by contract type and gender; turnover rate from 50 employees.", (
        Field("employees_permanent", "Employees on permanent contracts", unit="headcount"),
        Field("employees_temporary", "Employees on temporary contracts", unit="headcount"),
        Field("employees_female", "Female employees", unit="headcount"),
        Field("employees_male", "Male employees", unit="headcount"),
        Field("employees_other", "Other or not reported", unit="headcount", required=False),
        Field("turnover_rate_pct", "Employee turnover rate", unit="%", min_employees=50),
    )),
    Disclosure("B9", "Workforce: health and safety", "Recordable work-related accidents and fatalities.", (
        Field("recordable_accidents", "Recordable work-related accidents", unit="accidents"),
        Field("accident_rate", "Rate of recordable work-related accidents", required=False, help="As defined in the standard."),
        Field("fatalities", "Fatalities from work-related injuries and ill health", unit="people"),
    )),
    Disclosure("B10", "Workforce: remuneration, collective bargaining and training", "Minimum wage, pay gap, collective agreements and training hours.", (
        Field("minimum_wage_met", "All employees paid at or above the applicable minimum wage", "bool"),
        Field("gender_pay_gap_pct", "Gender pay gap", unit="%", min_employees=150, help="Smaller companies may leave this out; check the threshold in the delegated act."),
        Field("collective_bargaining_pct", "Employees covered by collective agreements", unit="%"),
        Field("training_hours_female", "Average training hours, women", unit="hours per employee"),
        Field("training_hours_male", "Average training hours, men", unit="hours per employee"),
    )),
    Disclosure("B11", "Convictions and fines for corruption and bribery", "Only when there were convictions or fines in the period.", (
        Field("convictions", "Convictions", unit="convictions"),
        Field("fines_eur", "Total fines", unit="EUR"),
    )),
)

BY_CODE = {d.code: d for d in BASIC_MODULE}


def get(code: str) -> Disclosure:
    try:
        return BY_CODE[code.upper()]
    except KeyError as exc:
        raise KeyError(f"Unknown disclosure {code!r}; use B1 to B11.") from exc
