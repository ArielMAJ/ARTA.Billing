"""
What each owner has. The gateway is who knows what was paid, so what it says replaces
what is here, whatever the order in which it arrives. Then ARTA.Credits gets what comes
from it, and if it can't, nothing is saved and the gateway says it again later.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from loguru import logger
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from src.database.engine import session
from src.database.models import (
    Event,
    Gift,
    Owner,
    Payment,
    RefusedTrial,
    Subscription,
)
from src.exceptions.errors import ApiError, Conflict, NotFound
from src.gateways import gateway
from src.gateways.base import Article, Buyer, News, PaymentNow, SubscriptionNow, Whose
from src.schemas.billing import (
    Alike,
    BillingOut,
    ChangeIn,
    CheckoutIn,
    CouponCheckIn,
    Discount,
    GoTo,
    OverviewOut,
    PackIn,
    PaymentOut,
    PlansOut,
    PortalIn,
    RegisterIn,
    SubscriberOut,
    TrialsOut,
)
from src.schemas.offer import Offer, Plan
from src.services import (
    alerts,
    coupons,
    credits,
    offers,
    owners,
    referrals,
    trials,
)
from src.services.alerts import NewPayment
from src.services.trials import NewTrial

FIRST = "first"
LONG = "long"
"""References of the credits that come with a plan, and with paying many months"""
TELL_FOR = timedelta(days=7)
"""How long who had a trial refused is told why"""


async def plans(project: str, country: str | None, id: str | None) -> PlansOut:
    """For an owner that has a plan, in the currency that it pays with."""
    async with session() as db:
        offer = await offers.current(db, project)
        one = None
        if id:
            one = await db.scalar(
                select(Subscription)
                .join(Owner, Owner.id == Subscription.owner_id)
                .where(
                    Owner.project == project,
                    Owner.owner == id,
                    Subscription.ended_at.is_(None),
                )
            )
    return PlansOut.model_validate(_for(offer, one, country))


def _for(offer: Offer, one: Subscription | None, country: str | None) -> Offer:
    """Reais in Brazil and dollars elsewhere. Who has a plan stays with its currency."""
    if one:
        return offer.sold_in(one.currency)
    return offer.sold_in("BRL" if country in (None, "BR") else "USD")


async def register(project: str, id: str, who: RegisterIn) -> BillingOut:
    async with session() as db:
        owner = await owners.take(db, project, id)
        found = owners.notice(owner, who)
        await owners.set_inviter(db, owner, who.code)
        # One more company of the same person isn't someone trying again
        found.pop("person", None)
        await owners.refuse_trial(db, owner, found)
        return await _describe(db, owner, who.country)


async def get(project: str, id: str, country: str | None = None) -> BillingOut:
    async with session() as db:
        owner = await owners.take(db, project, id)
        return await _describe(db, owner, country)


async def payments(project: str, id: str) -> list[PaymentOut]:
    async with session() as db:
        rows = await db.scalars(
            select(Payment)
            .join(Owner, Owner.id == Payment.owner_id)
            .where(Owner.project == project, Owner.owner == id)
            .order_by(Payment.paid_at.desc())
            .limit(100)
        )
        return [PaymentOut.model_validate(row) for row in rows]


async def check_coupon(project: str, id: str, new: CouponCheckIn) -> Discount:
    async with session() as db:
        owner = await owners.take(db, project, id)
        offer = await offers.current(db, project)
        _priced(offer, new.plan, new.months)
        coupon = await coupons.check(db, owner, new.coupon, new.plan, new.months)
        return Discount(percent=coupon.percent, source="coupon")


async def checkout(project: str, id: str, new: CheckoutIn) -> GoTo:
    page = await _checkout(project, id, new)
    if not page:
        # Only now, so that what it was recognized by is kept
        raise Conflict("There was already a trial.", code="TRIAL_USED")
    return page


async def _checkout(project: str, id: str, new: CheckoutIn) -> GoTo | None:
    async with session() as db:
        owner = await owners.take(db, project, id)
        offer = await offers.current(db, project)
        if offer.mode != "on":
            raise _closed()
        offer = _for(offer, None, new.country)
        plan, price = _priced(offer, new.plan, new.months)
        if await _running(db, owner):
            raise Conflict("There is already a plan.", code="ALREADY_HAS_PLAN")
        found = owners.notice(owner, new)
        is_first = not await owners.has_tried(db, owner)
        if not is_first:
            await owners.refuse_trial(db, owner, found)
            # It was told, and goes on without the trial
            await db.execute(
                update(RefusedTrial)
                .where(RefusedTrial.owner_id == owner.id)
                .values(plan=None)
            )
        if new.trial and not is_first:
            return None
        coupon = (
            await coupons.keep(db, owner, new.coupon, plan.id, new.months)
            if new.coupon
            else None
        )
        days = _trial_days(offer, owner) if is_first and not new.pays_now else 0
        off = 0
        if not days:
            # In a trial, the first payment gets it when it is made
            friends = await referrals.of(db, owner, offer)
            off = max(coupon.percent if coupon else 0, friends.percent)
        more = {"first": "1" if is_first else "0"}
        if coupon:
            more["coupon"] = str(coupon.id)
        if days and new.app and new.plan_url:
            more |= {"app": new.app, "plan_url": new.plan_url}
            more["language"] = new.language
        return await _open(
            db,
            owner,
            offer,
            Whose(project, id, more),
            Article(plan.id, plan.name, price, offer.currency, new.months),
            new,
            trial_days=days,
            percent_off=off,
        )


async def close_checkout(project: str, id: str) -> None:
    """Nobody can pay in the page that was open. For an owner that is about to end."""
    async with session() as db:
        owner = await owners.take(db, project, id)
        is_paid = await _running(db, owner) is not None
        if owner.open_checkout and not is_paid:
            name, last = owner.open_checkout.split(":", 1)
            is_paid = not await gateway(name).close_checkout(last)
        if is_paid:
            raise Conflict("There is already a plan.", code="ALREADY_HAS_PLAN")
        owner.open_checkout = None


async def buy(project: str, id: str, new: PackIn) -> GoTo:
    async with session() as db:
        owner = await owners.take(db, project, id)
        offer = await offers.current(db, project)
        one = await _running(db, owner)
        offer = _for(offer, one, new.country)
        pack = offer.pack(new.pack)
        # Credits are only for who has a plan, also when nobody else can begin one
        if offer.mode == "off":
            raise _closed()
        if not pack:
            raise NotFound()
        if not one:
            raise ApiError("Only with a plan.", code="NEEDS_PLAN", status=403)
        # Each credit is a cent of real, which says nothing to who pays in dollars
        amount = f"{pack.credits / 100:.2f}".replace(".", ",")
        name = f"Créditos {amount}"
        if offer.currency != "BRL":
            word = "credits" if new.language == "en" else "créditos"
            name = f"{pack.credits} {word}"
        return await _open(
            db,
            owner,
            offer,
            Whose(project, id, {"credits": str(pack.credits)}),
            Article(pack.id, name, pack.price, offer.currency),
            new,
        )


async def _open(
    db: AsyncSession,
    owner: Owner,
    offer: Offer,
    whose: Whose,
    article: Article,
    new: CheckoutIn | PackIn,
    **options: int,
) -> GoTo:
    pays = gateway(offer.gateway)
    if owner.open_checkout:
        # Two pages open at once could be paid twice
        name, last = owner.open_checkout.split(":", 1)
        await gateway(name).close_checkout(last)
    customer = owner.customers.get(pays.name)
    if not customer:
        buyer = Buyer(new.email, new.name, new.language)
        customer = await pays.new_customer(Whose(owner.project, owner.owner), buyer)
        owner.customers = {**owner.customers, pays.name: customer}
    checkout, url = await pays.checkout(
        whose,
        customer,
        article,
        language=new.language,
        done_url=new.done_url,
        back_url=new.back_url,
        **options,
    )
    owner.open_checkout = f"{pays.name}:{checkout}"
    return GoTo(url=url)


async def portal(project: str, id: str, new: PortalIn) -> GoTo:
    async with session() as db:
        owner = await owners.take(db, project, id)
        one = await _running(db, owner)
        offer = await offers.current(db, project)
        name = one.gateway if one else offer.gateway
        customer = owner.customers.get(name)
    if not customer:
        raise NotFound()
    return GoTo(url=await gateway(name).portal(customer, new.back_url))


async def change(project: str, id: str, new: ChangeIn) -> BillingOut:
    async with session() as db:
        owner, one, offer = await _with_plan(db, project, id)
        offer = _for(offer, one, None)
        plan, price = _priced(offer, new.plan, new.months)
        if (plan.id, new.months) == (one.plan, one.months):
            return await _describe(db, owner)
        await gateway(one.gateway).change(
            Whose(project, id),
            one.external_id,
            Article(plan.id, plan.name, price, offer.currency, new.months),
            is_trial=one.status == "trial",
            is_more=_is_more(offer, one, plan, new.months),
        )
        return await _look_again(db, owner, one)


async def cancel(project: str, id: str) -> BillingOut:
    """What was paid stays until it ends. In a trial, its credits end now."""
    async with session() as db:
        owner, one, _ = await _with_plan(db, project, id)
        await gateway(one.gateway).end_at_period(one.external_id, True)
        return await _look_again(db, owner, one)


async def resume(project: str, id: str) -> BillingOut:
    async with session() as db:
        owner, one, _ = await _with_plan(db, project, id)
        await gateway(one.gateway).end_at_period(one.external_id, False)
        return await _look_again(db, owner, one)


async def start(project: str, id: str) -> BillingOut:
    """Pays now, instead of when the trial ends."""
    async with session() as db:
        owner, one, offer = await _with_plan(db, project, id)
        if one.status != "trial":
            raise Conflict("It is not a trial.", code="NOT_A_TRIAL")
        found = await _next_discount(db, owner, one, offer)
        await gateway(one.gateway).pay_now(
            one.external_id, found.percent if found else 0
        )
        return await _look_again(db, owner, one)


async def hear(name: str, news: News) -> None:
    """Something that the gateway said, which can be repeated or late."""
    new = await _hear(name, news)
    # Only after it is saved, so that nothing is told that didn't happen
    if isinstance(new, NewTrial):
        await trials.begun(name, new)
    elif new:
        await alerts.payment(name, new)


async def _hear(name: str, news: News) -> NewPayment | NewTrial | None:
    """If it was a payment, or the beginning of a trial, that wasn't known"""
    new: NewPayment | NewTrial | None = None
    async with session() as db:
        whose = news.whose or await _whose_charge(db, name, news.external_id)
        if not whose:
            return None
        owner = await owners.take(db, whose.project, whose.owner)
        is_new = await db.scalar(
            insert(Event)
            .values(gateway=name, external_id=news.id, kind=news.kind)
            .on_conflict_do_nothing()
            .returning(Event.id)
        )
        if not is_new:
            return None
        pays = gateway(name)
        match news.about:
            case "subscription":
                now = await pays.subscription(news.external_id)
                known = select(Subscription.id).where(
                    Subscription.gateway == name,
                    Subscription.external_id == now.external_id,
                )
                is_known = await db.scalar(known)
                one = await _write(db, owner, name, now)
                if one and not is_known:
                    offer = await offers.current(db, owner.project)
                    off = await _next_discount(db, owner, one, offer)
                    percent = off.percent if off else 0
                    new = trials.describe(now, one, offer, percent)
            case "invoice":
                paid = await pays.payment(news.external_id)
                if paid:
                    new = await _write_payment(db, owner, name, paid)
            case "checkout":
                paid = await pays.bought(news.external_id)
                if paid:
                    new = await _write_payment(db, owner, name, paid)
            case "refund":
                await _give_back(db, owner, name, news.external_id)
            case "draft":
                await _make_cheaper(db, owner, name, news.external_id)
        await _send(db, owner)
    return new


