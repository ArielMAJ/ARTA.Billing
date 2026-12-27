"""
An email to who takes care of the platform at each new payment, sent by
ARTA.Notifications to who gets its reports. The backoffice turns it on and off. What it
says of who paid comes from the gateway at that moment, and isn't kept here.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
from loguru import logger
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config.env import Config
from src.database.engine import session
from src.database.models import Owner, Payment, Switch
from src.gateways import gateway
from src.gateways.base import PaymentNow, Receipt
from src.schemas.billing import AlertsOut
from src.services import offers
from src.services.words import WORDS

PAYMENTS = "payment-emails"
SENDER = "ARTA Billing"
BRASILIA = timezone(timedelta(hours=-3))
"""It has no summer time"""
LONGEST = 1000
_client = httpx.AsyncClient(
    transport=httpx.AsyncHTTPTransport(retries=2),
    timeout=20,
)


@dataclass(frozen=True)
class NewPayment:
    paid: PaymentNow
    project: str
    owner: str
    currency: str
    what: str
    """The name of the plan, or how many credits"""
    months: int
    credits: int
    kind: str
    """first, again, difference or credits"""
    whole: int
    """All that this owner already paid, with this one"""
    next_at: datetime | None


def has_emails() -> bool:
    return bool(Config.NOTIFICATIONS_URL and Config.NOTIFICATIONS_API_KEY)


async def is_on() -> bool:
    async with session() as db:
        found = await db.scalar(select(Switch.is_on).where(Switch.name == PAYMENTS))
    return found is not False


async def show() -> AlertsOut:
    return AlertsOut(payments=await is_on() if has_emails() else None)


async def turn(on: bool, by: str) -> None:
    changed = {"is_on": on, "changed_by": by}
    async with session() as db:
        await db.execute(
            insert(Switch)
            .values(name=PAYMENTS, **changed)
            .on_conflict_do_update(index_elements=[Switch.name], set_=changed)
        )


async def describe(
    db: AsyncSession,
    owner: Owner,
    new: Payment,
    paid: PaymentNow,
    next_at: datetime | None,
) -> NewPayment:
    offer = await offers.current(db, owner.project)
    before = select(func.count()).where(
        Payment.subscription_id == new.subscription_id, Payment.id != new.id
    )
    if not new.subscription_id:
        kind = "credits"
    elif not paid.is_whole:
        kind = "difference"
    else:
        kind = "again" if await db.scalar(before) else "first"
    plan = offer.plan(new.plan) if new.plan else None
    whole = select(func.sum(Payment.amount)).where(
        Payment.owner_id == owner.id, Payment.refunded_at.is_(None)
    )
    return NewPayment(
        paid=paid,
        project=owner.project,
        owner=owner.owner,
        currency=offer.currency,
        what=plan.name if plan else (new.plan or ""),
        months=new.months,
        credits=new.credits,
        kind=kind,
        whole=await db.scalar(whole) or 0,
        next_at=next_at,
    )


async def payment(name: str, new: NewPayment) -> None:
    """The payment is already saved, so nothing here can be a problem for it."""
    try:
        if has_emails() and await is_on():
            await _send(_write(new, await gateway(name).receipt(new.paid)))
    except Exception as error:
        logger.error(f"A payment wasn't told: {type(error).__name__}")


def _write(new: NewPayment, receipt: Receipt) -> dict:
    words = WORDS.get(Config.OWNER_LANGUAGE, WORDS["en"])
    paid = new.paid

    def local(number: str) -> str:
        """1,234.56 as people write it"""
        other = str.maketrans(",.", ".,")
        return number if words["code"] == "en" else number.translate(other)

    def money(cents: int, currency: str = new.currency) -> str:
        text = local(f"{abs(cents) / 100:,.2f}")
        sign, symbol = "-" * (cents < 0), "R$" if currency == "BRL" else currency
        return f"{sign}{symbol} {text}"

    def moment(when: datetime | None, shape: str = words["moment"]) -> str | None:
        return when.astimezone(BRASILIA).strftime(shape) if when else None

    amount, who = money(paid.amount), receipt.name or receipt.email or new.owner
    if new.credits:
        what = words["credits"].format(count=local(f"{new.credits:,}"))
    else:
        every = words["every"].get(new.months)
        what = f"{new.what} ({every})" if every else new.what
    has_fee = receipt.fee is not None
    fields = {
        "about": {
            "app": new.project,
            "what": what,
            "kind": words["kinds"][new.kind],
            "amount": amount,
            "discount": money(receipt.discount) if receipt.discount else None,
            "fee": money(receipt.fee or 0, receipt.fee_currency) if has_fee else None,
            "net": money(receipt.net or 0, receipt.fee_currency) if has_fee else None,
            "paid_at": moment(paid.paid_at),
            "next": moment(new.next_at, words["day"]),
        },
        "who": {
            "name": receipt.name,
            "email": receipt.email,
            "phone": receipt.phone,
            "place": receipt.place,
            "owner": new.owner,
            "whole": money(new.whole),
        },
        "how": {
            "method": receipt.method,
            "statement": receipt.statement,
            "risk": receipt.risk,
            "invoice": receipt.invoice,
            "charge": paid.charge_id,
            "environment": words["test"] if receipt.is_test else words["real"],
        },
    }
    subject = words["subject"].format(amount=amount, who=who, app=new.project)
    if receipt.is_test:
        subject = f"[{words['test']}] {subject}"
    body = {
        "sender": SENDER,
        "subject": _line(subject, 200),
        "title": _line(words["title"].format(amount=amount), 200),
        "text": _line(words["text"].format(who=who, what=what), LONGEST),
        "parts": [
            {
                "title": words["parts"][part],
                "rows": [
                    [words["fields"][field], _line(value, LONGEST)]
                    for field, value in rows.items()
                    if value
                ],
            }
            for part, rows in fields.items()
        ],
        "ending": words["ending"],
        "language": words["code"],
        "idempotency_key": f"payment:{paid.external_id}"[:100],
    }
    if receipt.link:
        body |= {"link": receipt.link, "button": words["button"]}
    return body


def _line(text: str, most: int) -> str:
    """People choose their names, and an email has no line breaks in these places"""
    return " ".join(text.split())[:most]


async def _send(body: dict) -> None:
    headers = {"API-KEY": Config.NOTIFICATIONS_API_KEY}
    if Config.NOTIFICATIONS_BYPASS_SECRET:
        headers["x-vercel-protection-bypass"] = Config.NOTIFICATIONS_BYPASS_SECRET
    response = await _client.post(
        f"{Config.NOTIFICATIONS_URL}/reports", json=body, headers=headers
    )
    if not response.is_success:
        logger.error(f"The email of a payment wasn't sent: {response.status_code}")
