"""Inbound webhooks. Kept out of the user-facing routers: no session, no per-user rate limit."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ..gateway import get_db
from ..services import payments

router = APIRouter(prefix="/api")


@router.post("/billing/webhook")
async def stripe_webhook(request: Request, db: Session = Depends(get_db)):
    config = payments.StripeConfig.from_env()
    if config is None:
        raise HTTPException(404, "Stripe is not configured.")
    payload = await request.body()
    try:
        event = payments.verify_signature(payload, request.headers.get("stripe-signature", ""), config.webhook_secret)
    except payments.SignatureError as exc:
        raise HTTPException(400, f"Invalid signature: {exc}") from None
    return {"received": True, "result": payments.handle_event(db, event)}