async def _whose_charge(db: AsyncSession, name: str, charge: str) -> Whose | None:
    """A refund only says of which charge it is"""
    row = await db.execute(
        select(Owner.project, Owner.owner)
        .join(Payment, Payment.owner_id == Owner.id)
        .where(Payment.gateway == name, Payment.charge_id == charge)
    )
    found = row.first()
    return Whose(*found) if found else None


async def _write(
    db: AsyncSession, owner: Owner, name: str, now: SubscriptionNow
) -> Subscription | None:
    one = await db.scalar(
        select(Subscription).where(
            Subscription.gateway == name, Subscription.external_id == now.external_id
        )
    )
    if not one:
        if now.status in ("begins", "ended"):
            return None
        other = await _running(db, owner)
        if other:
            logger.error(f"Owner {owner.id} paid for two plans. The second one ends")
            await gateway(name).end_now(now.external_id)
            return None
        is_first = now.whose.more.get("first") == "1"
        # Also what changed since the page was opened, such as another one that began
        if now.status == "trial" and await _is_again(db, owner, name, now):
            return None
        if now.card:
            card = owners.fingerprint("card", now.card)
            if card not in owner.fingerprints:
                owners.remember(owner, [card])
                # Only now it is known that this card already tried it
                is_first = is_first and not await owners.has_tried(db, owner)
        one = Subscription(
            owner_id=owner.id,
            gateway=name,
            external_id=now.external_id,
            created_at=now.began_at,
            bonus=is_first,
        )
        if coupon := now.whose.more.get("coupon"):
            one.coupon_id = UUID(coupon)
            await coupons.use(db, owner, one.coupon_id)
        db.add(one)
        owner.open_checkout = None
    elif now.card:
        owners.remember(owner, [owners.fingerprint("card", now.card)])
    one.plan, one.months, one.price = now.plan, now.months, now.price
    one.currency = now.currency
    one.status = now.status if now.status != "begins" else "late"
    one.trial_ends_at, one.period_ends_at = now.trial_ends_at, now.period_ends_at
    one.ends_at_period = now.ends_at_period
    if now.status == "ended":
        one.ended_at = one.ended_at or datetime.now(UTC)
    await db.flush()
    return one


