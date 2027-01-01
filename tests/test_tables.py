"""Fields with rows: waste by type, sites, topics. From the browser form, from the API, and in the texts."""
import json

import pytest
from conftest import events

from app import vsme
from app.services import reports, template_lists

WASTE = [
    {"type": "200108", "amount": "14", "unit": "tonnes", "recycled_pct": "100", "reuse_pct": "0"},
    {"type": "20 01 21", "amount": "200", "unit": "kg", "recycled_pct": "80", "reuse_pct": "10"},
]


def as_form(key: str, table: list[dict]) -> dict[str, str]:
    return {f"{key}.{n}.{column}": value for n, row in enumerate(table) for column, value in row.items()}


def put(client, auth, report_id, code, **values):
    return client.put(f"/api/reports/{report_id}/disclosures/{code}", json={"values": values}, headers=auth).json()


def test_a_table_comes_from_the_form_with_its_empty_rows_dropped(client, auth, report_id):
    empty = dict.fromkeys(WASTE[0], "")
    page = client.post(f"/reports/{report_id}/disclosures/B7", data={"circular_practices": "none", **as_form("waste", [WASTE[0], empty, WASTE[1], empty])}, headers=auth).text
    assert 'value="20 01 08"' in page and "Biodegradable kitchen and canteen waste" in page and "saved" in page
    report = client.get(f"/api/reports/{report_id}", headers=auth).json()
    assert [row["type"] for row in report["datapoints"]["B7.waste"]] == ["20 01 08", "20 01 21"]
    derived = {k: v["value"] for k, v in report["derived"].items()}
    assert (derived["waste_hazardous"], derived["waste_non_hazardous"]) == (0.2, 14) and derived["waste_diverted"] == 99.9  # (14 + 0.18) / 14.2
    client.post(f"/reports/{report_id}/disclosures/B7", data={"circular_practices": "none", **as_form("waste", [empty])}, headers=auth)
    assert "B7.waste" not in client.get(f"/api/reports/{report_id}", headers=auth).json()["datapoints"]


@pytest.mark.parametrize(("change", "message"), [
    ({"type": "20 01 99 99"}, None), ({"type": "99 99 99"}, "not a six-digit code"), ({"amount": "veel"}, "is not a number"), ({"unit": ""}, "Unit: fill this in"),
    ({"recycled_pct": "101"}, "cannot be more than 100"), ({"recycled_pct": "60", "reuse_pct": "50"}, "more than 100%"), ({"type": "20 01 21"}, "occurs twice"),
])
def test_a_mistake_in_a_row_is_named_and_nothing_is_lost(client, auth, report_id, change, message):
    if message is None:
        assert template_lists.waste("20 01 99 99") == "20 01 99"  # what follows the code is its description
        return
    put(client, auth, report_id, "B7", waste=WASTE)
    page = client.post(f"/reports/{report_id}/disclosures/B7", data=as_form("waste", [WASTE[0] | change, WASTE[1]]), headers=auth).text
    assert message in page
    assert f'value="{change.get("type", "200108")}"' in page  # what was typed is still there to correct
    assert len(client.get(f"/api/reports/{report_id}", headers=auth).json()["datapoints"]["B7.waste"]) == 2  # and the saved rows too


def test_the_api_takes_rows_and_refuses_other_shapes(client, auth, report_id):
    assert put(client, auth, report_id, "B7", waste=WASTE)["errors"] == {}
    assert "list with one object" in put(client, auth, report_id, "B7", waste="14 tonnes")["errors"]["waste"]
    assert "at most 100" in put(client, auth, report_id, "B2", measures=[{"topic": "Water", "description": "x"}] * 101)["errors"]["measures"]
    assert client.put(f"/api/reports/{report_id}/disclosures/B7", json={"values": {"waste": [["14"]]}}, headers=auth).status_code == 422


