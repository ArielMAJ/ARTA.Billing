"""Only for who takes care of all the projects, such as ARTA.Backoffice."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.schemas.billing import (
    AlertsIn,
    AlertsOut,
    ByIn,
    CouponIn,
    CouponOut,
    NewKeyOut,
    OverviewOut,
    ProjectIn,
    ProjectOut,
    SubscriberOut,
    TrialsOut,
)
from src.schemas.offer import OfferIn, OfferOut
from src.services import alerts, billing, coupons, offers, projects
from src.services.projects import ManagedProject

router = APIRouter(tags=["Admin"])
every_project = APIRouter(
    prefix="/projects", tags=["Projects"], dependencies=[Depends(projects.admin)]
)


every_alert = APIRouter(
    prefix="/alerts", tags=["Alerts"], dependencies=[Depends(projects.admin)]
)


@every_alert.get("")
async def get_alerts() -> AlertsOut:
    """The emails to who takes care of the platform, about every project."""
    return await alerts.show()


@every_alert.put("")
async def change_alerts(new: AlertsIn) -> AlertsOut:
    if new.payments is not None:
        await alerts.turn(new.payments, new.by)
    return await alerts.show()


@router.get("/offer")
async def get_offer(project: ManagedProject) -> OfferOut:
    return await offers.get(project)


@router.put("/offer")
async def change_offer(project: ManagedProject, new: OfferIn) -> OfferOut:
    """From the next request on. Who already pays keeps the price that it had."""
    return await offers.change(project, new)


@router.get("/coupons")
async def get_coupons(project: ManagedProject) -> list[CouponOut]:
    return await coupons.every(project)


@router.post("/coupons", status_code=201)
async def add_coupon(project: ManagedProject, new: CouponIn) -> CouponOut:
    return await coupons.add(project, new)


@router.post("/coupons/{id}/disable", status_code=204)
async def turn_off_coupon(project: ManagedProject, id: UUID) -> None:
    await coupons.turn_off(project, id)


@router.get("/subscribers")
async def get_subscribers(
    project: ManagedProject,
    search: Annotated[str, Query(max_length=80, pattern=r"^[^\x00]*$")] = "",
    offset: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
) -> list[SubscriberOut]:
    return await billing.subscribers(project, search, offset, limit)


@router.get("/overview")
async def get_overview(project: ManagedProject) -> OverviewOut:
    return await billing.overview(project)


@router.get("/trials")
async def get_trials(project: ManagedProject) -> TrialsOut:
    """The ones that were refused, and accounts that look like the same person."""
    return await billing.refused_trials(project)


@every_project.get("")
async def get_projects() -> list[ProjectOut]:
    return await projects.every()


@every_project.post("", status_code=201)
async def add_project(new: ProjectIn) -> NewKeyOut:
    """With its key, which can't be seen again."""
    return await projects.add(new.id, new.by)


@every_project.post("/{slug}/keys", status_code=201)
async def add_key(slug: str, new: ByIn) -> NewKeyOut:
    return await projects.add_key(slug, new.by)


@every_project.post("/{slug}/keys/{id}/revoke", status_code=204)
async def revoke_key(slug: str, id: UUID, of: ByIn) -> None:
    await projects.revoke_key(slug, id, of.by)