async def _is_again(
    db: AsyncSession, owner: Owner, name: str, now: SubscriptionNow
) -> bool:
    """
    The card is only known when the trial already began. If it, or anything else of this
    owner, already had one, this one ends without any charge.
    """
    card = {"card": owners.fingerprint("card", now.card)} if now.card else {}
    owners.remember(owner, card.values())
    if not await owners.has_tried(db, owner):
        return False
    await gateway(name).end_now(now.external_id)
    # Told also when it wasn't the card, as the person has to know what happened
    await owners.refuse_trial(db, owner, card, now.plan)
    owner.open_checkout = None
    return True


async def _write_payment(
    db: AsyncSession, owner: Owner, name: str, paid: PaymentNow
) -> NewPayment | None:
    next_at = None
    line: dict = {
        "owner_id": owner.id,
        "gateway": name,
        "external_id": paid.external_id,
        "charge_id": paid.charge_id,
        "amount": paid.amount,
        "currency": paid.currency,
        "paid_at": paid.paid_at,
    }
    if paid.subscription_id:
        now = await gateway(name).subscription(paid.subscription_id)
        one = await _write(db, owner, name, now)
        if not one:
            return None
        line |= {
            "subscription_id": one.id,
            "plan": one.plan,
            "months": one.months if paid.is_whole else 0,
        }
        next_at = None if one.ends_at_period else one.period_ends_at
    else:
        line["credits"] = int(paid.whose.more.get("credits", 0))
        owner.open_checkout = None
    new = await db.scalar(
        insert(Payment).values(**line).on_conflict_do_nothing().returning(Payment)
    )
    return await alerts.describe(db, owner, new, paid, next_at) if new else None


