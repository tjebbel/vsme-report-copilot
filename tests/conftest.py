import json
import os
import sys
from pathlib import Path

os.environ.setdefault("SECRET_KEY", "test-secret-key-for-pytest-only-0123456789")
os.environ.pop("REDIS_URL", None)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import pytest  # noqa: E402
from fakes import ScriptedLLM  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.main import create_app  # noqa: E402

PASSWORD = "correct-horse-battery"


@pytest.fixture()
def llm() -> ScriptedLLM:
    return ScriptedLLM()


@pytest.fixture()
def client(tmp_path, llm) -> TestClient:
    app = create_app(database_url=f"sqlite:///{tmp_path / 'test.db'}", llm_factory=lambda: llm)
    with TestClient(app) as c:
        yield c


def signup(client: TestClient, email: str = "owner@bakery.nl") -> dict:
    client.post("/api/auth/register", json={"email": email, "password": PASSWORD})
    token = client.post("/api/auth/token", json={"email": email, "password": PASSWORD}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def auth(client) -> dict:
    return signup(client)


@pytest.fixture()
def report_id(client, auth) -> int:
    company = client.post("/api/companies", json={"name": "Bakkerij De Korenschoof", "sector": "Bakery", "country": "Netherlands"}, headers=auth).json()
    return client.post(f"/api/companies/{company['id']}/reports", json={"year": 2026}, headers=auth).json()["id"]


def events(response) -> list[dict]:
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]
