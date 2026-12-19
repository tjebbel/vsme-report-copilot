"""Server-rendered pages: landing, report editor, HTMX save, review panel, billing."""
from conftest import PASSWORD
from fakes import answer


def login(client):
    client.post("/register", data={"email": "web@bakery.nl", "password": PASSWORD})


def test_landing_and_login_errors(client):
    assert "Start free" in client.get("/").text
    wrong = client.post("/login", data={"email": "nobody@x.nl", "password": "whatever-123"})
    assert wrong.status_code == 401 and "Wrong email or password" in wrong.text


def test_dashboard_to_report_editor_and_htmx_save(client):
    login(client)
    client.post("/companies", data={"name": "Bakkerij Web", "sector": "Bakery", "country": "Netherlands"})
    dashboard = client.get("/dashboard").text
    assert "Bakkerij Web" in dashboard
    company_id = dashboard.split('action="/companies/')[1].split("/")[0]
    created = client.post(f"/companies/{company_id}/reports", data={"year": "2026"}, follow_redirects=False)
    report_url = created.headers["location"]
    page = client.get(report_url).text
    assert "B3 Energy and greenhouse gas emissions" in page and "Draft B3 with AI" in page and "0% of required" in page

    card = client.post(f"{report_url}/disclosures/B3", data={"electricity_mwh": "180", "fuels_mwh": "abc"})
    assert 'id="card-B3"' in card.text and "is not a number" in card.text and "aria-invalid" in card.text
    card = client.post(f"{report_url}/disclosures/B3", data={"electricity_mwh": "180", "fuels_mwh": "420", "scope1_tco2e": "76", "scope2_location_tco2e": "54"})
    assert "4/4 required" in card.text and "saved" in card.text
    assert 'id="overall" hx-swap-oob="true"' in card.text  # header completeness updates in place


def test_review_panel_and_billing(client, llm):
    login(client)
    client.post("/companies", data={"name": "Review BV"})
    company_id = client.get("/dashboard").text.split('action="/companies/')[1].split("/")[0]
    report_url = client.post(f"/companies/{company_id}/reports", data={"year": "2026"}, follow_redirects=False).headers["location"]
    llm.replies = [answer("Data looks complete enough to start drafting.")]
    panel = client.post(f"{report_url}/review")
    assert "AI data review" in panel.text and "No issues found" in panel.text
    llm.replies = [answer("ok")]
    client.post(f"{report_url}/review")
    blocked = client.post(f"{report_url}/review")
    assert "Upgrade to Pro" in blocked.text  # free plan: 2 reviews a month
    client.post("/billing/plan", data={"plan": "pro"})
    assert "You are on the <strong>Pro</strong> plan" in client.get("/billing").text
