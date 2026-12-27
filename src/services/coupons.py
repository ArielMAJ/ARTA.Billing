from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import session, wait_turn
from src.database.models import Coupon, CouponUse, Owner, Payment, Subscription
from src.exceptions.errors import ApiError, Conflict, NotFound
from src.schemas.billing import CouponIn, CouponOut

KEEP_FOR = timedelta(minutes=35)
"""More than the page where people pay stays open"""


def _refuse() -> ApiError:
    # The same for all the reasons, so that nobody finds out which codes exist
    return ApiError("This coupon is not valid here.", code="COUPON_REFUSED", status=422)


def _in_use(now: datetime):
    return or_(CouponUse.kept_until.is_(None), CouponUse.kept_until > now)


async def check(
    db: AsyncSession, owner: Owner, code: str, plan: str, months: int
) -> Coupon:
    coupon = await db.scalar(
        select(Coupon).where(Coupon.project == owner.project, Coupon.code == code)
    )
    now = datetime.now(UTC)
    if (
        not coupon
        or coupon.disabled_at
        or (coupon.ends_at and coupon.ends_at <= now)
        or (coupon.plans and plan not in coupon.plans)
        or (coupon.months and months not in coupon.months)
    ):
        raise _refuse()
    mine = await db.scalar(
        select(CouponUse).where(
            CouponUse.coupon_id == coupon.id, CouponUse.owner_id == owner.id
        )
    )
    if mine and mine.kept_until is None:
        raise _refuse()
    if coupon.is_first_only and await db.scalar(
        select(Subscription.id).where(Subscription.owner_id == owner.id).limit(1)
    ):
        raise _refuse()
    if coupon.most_uses is not None:
        used = await db.scalar(
            select(func.count()).where(
                CouponUse.coupon_id == coupon.id,
                CouponUse.owner_id != owner.id,
                _in_use(now),
            )
        )
        if (used or 0) >= coupon.most_uses:
            raise _refuse()
    return coupon


async def keep(
    db: AsyncSession, owner: Owner, code: str, plan: str, months: int
) -> Coupon:
    """One of its uses, while the person pays."""
    await wait_turn(db, "coupon", owner.project, code)
    coupon = await check(db, owner, code, plan, months)
    until = datetime.now(UTC) + KEEP_FOR
    mine = await db.scalar(
        select(CouponUse).where(
            CouponUse.coupon_id == coupon.id, CouponUse.owner_id == owner.id
        )
    )
    if mine:
        mine.kept_until = until
    else:
        db.add(CouponUse(coupon_id=coupon.id, owner_id=owner.id, kept_until=until))
    return coupon


async def use(db: AsyncSession, owner: Owner, id: UUID) -> None:
    mine = await db.scalar(
        select(CouponUse).where(
            CouponUse.coupon_id == id, CouponUse.owner_id == owner.id
        )
    )
    if mine:
        mine.kept_until = None
    else:
        db.add(CouponUse(coupon_id=id, owner_id=owner.id))


async def percent_now(db: AsyncSession, one: Subscription | None) -> int:
    """In the next payment"""
    coupon = await db.get(Coupon, one.coupon_id) if one and one.coupon_id else None
    if not coupon:
        return 0
    if coupon.payments is None:
        return coupon.percent
    paid = await db.scalar(
        select(func.count()).where(
            Payment.subscription_id == one.id, Payment.months > 0
        )
    )
    return coupon.percent if (paid or 0) < coupon.payments else 0


async def every(project: str) -> list[CouponOut]:
    used = (
        select(func.count())
        .where(CouponUse.coupon_id == Coupon.id, CouponUse.kept_until.is_(None))
        .scalar_subquery()
    )
    async with session() as db:
        rows = await db.execute(
            select(Coupon, used)
            .where(Coupon.project == project)
            .order_by(Coupon.created_at.desc())
            .limit(500)
        )
        return [
            CouponOut.model_validate(coupon).model_copy(update={"used": count})
            for coupon, count in rows
        ]


async def add(project: str, new: CouponIn) -> CouponOut:
    if new.ends_at and new.ends_at <= datetime.now(UTC):
        raise ApiError("This date is over.", code="ALREADY_OVER", status=422)
    try:
        async with session() as db:
            coupon = Coupon(project=project, **new.model_dump())
            db.add(coupon)
            await db.flush()
            await db.refresh(coupon)
            return CouponOut.model_validate(coupon)
    except IntegrityError:
        raise Conflict() from None


async def turn_off(project: str, id: UUID) -> None:
    """Who already has it keeps it."""
    async with session() as db:
        coupon = await db.get(Coupon, id)
        if not coupon or coupon.project != project:
            raise NotFound()
        coupon.disabled_at = coupon.disabled_at or datetime.now(UTC)
