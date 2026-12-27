"""
What someone gets for inviting others. Nothing runs by itself: it is counted when
someone looks at it, and before each payment of who invited.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.models import Owner, Payment, Subscription
from src.schemas.billing import Invited
from src.schemas.offer import Offer
from src.services.owners import are_the_same

MONTH = timedelta(days=30)


@dataclass(frozen=True)
class Due:
    reference: str
    ends: datetime


@dataclass(frozen=True)
class Referrals:
    percent: int
    due: list[Due]
    invited: list[Invited]


async def of(db: AsyncSession, inviter: Owner, offer: Offer) -> Referrals:
    now = datetime.now(UTC)
    wait = timedelta(days=offer.referral_wait_days)
    lasts = timedelta(days=offer.bonus_days)
    people = await db.scalars(
        select(Owner).where(Owner.invited_by == inviter.id).order_by(Owner.created_at)
    )
    # Cards are only known after paying, and show who invited itself
    others = [one for one in people if not are_the_same(one, inviter)]
    ids = [one.id for one in others]
    running = {
        one.owner_id: one
        for one in await db.scalars(
            select(Subscription).where(
                Subscription.owner_id.in_(ids), Subscription.ended_at.is_(None)
            )
        )
    }
    payments: dict = {}
    for payment in await db.scalars(
        select(Payment).where(
            Payment.owner_id.in_(ids),
            Payment.subscription_id.is_not(None),
            Payment.refunded_at.is_(None),
            Payment.paid_at <= now - wait,
        )
    ):
        payments.setdefault(payment.owner_id, []).append(payment)

    percent, due, invited = 0, [], []
    for other in others:
        plan = running.get(other.id)
        paid = payments.get(other.id, [])
        gives = 0
        if plan and plan.status == "active" and paid:
            known = offer.plan(plan.plan)
            gives = known.referral_percent if known else 0
        percent += gives
        for payment in paid:
            for month in range(payment.months):
                begins = payment.paid_at + wait + month * MONTH
                if begins <= now < begins + lasts:
                    reference = f"friend:{payment.id}:{month}"
                    due.append(Due(reference, begins + lasts))
        invited.append(
            Invited(
                since=other.created_at,
                plan=plan.plan if plan else offer.free.id,
                percent=gives,
            )
        )
    return Referrals(min(percent, offer.most_referral_percent), due, invited)