async def _give_back(db: AsyncSession, owner: Owner, name: str, charge: str) -> None:
    for payment in await db.scalars(
        select(Payment).where(
            Payment.owner_id == owner.id,
            Payment.gateway == name,
            Payment.charge_id == charge,
        )
    ):
        payment.refunded_at = payment.refunded_at or datetime.now(UTC)
    await db.flush()


async def _make_cheaper(db: AsyncSession, owner: Owner, name: str, draft: str) -> None:
    pays = gateway(name)
    subscription = await pays.draft(draft)
    if not subscription:
        return
    one = await db.scalar(
        select(Subscription).where(
            Subscription.gateway == name, Subscription.external_id == subscription
        )
    )
    if one:
        offer = await offers.current(db, owner.project)
        found = await _next_discount(db, owner, one, offer)
        await pays.discount(draft, found.percent if found else 0)


async def _next_discount(
    db: AsyncSession, owner: Owner, one: Subscription | None, offer: Offer
) -> Discount | None:
    """The largest one, as they don't add up."""
    coupon = await coupons.percent_now(db, one)
    friends = (await referrals.of(db, owner, offer)).percent
    if not (coupon or friends):
        return None
    if coupon >= friends:
        return Discount(percent=coupon, source="coupon")
    return Discount(percent=friends, source="referrals")


