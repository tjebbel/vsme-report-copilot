"""Export to EFRAG's official VS Digital Template.

The template is an MIT-licensed workbook with 800+ named ranges named after XBRL elements. These tests
check three things: the mapping fills the right named ranges, the file stays structurally identical
apart from those input cells (formulas, dropdowns and checks intact), and, where LibreOffice is
installed, that the template's own formulas compute the expected totals from the exported inputs.
"""

import io
import json
import shutil
import subprocess
import warnings
import zipfile

import openpyxl
import pytest

from app import vsme
from app.services import efrag_template as et
from app.services import reports

VALUES = {
    "B1.reporting_option": "A: Basic Module", "B1.basis": "Individual", "B1.legal_form": "B.V.",
    "B1.balance_sheet_total_eur": "2400000", "B1.turnover_eur": "5100000", "B1.employees": "42",
    "B1.country": "Netherlands", "B1.nace_code": "C10.71 and 47.24", "B1.employee_counting": "At the end of the reporting period",
    "B1.compliance_statement": "This report follows the Basic Module of the Voluntary Standard.", "B1.certifications": "SKAL organic, 2025",
    "B1.sites": json.dumps([{"address": "Voorbeeldstraat 1", "postal_code": "0000 AA", "city": "Utrecht", "country": "Netherlands (Kingdom of the)"},
                            {"address": "Voorbeeldlaan 2", "postal_code": "0000 AB", "city": "Zeist", "country": "Netherlands (Kingdom of the)"}]),
    "B2.has_measures": "yes", "B2.policies_public": "no", "B2.targets": "20% less gas per kilogram of bread by 2028.",
    "B2.measures": json.dumps([{"topic": "Climate change", "description": "Heat recovery on the ovens."}, {"topic": "Business conduct", "description": "Code of conduct."}]),
    "B4.pollution_reporting_required": "yes",
    "B4.pollutants": json.dumps([{"name": "Ammonia (NH3)", "air_kg": "12.5"}, {"name": "Example substance", "water_kg": "3", "soil_kg": "0.5"}]),
    "B5.has_sensitive_sites": "yes", "B5.nature_sites": json.dumps([{"site": "2", "area": "Example nature area", "location": "Near the area"}]),
    "B7.circular_practices": "Unsold bread goes to a farm as feed.",
    "B7.waste": json.dumps([{"type": "20 01 08", "amount": "14", "unit": "tonnes", "recycled_pct": "100", "reuse_pct": "0"},
                            {"type": "20 03 01", "amount": "9000", "unit": "kg", "recycled_pct": "0", "reuse_pct": "0"},
                            {"type": "20 01 21", "amount": "0.2", "unit": "tonnes", "recycled_pct": "80", "reuse_pct": "10"}]),
    "B7.materials": json.dumps([{"name": "Flour", "amount": "310", "unit": "tonnes"}]),
    "B8.by_country": json.dumps([{"country": "Netherlands (Kingdom of the)", "employees": "40"}, {"country": "Belgium", "employees": "2"}]),
    "B1.identifier_scheme": "LEI", "B1.identifier": "9999EXAMPLEBAKERY020",
    "B3.electricity_mwh": "420.5", "B3.electricity_renewable_mwh": "120", "B3.fuels_mwh": "310", "B3.fuels_renewable_mwh": "31",
    "B3.scope1_tco2e": "58.2", "B3.scope2_location_tco2e": "130",
    "B6.water_withdrawal_m3": "1500", "B6.water_intensive": "yes", "B6.water_consumption_m3": "300", "B6.water_consumption_stress_m3": "40",
    "B8.employees_permanent": "35", "B8.employees_female": "18", "B8.employees_male": "24", "B8.employees_other": "0",
    "B9.recordable_accidents": "1", "B9.accident_rate_basis": "100", "B9.fatalities": "0", "B10.minimum_wage_met": "yes",
    "B10.pay_gap_required": "yes", "B10.hourly_pay_male_eur": "24", "B10.hourly_pay_female_eur": "22.8", "B10.employees_covered": "40", "B10.training_hours": "546",
    "B11.convictions": "0", "B11.fines_eur": "0",
}


