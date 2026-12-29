"""The AI agent service: streaming drafts, caching, number checks, quotas, review agent."""
from conftest import events
from fakes import answer, call
from test_platform import B1, B3

from app.config import settings


def draft(client, auth, report_id, code="B3"):
    return client.post(f"/api/reports/{report_id}/disclosures/{code}/draft", headers=auth)


def test_draft_streams_tokens_then_done_and_is_metered(client, auth, report_id, llm):
    text = "In 2026 the company used 600.5 MWh of energy, 10% renewable."
    llm.drafts = [text]
    client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": B1}, headers=auth)
    client.put(f"/api/reports/{report_id}/disclosures/B3", json={"values": B3}, headers=auth)
    response = draft(client, auth, report_id)
    assert response.headers["content-type"].startswith("text/event-stream")
    stream = events(response)
    tokens = [e["text"] for e in stream if e["type"] == "token"]
    assert len(tokens) > 3 and "".join(tokens) == text
    assert stream[-1]["type"] == "done" and stream[-1]["cached"] is False and stream[-1]["unverified"] == []
    prompt = llm.calls[-1][1][0].content
    assert "the standard does not ask for it): 54.17 tCO2e per million EUR turnover" in prompt and "Scope 1 emissions: 76 tCO2e" in prompt
    assert "Turnover (from B1): 2,400,000 EUR" in prompt  # context the intensity is based on
    report = client.get(f"/api/reports/{report_id}", headers=auth).json()
    assert report["drafts"]["B3"]["text"].startswith("In 2026 the company used 600.5 MWh")
    assert client.get("/api/billing/usage", headers=auth).json()["drafts_used"] == 1


def test_same_inputs_replay_from_cache_for_free(client, auth, report_id, llm):
    client.put(f"/api/reports/{report_id}/disclosures/B3", json={"values": B3}, headers=auth)
    first, second = events(draft(client, auth, report_id)), events(draft(client, auth, report_id))
    assert second[-1]["cached"] is True and second[-1]["draft_id"] == first[-1]["draft_id"]
    assert llm.streams == 1 and client.get("/api/billing/usage", headers=auth).json()["drafts_used"] == 1
    client.put(f"/api/reports/{report_id}/disclosures/B3", json={"values": {**B3, "scope1_tco2e": "80"}}, headers=auth)
    assert events(draft(client, auth, report_id))[-1]["cached"] is False and llm.streams == 2


def test_invented_numbers_are_flagged(client, auth, report_id, llm):
    llm.drafts = ["Electricity use was 180 MWh and the company cut emissions by 42% since 2019."]
    client.put(f"/api/reports/{report_id}/disclosures/B3", json={"values": B3}, headers=auth)
    done = events(draft(client, auth, report_id))[-1]
    assert done["unverified"] == ["42%"]
    page = client.get(f"/reports/{report_id}", headers=auth)
    assert "Check these numbers, they are not in your data: 42%" in page.text


def test_free_plan_quota_then_upgrade(client, auth, report_id, llm):
    for code in ["B1", "B2", "B3", "B4", "B5"]:
        assert events(draft(client, auth, report_id, code))[-1]["type"] == "done"
    blocked = draft(client, auth, report_id, "B6")
    assert blocked.status_code == 402 and "Upgrade" in blocked.json()["detail"]
    assert client.post("/api/billing/plan", json={"plan": "pro"}, headers=auth).json()["drafts_limit"] == 200
    assert events(draft(client, auth, report_id, "B6"))[-1]["type"] == "done"


def test_ai_rate_limit(client, auth, report_id, monkeypatch):
    monkeypatch.setattr(settings, "rate_limit_ai", 2)
    codes = [draft(client, auth, report_id, code).status_code for code in ["B1", "B2", "B3"]]
    assert codes == [200, 200, 429]


