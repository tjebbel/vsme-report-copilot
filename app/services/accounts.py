"""Accounts: sign-up, login, password change, a copy of all data, and deletion."""
from __future__ import annotations

import re

from fastapi import HTTPException, Request
from sqlalchemy import delete as sql_delete
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import settings
from ..gateway import create_reset_token, hash_password, limit_account, user_from_token, verify_login
from ..models import UsageEvent, User
from . import billing, payments, reports, sharing
from .mail import Mailer

EMAIL = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MIN_PASSWORD, MAX_PASSWORD = 10, 200  # the maximum keeps a megabyte of "password" away from the hasher


def check_password_rules(password: str) -> None:
    if len(password) < MIN_PASSWORD:
        raise HTTPException(422, f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(password) > MAX_PASSWORD:
        raise HTTPException(422, f"Use a password of at most {MAX_PASSWORD} characters.")


def register(db: Session, email: str, password: str) -> User:
    email = email.strip().lower()
    if len(email) > 254 or not EMAIL.fullmatch(email):
        raise HTTPException(422, "Enter a valid email address.")
    check_password_rules(password)
    user = User(email=email, password_hash=hash_password(password))
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "An account with this email already exists.") from None
    return user


def authenticate(request: Request, db: Session, email: str, password: str) -> User | None:
    limit_account(request, email)
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    return user if verify_login(user, password[:MAX_PASSWORD]) else None


def confirm_password(request: Request, user: User, password: str) -> None:
    limit_account(request, user.email)
    if not verify_login(user, password[:MAX_PASSWORD]):
        raise HTTPException(403, "That is not your current password.")


def change_password(request: Request, db: Session, user: User, current: str, new: str) -> None:
    """Also ends every session: tokens carry a mark of the password they were issued under."""
    confirm_password(request, user, current)
    check_password_rules(new)
    user.password_hash = hash_password(new)
    db.commit()


def reset_mail(request: Request, db: Session, email: str) -> tuple[str, str, str] | None:
    """(address, subject, text) of a reset mail, or None when there is no such account. The caller answers the
    same either way, and sends the mail after the response, so neither words nor timing give it away."""
    limit_account(request, email)
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if user is None:
        return None
    link = f"{settings.public_base_url}/reset/{create_reset_token(user)}"
    return user.email, "Choose a new password", (
        f"Someone asked for a new password for your VSME Report Copilot account.\n\nChoose one within 30 minutes:\n{link}\n\n"
        "Was it not you? Then ignore this mail; your password stays as it is.\n"
    )


def can_reset() -> bool:
    return Mailer.from_env() is not None


def reset_password(db: Session, token: str, new: str) -> User | None:
    """Set a new password with a link from the mail. None when the link is wrong, too old or already used."""
    user = user_from_token(db, token, use="reset")
    if user is None:
        return None
    check_password_rules(new)
    user.password_hash = hash_password(new)
    db.commit()
    return user


def delete(request: Request, db: Session, user: User, password: str) -> None:
    """Remove the account with its companies, reports, drafts and usage history."""
    confirm_password(request, user, password)
    if user.plan != "free" and payments.StripeConfig.from_env() is not None:
        raise HTTPException(409, "Cancel your subscription first, otherwise Stripe keeps charging you.")
    db.execute(sql_delete(UsageEvent).where(UsageEvent.user_id == user.id))
    db.delete(user)
    db.commit()


def export(db: Session, user: User) -> dict:
    """Everything the app stores about this user, except the password hash."""
    return {
        "email": user.email,
        "created_at": user.created_at.isoformat(),
        "usage": billing.usage_summary(db, user),
        "companies": [
            {
                "name": company.name,
                "country": company.country,
                "sector": company.sector,
                "reports": [
                    {
                        "year": report.year,
                        "language": report.language,
                        "datapoints": reports.data(report),
                        "share_links": [
                            {"recipient": s.recipient, "scope": s.scope, "created_at": s.created_at.isoformat(), "expires_at": s.expires_at.isoformat(),
                             "open": sharing.is_open(s), "withdrawn": s.withdrawn, "visits": s.visits,
                             "last_visit_at": s.last_visit_at.isoformat() if s.last_visit_at else None}
                            for s in sorted(report.share_links, key=lambda s: s.id)
                        ],
                        "drafts": [
                            {"disclosure": d.disclosure, "text": d.text, "model": d.model, "created_at": d.created_at.isoformat()}
                            for d in sorted(report.drafts, key=lambda d: d.id)
                        ],
                    }
                    for report in sorted(company.reports, key=lambda r: r.year)
                ],
            }
            for company in user.companies
        ],
    }
