"""Export to EFRAG's official VS Digital Template.

The template is an MIT-licensed workbook with 800+ named ranges named after XBRL elements. These tests
check three things: the mapping fills the right named ranges, the file stays structurally identical
apart from those input cells (formulas, dropdowns and checks intact), and, where LibreOffice is
installed, that the template's own formulas compute the expected totals from the exported inputs.
"""

import io
import shutil
import subprocess
import warnings
import zipfile

import openpyxl
import pytest

from app import vsme
from app.services import efrag_template as et

VALUES = {
    "B1.reporting_option": "A: Basic Module", "B1.basis": "Individual", "B1.legal_form": "B.V.",
    "B1.balance_sheet_total_eur": "2400000", "B1.turnover_eur": "5100000", "B1.employees": "42",
    "B1.country": "Netherlands", "B1.nace_code": "C10.71 and 47.24", "B1.employee_counting": "At the end of the reporting period",
    "B1.compliance_statement": "This report follows the Basic Module of the Voluntary Standard.", "B1.certifications": "SKAL organic, 2025",
    "B7.circular_practices": "Unsold bread goes to a farm as feed.",
    "B1.identifier_scheme": "LEI", "B1.identifier": "9999EXAMPLEBAKERY020",
    "B3.electricity_mwh": "420.5", "B3.electricity_renewable_mwh": "120", "B3.fuels_mwh": "310",
    "B3.scope1_tco2e": "58.2", "B3.scope2_location_tco2e": "130",
    "B6.water_withdrawal_m3": "1500", "B6.water_consumption_m3": "300", "B6.water_consumption_stress_m3": "40",
    "B8.employees_permanent": "35", "B8.employees_female": "18", "B8.employees_male": "24", "B8.employees_other": "0",
    "B9.recordable_accidents": "1", "B9.fatalities": "0", "B10.minimum_wage_met": "yes",
    "B11.convictions": "0", "B11.fines_eur": "0",
}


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
    # Things the copilot cannot fill honestly are listed, not guessed.
    assert any("Fuel Converter" in item for item in plan.to_complete)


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
        assert name == "xl/workbook.xml" or name.startswith("xl/worksheets/sheet"), name
        before, after = before.decode(), after.decode()
        for marker in ("<f", "<dataValidation ", "x14:dataValidation ", "<conditionalFormatting", "<definedName "):
            assert before.count(marker) == after.count(marker), (name, marker)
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
def test_template_formulas_compute_from_exported_inputs(tmp_path):
    """Recalculate with LibreOffice: the template's own formulas must see our inputs."""
    data = et.fill(et.TEMPLATE, et.build_plan(VALUES, "Bakkerij De Zon", 2025).cells)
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
    general, env, social = wb["General Information"], wb["Environmental Disclosures"], wb["Social Disclosures"]
    assert (general["D9"].value, general["D13"].value) == ("2025-01-01", "2025-12-31")
    assert env["K12"].value == pytest.approx(420.5)  # electricity total = renewable + non-renewable
    assert env["D303"].value == pytest.approx(300)  # water consumption = withdrawal - discharge
    assert social["D11"].value == 7  # temporary contracts = 42 employees - 35 permanent


def test_api_export_and_summary(client, auth, report_id):
    b1 = {k.split(".", 1)[1]: v for k, v in VALUES.items() if k.startswith("B1.")}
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
