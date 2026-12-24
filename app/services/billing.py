"""Plans and usage limits. Billing runs in demo mode: changing plan takes no payment."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..models import Company, UsageEvent, User
from ..telemetry import cost_eur


@dataclass(frozen=True)
class Plan:
    key: str
    name: str
    price_eur_month: int
    companies: int
    drafts_per_month: int
    reviews_per_month: int


PLANS = {
    "free": Plan("free", "Free", 0, companies=1, drafts_per_month=5, reviews_per_month=2),
    "pro": Plan("pro", "Pro", 29, companies=10, drafts_per_month=200, reviews_per_month=50),
}


class QuotaExceeded(Exception):
    pass


def plan_of(user: User) -> Plan:
    return PLANS.get(user.plan, PLANS["free"])


def month_start(now: datetime | None = None) -> datetime:
    now = now or datetime.now(UTC)
    return now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def usage_this_month(session: Session, user: User, kind: str) -> int:
    return session.scalar(
        select(func.count(UsageEvent.id)).where(
            UsageEvent.user_id == user.id, UsageEvent.kind == kind, UsageEvent.created_at >= month_start()
        )
    ) or 0


def limit(user: User, kind: str) -> int:
    plan = plan_of(user)
    return plan.drafts_per_month if kind == "draft" else plan.reviews_per_month


def check_quota(session: Session, user: User, kind: str) -> None:
    used, allowed = usage_this_month(session, user, kind), limit(user, kind)
    if used >= allowed:
        raise QuotaExceeded(
            f"You have used {used} of {allowed} AI {kind}s this month on the {plan_of(user).name} plan. "
            "Upgrade to Pro for more."
        )


def record(session: Session, user: User, kind: str, input_tokens: int = 0, output_tokens: int = 0) -> UsageEvent:
    event = UsageEvent(user_id=user.id, kind=kind)
    set_usage(event, input_tokens, output_tokens)
    session.add(event)
    session.commit()
    return event


def set_usage(event: UsageEvent, input_tokens: int, output_tokens: int) -> None:
    event.input_tokens, event.output_tokens = input_tokens, output_tokens
    event.tokens = input_tokens + output_tokens
    event.cost_eur = cost_eur(input_tokens, output_tokens)


def spend_this_month(session: Session, user: User) -> tuple[int, float]:
    tokens, cost = session.execute(
        select(func.coalesce(func.sum(UsageEvent.tokens), 0), func.coalesce(func.sum(UsageEvent.cost_eur), 0.0)).where(
            UsageEvent.user_id == user.id, UsageEvent.created_at >= month_start()
        )
    ).one()
    return int(tokens), round(float(cost), 4)


def can_add_company(session: Session, user: User) -> bool:
    count = session.scalar(select(func.count(Company.id)).where(Company.owner_id == user.id)) or 0
    return count < plan_of(user).companies


def usage_summary(session: Session, user: User) -> dict:
    plan = plan_of(user)
    return {
        "plan": plan.key,
        "plan_name": plan.name,
        "drafts_used": usage_this_month(session, user, "draft"),
        "drafts_limit": plan.drafts_per_month,
        "reviews_used": usage_this_month(session, user, "review"),
        "reviews_limit": plan.reviews_per_month,
        "companies_limit": plan.companies,
        "tokens_this_month": spend_this_month(session, user)[0],
        "ai_cost_eur_this_month": spend_this_month(session, user)[1],
    }


def change_plan(session: Session, user: User, plan: str) -> None:
    if plan not in PLANS:
        raise ValueError(f"Unknown plan {plan!r}")
    user.plan = plan
    session.commit()