def test_failed_ai_call_is_not_charged(client, auth, report_id, llm):
    llm.fail = True
    stream = events(draft(client, auth, report_id))
    assert stream[-1]["type"] == "error" and "does not count" in stream[-1]["message"]
    assert "upstream timeout" not in stream[-1]["message"]  # details go to the log
    assert client.get("/api/billing/usage", headers=auth).json()["drafts_used"] == 0


def test_missing_api_key_gives_503(tmp_path):
    from conftest import signup
    from fastapi.testclient import TestClient

    from app.llm import LLMConfigError
    from app.main import create_app

    def no_key():
        raise LLMConfigError("Set ANTHROPIC_API_KEY in .env (or choose another LLM_PROVIDER).")

    with TestClient(create_app(database_url=f"sqlite:///{tmp_path / 'x.db'}", llm_factory=no_key)) as c:
        auth = signup(c)
        company = c.post("/api/companies", json={"name": "X"}, headers=auth).json()
        rid = c.post(f"/api/companies/{company['id']}/reports", json={"year": 2026}, headers=auth).json()["id"]
        response = c.post(f"/api/reports/{rid}/disclosures/B3/draft", headers=auth)
        assert response.status_code == 503 and "ANTHROPIC_API_KEY" in response.json()["detail"]


def test_review_agent_uses_tools_and_flags_issues(client, auth, report_id, llm):
    client.put(f"/api/reports/{report_id}/disclosures/B1", json={"values": B1}, headers=auth)
    client.put(f"/api/reports/{report_id}/disclosures/B8", json={"values": {"employees_permanent": "20", "employees_temporary": "3", "employees_female": "11", "employees_male": "13"}}, headers=auth)
    llm.replies = [
        call("get_disclosure", code="B8"),
        call("calculate", expression="20 + 3"),
        call("flag_issue", code="B8", severity="high", message="Contracts add up to 23, B1 says 24 employees."),
        answer("One inconsistency in B8; the rest is ready for drafting."),
    ]
    result = client.post(f"/api/reports/{report_id}/review", headers=auth).json()
    assert result["issues"] == [{"disclosure": "B8", "severity": "high", "message": "Contracts add up to 23, B1 says 24 employees."}]
    assert result["summary"].startswith("One inconsistency")
    tool_outputs = [m.content for m in llm.calls[-1][1] if m.role == "tool"]
    assert '"missing_required"' in tool_outputs[0] and tool_outputs[1] == "20 + 3 = 23"
    assert client.get("/api/billing/usage", headers=auth).json()["reviews_used"] == 1


def test_demo_recording_script_runs_end_to_end(tmp_path):
    import importlib.util
    from pathlib import Path

    from fakes import ScriptedLLM, answer, call

    spec = importlib.util.spec_from_file_location("record_demo", Path(__file__).resolve().parents[1] / "scripts" / "record_demo.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    llm = ScriptedLLM(replies=[call("flag_issue", code="B8", severity="high", message="23 is not 24."), answer("One issue.")])
    recording = module.record(llm_factory=lambda: llm, out=tmp_path / "recording.json")
    assert set(recording["drafts"]) == set(module.DRAFT)
    assert recording["review"]["issues"][0]["disclosure"] == "B8"
    assert "B3" in recording["export_markdown"] and (tmp_path / "recording.json").exists()


def test_an_empty_draft_is_not_charged_stored_or_replayed(client, auth, report_id, llm):
    llm.drafts = ["", "  \n", "The bakery reports its data as entered."]
    for _ in range(2):  # the model returns nothing, twice
        stream = events(draft(client, auth, report_id))
        assert stream[-1]["type"] == "error" and "does not count" in stream[-1]["message"]
    assert client.get("/api/billing/usage", headers=auth).json()["drafts_used"] == 0
    assert client.get(f"/api/reports/{report_id}", headers=auth).json()["drafts"] == {}

    stream = events(draft(client, auth, report_id))  # the retry reaches the model instead of a cached empty draft
    assert stream[-1]["type"] == "done" and stream[-1]["cached"] is False and llm.streams == 3
    assert client.get("/api/billing/usage", headers=auth).json()["drafts_used"] == 1