async def _look_again(db: AsyncSession, owner: Owner, one: Subscription) -> BillingOut:
    """Without waiting for the gateway to say it"""
    now = await gateway(one.gateway).subscription(one.external_id)
    await _write(db, owner, one.gateway, now)
    await _send(db, owner)
    return await _describe(db, owner)


async def _running(db: AsyncSession, owner: Owner) -> Subscription | None:
    return await db.scalar(
        select(Subscription).where(
            Subscription.owner_id == owner.id, Subscription.ended_at.is_(None)
        )
    )


async def _with_plan(
    db: AsyncSession, project: str, id: str
) -> tuple[Owner, Subscription, Offer]:
    owner = await owners.take(db, project, id)
    one = await _running(db, owner)
    if not one:
        raise ApiError("There is no plan.", code="NEEDS_PLAN", status=403)
    return owner, one, await offers.current(db, project)


def _priced(offer: Offer, id: str, months: int) -> tuple[Plan, int]:
    plan = offer.plan(id)
    if not plan or months not in plan.prices:
        raise NotFound()
    return plan, plan.prices[months]


def _is_more(offer: Offer, one: Subscription, plan: Plan, months: int) -> bool:
    """Whether it is worth having now, and not only when what was paid ends."""
    order = [known.id for known in offer.plans]
    if one.plan == plan.id:
        return months > one.months
    # One that isn't sold anymore is left at once
    return one.plan not in order or order.index(plan.id) > order.index(one.plan)


def _closed() -> ApiError:
    return ApiError("Plans are not available now.", code="BILLING_OFF", status=403)


def _trial_days(offer: Offer, owner: Owner) -> int:
    return offer.invited_trial_days if owner.invited_by else offer.trial_days


