"""Accounts, sessions, limits and headers: what someone with bad intentions, or bad luck, runs into."""
import re
import threading
from pathlib import Path

import pytest
from conftest import PASSWORD, signup
from fakes import answer
from fastapi.testclient import TestClient

from app.config import settings
from app.main import create_app
from app.models import User
from app.services import billing

TEMPLATES = Path(__file__).resolve().parents[1] / "app" / "templates"
HTML = {"accept": "text/html"}


def login(client, email="web@bakery.nl"):
    client.post("/register", data={"email": email, "password": PASSWORD})


# ----------------------------------------------------------------------------- passwords and sessions


@pytest.mark.parametrize("path", ["/login", "/api/auth/token"])
def test_password_guessing_is_slowed_down(client, path):
    signup(client, "owner@bakery.nl")
    guess = {"email": "owner@bakery.nl", "password": "wrong-password-1"}
    codes = [(client.post(path, data=guess) if path == "/login" else client.post(path, json=guess)).status_code for _ in range(15)]
    assert codes[0] == 401 and codes[-1] == 429
    assert codes.count(401) <= settings.rate_limit_login


def test_the_limit_holds_across_the_turn_of_the_minute(monkeypatch):
    from app import gateway

    clock = [119.0]  # one second before a new minute
    monkeypatch.setattr(gateway.time, "time", lambda: clock[0])
    limiter = gateway.MemoryRateLimiter()

    def allowed(n: int) -> int:
        passed = 0
        for _ in range(n):
            try:
                limiter.hit("k", 10)
                passed += 1
            except gateway.RateLimited:
                pass
        return passed

    assert allowed(10) == 10
    clock[0] = 121.0
    assert allowed(10) == 0  # with fixed windows this would be ten more
    clock[0] = 400.0
    assert allowed(12) == 10


def test_unknown_accounts_take_a_password_check_too(client, monkeypatch):
    checked = []
    import app.gateway as gateway

    original = gateway.verify_password
    monkeypatch.setattr(gateway, "verify_password", lambda password, hashed: checked.append(hashed) or original(password, hashed))
    client.post("/api/auth/token", json={"email": "nobody@x.nl", "password": PASSWORD})
    assert len(checked) == 1


def test_changing_the_password_ends_other_sessions(client, auth):
    refused = client.post("/api/auth/password", json={"current": "not-my-password", "new": "a-new-password-1"}, headers=auth)
    assert refused.status_code == 403
    changed = client.post("/api/auth/password", json={"current": PASSWORD, "new": "a-new-password-1"}, headers=auth)
    assert client.get("/api/me", headers=auth).status_code == 401
    assert client.get("/api/me", headers={"Authorization": f"Bearer {changed.json()['access_token']}"}).status_code == 200


def test_password_page_keeps_this_device_logged_in(client):
    login(client)
    assert "not your current password" in client.post("/account/password", data={"current": "wrong-password", "new": "a-new-password-1"}).text
    assert "has been changed" in client.post("/account/password", data={"current": PASSWORD, "new": "a-new-password-1"}).text


def test_very_long_passwords_do_not_reach_the_hasher(client):
    assert client.post("/register", data={"email": "a@b.nl", "password": "x" * 5000}).status_code == 422


