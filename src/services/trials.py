"""
An email to who began a trial, with what was agreed: until when it is free, what is paid
then and how to cancel. The companies of the cards ask for it. Who the person is comes
from the gateway at that moment, and isn't kept here.
"""

from dataclasses import dataclass
from datetime import timedelta, timezone

from loguru import logger

from src.database.models import Subscription
from src.gateways import gateway
from src.gateways.base import SubscriptionNow
from src.schemas.offer import Offer
from src.services import mail

BRASILIA = timezone(timedelta(hours=-3))
"""It has no summer time"""


@dataclass(frozen=True)
class NewTrial:
    now: SubscriptionNow
    plan: str
    first: int
    """What is paid when it ends, with its discount"""
    currency: str


def describe(
    now: SubscriptionNow, one: Subscription, offer: Offer, percent_off: int
) -> NewTrial | None:
    """Only when the app said its name and where its plan can be cancelled"""
    more, plan = now.whose.more, offer.plan(one.plan)
    if one.status != "trial" or not (plan and more.get("app") and more.get("plan_url")):
        return None
    first = round(one.price * (100 - percent_off) / 100)
    return NewTrial(now, plan.name, first, offer.currency)


async def begun(name: str, new: NewTrial) -> None:
    """The trial already began, so nothing here can be a problem for it."""
    now = new.now
    if not mail.is_ready() or not now.trial_ends_at or not now.customer:
        return
    try:
        buyer = await gateway(name).buyer(now.customer)
        link = now.whose.more["plan_url"]
        body = {
            "template": "trial-started",
            "app": {
                "name": now.whose.more["app"],
                "url": "/".join(link.split("/", 3)[:3]),
            },
            "to": buyer.email,
            "trial": {
                "plan": new.plan,
                "account": buyer.name or None,
                "ends_on": now.trial_ends_at.astimezone(BRASILIA).date().isoformat(),
                "first_amount": new.first,
                "amount": now.price,
                "currency": new.currency.upper(),
                "months": now.months,
                "card": now.card_ends,
            },
            "link": link,
            "language": now.whose.more.get("language") or buyer.language,
            "idempotency_key": f"trial:{now.external_id}"[:100],
        }
        await mail.send("/emails", body)
    except Exception as error:
        logger.error(f"The start of a trial wasn't told: {type(error).__name__}")