def as_sent(code: str) -> dict[str, object]:
    """The stored values of one disclosure as an API client sends them: a table is a list of rows."""
    return {key.split(".", 1)[1]: json.loads(value) if value.startswith("[") else value for key, value in VALUES.items() if key.startswith(f"{code}.")}


def load(data: bytes, **kwargs) -> openpyxl.Workbook:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # openpyxl warns that it cannot read the template's extensions
        return openpyxl.load_workbook(io.BytesIO(data), **kwargs)


def cell_value(wb: openpyxl.Workbook, target: str):
    if "!" in target:
        sheet, ref = target.rsplit("!", 1)
    else:
        sheet, ref = next(iter(wb.defined_names[target].destinations))
    return wb[sheet][ref.replace("$", "")].value


def test_plan_maps_basic_module_to_template_elements():
    plan = et.build_plan(VALUES, "Bakkerij De Zon", 2025)
    cells = plan.cells
    assert cells["BasisForPreparation"] == "Option A (Basic Module only)"
    assert cells["BasisForReporting"] == "Sustainability report prepared on an individual basis"
    assert cells["UndertakingsLegalForm"] == "private limited liability undertaking"
    assert cells["EnergyConsumptionFromElectricity_RenewableEnergyMember"] == 120
    assert cells["EnergyConsumptionFromElectricity_NonRenewableEnergyMember"] == pytest.approx(300.5)
    assert cells["TotalEnergyConsumption"] == pytest.approx(730.5)
    assert cells["WaterDischargeFromUndertakingProductionProcesses"] == 1200  # 1500 withdrawn - 300 consumed
    assert cells["AmountOfWaterConsumedAtSitesLocatedInAreasWithWaterStress"] == 40
    assert cells["EmployeesReceivePayEqualOrAboveMinimumWageDeterminedByNationalLawOrCollectiveAgreement"] == "YES"
    assert cells["General Information!D6"] == 2025 and cells["General Information!D12"] == 31
    assert cells["CountryOfPrimaryOperationsAndLocationOfSignificantAssets"] == "Netherlands (Kingdom of the)"  # the template's spelling
    assert cells["General Information!E178"].startswith("NACE C - 10.71") and cells["General Information!E179"].startswith("NACE G - 47.24")
    assert (cells["General Information!D4"], cells["General Information!E4"]) == ("LEI", VALUES["B1.identifier"])
    assert cells["UndertakingAppliesCircularEconomyPrinciples"] == "YES" and cells["General Information!E392"] is True
    assert cells["Environmental Disclosures!D316"] == "    20 01 08 - Non-Hazardous - Biodegradable kitchen and canteen waste" and cells["Environmental Disclosures!L318"] == 0.1
    assert (cells["EnergyConsumptionFromFuels_RenewableEnergyMember"], cells["EnergyConsumptionFromFuels_NonRenewableEnergyMember"]) == (31, 279)
    # Things the copilot cannot fill honestly are listed, not guessed.
    plan = et.build_plan({key: value for key, value in VALUES.items() if key != "B3.fuels_renewable_mwh"}, "Bakkerij De Zon", 2025)
    assert any("B3 fuels" in item for item in plan.to_complete) and "EnergyConsumptionFromFuels_RenewableEnergyMember" not in plan.cells


def test_values_outside_the_templates_lists_are_left_to_the_user():
    plan = et.build_plan({"B1.country": "Utopia", "B1.nace_code": "J62.01, 10", "B1.employees": "5"}, "X", 2025)
    assert not any(target.endswith(("SignificantAssets", "!E178", "!D4", "Methodology")) for target in plan.cells)
    for word in ("Utopia", "J62.01, 10", "counting method", "identifier"):
        assert any(word in item for item in plan.to_complete), word


@pytest.mark.parametrize(
    ("typed", "name"),
    [("Netherlands", "Netherlands (Kingdom of the)"), ("Nederland", "Netherlands (Kingdom of the)"), ("België", "Belgium"), ("germany", "Germany"), ("Utopia", None)],
)
def test_countries_are_matched_to_the_templates_spelling(typed, name):
    assert et.country(typed) == name


