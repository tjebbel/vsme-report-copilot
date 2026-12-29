"""Gateway, business logic and billing: auth, ownership, validation, checks, limits."""
from conftest import PASSWORD, signup

from app.config import settings

B1 = {"reporting_option": "A: Basic Module", "basis": "Individual", "legal_form": "BV", "nace_code": "C10.71",
      "balance_sheet_total_eur": "850.000", "turnover_eur": "2.400.000", "employees": "24", "country": "Netherlands"}
B3 = {"electricity_mwh": "180", "electricity_renewable_mwh": "60", "fuels_mwh": "420,5", "scope1_tco2e": "76", "scope2_location_tco2e": "54"}


def test_register_token_and_me(client):
    assert client.post("/api/auth/register", json={"email": "a@b.nl", "password": PASSWORD}).status_code == 201
    assert client.post("/api/auth/register", json={"email": "A@b.nl", "password": PASSWORD}).status_code == 409
    assert client.post("/api/auth/register", json={"email": "c@d.nl", "password": "short"}).status_code == 422
    assert client.post("/api/auth/token", json={"email": "a@b.nl", "password": "wrong-password!"}).status_code == 401
    token = client.post("/api/auth/token", json={"email": "a@b.nl", "password": PASSWORD}).json()["access_token"]
    me = client.get("/api/me", headers={"Authorization": f"Bearer {token}"})
    assert me.status_code == 200 and me.json()["usage"]["plan"] == "free"
    assert client.get("/api/me").status_code == 401
    assert "X-Request-ID" in me.headers


def test_web_pages_need_a_session_cookie(client):
    assert client.get("/dashboard", follow_redirects=False).headers["location"] == "/login"
    response = client.post("/register", data={"email": "web@user.nl", "password": PASSWORD}, follow_redirects=False)
    assert response.status_code == 303 and "session" in response.cookies
    page = client.get("/dashboard")
    assert page.status_code == 200 and "Add a company" in page.text


def test_reports_are_private_and_plans_limit_companies(client, auth, report_id):
    assert client.post("/api/companies", json={"name": "Second"}, headers=auth).status_code == 402
    other = signup(client, "someone@else.nl")
    assert client.get(f"/api/reports/{report_id}", headers=other).status_code == 404
    assert client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": B1}, headers=other).status_code == 404


def test_save_parses_dutch_numbers_and_tracks_completeness(client, auth, report_id):
    result = client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": {**B1, "employees": "veel"}}, headers=auth).json()
    assert "employees" in result["errors"] and result["filled"] == 7
    result = client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": B1}, headers=auth).json()
    assert result["errors"] == {} and (result["filled"], result["required"]) == (8, 8)
    report = client.get(f"/api/reports/{report_id}", headers=auth).json()
    assert report["datapoints"]["B1.turnover_eur"] == "2400000"
    required = lambda: {code: part["required"] for code, part in client.get(f"/api/reports/{report_id}", headers=auth).json()["completeness"].items()}  # noqa: E731
    assert required()["B3"] == 4 and required()["B8"] == 4
    client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": {**B1, "employees": "10"}}, headers=auth)
    assert (required()["B3"], required()["B6"], required()["B7"], required()["B8"]) == (0, 0, 0, 4)  # voluntary up to 10 employees
    client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": {**B1, "employees": ""}}, headers=auth)
    assert required()["B3"] == 4  # an unknown headcount is not a small company


def test_derived_metrics_and_consistency_checks(client, auth, report_id):
    client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": B1}, headers=auth)
    client.put(f"/api/reports/{report_id}/disclosures/B3", json={"values": B3}, headers=auth)
    client.put(f"/api/reports/{report_id}/disclosures/B8", json={"values": {"employees_permanent": "20", "employees_temporary": "3", "employees_female": "11", "employees_male": "13"}}, headers=auth)
    report = client.get(f"/api/reports/{report_id}", headers=auth).json()
    derived = {k: v["value"] for k, v in report["derived"].items()}
    assert derived["energy_total"] == 600.5 and derived["renewable_share"] == 10.0
    assert derived["ghg_total"] == 130 and derived["ghg_intensity"] == 54.17  # 130 t / EUR 2.4 million
    assert any("permanent plus temporary" in c for c in report["checks"])


def test_rate_limit_returns_429_with_retry_after(client, monkeypatch):
    fresh = signup(client, "busy@user.nl")  # register and token count against the IP, not the user
    monkeypatch.setattr(settings, "rate_limit_api", 3)
    codes = [client.get("/api/me", headers=fresh).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    assert int(client.get("/api/me", headers=fresh).headers["Retry-After"]) > 0


def test_export_markdown(client, auth, report_id):
    client.put(f"/api/reports/{report_id}/disclosures/B3", json={"values": B3}, headers=auth)
    response = client.get(f"/api/reports/{report_id}/export.md", headers=auth)
    assert response.status_code == 200 and "attachment" in response.headers["content-disposition"]
    text = response.text
    assert text.startswith("# Sustainability report 2026: Bakkerij De Korenschoof")
    assert "| Total energy consumption | 600.5 MWh |" in text and "## B11" in text
