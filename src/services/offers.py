"""What each project sells. Read every time, so a change applies to the next request."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import session, wait_turn
from src.database.models import Offer as OfferLine
from src.exceptions.errors import Conflict
from src.gateways import GATEWAYS
from src.schemas.offer import Offer, OfferIn, OfferOut


async def _last(db: AsyncSession, project: str) -> tuple[Offer, int]:
    line = await db.scalar(
        select(OfferLine)
        .where(OfferLine.project == project)
        .order_by(OfferLine.number.desc())
        .limit(1)
    )
    return (Offer(**line.values), line.number) if line else (Offer(), 0)


async def current(db: AsyncSession, project: str) -> Offer:
    return (await _last(db, project))[0]


def _out(offer: Offer, number: int) -> OfferOut:
    ready = {name: one.is_ready for name, one in GATEWAYS.items()}
    return OfferOut(**offer.model_dump(), number=number, is_ready=ready)


async def get(project: str) -> OfferOut:
    async with session() as db:
        return _out(*await _last(db, project))


async def change(project: str, new: OfferIn) -> OfferOut:
    offer = Offer(**new.model_dump(exclude={"changed_by", "number"}))
    async with session() as db:
        await wait_turn(db, "offer", project)
        _, number = await _last(db, project)
        if number != new.number:
            raise Conflict("Someone changed this meanwhile.", code="CHANGED_MEANWHILE")
        db.add(
            OfferLine(
                project=project,
                number=number + 1,
                values=offer.model_dump(mode="json"),
                changed_by=new.changed_by,
            )
        )
    return _out(offer, number + 1)
