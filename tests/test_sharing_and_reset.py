"""Links for people without an account, and passwords for people who forgot theirs."""
import re
from datetime import UTC, datetime, timedelta

import pytest
from conftest import PASSWORD, signup

from app.models import ShareLink
from app.services import accounts, mail, sharing


def make_link(client, auth, report_id, **body) -> dict:
    response = client.post(f"/api/reports/{report_id}/shares", json={"recipient": "Rabobank", **body}, headers=auth)
    assert response.status_code == 201, response.text
    return response.json()


def path(link: dict) -> str:
    return "/shared/" + link["url"].rsplit("/", 1)[1]


def test_a_shared_report_is_readable_without_an_account(client, auth, report_id):
    client.put(f"/api/reports/{report_id}/disclosures/B6", json={"values": {"water_withdrawal_m3": "1350"}}, headers=auth)
    link = make_link(client, auth, report_id)
    page = client.get(path(link))
    assert page.status_code == 200 and "Bakkerij De Korenschoof" in page.text and "1,350 m3" in page.text
    assert "owner@bakery.nl" not in page.text and "<form" not in page.text and "Rabobank" not in page.text  # nothing about the owner, nothing to change
    assert page.headers["referrer-policy"] == "no-referrer" and "noindex" in page.headers["x-robots-tag"]
    assert client.get(path(link) + "/report.md").status_code == 200
    assert client.get(path(link) + "/report.xlsx").status_code == 200
    assert client.get(f"/api/reports/{report_id}/shares", headers=auth).json()[0]["visits"] == 1


def test_a_link_for_a_customer_shows_only_what_the_value_chain_cap_allows(client, auth, report_id):
    put = lambda code, **values: client.put(f"/api/reports/{report_id}/disclosures/{code}", json={"values": values}, headers=auth)  # noqa: E731
    put("B1", employees="24", turnover_eur="2400000", certifications="Example label")
    put("B3", electricity_mwh="180", fuels_mwh="420", scope1_tco2e="76", scope2_location_tco2e="54")
    put("B6", water_withdrawal_m3="1350")
    put("B9", recordable_accidents="1", accident_rate_basis="100", fatalities="0")
    put("B10", minimum_wage_met="true", pay_gap_required="true", hourly_pay_male_eur="24", hourly_pay_female_eur="22", employees_covered="24", training_hours="310")
    put("B11", convictions="2", fines_eur="5000")
    link = client.post(f"/api/reports/{report_id}/shares", json={"recipient": "Customer", "scope": "cap"}, headers=auth).json()
    assert link["scope"] == "cap"
    for text in (client.get(path(link)).text, client.get(path(link) + "/report.md").text):
        assert "value-chain cap" in text and "600 MWh" in text and "1,350 m3" in text and "4.17" in text and "12.9 hours per employee" in text
        for kept_back in ("Example label", "420", "5,000", "Fatalities", "pay gap", "B11", "B2 "):
            assert kept_back not in text, kept_back
    assert client.get(path(link) + "/report.xlsx").status_code == 404  # the template holds the whole report

    put("B1", employees="8")  # up to 10 employees a customer may ask for less: no energy, water or waste
    small = client.get(path(link)).text
    assert "1,350 m3" not in small and "MWh" not in small and "Number of employees" in small
    put("B1", employees="")
    assert "1,350 m3" not in client.get(path(link)).text  # an unknown size shows the least
    assert client.post(f"/api/reports/{report_id}/shares", json={"scope": "everything"}, headers=auth).status_code == 422


def test_an_older_database_gets_the_new_column(tmp_path):
    from sqlalchemy import inspect, text

    from app.db import Database

    database = Database(f"sqlite:///{tmp_path}/old.db")
    database.create_all()
    with database.engine.begin() as connection:
        connection.execute(text("ALTER TABLE share_links DROP COLUMN scope"))
    database.create_all()
    assert "scope" in {column["name"] for column in inspect(database.engine).get_columns("share_links")}


def test_wrong_expired_and_withdrawn_links_look_the_same(client, auth, report_id):
    link, second = make_link(client, auth, report_id), make_link(client, auth, report_id)
    good = path(link)
    wrong = [good[:-1] + ("0" if good[-1] != "0" else "1"), "/shared/1", "/shared/999-abc", "/shared/x-y", "/shared/" + "1" * 200]
    client.delete(f"/api/reports/{report_id}/shares/{second['id']}", headers=auth)
    with client.app.state.db.sessions() as session:
        session.get(ShareLink, link["id"]).expires_at = datetime.now(UTC) - timedelta(minutes=1)
        session.commit()
    answers = {client.get(p).text for p in [good, path(second), *wrong]}
    assert len(answers) == 1 and client.get(good).status_code == 404


def test_only_the_owner_makes_and_withdraws_links(client, auth, report_id):
    link, other = make_link(client, auth, report_id), signup(client, "someone@else.nl")
    assert client.post(f"/api/reports/{report_id}/shares", json={}, headers=other).status_code == 404
    assert client.delete(f"/api/reports/{report_id}/shares/{link['id']}", headers=other).status_code == 404
    assert client.get(path(link)).status_code == 200


def test_links_end_with_the_report(client, auth, report_id):
    link = make_link(client, auth, report_id)
    client.delete(f"/api/reports/{report_id}", headers=auth)
    assert client.get(path(link)).status_code == 404


def test_the_number_and_the_term_of_links_are_limited(client, auth, report_id):
    assert client.post(f"/api/reports/{report_id}/shares", json={"days": 3650}, headers=auth).status_code == 422
    for _ in range(sharing.MAX_ACTIVE):
        make_link(client, auth, report_id)
    assert client.post(f"/api/reports/{report_id}/shares", json={}, headers=auth).status_code == 422