def test_a_stored_number_survives_saving_the_form_again(client, auth, report_id):
    put(client, auth, report_id, "B7", waste=[WASTE[0] | {"amount": 12.375}])
    page = client.get(f"/reports/{report_id}", headers=auth).text
    assert 'value="12.375"' in page
    client.post(f"/reports/{report_id}/disclosures/B7", data=as_form("waste", [WASTE[0] | {"amount": "12.375"}]), headers=auth)
    assert client.get(f"/api/reports/{report_id}", headers=auth).json()["datapoints"]["B7.waste"][0]["amount"] == "12.375"  # not 12375


def test_rows_read_as_text_in_the_export_and_in_the_prompt(client, auth, report_id):
    put(client, auth, report_id, "B7", waste=WASTE)
    text = client.get(f"/api/reports/{report_id}/export.md", headers=auth).text
    assert "| Waste in the year, by type, row 1 | Waste code: 20 01 08 (Biodegradable kitchen and canteen waste, non-hazardous); Amount: 14 tonnes; Recycled: 100%; Prepared for reuse: 0% |" in text


def test_checks_between_tables_and_other_fields(client, auth, report_id):
    put(client, auth, report_id, "B1", employees="24", sites=[{"address": "Voorbeeldstraat 1", "postal_code": "0000 AA", "city": "Utrecht", "country": "Nederland"}])
    checks = put(client, auth, report_id, "B5", has_sensitive_sites="yes", nature_sites=[{"site": "2", "area": "Example", "location": "In the area"}])["checks"]
    assert any("site 2 is not a row" in c for c in checks)
    checks = put(client, auth, report_id, "B8", by_country=[{"country": "Belgium", "employees": "20"}])["checks"]
    assert any("by country (20) differs" in c for c in checks)
    checks = put(client, auth, report_id, "B9", recordable_accidents="1")["checks"]
    assert any("per 100 or per 500" in c for c in checks)
    checks = put(client, auth, report_id, "B10", pay_gap_required="yes", employees_covered="30")["checks"]
    assert any("obliged" in c for c in checks) and any("more employees under a collective agreement" in c for c in checks)


def test_text_from_before_the_field_was_a_table_is_kept():
    stored = {"B1.sites": "Utrecht (bakery and shop)", "B2.measures": "LED lighting", "B7.waste": "31"}
    assert reports.rows(stored, "B1.sites") == [{"address": "Utrecht (bakery and shop)"}]
    assert reports.rows(stored, "B2.measures") == [{"description": "LED lighting"}] and reports.rows(stored, "B7.waste") == []


def test_official_lists_are_offered_while_typing(client, auth):
    options = client.get("/lists/waste", headers=auth).text
    assert options.count("<option") == len(template_lists.wastes()) > 850 and 'value="20 01 08"' in options
    assert 'value="Belgium"' in client.get("/lists/countries", headers=auth).text
    assert client.get("/lists/passwords", headers=auth).status_code == 404 and client.get("/lists/waste", follow_redirects=False).status_code != 200


def test_every_table_column_has_a_known_kind():
    for disclosure in vsme.BASIC_MODULE:
        for field in disclosure.fields:
            assert (field.kind == "table") == bool(field.columns), field.key
            assert {c.kind for c in field.columns} <= {"number", "text", "choice", "country", "waste"}
    assert json.dumps(vsme.UNITS)