async def _send(db: AsyncSession, owner: Owner) -> None:
    """To ARTA.Credits, what comes from what is here. Repeating it changes nothing."""
    offer = await offers.current(db, owner.project)
    if not offer.plans:
        return
    one = await _running(db, owner)
    plan = offer.plan(one.plan) if one else None
    paid = list(await db.scalars(select(Payment).where(Payment.owner_id == owner.id)))
    of_plan = [
        payment
        for payment in paid
        if one and payment.subscription_id == one.id and not payment.refunded_at
    ]
    # With everything off there is no payment to wait for
    is_paying = one is not None and (
        one.status in ("active", "late")
        and (bool(of_plan) or await coupons.percent_now(db, one) == 100)
    )
    # The use of the AI is the one of the plan since the trial, also while the gateway
    # makes the first payment, about one hour after it. Who leaves the trial loses it.
    # A card that already had a trial only goes without the bonus
    was_paid = one is not None and any(
        payment.subscription_id == one.id for payment in paid
    )
    has_limits = is_paying or (
        one is not None
        and (
            (one.status == "trial" and not one.ends_at_period)
            or (one.status == "active" and not was_paid)
        )
    )
    await credits.set_plan(
        owner.project,
        owner.owner,
        offer.credits_of(plan.week) if plan and has_limits else None,
        offer.credits_of(plan.session) if plan and has_limits else None,
    )

    given = {
        gift.reference: gift
        for gift in await db.scalars(select(Gift).where(Gift.owner_id == owner.id))
    }

    async def give(reference: str, kind: str, amount: int, ends: datetime) -> None:
        if reference in given or amount <= 0 or ends <= datetime.now(UTC):
            return
        await credits.give(owner.project, owner.owner, reference, kind, amount, ends)
        db.add(Gift(owner_id=owner.id, reference=reference, amount=amount))

    async def take_back(reference: str) -> None:
        gift = given.get(reference)
        if gift and not gift.revoked_at:
            await credits.take_back(owner.project, owner.owner, reference)
            gift.revoked_at = datetime.now(UTC)

    lasts = timedelta(days=offer.bonus_days)
    if one and plan and one.bonus and is_paying:
        week = offer.credits_of(plan.week)
        first = min(of_plan, key=lambda payment: payment.paid_at, default=None)
        since = first.paid_at if first else one.created_at
        await give(f"{FIRST}:{one.id}", "bonus", week, since + lasts)
        if first and first.months > 1:
            await give(f"{LONG}:{one.id}", "bonus", week, since + lasts)
    # Of a trial that was cancelled, or of a payment that was given back
    for past in await db.scalars(
        select(Subscription).where(Subscription.owner_id == owner.id)
    ):
        kept = any(
            payment.subscription_id == past.id and not payment.refunded_at
            for payment in paid
        )
        is_leaving = past.ended_at or (past.status == "trial" and past.ends_at_period)
        if is_leaving and not kept:
            await take_back(f"{FIRST}:{past.id}")
            await take_back(f"{LONG}:{past.id}")

    lasts = timedelta(days=offer.bought_days)
    for payment in paid:
        if payment.credits:
            reference = f"bought:{payment.id}"
            if payment.refunded_at:
                await take_back(reference)
            else:
                await give(
                    reference, "bought", payment.credits, payment.paid_at + lasts
                )
    for due in (await referrals.of(db, owner, offer)).due:
        await give(due.reference, "referral", offer.referral_credits, due.ends)
    await db.flush()


async def _describe(
    db: AsyncSession, owner: Owner, country: str | None = None
) -> BillingOut:
    offer = await offers.current(db, owner.project)
    if not offer.plans:
        raise _closed()
    one = await _running(db, owner)
    offer = _for(offer, one, country)
    friends = await referrals.of(db, owner, offer)
    if friends.due and offer.referral_credits:
        # Nothing runs by itself, so they arrive when someone looks
        known = set(
            await db.scalars(select(Gift.reference).where(Gift.owner_id == owner.id))
        )
        if any(due.reference not in known for due in friends.due):
            await _send(db, owner)
    has_tried = await owners.has_tried(db, owner)
    about = {
        "mode": offer.mode,
        "trial_days": 0 if has_tried else _trial_days(offer, owner),
        "discount": await _next_discount(db, owner, one, offer),
        "code": owner.code,
        "invited": friends.invited,
        "currency": one.currency if one else offer.currency,
    }
    plan = offer.plan(one.plan) if one else None
    if not one or not plan:
        if one:
            logger.error(f"The plan {one.plan} of {owner.project} doesn't exist")
        refused = await db.scalar(
            select(RefusedTrial)
            .where(
                RefusedTrial.owner_id == owner.id,
                RefusedTrial.plan.is_not(None),
                RefusedTrial.refused_at > datetime.now(UTC) - TELL_FOR,
            )
            .order_by(RefusedTrial.refused_at.desc())
            .limit(1)
        )
        if refused:
            about["refused_trial"] = {
                "plan": refused.plan,
                "reason": refused.reason,
                "at": refused.refused_at,
            }
        return BillingOut(plan=offer.free, status="free", **about)
    return BillingOut(
        plan=plan,
        status=one.status,
        months=one.months,
        price=one.price,
        trial_ends_at=one.trial_ends_at if one.status == "trial" else None,
        period_ends_at=one.period_ends_at,
        ends_at_period=one.ends_at_period,
        next_plan=offer.free.id if one.ends_at_period else None,
        **about,
    )


