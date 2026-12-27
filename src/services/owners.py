"""Who pays, who invited whom, and who already tried it."""

import hmac
import secrets
from collections.abc import Iterable
from hashlib import sha256

from sqlalchemy import String, cast, exists, or_, select
from sqlalchemy.dialects.postgresql import ARRAY, insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.config.env import Config
from src.database.engine import wait_turn
from src.database.models import Owner, Subscription
from src.schemas.billing import Who

# Without letters and numbers that look like others
LETTERS = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"


def new_code() -> str:
    return "".join(secrets.choice(LETTERS) for _ in range(8))


def fingerprint(kind: str, value: str) -> str:
    """Nobody can go back from it to a document, even trying all of them"""
    key = Config.HASH_KEY.encode()
    return hmac.new(key, f"{kind}:{value}".encode(), sha256).hexdigest()[:32]


def of_who(who: Who) -> list[str]:
    known = {"person": who.person, "document": who.document}
    return [fingerprint(kind, value) for kind, value in known.items() if value]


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