def test_a_second_report_shows_the_figures_of_the_year_before(client, auth):
    company = client.post("/api/companies", json={"name": "Bakkerij De Korenschoof", "sector": "Bakery", "country": "Netherlands"}, headers=auth).json()["id"]
    first, second = (client.post(f"/api/companies/{company}/reports", json={"year": year}, headers=auth).json()["id"] for year in (2027, 2028))
    put(client, auth, second, "B1", employees="24")
    assert "| Datapoint | Value |" in client.get(f"/api/reports/{second}/export.md", headers=auth).text  # nothing filled in for 2027 yet
    put(client, auth, first, "B1", employees="20", turnover_eur="5000000", legal_form="B.V.")
    put(client, auth, first, "B3", electricity_mwh="400", electricity_renewable_mwh="100", fuels_mwh="300", fuels_renewable_mwh="30")
    put(client, auth, first, "B9", recordable_accidents="1", accident_rate_basis="500")
    put(client, auth, second, "B1", employees="24", turnover_eur="5500000", legal_form="B.V.")
    put(client, auth, second, "B3", electricity_mwh="380", electricity_renewable_mwh="190", fuels_mwh="290", fuels_renewable_mwh="29", scope1_tco2e="50", scope2_location_tco2e="60")
    put(client, auth, second, "B9", recordable_accidents="1", accident_rate_basis="100")

    text = client.get(f"/api/reports/{second}/export.md", headers=auth).text
    link = client.post(f"/api/reports/{second}/shares", json={}, headers=auth).json()["url"]
    page = client.get(link[link.index("/shared/"):]).text
    assert '<th scope="col">2027</th>' in page and '<td class="long">20 headcount</td>' in page
    assert "| Datapoint | 2028 | 2027 |" in text and "| Number of employees | 24 headcount | 20 headcount |" in text
    assert "190 MWh | 100 MWh |" in text and "29 MWh | 30 MWh |" in text  # two fields with nearly the same name stay apart
    assert "| Scope 1 emissions | 50 tCO2e | not reported |" in text
    assert "| GHG intensity (extra, the standard does not ask for it) |" in text  # a colon in a name would split the row in the wrong place
    assert "| Legal form | B.V. |  |" in text  # only figures are compared
    assert "25 (Rate of recordable accidents per 500 full-time workers) |" in text  # another basis last year is said, not hidden
    assert "| Datapoint | Value |" in client.get(f"/api/reports/{first}/export.md", headers=auth).text


def test_amounts_in_tables_are_compared_by_kind_not_by_row(client, auth):
    company = client.post("/api/companies", json={"name": "Bakkerij De Korenschoof", "sector": "Bakery", "country": "Netherlands"}, headers=auth).json()["id"]
    first, second = (client.post(f"/api/companies/{company}/reports", json={"year": year}, headers=auth).json()["id"] for year in (2027, 2028))
    paper = {"type": "20 01 01", "amount": "3", "unit": "tonnes", "recycled_pct": "100", "reuse_pct": "0"}
    put(client, auth, first, "B7", waste=WASTE)
    put(client, auth, second, "B7", waste=[paper, {**WASTE[0], "amount": "12"}])
    lines = client.get(f"/api/reports/{second}/export.md", headers=auth).text.splitlines()
    kitchen, new, gone = (next(line for line in lines if code in line).split(" | ") for code in ("20 01 08", "20 01 01", "20 01 21"))
    assert "Amount: 12 tonnes" in kitchen[1] and "Amount: 14 tonnes" in kitchen[2]  # another row last year
    assert "3 tonnes" in new[1] and new[2] == "not reported |"
    assert gone[1] == "not reported" and "200 kg" in gone[2]


@pytest.mark.parametrize(("rows", "message"), [
    ([{"name": "ammonia", "air_kg": "12,5"}], None), ([{"name": "ammonia"}], "enter the amount"),
    ([{"name": "ammonia", "air_kg": "1"}, {"name": "NH3", "water_kg": "2"}], "Ammonia (NH3) occurs twice"),
    ([{"name": f"Substance {n}", "air_kg": "1"} for n in range(12)], "room for 11"),
])
def test_pollutants_are_checked_against_the_european_list(client, auth, report_id, rows, message):
    saved = put(client, auth, report_id, "B4", pollution_reporting_required="yes", pollutants=rows)
    assert message in saved["errors"].get("pollutants", "") if message else saved["errors"] == {}
    assert any(check.startswith("B4: give either") for check in saved["checks"]) is bool(message)
    if message is None:
        assert client.get(f"/api/reports/{report_id}", headers=auth).json()["datapoints"]["B4.pollutants"] == [{"name": "Ammonia (NH3)", "air_kg": "12.5"}]
        both = put(client, auth, report_id, "B4", pollution_reporting_required="yes", pollutants=rows, public_report="report.pdf")["checks"]
        assert any("not both" in check for check in both) and any("has to start with" in check for check in both)
        assert "Ammonia (NH3)" in client.get("/lists/pollutants", headers=auth).text


