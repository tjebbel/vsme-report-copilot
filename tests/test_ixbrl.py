"""Inline XBRL through EFRAG's converter. Most tests use a stand-in for the converter; the last one runs the
real thing when it is installed (IXBRL_CONVERTER, see app/services/ixbrl.py), as the `ixbrl` workflow does."""
import io
import json
import os
import re
import shutil
import sys
import zipfile

import pytest
from test_efrag_export import VALUES, as_sent, cell_value, load

from app.services import efrag_template as et
from app.services import ixbrl

FAKE = '''
import os, sys, zipfile, pathlib
out = pathlib.Path(sys.argv[2])
pathlib.Path(__file__).with_name("arguments").write_text(" ".join(sys.argv[3:]))
assert "ANTHROPIC_API_KEY" not in os.environ and "SECRET_KEY" not in os.environ
if "nothing" in pathlib.Path(__file__).with_name("mode").read_text():
    print("        Error   : Excel Parsing   : The report has no valid period. (Excel: 'General Information'!$D$9)")
    sys.exit(0)
(out / "r.html").write_text("<html>report</html>")
with zipfile.ZipFile(out / "r.zip", "w") as z: z.writestr("reports/r.html", "<html>report</html>")
print("        Warning : Excel Parsing   : The Digital Template reports that it is incomplete.")
print("        Info    : XBRL Validation : Validated r.zip: no errors or warnings.")
'''


@pytest.fixture()
def converter(tmp_path, monkeypatch):
    scripts = tmp_path / "converter" / "scripts"
    scripts.mkdir(parents=True)
    (scripts / "parse-and-ixbrl.py").write_text(FAKE)
    (scripts / "mode").write_text("fine")
    monkeypatch.setenv("IXBRL_CONVERTER", str(tmp_path / "converter"))
    monkeypatch.setenv("IXBRL_PYTHON", sys.executable)
    monkeypatch.setenv("SOFFICE", "soffice-stand-in")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "must-not-leak")
    runs = []

    def recalculate(xlsx, soffice, folder, timeout=0):
        runs.append(xlsx)
        path = folder / "report.xlsx"
        path.write_bytes(xlsx)
        return path

    monkeypatch.setattr(ixbrl, "recalculate", recalculate)
    return scripts, runs


def fill_in(client, auth, report_id, **extra):
    b1 = as_sent("B1") | extra
    assert client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": b1}, headers=auth).json()["errors"] == {}


def test_package_download_and_panel_share_one_conversion(client, auth, report_id, converter):
    fill_in(client, auth, report_id)
    assert "Inline XBRL</button>" in client.get(f"/reports/{report_id}", headers=auth).text
    panel = client.post(f"/reports/{report_id}/xbrl", headers=auth).text
    assert "found no errors" in panel and "incomplete" in panel
    response = client.get(f"/api/reports/{report_id}/export.xbrl.zip", headers=auth)
    assert response.headers["x-xbrl-valid"] == "yes" and "xbrl-report-bakkerij-de-korenschoof-2026.zip" in response.headers["content-disposition"]
    assert zipfile.ZipFile(io.BytesIO(response.content)).namelist() == ["reports/r.html"]
    assert len(converter[1]) == 1
    fill_in(client, auth, report_id, employees="43")
    client.post(f"/reports/{report_id}/xbrl", headers=auth)
    assert len(converter[1]) == 2  # other data, another conversion


def test_last_years_figures_go_along_without_what_is_confidential(client, auth, report_id, converter):
    company = client.get(f"/api/reports/{report_id}", headers=auth).json()
    fill_in(client, auth, report_id)
    client.get(f"/api/reports/{report_id}/export.xbrl.zip", headers=auth)
    assert (converter[0] / "arguments").read_text() == "" and company["year"] == 2026
    owner = client.get("/api/companies", headers=auth).json()[0]["id"]
    later = client.post(f"/api/companies/{owner}/reports", json={"year": 2027}, headers=auth).json()["id"]
    client.put(f"/api/reports/{report_id}/disclosures/B11", json={"values": as_sent("B11")}, headers=auth)
    fill_in(client, auth, later, omitted=[{"section": "B1 Sites"}])
    assert client.get(f"/api/reports/{later}/export.xbrl.zip", headers=auth).status_code == 200
    assert (converter[0] / "arguments").read_text().startswith("--prior ")
    now, before = (load(data) for data in converter[1][-2:])
    assert (now["General Information"]["D6"].value, before["General Information"]["D6"].value) == (2027, 2026)
    assert cell_value(before, "NumberOfEmployees") == 42 and before["General Information"]["D402"].value is None
    assert now["Table of Contents & Validation"]["D16"].value is True


