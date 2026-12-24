"""Stripe test-mode billing (signed webhooks drive plan changes) and LLM tracing with cost."""

import json

import pytest
from conftest import events, signup

from app.services import payments

SECRET = "whsec_test_secret"


@pytest.fixture()
def stripe_env(monkeypatch):
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_test_dummy")
    monkeypatch.setenv("STRIPE_PRICE_PRO", "price_test_pro")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)


def post_event(client, event: dict, secret: str = SECRET, timestamp: int | None = None):
    payload = json.dumps(event).encode()
    return client.post(
        "/api/billing/webhook",
        content=payload,
        headers={"Stripe-Signature": payments.sign(payload, secret, timestamp), "Content-Type": "application/json"},
    )


def test_signature_verification():
    payload = b'{"id": "evt_1"}'
    header = payments.sign(payload, SECRET, timestamp=1_700_000_000)
    assert payments.verify_signature(payload, header, SECRET, now=1_700_000_100)["id"] == "evt_1"
    with pytest.raises(payments.SignatureError, match="does not match"):
        payments.verify_signature(payload, header, "whsec_other", now=1_700_000_100)
    with pytest.raises(payments.SignatureError, match="tolerance"):
        payments.verify_signature(payload, header, SECRET, now=1_700_001_000)
    with pytest.raises(payments.SignatureError, match="malformed"):
        payments.verify_signature(payload, "v1=abc", SECRET)
    with pytest.raises(payments.SignatureError):
        payments.verify_signature(payload + b" ", header, SECRET, now=1_700_000_100)  # tampered body


def test_webhook_needs_configuration(client):
    assert post_event(client, {"id": "evt_x", "type": "ping"}).status_code == 404


def test_webhooks_upgrade_then_downgrade_once_each(client, stripe_env):
    auth = signup(client)
    user_id = client.get("/api/me", headers=auth).json()["id"]
    completed = {
        "id": "evt_checkout", "type": "checkout.session.completed",
        "data": {"object": {"mode": "subscription", "client_reference_id": str(user_id), "customer": "cus_123", "subscription": "sub_123"}},
    }
    assert post_event(client, completed).json()["result"] == f"user {user_id} upgraded to pro"
    assert client.get("/api/billing/usage", headers=auth).json()["plan"] == "pro"
    assert post_event(client, completed).json()["result"] == "duplicate"  # Stripe retries are applied once

    assert post_event(client, completed, secret="whsec_wrong").status_code == 400
    assert post_event(client, completed, timestamp=1).status_code == 400  # replayed old event

    deleted = {"id": "evt_deleted", "type": "customer.subscription.deleted", "data": {"object": {"customer": "cus_123", "status": "canceled"}}}
    assert post_event(client, deleted).json()["result"] == f"user {user_id} now on free"
    assert client.get("/api/billing/usage", headers=auth).json()["plan"] == "free"


def test_checkout_and_demo_switch_with_stripe(client, stripe_env, monkeypatch):
    auth = signup(client)
    sent = {}

    def fake_post(config, path, params, idempotency_key=None):
        sent.update(path=path, params=params)
        return {"url": "https://checkout.stripe.com/c/pay/cs_test_123"}

    monkeypatch.setattr(payments, "_post", fake_post)
    response = client.post("/api/billing/checkout", headers=auth)
    assert response.json() == {"url": "https://checkout.stripe.com/c/pay/cs_test_123"}
    assert sent["path"] == "/checkout/sessions" and sent["params"]["line_items[0][price]"] == "price_test_pro"
    assert sent["params"]["mode"] == "subscription" and sent["params"]["customer_email"] == "owner@bakery.nl"
    # With Stripe on, the free plan switch is gone: only a verified payment upgrades.
    assert client.post("/api/billing/plan", json={"plan": "pro"}, headers=auth).status_code == 409
    assert client.get("/api/billing/usage", headers=auth).json()["plan"] == "free"


def test_checkout_without_stripe_points_to_demo_mode(client, auth):
    assert client.post("/api/billing/checkout", headers=auth).status_code == 409


def test_llm_calls_are_traced_with_gen_ai_attributes_and_cost(client, auth, report_id, monkeypatch):
    monkeypatch.setenv("LLM_PRICE_INPUT_EUR_PER_MTOK", "3")
    monkeypatch.setenv("LLM_PRICE_OUTPUT_EUR_PER_MTOK", "15")
    done = events(client.post(f"/api/reports/{report_id}/disclosures/B3/draft", headers=auth))[-1]
    assert done["type"] == "done"

    span = client.app.state.ai.recorder.recent[-1]
    attrs = span.attributes
    assert attrs["gen_ai.operation.name"] == "chat" and attrs["gen_ai.request.model"] == "scripted-model"
    assert (attrs["gen_ai.usage.input_tokens"], attrs["gen_ai.usage.output_tokens"]) == (120, 45)
    assert attrs["app.cost_eur"] == pytest.approx((120 * 3 + 45 * 15) / 1_000_000)
    assert "app.time_to_first_token_ms" in attrs and span.duration_ms >= 0

    usage = client.get("/api/billing/usage", headers=auth).json()
    assert usage["tokens_this_month"] == 165
    assert usage["ai_cost_eur_this_month"] == pytest.approx(0.0010, abs=1e-4)