def test_sector_codes_are_matched_to_the_templates_list():
    assert [n[:14] for n in et.nace("C10.71 and 47.24")[0]] == ["NACE C - 10.71", "NACE G - 47.24"]
    assert et.nace("10711")[0] == et.nace("10.71")[0]  # a Dutch SBI code
    assert et.nace("bakery") == ([], []) and et.nace("J10.71") == ([], ["J10.71"])  # the letter contradicts the code


def test_none_is_not_a_practice():
    for nothing in ("None", "geen", "n/a", "Niet van toepassing."):
        cells = et.build_plan({"B7.circular_practices": nothing, "B1.certifications": nothing}, "X", 2025).cells
        assert cells["UndertakingAppliesCircularEconomyPrinciples"] == "NO", nothing
        assert not {"DescriptionOfHowCircularEconomyPrinciplesAreApplied", "DescriptionOfSustainabilityRelatedCertificationsOrLabels"} & cells.keys()
    assert any("compliance" in item for item in et.build_plan({"B1.reporting_option": "A: Basic Module"}, "X", 2025).to_complete)


def test_choices_in_the_form_are_those_of_the_template():
    assert set(vsme.EMPLOYEE_COUNTING) == set(et.enumeration("enum_employee_methodology"))
    assert set(vsme.IDENTIFIERS) == set(et.enumeration("enum_ListIdentifier"))
    assert set(vsme.UNITS.values()) == set(et.enumeration("enum_ListUnitMeasurement"))
    header = load(et.TEMPLATE.read_bytes(), data_only=True)["General Information"][507]
    assert tuple(" ".join(cell.value.split()) for cell in header if cell.value) == vsme.TOPICS


def test_unknown_split_and_legal_form_are_not_guessed():
    plan = et.build_plan({"B3.electricity_mwh": "100", "B1.legal_form": "NV"}, "X", 2025)
    assert "EnergyConsumptionFromElectricity_RenewableEnergyMember" not in plan.cells
    assert any("renewable and non-renewable" in item for item in plan.to_complete)
    assert plan.cells["UndertakingsLegalForm"] == et.OTHER_LEGAL_FORM
    assert plan.cells["OtherUndertakingsLegalForm"] == "NV"


def test_fill_changes_only_input_cells():
    plan = et.build_plan(VALUES, "Bakkerij De Zon & Co <test>", 2025)
    data = et.fill(et.TEMPLATE, plan.cells)
    original, filled = zipfile.ZipFile(et.TEMPLATE), zipfile.ZipFile(io.BytesIO(data))
    assert filled.testzip() is None and filled.namelist() == original.namelist()
    for name in original.namelist():
        before, after = original.read(name), filled.read(name)
        if before == after:
            continue
        assert name in ("xl/workbook.xml", "xl/calcChain.xml") or name.startswith("xl/worksheets/sheet"), name
        before, after = before.decode(), after.decode()
        for marker in ("<f", "<dataValidation ", "x14:dataValidation ", "<conditionalFormatting", "<definedName "):
            typed_over = 2 if marker == "<f" and name.endswith("sheet5.xml") else 0  # fuel use in MWh, which the template leaves unlocked
            assert before.count(marker) == after.count(marker) + typed_over, (name, marker)
    # Excel calls a file damaged when its list of formulas names a cell without one.
    listed = lambda archive: archive.read("xl/calcChain.xml").decode().count("<c ")  # noqa: E731
    assert listed(original) - listed(filled) == 2 and '<c r="G14" i="1"/>' not in filled.read("xl/calcChain.xml").decode()
    assert 'fullCalcOnLoad="1"' in filled.read("xl/workbook.xml").decode()

    wb = load(data)
    for target, value in plan.cells.items():
        got = cell_value(wb, target)
        assert got == pytest.approx(value) if isinstance(value, float) else got == value, target
    assert cell_value(wb, "General Information!D3") == "Bakkerij De Zon & Co <test>"


