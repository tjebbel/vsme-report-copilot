"""The Basic Module of the EU Voluntary Standard (VSME), as the forms and checks of this app.

A plain-language version of the datapoints of disclosures B1 to B11 in Annex I of Delegated Regulation (EU)
2026/1560, which differs on several points from the VSME recommendation of 2025 it replaced: GHG intensity is
no longer in B3, the turnover rate moved to C5, and training hours are not split by gender. Check the official
text before filing a report.
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Field:
    key: str
    label: str
    kind: str = "number"  # number | text | bool | choice | table, and in a table also country | waste
    unit: str = ""
    required: bool = True
    min_employees: int = 0  # only required from this headcount
    choices: tuple[str, ...] = ()
    help: str = ""
    maximum: float | None = None
    columns: tuple[Field, ...] = ()  # of a table: one entry per row, stored as JSON


@dataclass(frozen=True)
class Disclosure:
    code: str
    title: str
    summary: str
    fields: tuple[Field, ...] = field(default_factory=tuple)


# The wording of these choices is that of EFRAG's Digital Template, which only accepts its own lists.
EMPLOYEE_COUNTING = ("At the end of the reporting period", "As an average across the reporting period")
IDENTIFIERS = ("LEI", "EU ID", "DUNS", "PermID")
TOPICS = (
    "Climate change", "Pollution", "Water", "Biodiversity and ecosystems", "Circular economy and Resource Use",
    "Own workforce and Workers in the value chain", "Affected communities", "Consumers and end-users", "Business conduct",
)
UNITS = {"tonnes": "metric tonnes (t)", "kg": "kilograms (kg)", "m3": "cubic meters (m3)"}  # shown -> in the template
MAX_ROWS = 100  # the template's tables have room for a hundred

# The value-chain cap: what a customer that reports under CSRD may ask a supplier for (Annex II of the regulation).
# Fields of the forms and figures the app calculates, per disclosure. The second set only counts above 10 employees.
CAP_ALWAYS = {
    "B1": ("reporting_option", "basis", "legal_form", "nace_code", "balance_sheet_total_eur", "turnover_eur", "employees", "employee_counting", "country"),
    "B8": ("employees_permanent", "employees_temporary", "employees_female", "employees_male", "employees_other"),
    "B9": ("recordable_accidents", "accident_rate"),
    "B10": ("minimum_wage_met", "coverage", "training"),
}
CAP_FROM_11 = {
    "B3": ("energy_total", "scope1_tco2e", "scope2_location_tco2e", "ghg_total"),
    "B6": ("water_withdrawal_m3",),
    "B7": ("circular_practices", "waste_hazardous", "waste_non_hazardous", "waste_diverted"),
}

# Sections a company may leave out as confidential (paragraph 22), as the template divides them: the fields of
# each, and the names of its tick boxes on the template's validation sheet.
OMITTABLE: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "B1 Company profile (legal form, sector, balance sheet, turnover, employees, country)": (
        ("B1.legal_form", "B1.nace_code", "B1.balance_sheet_total_eur", "B1.turnover_eur", "B1.employees", "B1.employee_counting", "B1.country"), ("b1_other_undertakings_information",)),
    "B1 Subsidiaries": (("B1.subsidiaries",), ("b1_list_of_subsidiaries",)),
    "B1 Certifications": (("B1.certifications",), ("b1_certifications_or_labels",)),
    "B1 Sites": (("B1.sites",), ("b1_list_of_sites",)),
    "B2 Practices, policies and future initiatives": (("B2.has_measures", "B2.measures", "B2.policies_public", "B2.targets"), ("b2_practices_policies_and_future_initiatives",)),
    "B3 Energy": (("B3.electricity_mwh", "B3.electricity_renewable_mwh", "B3.fuels_mwh", "B3.fuels_renewable_mwh"), ("b3_total_energy_consumption", "b3_breakdown_of_energy_consumption")),
    "B3 Greenhouse gas emissions": (("B3.scope1_tco2e", "B3.scope2_location_tco2e"), ("b3_estimated_ghg_emissions",)),
    "B4 Pollution": (("B4.pollution_reporting_required", "B4.pollutants", "B4.public_report"), ("b4_pollution_of_air_water_and_soil",)),
    "B5 Biodiversity": (("B5.has_sensitive_sites", "B5.nature_sites"), ("b5_sites_in_biodiversity_sensitive_areas",)),
    "B6 Water withdrawal": (("B6.water_withdrawal_m3",), ("b6_water_withdrawal",)),
    "B6 Water consumption": (("B6.water_intensive", "B6.water_consumption_m3", "B6.water_consumption_stress_m3"), ("b6_water_consumption",)),
    "B7 Circular economy": (("B7.circular_practices",), ("b7_description_of_circular_economy_principles",)),
    "B7 Waste": (("B7.waste",), ("b7_waste_generated",)),
    "B7 Materials": (("B7.materials",), ("b7_annual_mass_flow_of_materials",)),
    "B8 Contracts": (("B8.employees_permanent", "B8.employees_temporary"), ("b8_type_of_contract",)),
    "B8 Gender": (("B8.employees_female", "B8.employees_male", "B8.employees_other"), ("b8_gender",)),
    "B8 Countries": (("B8.by_country",), ("b8_country_of_employment",)),
    "B9 Health and safety": (("B9.recordable_accidents", "B9.accident_rate_basis", "B9.fatalities"), ("b9_health_and_safety",)),
    "B10 Pay and collective agreements": (("B10.minimum_wage_met", "B10.pay_gap_required", "B10.hourly_pay_male_eur", "B10.hourly_pay_female_eur", "B10.employees_covered"), ("b10_remuneration_and_collective_bargaining",)),
    "B10 Training": (("B10.training_hours",), ("b10_number_annual_training_hours_per_employee",)),
    "B11 Convictions and fines": (("B11.convictions", "B11.fines_eur"), ("b11_convitions_and_fines_for_corruption_and_bribery",)),  # the template's own spelling
}

# The standard marks B3, B6 and B7 as voluntary for companies with 10 employees or fewer.
FROM_11 = 11

BASIC_MODULE: tuple[Disclosure, ...] = (
    Disclosure("B1", "Basis for preparation", "Reporting option, scope of the report and the company profile.", (
        Field("reporting_option", "Reporting option", "choice", choices=("A: Basic Module", "B: Basic and Comprehensive Module")),
        Field("basis", "Basis of the report", "choice", choices=("Individual", "Consolidated")),
        Field("subsidiaries", "Subsidiaries in a consolidated report", "table", required=False, help="Only for a group.", columns=(
            Field("name", "Name", "text"), Field("address", "Registered address", "text"),
        )),
        Field("legal_form", "Legal form", "text"),
        Field("nace_code", "NACE sector code(s)", "text", help="Four digits, e.g. 10.71 for a bakery. The first four digits of a Dutch SBI code are the same."),
        Field("balance_sheet_total_eur", "Balance sheet total", unit="EUR"),
        Field("turnover_eur", "Turnover", unit="EUR"),
        Field("employees", "Number of employees", unit="headcount"),
        Field("employee_counting", "How employees were counted", "choice", required=False, choices=EMPLOYEE_COUNTING),
        Field("country", "Country of main operations", "text"),
        Field("sites", "Sites you own, lease or manage", "table", required=False, columns=(
            Field("address", "Street and number", "text"), Field("postal_code", "Postal code", "text"),
            Field("city", "City", "text"), Field("country", "Country", "country"),
        )),
        Field("certifications", "Sustainability certifications or labels", "text", required=False),
        Field("compliance_statement", "Statement of compliance", "text", required=False,
              help="In your own words: that the report follows the Voluntary Standard, and which module. Only the company can state this."),
        Field("omitted", "Sections left out because they are confidential", "table", required=False,
              help="Only in exceptional cases, and to be checked again every year. The report says that the section is left out; what you filled in there stays out of the exports, shared links and drafts.",
              columns=(Field("section", "Section", "choice", choices=tuple(OMITTABLE)),)),
        Field("identifier_scheme", "Kind of company identifier", "choice", required=False, choices=IDENTIFIERS,
              help="An XBRL report must name the company by one of these."),
        Field("identifier", "Company identifier", "text", required=False, help="E.g. the 20 characters of your LEI. The EU ID (EUID) is in the business register."),
    )),
    Disclosure("B2", "Practices, policies and future initiatives", "Measures for the transition to a more sustainable economy.", (
        Field("has_measures", "Has practices, policies or future initiatives", "bool"),
        Field("measures", "What you do, per topic", "table", required=False, columns=(
            Field("topic", "Topic", "choice", choices=TOPICS), Field("description", "Practice, policy or initiative", "text"),
        )),
        Field("policies_public", "Policies are publicly available", "bool", required=False),
        Field("targets", "Targets to monitor them", "text", required=False),
    )),
    Disclosure("B3", "Energy and greenhouse gas emissions", "Energy use in MWh, Scope 1 and location-based Scope 2 emissions. Voluntary up to 10 employees.", (
        Field("electricity_mwh", "Electricity consumption", unit="MWh", min_employees=FROM_11),
        Field("electricity_renewable_mwh", "of which renewable", unit="MWh", required=False),
        Field("fuels_mwh", "Fuel consumption", unit="MWh", min_employees=FROM_11, help="Gas, diesel, petrol and heat, converted to MWh."),
        Field("fuels_renewable_mwh", "of which renewable", unit="MWh", required=False),
        Field("scope1_tco2e", "Scope 1 emissions", unit="tCO2e", min_employees=FROM_11),
        Field("scope2_location_tco2e", "Scope 2 emissions (location-based)", unit="tCO2e", min_employees=FROM_11),
    )),
    Disclosure("B4", "Pollution of air, water and soil", "Only when the company already reports pollutants by law or under an environmental management system.", (
        Field("pollution_reporting_required", "Already reports pollutant emissions by law or under an EMS", "bool"),
        Field("pollutants", "Pollutants in the year", "table", required=False, help="Only if you already report them. Fill in at least one amount per pollutant.", columns=(
            Field("name", "Pollutant", "text"), Field("air_kg", "To air", unit="kg", required=False),
            Field("water_kg", "To water", unit="kg", required=False), Field("soil_kg", "To soil", unit="kg", required=False),
        )),
        Field("public_report", "Or a link to the public report that has them", "text", required=False, help="E.g. your environmental report. Then the table is not needed."),
    )),
    Disclosure("B5", "Biodiversity", "Sites in or near biodiversity-sensitive areas.", (
        Field("has_sensitive_sites", "Has sites in or near a biodiversity-sensitive area, such as Natura 2000", "bool"),
        Field("nature_sites", "Those sites", "table", required=False, columns=(
            Field("site", "Site (its row number in B1)"), Field("area", "Name of the area", "text"),
            Field("location", "Where", "choice", choices=("In the area", "Near the area")),
        )),
    )),
    Disclosure("B6", "Water", "Water withdrawal, and consumption for water-intensive processes. Voluntary up to 10 employees.", (
        Field("water_withdrawal_m3", "Total water withdrawal", unit="m3", min_employees=FROM_11),
        Field("water_intensive", "Has production processes that consume a significant amount of water", "bool", min_employees=FROM_11),
        Field("water_consumption_m3", "Water consumption", unit="m3", required=False, help="Only with such processes: withdrawal minus what the processes discharge."),
        Field("water_consumption_stress_m3", "of which at sites in areas with water stress", unit="m3", required=False, help="Only with such processes. Enter 0 if there are no such sites."),
    )),
    Disclosure("B7", "Resource use, circular economy and waste", "Circular practices, and waste by type. Voluntary up to 10 employees.", (
        Field("circular_practices", "Circular economy principles applied", "text", min_employees=FROM_11, help="Write 'none' if you apply none."),
        Field("waste", "Waste in the year, by type", "table", min_employees=FROM_11,
              help="The codes of the European List of Waste are on the invoices or annual statement of your waste collector.", columns=(
            Field("type", "Waste code", "waste"), Field("amount", "Amount"), Field("unit", "Unit", "choice", choices=tuple(UNITS)),
            Field("recycled_pct", "Recycled", unit="%", maximum=100), Field("reuse_pct", "Prepared for reuse", unit="%", maximum=100),
        )),
        Field("materials", "Main materials used", "table", required=False, help="Only in a sector with significant material flows, such as manufacturing, construction or packaging.", columns=(
            Field("name", "Material", "text"), Field("amount", "Amount"), Field("unit", "Unit", "choice", choices=tuple(UNITS)),
        )),
    )),
    Disclosure("B8", "Workforce: general characteristics", "Employees by contract type, gender and country.", (
        Field("employees_permanent", "Employees on permanent contracts", unit="headcount"),
        Field("employees_temporary", "Employees on temporary contracts", unit="headcount"),
        Field("employees_female", "Female employees", unit="headcount"),
        Field("employees_male", "Male employees", unit="headcount"),
        Field("employees_other", "Other or not reported", unit="headcount", required=False),
        Field("by_country", "Employees by country of their contract", "table", required=False, help="Only with contracts in more than one country.", columns=(
            Field("country", "Country", "country"), Field("employees", "Employees"),
        )),
    )),
    Disclosure("B9", "Workforce: health and safety", "Recordable work-related accidents and fatalities.", (
        Field("recordable_accidents", "Recordable work-related accidents", unit="accidents", help="With death or more than three days of absence as a result."),
        Field("accident_rate_basis", "Accident rate per 100 or per 500 full-time workers", "choice", required=False, choices=("100", "500"), help="Needed when there were accidents. The app calculates the rate."),
        Field("fatalities", "Fatalities from recordable accidents and work-related ill health", unit="people"),
    )),
    Disclosure("B10", "Workforce: remuneration, collective bargaining and training", "Minimum wage, collective agreements and training hours; the pay gap only if the law already asks for it.", (
        Field("minimum_wage_met", "All employees paid at or above the applicable minimum wage", "bool"),
        Field("pay_gap_required", "Already obliged by law to report the gender pay gap", "bool"),
        Field("hourly_pay_male_eur", "Average gross hourly pay, men", unit="EUR", required=False, help="Only if you are obliged to report the gap. The app calculates it."),
        Field("hourly_pay_female_eur", "Average gross hourly pay, women", unit="EUR", required=False),
        Field("employees_covered", "Employees covered by collective agreements", unit="headcount"),
        Field("training_hours", "Training hours in the year, all employees together", unit="hours"),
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
