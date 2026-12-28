"""For the server of each project, which knows who can see and change each owner."""

from typing import Annotated

from fastapi import APIRouter, Path, Query

from src.schemas.billing import (
    BillingOut,
    ChangeIn,
    CheckoutIn,
    Country,
    CouponCheckIn,
    Discount,
    GoTo,
    Name,
    PackIn,
    PaymentOut,
    PlansOut,
    PortalIn,
    RegisterIn,
)
from src.services import billing
from src.services.projects import CurrentProject
from src.utils.rate_limits import consume

router = APIRouter(tags=["Owners"])
Owner = Annotated[Name, Path()]
Where = Annotated[Country | None, Query()]


@router.get("/plans")
async def get_plans(
    project: CurrentProject,
    country: Where = None,
    owner: Annotated[Name | None, Query()] = None,
) -> PlansOut:
    """In one currency: reais in Brazil, and dollars elsewhere."""
    return await billing.plans(project, country, owner)


@router.get("/owners/{owner}")
async def get_owner(
    project: CurrentProject, owner: Owner, country: Where = None
) -> BillingOut:
    """Its plan, with the limits, and what comes next."""
    return await billing.get(project, owner, country)


@router.put("/owners/{owner}")
async def register(
    project: CurrentProject, owner: Owner, who: RegisterIn
) -> BillingOut:
    """Who it is and who invited it. Can be repeated."""
    return await billing.register(project, owner, who)


@router.get("/owners/{owner}/payments")
async def get_payments(project: CurrentProject, owner: Owner) -> list[PaymentOut]:
    return await billing.payments(project, owner)


@router.post("/owners/{owner}/coupon")
async def check_coupon(
    project: CurrentProject, owner: Owner, new: CouponCheckIn
) -> Discount:
    await consume("coupon", f"{project}:{owner}")
    return await billing.check_coupon(project, owner, new)


@router.post("/owners/{owner}/checkout")
async def checkout(project: CurrentProject, owner: Owner, new: CheckoutIn) -> GoTo:
    """Where to pay for a plan. It only begins when the gateway says so."""
    await consume("checkout", f"{project}:{owner}")
    return await billing.checkout(project, owner, new)


@router.post("/owners/{owner}/checkout/close", status_code=204)
async def close_checkout(project: CurrentProject, owner: Owner) -> None:
    """So that nobody pays for something that is about to be deleted."""
    await billing.close_checkout(project, owner)


@router.post("/owners/{owner}/credits")
async def buy(project: CurrentProject, owner: Owner, new: PackIn) -> GoTo:
    await consume("checkout", f"{project}:{owner}")
    return await billing.buy(project, owner, new)


@router.post("/owners/{owner}/portal")
async def portal(project: CurrentProject, owner: Owner, new: PortalIn) -> GoTo:
    """Where to change the card and see the receipts."""
    await consume("checkout", f"{project}:{owner}")
    return await billing.portal(project, owner, new)


@router.post("/owners/{owner}/change")
async def change(project: CurrentProject, owner: Owner, new: ChangeIn) -> BillingOut:
    """Now, paying the difference when the new one costs more."""
    await consume("checkout", f"{project}:{owner}")
    return await billing.change(project, owner, new)


@router.post("/owners/{owner}/cancel")
async def cancel(project: CurrentProject, owner: Owner) -> BillingOut:
    return await billing.cancel(project, owner)


@router.post("/owners/{owner}/resume")
async def resume(project: CurrentProject, owner: Owner) -> BillingOut:
    return await billing.resume(project, owner)


@router.post("/owners/{owner}/start")
async def start(project: CurrentProject, owner: Owner) -> BillingOut:
    await consume("checkout", f"{project}:{owner}")
    return await billing.start(project, owner)
