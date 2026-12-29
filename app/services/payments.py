"""Stripe Checkout for the Pro plan, and the webhook that turns payments into plan changes.

Billing runs in demo mode (switch plans without paying) until STRIPE_SECRET_KEY, STRIPE_PRICE_PRO
and STRIPE_WEBHOOK_SECRET are set. Use test-mode keys (sk_test_...) and forward events with the
Stripe CLI: `stripe listen --forward-to localhost:8000/api/billing/webhook`.

The plan only changes when Stripe says so through a signed webhook, never on the redirect back from
Checkout, so a user cannot upgrade by visiting the success URL. Webhook signatures are checked the
way Stripe documents it (HMAC-SHA256 over "timestamp.payload", five-minute tolerance), events are
processed once (Stripe retries deliveries), and the Stripe API is called with plain HTTPS so no
SDK is needed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..models import StripeEvent, User

API = "https://api.stripe.com/v1"
ACTIVE = {"active", "trialing", "past_due"}  # past_due keeps access while Stripe retries the payment


class SignatureError(Exception):
    pass


class PaymentsError(Exception):
    pass


@dataclass(frozen=True)
class StripeConfig:
    secret_key: str
    price_pro: str
    webhook_secret: str
    base_url: str

    @classmethod
    def from_env(cls) -> StripeConfig | None:
        key, price, secret = (os.environ.get(name, "").strip() for name in ("STRIPE_SECRET_KEY", "STRIPE_PRICE_PRO", "STRIPE_WEBHOOK_SECRET"))
        if not (key and price and secret):
            return None
        return cls(key, price, secret, os.environ.get("PUBLIC_BASE_URL", "http://localhost:8000").rstrip("/"))


def verify_signature(payload: bytes, header: str, secret: str, tolerance: int = 300, now: float | None = None) -> dict:
    """Check a Stripe-Signature header ("t=...,v1=...") and return the parsed event."""
    timestamp, signatures = None, []
    for part in (header or "").split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)
    if not timestamp or not timestamp.isdigit() or not signatures:
        raise SignatureError("malformed Stripe-Signature header")
    if abs((now if now is not None else time.time()) - int(timestamp)) > tolerance:
        raise SignatureError("timestamp outside the tolerance window")
    expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, signature) for signature in signatures):
        raise SignatureError("signature does not match")
    try:
        return json.loads(payload)
    except ValueError as exc:
        raise SignatureError("payload is not JSON") from exc


def sign(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """Build a Stripe-Signature header, for tests and local experiments."""
    timestamp = int(time.time()) if timestamp is None else timestamp
    digest = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={digest}"


def _post(config: StripeConfig, path: str, params: dict[str, object], idempotency_key: str | None = None) -> dict:
    headers = {"Authorization": f"Bearer {config.secret_key}", "Content-Type": "application/x-www-form-urlencoded"}
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    request = urllib.request.Request(f"{API}{path}", data=urllib.parse.urlencode(params).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise PaymentsError(f"Stripe returned {exc.code}: {detail}") from None
    except OSError as exc:
        raise PaymentsError(f"Could not reach Stripe: {exc}") from None


def checkout_url(config: StripeConfig, user: User) -> str:
    """Start a Checkout Session for the Pro subscription and return the hosted payment page URL."""
    params: dict[str, object] = {
        "mode": "subscription",
        "line_items[0][price]": config.price_pro,
        "line_items[0][quantity]": 1,
        "client_reference_id": user.id,
        "metadata[user_id]": user.id,
        "success_url": f"{config.base_url}/billing?checkout=success",
        "cancel_url": f"{config.base_url}/billing?checkout=cancelled",
        "allow_promotion_codes": "true",
    }
    if user.stripe_customer_id:
        params["customer"] = user.stripe_customer_id
    else:
        params["customer_email"] = user.email
    return _post(config, "/checkout/sessions", params)["url"]


def portal_url(config: StripeConfig, user: User) -> str:
    """Stripe's customer portal, where a subscriber cancels or changes payment details."""
    if not user.stripe_customer_id:
        raise PaymentsError("No Stripe customer yet: subscribe first.")
    return _post(config, "/billing_portal/sessions", {"customer": user.stripe_customer_id, "return_url": f"{config.base_url}/billing"})["url"]


def handle_event(session: Session, event: dict) -> str:
    """Apply one verified webhook event. Returns a short description of what happened."""
    event_id, kind = str(event.get("id", "")), str(event.get("type", ""))
    if not event_id:
        return "ignored: no event id"
    if session.get(StripeEvent, event_id) is not None:
        return "duplicate"
    obj = (event.get("data") or {}).get("object") or {}
    result = "ignored"
    if kind == "checkout.session.completed" and obj.get("mode") == "subscription":
        user_id = obj.get("client_reference_id") or (obj.get("metadata") or {}).get("user_id")
        user = session.get(User, int(user_id)) if str(user_id or "").isdigit() else None
        if user is not None:
            user.plan = "pro"
            user.stripe_customer_id = obj.get("customer") or user.stripe_customer_id
            user.stripe_subscription_id = obj.get("subscription") or user.stripe_subscription_id
            result = f"user {user.id} upgraded to pro"
    elif kind in ("customer.subscription.updated", "customer.subscription.deleted"):
        user = session.scalar(select(User).where(User.stripe_customer_id == obj["customer"])) if obj.get("customer") else None
        if user is not None and user.stripe_subscription_id and obj.get("id") and obj["id"] != user.stripe_subscription_id:
            result = "ignored: an earlier subscription of this customer"
        elif user is not None:
            active = kind == "customer.subscription.updated" and obj.get("status") in ACTIVE
            user.plan = "pro" if active else "free"
            result = f"user {user.id} now on {user.plan}"
    session.add(StripeEvent(id=event_id, type=kind))
    try:
        session.commit()
    except IntegrityError:  # the same event arrived twice at the same moment; the other one was applied
        session.rollback()
        return "duplicate"
    return result