def test_formula_cells_are_refused():
    sheets, names = et.workbook_maps(zipfile.ZipFile(et.TEMPLATE))
    sheet, ref = names["EnergyConsumptionFromElectricity_TotalRenewableAndNonRenewableEnergyMember"]
    xml = zipfile.ZipFile(et.TEMPLATE).read(sheets[sheet]).decode()
    with pytest.raises(et.TemplateError):
        et.set_cell(xml, ref, 1.0)
    with pytest.raises(et.TemplateError):
        et.fill(et.TEMPLATE, {"NoSuchElement": 1})


def test_set_cell_inserts_missing_cells_and_rows_in_order():
    xml = '<worksheet><sheetData><row r="2" spans="1:3"><c r="A2"/><c r="C2" s="4"/></row><row r="9"><c r="A9"/></row></sheetData></worksheet>'
    xml = et.set_cell(xml, "B2", 5)
    xml = et.set_cell(xml, "C2", "a & b")
    xml = et.set_cell(xml, "A5", True)
    assert '<c r="A2"/><c r="B2"><v>5</v></c><c r="C2" s="4" t="inlineStr"><is><t xml:space="preserve">a &amp; b</t></is></c>' in xml
    assert 'spans=' not in xml.split('<row r="9"')[0]
    assert xml.index('<row r="5">') < xml.index('<row r="9"')


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice is not installed")
@pytest.mark.parametrize("group", [{}, {"B1.basis": "Consolidated", "B1.subsidiaries": json.dumps([{"name": "Voorbeeld Winkel B.V.", "address": "Voorbeeldstraat 1, Utrecht"}]),
                                    "B4.public_report": "https://example.org/report", "B4.pollutants": ""},
                                   {"B1.omitted": json.dumps([{"section": s} for s in vsme.OMITTABLE])}], ids=["company", "group", "all confidential"])
def test_template_formulas_compute_from_exported_inputs(tmp_path, group):
    """Recalculate with LibreOffice: the template's own formulas must see our inputs."""
    data = et.fill(et.TEMPLATE, et.build_plan({**VALUES, **group}, "Bakkerij De Zon", 2025).cells)
    source = tmp_path / "export.xlsx"
    source.write_bytes(data)
    profile = tmp_path / "profile" / "user"
    profile.mkdir(parents=True)
    (profile / "registrymodifications.xcu").write_text(
        '<?xml version="1.0" encoding="UTF-8"?><oor:items xmlns:oor="http://openoffice.org/2001/registry">'
        '<item oor:path="/org.openoffice.Office.Calc/Formula/Load"><prop oor:name="OOXMLRecalcMode" oor:op="fuse">'
        "<value>0</value></prop></item></oor:items>"
    )
    out = tmp_path / "out"
    subprocess.run(
        ["soffice", f"-env:UserInstallation=file://{tmp_path / 'profile'}", "--headless", "--calc",
         "--convert-to", "xlsx", "--outdir", str(out), str(source)],
        check=True, capture_output=True, timeout=180,
    )
    wb = load((out / "export.xlsx").read_bytes(), data_only=True)
    if "B1.omitted" in group:  # nothing is asked for, and nothing confidential is left behind
        contents = wb["Table of Contents & Validation"]
        assert all("SENSITIVE" in contents[f"C{row}"].value for row in range(11, 45) if contents[f"D{row}"].value is not None and row != 18)
        # A warning that confidential data is still there comes only where the template counts its own constants and formulas.
        assert [row for row in range(11, 45) if contents[f"F{row}"].value] == [13, 28, 39, 41]
        assert et.unfinished_sections(out / "export.xlsx") == []
        return
    general, env, social = wb["General Information"], wb["Environmental Disclosures"], wb["Social Disclosures"]
    assert (general["D9"].value, general["D13"].value) == ("2025-01-01", "2025-12-31")
    assert env["K12"].value == pytest.approx(420.5)  # electricity total = renewable + non-renewable
    assert env["K14"].value == pytest.approx(310) and env["L12"].value in ("OK", "✅ OK")  # fuels, and the parts fit the total
    assert env["D303"].value == pytest.approx(300)  # water consumption = withdrawal - discharge
    assert social["D11"].value == 7  # temporary contracts = 42 employees - 35 permanent
    assert env["J416"].value == pytest.approx(0.2) and env["J417"].value == pytest.approx(23)  # hazardous and other waste, in tonnes
    assert env["D191"].value.endswith("Voorbeeldlaan 2")  # the site in B5 is found in the list of B1

    # The app shows the same derived figures as the template calculates.
    metrics = reports.metrics(VALUES)
    assert social["D138"].value == pytest.approx(metrics["accident_rate"].value, abs=0.01)
    assert social["D146"].value * 100 == pytest.approx(metrics["pay_gap"].value, abs=0.1)
    assert social["D148"].value * 100 == pytest.approx(metrics["coverage"].value, abs=0.1)
    assert social["D155"].value == pytest.approx(metrics["training"].value, abs=0.1)
    assert (env["J422"].value + env["J423"].value) * 100 == pytest.approx(metrics["waste_diverted"].value, abs=0.1)

    # And with everything filled in, the template has nothing left to ask for.
    assert et.unfinished_sections(out / "export.xlsx") == []


