"""Read-only links to one report, for a bank or a customer that asked for the data.

The link holds a row number and a signature made with SECRET_KEY, so the database alone is not enough to
open a report and the owner can still see the link again. The row holds what a signature cannot: the end
date, whether the link was withdrawn, and how often it was opened.
"""
from __future__ import annotations

import hashlib
import hmac
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..config import settings
from ..models import Report, ShareLink

DAYS = (7, 30, 90)
SCOPES = {"full": "The whole report", "cap": "Only what a customer may ask for"}  # cap: Annex II, the value-chain cap
MAX_ACTIVE = 10


class SharingError(Exception):
    pass


def _utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)  # SQLite returns times without a zone


def token(link: ShareLink) -> str:
    message = f"share:{link.id}:{link.report_id}:{_utc(link.created_at).timestamp():.6f}".encode()
    return f"{link.id}-{hmac.new(settings.secret_key.encode(), message, hashlib.sha256).hexdigest()[:40]}"


def is_open(link: ShareLink, now: datetime | None = None) -> bool:
    return not link.withdrawn and _utc(link.expires_at) > (now or datetime.now(UTC))


def active(report: Report) -> list[ShareLink]:
    return sorted((link for link in report.share_links if is_open(link)), key=lambda link: link.id)


def create(db: Session, report: Report, recipient: str, days: int, scope: str = "full") -> ShareLink:
    if scope not in SCOPES:
        raise SharingError("Choose the whole report or only what a customer may ask for.")
    if days not in DAYS:
        raise SharingError(f"Choose {', '.join(map(str, DAYS[:-1]))} or {DAYS[-1]} days.")
    if len(active(report)) >= MAX_ACTIVE:
        raise SharingError(f"A report can have {MAX_ACTIVE} open links. Withdraw one first.")
    link = ShareLink(recipient=" ".join(recipient.split())[:100], scope=scope, expires_at=datetime.now(UTC) + timedelta(days=days))
    report.share_links.append(link)
    db.commit()
    db.refresh(link)
    return link


def withdraw(db: Session, report: Report, link_id: int) -> bool:
    link = next((link for link in report.share_links if link.id == link_id), None)
    if link is None:
        return False
    link.withdrawn = True
    db.commit()
    return True


def open_link(db: Session, raw: str) -> ShareLink | None:
    """The link behind a token, or None when it is wrong, expired or withdrawn: the visitor cannot tell which."""
    number, _, _ = raw.partition("-")
    if not (number.isascii() and number.isdigit()) or len(number) > 9 or len(raw) > 60:
        return None
    link = db.scalar(select(ShareLink).where(ShareLink.id == int(number)))
    if link is None or not hmac.compare_digest(token(link).encode(), raw.encode()) or not is_open(link):
        return None
    return link


def count_visit(db: Session, link: ShareLink) -> None:
    # added up by the database, so that two visitors at the same moment count as two
    db.execute(update(ShareLink).where(ShareLink.id == link.id).values(visits=ShareLink.visits + 1, last_visit_at=datetime.now(UTC)))
    db.commit()