def test_sharing_from_the_report_page(client, auth, report_id):
    page = client.post(f"/reports/{report_id}/shares", data={"recipient": "ING", "days": "7"}, headers=auth).text
    assert "The link is ready" in page and "ING" in page
    withdraw = re.search(r'action="(/reports/\d+/shares/\d+/withdraw)"', page).group(1)
    assert "no longer works" in client.post(withdraw, headers=auth).text


def test_links_stay_out_of_the_log(client, auth, report_id, caplog):
    link = make_link(client, auth, report_id)
    caplog.set_level("INFO", logger="copilot")
    caplog.clear()
    client.get(path(link))
    ours = [r.getMessage() for r in caplog.records if r.name == "copilot"]
    assert any("/shared/..." in line for line in ours) and not any(path(link) in line for line in ours)


def test_a_link_with_odd_digits_is_just_a_wrong_link(client):
    for token in ("\u00b2-abc", "\u0663-abc"):  # str.isdigit() accepts both; int() refuses the first
        assert client.get(f"/shared/{token}").status_code == 404


def test_visits_at_the_same_moment_all_count(client, auth, report_id):
    link = make_link(client, auth, report_id)
    sessions = client.app.state.db.sessions
    with sessions() as one, sessions() as two:
        seen = [(db, db.get(ShareLink, link["id"])) for db in (one, two)]  # both read the row before either writes
        for db, row in seen:
            sharing.count_visit(db, row)
    assert client.get(f"/api/reports/{report_id}/shares", headers=auth).json()[0]["visits"] == 2


def test_the_data_export_holds_everything_about_a_link(client, auth, report_id):
    link = make_link(client, auth, report_id, scope="cap")
    client.get(path(link))
    client.delete(f"/api/reports/{report_id}/shares/{link['id']}", headers=auth)
    exported = client.get("/api/me/export", headers=auth).json()["companies"][0]["reports"][0]["share_links"][0]
    assert exported["scope"] == "cap" and exported["withdrawn"] is True and exported["visits"] == 1 and exported["last_visit_at"]


# ----------------------------------------------------------------------------- forgotten passwords


@pytest.fixture()
def outbox(monkeypatch) -> list[tuple[str, str, str]]:
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setenv("SMTP_HOST", "mail.example.com")
    monkeypatch.setenv("SMTP_FROM", "noreply@example.com")
    monkeypatch.setattr(mail.Mailer, "send", lambda self, *message: sent.append(message) or True)
    return sent


def reset_path(message: tuple[str, str, str]) -> str:
    return re.search(r"/reset/\S+", message[2]).group(0)


def test_reset_by_mail_works_once_and_ends_old_sessions(client, outbox):
    old = signup(client, "owner@bakery.nl")
    assert "Forgot your password?" in client.get("/login").text
    client.post("/forgot", data={"email": "Owner@bakery.nl"}, headers={"host": "evil.example"})
    assert outbox[0][0] == "owner@bakery.nl" and "evil.example" not in outbox[0][2]  # the address comes from the settings
    link = reset_path(outbox[0])
    assert client.post(link, data={"password": "short"}).status_code == 422
    assert "Your new password is set" in client.post(link, data={"password": "a-brand-new-password"}).text
    assert client.get("/api/me", headers=old).status_code == 401
    assert "no longer works" in client.post(link, data={"password": "another-new-password"}).text
    assert client.post("/api/auth/token", json={"email": "owner@bakery.nl", "password": "a-brand-new-password"}).status_code == 200


def test_an_unknown_address_gets_the_same_answer(client, outbox):
    signup(client, "owner@bakery.nl")
    known, unknown = (client.post("/forgot", data={"email": e}).text for e in ("owner@bakery.nl", "nobody@bakery.nl"))
    assert known == unknown and len(outbox) == 1


def test_reset_links_and_sessions_are_not_interchangeable(client, outbox):
    token = signup(client, "owner@bakery.nl")["Authorization"].split()[1]
    client.post("/forgot", data={"email": "owner@bakery.nl"})
    reset_token = reset_path(outbox[0]).rsplit("/", 1)[1]
    assert client.get("/api/me", headers={"Authorization": f"Bearer {reset_token}"}).status_code == 401
    assert client.post(f"/reset/{token}", data={"password": "a-brand-new-password"}).status_code == 400
    assert client.post("/reset/nonsense", data={"password": "a-brand-new-password"}).status_code == 400


def test_without_a_mail_server_the_page_says_so(client, monkeypatch):
    monkeypatch.delenv("SMTP_HOST", raising=False)
    assert not accounts.can_reset() and "Forgot" not in client.get("/login").text
    assert "cannot send email" in client.get("/forgot").text


def test_mail_password_is_not_sent_without_encryption(monkeypatch):
    calls = []

    class Server:
        def __init__(self, *a, **k): ...
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def ehlo(self): ...
        def has_extn(self, name): return False
        def login(self, *a): calls.append("login")
        def send_message(self, m): calls.append("send")

    monkeypatch.setattr(mail.smtplib, "SMTP", Server)
    assert mail.Mailer("h", 587, "a@b.nl", "user", "secret").send("c@d.nl", "s", "t") is False and calls == []
    assert mail.Mailer("h", 25, "a@b.nl", "", "").send("c@d.nl", "s", "t") is True and calls == ["send"]


def test_the_old_password_still_works_until_the_reset(client, outbox):
    signup(client, "owner@bakery.nl")
    client.post("/forgot", data={"email": "owner@bakery.nl"})
    assert client.post("/api/auth/token", json={"email": "owner@bakery.nl", "password": PASSWORD}).status_code == 200
