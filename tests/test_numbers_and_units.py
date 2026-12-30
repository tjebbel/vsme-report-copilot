"""How typed numbers are read, shown and checked. A misread separator is a factor of a thousand."""
import pytest

from app import vsme
from app.services.reports import file_slug, format_number, read_value, unit_checks

NUMBER = vsme.Field("amount", "Amount")


@pytest.mark.parametrize(
    ("typed", "stored"),
    [
        ("24", "24"), ("420,5", "420.5"), ("420.5", "420.5"), ("0.125", "0.125"), ("0,125", "0.125"), (".5", "0.5"),
        ("2.400.000", "2400000"), ("2,400,000", "2400000"), ("2 400 000", "2400000"), ("1.234,5", "1234.5"), ("1,234.5", "1234.5"),
        ("1250.375", "1250.375"), ("12,3750", "12.375"), ("0,00001", "0.00001"),
        (12.375, "12.375"), (180, "180"),  # JSON numbers from the API are taken as they are
    ],
)
def test_numbers_are_read_in_dutch_and_english_notation(typed, stored):
    assert read_value(NUMBER, typed) == (stored, None, None)


def test_a_dutch_thousand_is_read_with_a_note():
    value, error, note = read_value(NUMBER, "1.250")
    assert (value, error) == ("1250", None) and "Read as 1250" in note and "1,25" in note


@pytest.mark.parametrize(("typed", "options"), [("180,000", "180000 or 180"), ("12,375", "12375 or 12,3750")])
def test_a_number_with_two_meanings_is_refused(typed, options):
    value, error, _ = read_value(NUMBER, typed)
    assert value is None and options in error


@pytest.mark.parametrize("typed", ["nan", "inf", "1e400", "1_000", "1,2,3", "1.23.456", "1.2,3,4", "veel", "-5", "−5", "9" * 40, float("nan"), -1])
def test_other_input_is_refused(typed):
    value, error, _ = read_value(NUMBER, typed)
    assert value is None and error


def test_yes_and_no_and_nothing_else():
    field = vsme.Field("ok", "Fine", "bool")
    assert [read_value(field, v)[0] for v in ("yes", "Ja", True, "no", "nee", False, "")] == ["yes", "yes", "yes", "no", "no", "no", None]
    assert read_value(field, "maybe")[1]


def test_small_values_keep_their_digits():
    assert [format_number(v) for v in (0.125, 0.004, 0, 54.1666, 2_400_000)] == ["0.125", "0.004", "0", "54.17", "2,400,000"]


def test_saving_twice_changes_nothing(client, auth, report_id):
    url = f"/api/reports/{report_id}/disclosures/B3"
    client.put(url, json={"values": {"electricity_mwh": "12,3750"}}, headers=auth)
    shown = client.get(f"/api/reports/{report_id}", headers=auth).json()["datapoints"]["B3.electricity_mwh"]
    assert shown == "12.375"
    client.put(url, json={"values": {"electricity_mwh": shown}}, headers=auth)  # what the form sends back
    assert client.get(f"/api/reports/{report_id}", headers=auth).json()["datapoints"]["B3.electricity_mwh"] == "12.375"


def test_the_form_keeps_a_refused_entry_and_shows_how_a_number_was_read(client, auth, report_id):
    page = client.post(f"/reports/{report_id}/disclosures/B3", data={"electricity_mwh": "180,000", "fuels_mwh": "1.250"}, headers=auth).text
    assert 'value="180,000"' in page and "180000 or 180" in page
    assert 'value="1250"' in page and "Read as 1250" in page


def test_unit_mistakes_are_noticed():
    right = {"B3.fuels_mwh": "420.5", "B3.scope1_tco2e": "76", "B3.electricity_mwh": "180", "B3.scope2_location_tco2e": "39.6",
             "B1.turnover_eur": "2400000", "B1.employees": "24"}
    assert unit_checks(right) == []
    assert "per MWh of fuel" in unit_checks({**right, "B3.scope1_tco2e": "76000"})[0]  # kilograms
    assert "in kWh" in unit_checks({**right, "B3.fuels_mwh": "420500"})[0]
    assert "in kilograms" in unit_checks({**right, "B3.scope2_location_tco2e": "39600"})[0]
    assert "not in thousands" in unit_checks({**right, "B1.turnover_eur": "2400"})[0]
    assert unit_checks({"B3.fuels_mwh": "100", "B3.scope1_tco2e": "0"}) == []  # all purchased heat


def test_file_names_are_plain_ascii():
    assert [file_slug(n) for n in ('Łódź "BV"', "Café Zoë", "株式会社", "../../etc")] == ["odz-bv", "cafe-zoe", "company", "etc"]


def test_a_json_number_too_large_for_a_float_is_refused_not_a_crash(client, auth, report_id):
    body = '{"values": {"employees": 1' + "0" * 400 + "}}"
    response = client.put(f"/api/reports/{report_id}/disclosures/B1", content=body, headers={**auth, "content-type": "application/json"})
    assert response.status_code == 200 and "too large" in response.json()["errors"]["employees"]


def test_headcounts_with_decimals_add_up(client, auth, report_id):
    put = lambda code, **values: client.put(f"/api/reports/{report_id}/disclosures/{code}", json={"values": values}, headers=auth).json()  # noqa: E731
    put("B1", employees=0.8)  # counted in full-time equivalents; 0.1 + 0.7 is 0.7999999999999999 to a computer
    parts = {"employees_permanent": 0.1, "employees_temporary": 0.7, "employees_female": 0.1, "employees_male": 0.7}
    assert not [c for c in put("B8", **parts)["checks"] if c.startswith("B8")]
    assert len([c for c in put("B8", **{**parts, "employees_male": 0.8, "employees_temporary": 0.8})["checks"] if c.startswith("B8")]) == 2


def test_a_number_too_large_for_a_float_is_not_verified():
    from app.numbers import unverified_numbers

    huge = "9" * 400
    assert unverified_numbers(f"The total is {huge}.", ["5"]) == [huge]