async def subscribers(
    project: str, search: str, offset: int, limit: int
) -> list[SubscriberOut]:
    query = (
        select(Subscription, Owner.owner)
        .join(Owner, Owner.id == Subscription.owner_id)
        .where(Owner.project == project)
        .order_by(Subscription.created_at.desc(), Subscription.id)
    )
    if search:
        query = query.where(Owner.owner.icontains(search, autoescape=True))
    async with session() as db:
        rows = await db.execute(query.offset(offset).limit(limit))
        return [
            SubscriberOut(
                owner=owner,
                **{
                    key: getattr(one, key)
                    for key in SubscriberOut.model_fields
                    if key != "owner"
                },
            )
            for one, owner in rows
        ]


async def overview(project: str) -> OverviewOut:
    since = datetime.now(UTC) - timedelta(days=30)
    mine = Owner.project == project
    async with session() as db:
        rows = await db.execute(
            select(
                Subscription.plan,
                Subscription.status,
                Subscription.currency,
                func.count(),
                func.sum(Subscription.price / Subscription.months),
            )
            .join(Owner, Owner.id == Subscription.owner_id)
            .where(mine, Subscription.ended_at.is_(None))
            .group_by(Subscription.plan, Subscription.status, Subscription.currency)
        )
        running = [tuple(row) for row in rows]
        rows = await db.execute(
            select(Payment.currency, func.sum(Payment.amount))
            .join(Owner, Owner.id == Payment.owner_id)
            .where(mine, Payment.paid_at >= since, Payment.refunded_at.is_(None))
            .group_by(Payment.currency)
        )
        received = {currency: amount for currency, amount in rows}
        ended = await db.scalar(
            select(func.count())
            .select_from(Subscription)
            .join(Owner, Owner.id == Subscription.owner_id)
            .where(mine, or_(Subscription.ended_at >= since))
        )
    by_plan: dict[str, int] = {}
    for plan, status, _, count, _ in running:
        if status != "trial":
            by_plan[plan] = by_plan.get(plan, 0) + count

    def monthly(wanted: str) -> int:
        """Never one plus the other: reais and dollars aren't the same"""
        return int(
            sum(
                gives
                for _, status, currency, _, gives in running
                if status != "trial" and currency == wanted
            )
        )

    return OverviewOut(
        by_plan=by_plan,
        trials=sum(count for _, status, _, count, _ in running if status == "trial"),
        late=sum(count for _, status, _, count, _ in running if status == "late"),
        monthly=monthly("BRL"),
        received=received.get("BRL", 0),
        monthly_usd=monthly("USD"),
        received_usd=received.get("USD", 0),
        ended=ended or 0,
    )


ALIKE = text("""
    WITH tried AS (
        SELECT look, o.owner, min(s.created_at) AS began_at
        FROM owners o
        JOIN subscriptions s ON s.owner_id = o.id AND s.trial_ends_at IS NOT NULL
        CROSS JOIN LATERAL jsonb_array_elements_text(o.looks) AS look
        WHERE o.project = :project
        GROUP BY look, o.owner
    )
    SELECT array_agg(owner ORDER BY began_at), array_agg(began_at ORDER BY began_at)
    FROM tried GROUP BY look HAVING count(*) > 1 ORDER BY max(began_at) DESC LIMIT 50
""")


async def refused_trials(project: str) -> TrialsOut:
    since = datetime.now(UTC) - timedelta(days=30)
    async with session() as db:
        rows = await db.execute(
            select(RefusedTrial.reason, func.count())
            .join(Owner, Owner.id == RefusedTrial.owner_id)
            .where(Owner.project == project, RefusedTrial.refused_at >= since)
            .group_by(RefusedTrial.reason)
        )
        refused = {reason: count for reason, count in rows}
        groups = await db.execute(ALIKE, {"project": project})
        alike = {tuple(ids): Alike(owners=ids, began_at=at) for ids, at in groups}
    return TrialsOut(refused=refused, alike=list(alike.values()))