def test_confidential_sections_stay_in_the_app(client, auth, report_id):
    put(client, auth, report_id, "B1", employees="24", turnover_eur="5000000")
    put(client, auth, report_id, "B3", electricity_mwh="417", fuels_mwh="300", scope1_tco2e="50", scope2_location_tco2e="60")
    events(client.post(f"/api/reports/{report_id}/disclosures/B3/draft", headers=auth))
    before = client.get(f"/api/reports/{report_id}", headers=auth).json()["completeness"]["B3"]
    checks = put(client, auth, report_id, "B1", employees="24", turnover_eur="5000000", omitted=[{"section": "B3 Energy"}])["checks"]
    assert any(check.startswith("B3: the text was written before") for check in checks)
    shares = [client.post(f"/api/reports/{report_id}/shares", json={"scope": scope}, headers=auth).json()["url"] for scope in ("full", "cap")]
    paths = [path[path.index("/shared/"):] for path in shares]
    pages = [client.get(p).text for path in paths for p in (path, f"{path}/report.md")] + [client.get(f"/api/reports/{report_id}/export.md", headers=auth).text]
    for text in pages:
        assert "417" not in text and "717" not in text and "50 tCO2e" in text
    assert "Section: B3 Energy" in pages[-1]
    report = client.get(f"/api/reports/{report_id}", headers=auth).json()
    assert report["datapoints"]["B3.electricity_mwh"] == "417"  # kept for the company itself
    assert (before["required"], report["completeness"]["B3"]["required"]) == (4, 2)
    client.post(f"/api/reports/{report_id}/disclosures/B3/draft", headers=auth)
    assert not any("the text was written before" in check for check in client.get(f"/api/reports/{report_id}", headers=auth).json()["checks"])


def test_a_confidential_profile_hides_country_and_sector(client, auth, report_id, llm):
    put(client, auth, report_id, "B1", employees="24", country="Netherlands", omitted=[{"section": next(iter(vsme.OMITTABLE))}])
    put(client, auth, report_id, "B2", has_measures="no")
    for scope in ("full", "cap"):
        link = client.post(f"/api/reports/{report_id}/shares", json={"scope": scope}, headers=auth).json()["url"]
        page = client.get(link[link.index("/shared/"):]).text
        assert "Bakery" not in page and "Netherlands" not in page and "24 headcount" not in page
    client.post(f"/api/reports/{report_id}/disclosures/B2/draft", headers=auth)
    assert "sector not given, country not given" in str(llm.calls[-1])


def test_every_field_can_be_left_out_once():
    known = {f"{d.code}.{f.key}" for d in vsme.BASIC_MODULE for f in d.fields}
    listed = [key for keys, _ in vsme.OMITTABLE.values() for key in keys]
    assert len(listed) == len(set(listed)) and known - set(listed) == {f"B1.{key}" for key in (
        "reporting_option", "basis", "compliance_statement", "omitted", "identifier_scheme", "identifier")}


def test_a_group_lists_its_subsidiaries(client, auth, report_id):
    subsidiary = [{"name": "Voorbeeld Winkel B.V.", "address": "Voorbeeldstraat 1, Utrecht"}]
    assert any("subsidiaries" in check for check in put(client, auth, report_id, "B1", basis="Consolidated")["checks"])
    assert not any("subsidiaries" in check for check in put(client, auth, report_id, "B1", basis="Consolidated", subsidiaries=subsidiary)["checks"])
    assert any("individual basis" in check for check in put(client, auth, report_id, "B1", basis="Individual", subsidiaries=subsidiary)["checks"])