def test_api_export_and_summary(client, auth, report_id):
    b1 = as_sent("B1")
    b1.update({"nace_code": "C10.71"})
    assert client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": b1}, headers=auth).status_code == 200
    summary = client.get(f"/api/reports/{report_id}/export/efrag", headers=auth).json()
    assert summary["template_version"] == et.TEMPLATE_VERSION
    assert {"disclosure": "B1", "datapoint": "Number of employees", "value": 42.0} in summary["filled"]
    assert any(entry["datapoint"] == "NACE sector" and "10.71" in entry["value"] for entry in summary["filled"])

    response = client.get(f"/api/reports/{report_id}/export.xlsx", headers=auth)
    assert response.status_code == 200
    assert 'filename="vs-digital-template-bakkerij-de-korenschoof-2026.xlsx"' in response.headers["content-disposition"]
    wb = load(response.content)
    assert cell_value(wb, "NumberOfEmployees") == 42
    assert cell_value(wb, "General Information!D3") == "Bakkerij De Korenschoof"


def test_pollutants_reach_the_template():
    cells = et.build_plan(VALUES, "Bakkerij De Zon", 2027).cells
    sheet = "Environmental Disclosures!"
    assert (cells[f"{sheet}D74"], cells[f"{sheet}G74"], cells[f"{sheet}C72"]) == ("Ammonia (NH3)", 12.5, "kilograms (kg)")
    assert (cells[f"{sheet}D174"], cells[f"{sheet}J174"], cells[f"{sheet}K174"]) == ("Example substance", 3, 0.5)  # not on the European list
    linked = et.build_plan({**VALUES, "B4.public_report": "www.example.org/report"}, "Bakkerij De Zon", 2027).cells
    assert linked["PubliclyAvailableDisclosure"] is True and f"{sheet}D74" not in linked
    old = et.build_plan({**VALUES, "B4.pollutants": "About 12 kg of ammonia"}, "Bakkerij De Zon", 2027)  # from before it was a table
    assert any("B4 pollution" in item for item in old.to_complete) and f"{sheet}D74" not in old.cells


def test_subsidiaries_reach_the_template():
    group = {**VALUES, "B1.basis": "Consolidated",
             "B1.subsidiaries": json.dumps([{"name": "Voorbeeld Winkel B.V.", "address": "Voorbeeldstraat 1, Utrecht"}])}
    plan = et.build_plan(group, "Bakkerij De Zon", 2027)
    assert (plan.cells["General Information!D288"], plan.cells["General Information!E288"]) == ("Voorbeeld Winkel B.V.", "Voorbeeldstraat 1, Utrecht")
    alone = et.build_plan({**group, "B1.basis": "Individual"}, "Bakkerij De Zon", 2027)
    assert "General Information!D288" not in alone.cells
    missing = et.build_plan({**VALUES, "B1.basis": "Consolidated"}, "Bakkerij De Zon", 2027)
    assert any("subsidiaries" in item for item in missing.to_complete)
