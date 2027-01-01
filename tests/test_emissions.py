"""The bill-to-B3 calculator: arithmetic, scopes, and the page around it."""
import pytest
from test_web import login

from app import emissions


def test_quantities_become_mwh_and_tonnes_in_the_right_scope():
    result = emissions.calculate({"electricity_kwh": 180_000, "gas_m3": 10_000, "diesel_l": 2_000, "petrol_l": 1_000, "heat_gj": 360}, 2025)
    assert result.fields == {
        "electricity_mwh": 180.0,
        "fuels_mwh": pytest.approx(87.917 + 20.0 + 8.722 + 100.0, abs=0.01),
        "scope1_tco2e": pytest.approx(17.79 + 4.924 + 2.139, abs=0.01),
        "scope2_location_tco2e": pytest.approx(39.6 + 11.502, abs=0.01),
    }


def test_each_year_has_its_own_factors():
    result = emissions.calculate({"electricity_kwh": 180_000, "gas_m3": 10_000, "heat_gj": 360}, 2026).fields
    assert (result["scope1_tco2e"], result["scope2_location_tco2e"]) == (17.79, pytest.approx(36 + 12.35, abs=0.01))
    assert [emissions.factor_year(year) for year in (2020, 2025, 2026, 2030)] == [2025, 2025, 2026, 2026]


def test_wrong_input_is_refused():
    with pytest.raises(ValueError):
        emissions.calculate({"coal_kg": 1}, 2025)
    with pytest.raises(ValueError):
        emissions.calculate({"gas_m3": -1}, 2025)


def new_report(client, year="2025", country="Netherlands"):
    client.post("/companies", data={"name": "Reken BV", "country": country})
    company_id = client.get("/dashboard").text.split('action="/companies/')[1].split("/")[0]
    return client.post(f"/companies/{company_id}/reports", data={"year": year}, follow_redirects=False).headers["location"]


def test_calculator_page_shows_totals_without_saving(client):
    login(client)
    url = new_report(client)
    assert "Calculate from your energy bills" in client.get(url).text
    panel = client.post(f"{url}/energy-calculator", data={"gas_m3": "10.000", "electricity_kwh": "180.000"}).text
    assert 'data-field-scope1_tco2e="17.79"' in panel and 'data-field-scope2_location_tco2e="39.6"' in panel
    assert "use factors for that country and year" not in panel
    assert "0/4 required" in client.get(url).text  # nothing stored
    assert "is not a number" in client.post(f"{url}/energy-calculator", data={"gas_m3": "veel"}).text
    assert "at least one quantity" in client.post(f"{url}/energy-calculator", data={}).text


def test_calculator_warns_for_another_year_and_stays_private(client):
    login(client)
    url = new_report(client, year="2026")
    assert "use factors for that country and year" not in client.post(f"{url}/energy-calculator", data={"gas_m3": "1"}).text
    url = new_report(client, year="2024")
    assert "use factors for that country and year" in client.post(f"{url}/energy-calculator", data={"gas_m3": "1"}).text
    assert client.post("/reports/9999/energy-calculator", data={"gas_m3": "1"}).status_code == 404
