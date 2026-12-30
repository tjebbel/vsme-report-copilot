"""Record one complete run of the copilot on a fictional company, for the key-free demo page.

    python scripts/record_demo.py            # needs an LLM configured in .env; writes demo/recording.json

The script starts the real app on a temporary SQLite database, enters a fictional bakery's data through
the API, asks for a draft of each disclosure and for the review, and saves everything the app returned.
The data contains one deliberate inconsistency (contracts add up to 23, B1 says 24 employees) so the
review has something to find.
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from collections.abc import Callable
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("SECRET_KEY", "demo-recording-only-not-a-real-secret-0123456789")
os.environ["RATE_LIMIT_AI"] = "1000"
os.environ.pop("REDIS_URL", None)

COMPANY = {"name": "Bakkerij De Korenschoof (fictional)", "sector": "Bakery", "country": "Netherlands"}
YEAR = 2026
UTRECHT = {"postal_code": "0000 AA", "city": "Utrecht", "country": "Netherlands"}
INPUTS: dict[str, dict[str, str | list[dict[str, str]]]] = {
    "B1": {"reporting_option": "A: Basic Module", "basis": "Individual", "legal_form": "BV", "nace_code": "C10.71",
           "balance_sheet_total_eur": "850000", "turnover_eur": "2400000", "employees": "24", "country": "Netherlands",
           "sites": [{"address": "Voorbeeldstraat 1", **UTRECHT}, {"address": "Voorbeeldlaan 2", **UTRECHT, "city": "Zeist"}]},
    "B2": {"has_measures": "true", "measures": [{"topic": "Climate change", "description": "LED lighting and heat recovery on the ovens since 2025."},
                                                  {"topic": "Circular economy and Resource Use", "description": "Unsold bread goes to a food bank and to animal feed."}],
           "policies_public": "false", "targets": "20% less gas per kilogram of bread by 2028 compared with 2024."},
    "B3": {"electricity_mwh": "180", "electricity_renewable_mwh": "60", "fuels_mwh": "420.5", "fuels_renewable_mwh": "0", "scope1_tco2e": "76", "scope2_location_tco2e": "54"},
    "B4": {"pollution_reporting_required": "false"},
    "B5": {"has_sensitive_sites": "false"},
    "B6": {"water_withdrawal_m3": "1350", "water_intensive": "false"},
    "B7": {"circular_practices": "Unsold bread is donated or sold as animal feed; flour sacks are returned to the mill.",
           "waste": [{"type": "20 01 08", "amount": "14", "unit": "tonnes", "recycled_pct": "100", "reuse_pct": "0"},
                     {"type": "15 01 01", "amount": "8", "unit": "tonnes", "recycled_pct": "100", "reuse_pct": "0"},
                     {"type": "20 03 01", "amount": "9", "unit": "tonnes", "recycled_pct": "0", "reuse_pct": "0"},
                     {"type": "20 01 21", "amount": "0.2", "unit": "tonnes", "recycled_pct": "0", "reuse_pct": "0"}]},
    "B8": {"employees_permanent": "20", "employees_temporary": "3", "employees_female": "11", "employees_male": "13"},
    "B9": {"recordable_accidents": "1", "accident_rate_basis": "100", "fatalities": "0"},
    "B10": {"minimum_wage_met": "true", "pay_gap_required": "false", "employees_covered": "24", "training_hours": "310"},
    "B11": {"convictions": "0", "fines_eur": "0"},
}
DRAFT = ["B1", "B2", "B3", "B6", "B7", "B8", "B9", "B10"]


def record(llm_factory: Callable | None = None, out: Path = ROOT / "demo" / "recording.json") -> dict:
    from fastapi.testclient import TestClient

    from app.main import create_app

    with tempfile.TemporaryDirectory() as tmp:
        app = create_app(database_url=f"sqlite:///{Path(tmp) / 'demo.db'}", llm_factory=llm_factory)
        with TestClient(app) as client:
            credentials = {"email": "demo@example.com", "password": "demo-recording-only"}
            client.post("/api/auth/register", json=credentials)
            auth = {"Authorization": f"Bearer {client.post('/api/auth/token', json=credentials).json()['access_token']}"}
            client.post("/api/billing/plan", json={"plan": "pro"}, headers=auth)
            company = client.post("/api/companies", json=COMPANY, headers=auth).json()
            rid = client.post(f"/api/companies/{company['id']}/reports", json={"year": YEAR}, headers=auth).json()["id"]
            for code, values in INPUTS.items():
                response = client.put(f"/api/reports/{rid}/disclosures/{code}", json={"values": values}, headers=auth)
                response.raise_for_status()
                if errors := response.json()["errors"]:
                    raise SystemExit(f"{code}: {errors}")

            drafts = {}
            for code in DRAFT:
                print(f"drafting {code}", file=sys.stderr)
                response = client.post(f"/api/reports/{rid}/disclosures/{code}/draft", headers=auth)
                response.raise_for_status()
                events = [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
                errors = [e["message"] for e in events if e["type"] == "error"]
                if errors:
                    raise SystemExit(f"draft {code} failed: {errors[0]}")
                done = next(e for e in events if e["type"] == "done")
                drafts[code] = {"text": "".join(e["text"] for e in events if e["type"] == "token").strip(), "unverified": done["unverified"]}

            print("reviewing", file=sys.stderr)
            review = client.post(f"/api/reports/{rid}/review", headers=auth)
            review.raise_for_status()
            recording = {
                "recorded_on": date.today().isoformat(),
                "model": app.state.ai.model,
                "company": COMPANY,
                "year": YEAR,
                "inputs": INPUTS,
                "report": client.get(f"/api/reports/{rid}", headers=auth).json(),
                "drafts": drafts,
                "review": review.json(),
                "usage": client.get("/api/billing/usage", headers=auth).json(),
                "export_markdown": client.get(f"/api/reports/{rid}/export.md", headers=auth).text,
            }
        app.state.db.engine.dispose()
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(recording, indent=2, ensure_ascii=False))
    print(f"wrote {out}", file=sys.stderr)
    return recording


if __name__ == "__main__":
    record()