def test_cookie_flags(client, monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", True)
    cookie = client.post("/register", data={"email": "a@b.nl", "password": PASSWORD}, follow_redirects=False).headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" in cookie and "SameSite=lax" in cookie


# ----------------------------------------------------------------------------- your own data


def test_export_and_delete_account(client, auth, report_id):
    client.put(f"/api/reports/{report_id}/disclosures/B6", json={"values": {"water_withdrawal_m3": "1350"}}, headers=auth)
    client.post(f"/api/reports/{report_id}/disclosures/B6/draft", headers=auth)
    export = client.get("/api/me/export", headers=auth)
    report = export.json()["companies"][0]["reports"][0]
    assert report["datapoints"] == {"B6.water_withdrawal_m3": "1350"} and report["drafts"][0]["disclosure"] == "B6"
    assert "argon2" not in export.text

    assert client.post("/api/me/delete", json={"password": "wrong-password"}, headers=auth).status_code == 403
    assert client.post("/api/me/delete", json={"password": PASSWORD}, headers=auth).status_code == 204
    assert client.get("/api/me", headers=auth).status_code == 401
    newcomer = signup(client, "next@user.nl")  # may get the freed id in SQLite, but not the old token's access
    assert client.get("/api/me", headers=auth).status_code == 401
    assert client.get(f"/api/reports/{report_id}", headers=newcomer).status_code == 404


def test_account_with_a_paid_plan_is_not_deleted_while_stripe_charges(client, auth, monkeypatch):
    client.post("/api/billing/plan", json={"plan": "pro"}, headers=auth)
    for name in ("STRIPE_SECRET_KEY", "STRIPE_PRICE_PRO", "STRIPE_WEBHOOK_SECRET"):
        monkeypatch.setenv(name, "test")
    assert client.post("/api/me/delete", json={"password": PASSWORD}, headers=auth).status_code == 409


def test_delete_report_and_company_only_your_own(client, auth, report_id):
    other = signup(client, "someone@else.nl")
    company_id = client.get("/api/companies", headers=auth).json()[0]["id"]
    assert client.delete(f"/api/reports/{report_id}", headers=other).status_code == 404
    assert client.delete(f"/api/companies/{company_id}", headers=other).status_code == 404
    assert client.delete(f"/api/reports/{report_id}", headers=auth).status_code == 204
    assert client.delete(f"/api/companies/{company_id}", headers=auth).status_code == 204
    assert client.get("/api/companies", headers=auth).json() == []


def test_delete_buttons_on_the_pages(client):
    login(client)
    client.post("/companies", data={"name": "Tijdelijk BV"})
    page = client.get("/dashboard").text
    company = re.search(r'action="/companies/(\d+)/delete"', page).group(1)
    report_url = client.post(f"/companies/{company}/reports", data={"year": "2026"}, follow_redirects=False).headers["location"]
    assert "The report has been deleted" in client.post(f"{report_url}/delete").text
    assert "Tijdelijk BV" not in client.post(f"/companies/{company}/delete").text


# ----------------------------------------------------------------------------- limits


def test_parallel_requests_cannot_overrun_the_plan(client, auth):
    database, limit = client.app.state.db, billing.PLANS["free"].drafts_per_month
    start, outcomes = threading.Barrier(12), []

    def attempt():
        with database.sessions() as session:
            user = session.query(User).one()
            start.wait()
            try:
                billing.reserve(session, user, "draft")
                outcomes.append("ok")
            except billing.QuotaExceeded:
                outcomes.append("refused")

    threads = [threading.Thread(target=attempt) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert outcomes.count("ok") == limit and outcomes.count("refused") == 12 - limit


def test_failed_review_is_refunded_and_hides_the_details(client, auth, report_id, llm):
    llm.replies = []  # the scripted model runs out of answers: IndexError
    response = client.post(f"/api/reports/{report_id}/review", headers=auth)
    assert response.status_code == 502 and "does not count" in response.json()["detail"]
    page = client.post(f"/reports/{report_id}/review", headers=auth)
    assert page.status_code == 200 and "does not count" in page.text
    assert client.get("/api/billing/usage", headers=auth).json()["reviews_used"] == 0


def test_the_review_button_counts_towards_the_ai_limit(client, auth, report_id, llm, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_ai", 1)
    llm.replies = [answer("Fine."), answer("Fine.")]
    codes = [client.post(f"/reports/{report_id}/review", headers=auth).status_code for _ in range(2)]
    assert codes == [200, 429]


# ----------------------------------------------------------------------------- requests from elsewhere


def test_posts_from_other_websites_are_refused(client):
    login(client)
    change = {"plan": "pro"}
    for headers in ({"sec-fetch-site": "cross-site"}, {"sec-fetch-site": "same-site"}, {"origin": "https://evil.example"}, {"origin": "null"}):
        assert client.post("/billing/plan", data=change, headers=headers).status_code == 403
    assert "on the <strong>Free</strong> plan" in client.get("/billing").text
    for headers in ({"sec-fetch-site": "same-origin"}, {"origin": "http://testserver"}, {}):
        assert client.post("/billing/plan", data=change, headers=headers).status_code == 200
    assert client.get("/dashboard", headers={"sec-fetch-site": "cross-site"}).status_code == 200  # a link in an email works


def test_security_headers_and_no_inline_scripts(client):
    headers = client.get("/").headers
    policy = headers["content-security-policy"]
    assert "script-src 'self';" in policy and "frame-ancestors 'none'" in policy
    assert headers["x-content-type-options"] == "nosniff" and headers["x-frame-options"] == "DENY" and headers["cache-control"] == "no-store"
    assert "cache-control" not in client.get("/static/app.css").headers
    assert "cdn.jsdelivr.net" in client.get("/docs").headers["content-security-policy"]
    for template in TEMPLATES.glob("*.html"):
        html = template.read_text()
        assert not re.search(r"\son\w+=|<script(?![^>]*src=)|\sstyle=", html), f"inline script or style in {template.name}"


def test_request_ids_from_outside_are_checked(client):
    assert client.get("/healthz", headers={"x-request-id": "abc-123"}).headers["x-request-id"] == "abc-123"
    assert client.get("/healthz", headers={"x-request-id": "x status=200 forged entry"}).headers["x-request-id"] != "x status=200 forged entry"


def test_messages_come_from_the_app_not_from_the_address(client):
    login(client)
    assert "call this number" not in client.get("/dashboard", params={"message": "call this number", "error": "call this number"}).text
    client.post("/companies", data={"name": "Een"})
    assert "does not allow another company" in client.post("/companies", data={"name": "Twee"}).text


# ----------------------------------------------------------------------------- odd input


def test_odd_input_gives_a_message_not_a_crash(client, auth, report_id):
    login(client)
    assert "Give the company a name" in client.post("/companies", data={"name": "x" * 300}).text
    assert "Give the company a name" in client.post("/companies", data={"name": "   "}).text
    client.post("/companies", data={"name": 'Łódź "BV" | test'})
    company = re.search(r'action="/companies/(\d+)/reports"', client.get("/dashboard").text).group(1)
    assert "between 2020 and 2100" in client.post(f"/companies/{company}/reports", data={"year": "-5"}).text
    report = client.post(f"/companies/{company}/reports", data={"year": "2026"}, follow_redirects=False).headers["location"]
    client.post(f"{report}/disclosures/B1", data={"certifications": "Utrecht | shop\nZeist\x00"})
    exported = client.get(f"/api{report}/export.md")
    assert exported.status_code == 200 and "vsme-report-odz-bv-test-2026.md" in exported.headers["content-disposition"]
    assert "Utrecht \\| shop<br>Zeist |" in exported.text
    assert client.get(f"/api{report}/export.xlsx").status_code == 200


def test_errors_are_pages_in_the_browser_and_json_in_the_api(client, auth):
    page = client.get("/reports/99999999999999", headers={**HTML, **auth})
    assert page.status_code == 404 and "Page not found" in page.text
    assert client.get("/api/reports/99999999999999", headers=auth).json() == {"detail": "Report not found."}
    invalid = client.post("/api/auth/register", json={"email": "a@b.nl", "password": "short"})
    assert invalid.status_code == 422 and "short" not in invalid.text.replace("too_short", "")
    expired = client.post("/reports/1/review", headers={"hx-request": "true"})
    assert expired.status_code == 401 and expired.headers["hx-redirect"] == "/login"


def test_a_crash_shows_no_details(database_url, llm):
    app = create_app(database_url=database_url, llm_factory=lambda: llm)

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret detail")

    with TestClient(app, raise_server_exceptions=False) as client:
        page = client.get("/boom", headers=HTML)
        assert page.status_code == 500 and "Something went wrong" in page.text and "secret detail" not in page.text
    app.state.db.engine.dispose()
