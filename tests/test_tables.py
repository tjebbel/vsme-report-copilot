"""Fields with rows: waste by type, sites, topics. From the browser form, from the API, and in the texts."""
import json

import pytest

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
