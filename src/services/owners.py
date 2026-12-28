"""Who pays, who invited whom, and who already tried it."""

import hmac
import secrets
from collections.abc import Iterable
from datetime import UTC, datetime
from hashlib import sha256

from sqlalchemy import String, cast, exists, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config.env import Config
from src.database.engine import wait_turn
from src.database.models import Owner, RefusedTrial, Subscription
from src.schemas.billing import CheckoutIn, RegisterIn

# Without letters and numbers that look like others
MOST_LOOKS = 5
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_code() -> str:
    return "".join(secrets.choice(LETTERS) for _ in range(8))


def fingerprint(kind: str, value: str) -> str:
    """Nobody can go back from it to a document, even trying all of them"""
    key = Config.HASH_KEY.encode()
    return hmac.new(key, f"{kind}:{value}".encode(), sha256).hexdigest()[:32]


def same_mailbox(email: str) -> str:
    """Ana.b+2@gmail.com and anab@gmail.com are read by the same person."""
    name, _, place = email.strip().lower().rpartition("@")
    name = name.split("+", 1)[0] or name
    if place in ("gmail.com", "googlemail.com"):
        name, place = name.replace(".", ""), "gmail.com"
    return f"{name}@{place}"


def of_who(who: RegisterIn | CheckoutIn) -> dict[str, str]:
    """What it is recognized by, with the reason that each one gives."""
    known = {
        "person": who.person,
        "document": who.document,
        "email": same_mailbox(who.email) if who.email else None,
        "browser": who.browser,
    }
    return {kind: fingerprint(kind, value) for kind, value in known.items() if value}


def notice(owner: Owner, who: RegisterIn | CheckoutIn) -> dict[str, str]:
    """Remembers all of it, and gives what can stop a trial."""
    found = of_who(who)
    remember(owner, found.values())
    if who.looks:
        look = fingerprint("looks", who.looks)
        owner.looks = [*(one for one in owner.looks if one != look), look][-MOST_LOOKS:]
    return found


async def take(db: AsyncSession, project: str, owner: str) -> Owner:
    """The owner, which nobody else changes until this ends. New ones begin here."""
    await wait_turn(db, "owner", project, owner)
    is_it = (Owner.project == project, Owner.owner == owner)
    found = await db.scalar(select(Owner).where(*is_it))
    while not found:
        # A code that someone already has only makes it try again
        await db.execute(
            insert(Owner)
            .values(
                project=project,
                owner=owner,
                code=new_code(),
                customers={},
                fingerprints=[],
                looks=[],
            )
            .on_conflict_do_nothing()
        )
        found = await db.scalar(select(Owner).where(*is_it))
    return found


def remember(owner: Owner, found: Iterable[str]) -> None:
    owner.fingerprints = sorted({*owner.fingerprints, *found})


def are_the_same(one: Owner, other: Owner) -> bool:
    return bool(set(one.fingerprints) & set(other.fingerprints))


async def has_tried(db: AsyncSession, owner: Owner) -> bool:
    """If it, or someone with its document, person or card, already had a plan."""
    is_it = Owner.id == owner.id
    if owner.fingerprints:
        mine = cast(owner.fingerprints, ARRAY(String))
        is_it = or_(is_it, Owner.fingerprints.has_any(mine))
    return bool(
        await db.scalar(
            select(
                exists().where(
                    Subscription.owner_id == Owner.id,
                    Owner.project == owner.project,
                    is_it,
                )
            )
        )
    )


async def refuse_trial(
    db: AsyncSession, owner: Owner, found: dict[str, str], plan: str | None = None
) -> None:
    """Keeps by what someone else that already had one was recognized."""
    reasons = []
    for reason, one in found.items():
        others = exists().where(
            Subscription.owner_id == Owner.id,
            Owner.project == owner.project,
            Owner.id != owner.id,
            Owner.fingerprints.has_key(one),
        )
        if await db.scalar(select(others)):
            reasons.append(reason)
    if plan and not reasons:
        # Two pages of the same person, opened before any of them had a trial
        reasons = ["person"]
    line = {"plan": plan, "refused_at": datetime.now(UTC)}
    for reason in reasons:
        await db.execute(
            insert(RefusedTrial)
            .values(owner_id=owner.id, reason=reason, **line)
            .on_conflict_do_update(
                index_elements=[RefusedTrial.owner_id, RefusedTrial.reason],
                set_=line,
            )
        )


async def set_inviter(db: AsyncSession, owner: Owner, code: str | None) -> None:
    """Only once, and never after having a plan."""
    if not code or owner.invited_by:
        return
    inviter = await db.scalar(
        select(Owner).where(Owner.project == owner.project, Owner.code == code)
    )
    if not inviter or inviter.id == owner.id or are_the_same(inviter, owner):
        return
    if inviter.invited_by == owner.id or await has_tried(db, owner):
        return
    owner.invited_by = inviter.id