def test_reasons_reach_the_user(client, auth, report_id, converter):
    missing = client.get(f"/api/reports/{report_id}/export.xbrl.zip", headers=auth)
    assert missing.status_code == 422 and "identifier" in missing.json()["detail"] and converter[1] == []
    fill_in(client, auth, report_id)
    (converter[0] / "mode").write_text("nothing")
    assert "no valid period" in client.post(f"/reports/{report_id}/xbrl", headers=auth).text


def test_without_a_converter_there_is_no_button(client, auth, report_id, monkeypatch):
    monkeypatch.delenv("IXBRL_CONVERTER", raising=False)
    assert "Inline XBRL</button>" not in client.get(f"/reports/{report_id}", headers=auth).text
    assert client.get(f"/api/reports/{report_id}/export.xbrl.zip", headers=auth).status_code == 422


def test_an_invalid_lei_is_noticed(client, auth, report_id):
    fill_in(client, auth, report_id, identifier="9999EXAMPLEBAKERY021")
    assert any("LEI is not valid" in c for c in client.get(f"/api/reports/{report_id}", headers=auth).json()["checks"])
    fill_in(client, auth, report_id)
    assert not any("LEI" in c for c in client.get(f"/api/reports/{report_id}", headers=auth).json()["checks"])


@pytest.mark.skipif(shutil.which("soffice") is None, reason="LibreOffice is not installed")
@pytest.mark.parametrize(("omitted", "listed"), [([], ["None"]), (["B1 Sites", "B3 Energy"], [
    "B1 - List of site(s)", "B3 - Total Energy Consumption (in MWh)", "B3 - Breakdown of energy consumption (in MWh)"])])
def test_the_converter_gets_a_workbook_without_errors(tmp_path, omitted, listed):
    """Also from a LibreOffice that does not know XLOOKUP."""
    values = VALUES | ({"B1.omitted": json.dumps([{"section": s} for s in omitted])} if omitted else {})
    book = load(ixbrl.recalculate(et.fill(et.TEMPLATE, et.build_plan(values, "Bakkerij De Zon", 2025).cells), "soffice", tmp_path).read_bytes(), data_only=True)
    assert [v for row in range(127, 173) if (v := book["General Information"][f"E{row}"].value)] == listed
    assert not [cell.coordinate for sheet in book for row in sheet.iter_rows() for cell in row if str(cell.value).startswith("#N")]


@pytest.mark.skipif("IXBRL_CONVERTER" not in os.environ, reason="EFRAG's converter is not installed")
@pytest.mark.parametrize("omitted", [[], ["B1 Sites", "B5 Biodiversity"]], ids=["complete", "confidential"])
def test_efrags_converter_makes_a_valid_report(omitted):
    """With last year's figures next to it, and once with confidential sections."""
    now = VALUES | ({"B1.omitted": json.dumps([{"section": s} for s in omitted])} if omitted else {})
    this_year, last_year = (et.fill(et.TEMPLATE, et.build_plan(v, "Bakkerij De Zon", year).cells) for v, year in ((now, 2026), (VALUES | {"B3.scope1_tco2e": "60"}, 2025)))
    result = ixbrl.convert(ixbrl.Converter.from_env(), this_year, prior=last_year)
    print("\nproblems:", *result.problems, "\nunfinished:", *result.unfinished, sep="\n- ")
    assert result.valid
    html = result.html.decode()
    assert "Bakkerij De Zon" in html
    names = set(re.findall(r'<ix:non(?:Fraction|Numeric)[^>]* name="[^":]+:(\w+)"', html))
    print("facts:", len(names), sorted(names))
    for element in ("NumberOfEmployees", "GrossScope1GreenhouseGasEmissions", "TotalAmountOfWaterWithdrawnFromAllSites", "NumberOfPermanentContractEmployees"):
        assert element in names, element
