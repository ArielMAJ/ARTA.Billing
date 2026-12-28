import asyncio

import pytest

NEW = {"code": "VERAO20", "percent": 20, "created_by": "ari"}


async def add(shop, **changes):
    response = await shop.admin("POST", "/coupons", {**NEW, **changes})
    assert response.status_code == 201, response.text
    return response.json()


async def check(shop, owner, plan="team", months=1, code="verao20"):
    body = {"coupon": code, "plan": plan, "months": months}
    return await shop.ask("POST", f"/owners/{owner}/coupon", body)


async def test_a_coupon_makes_the_first_payments_cheaper(shop):
    await add(shop, payments=2)
    assert (await check(shop, "ana")).json() == {"percent": 20, "source": "coupon"}
    one = await shop.subscribe("ana", coupon=" verao20 ")
    assert (await shop.has("ana"))["discount"]["percent"] == 20
    assert [(await shop.pay(one))["off"] for _ in range(3)] == [20, 20, 0]
    assert (await shop.has("ana"))["discount"] is None
    [listed] = (await shop.admin("GET", "/coupons")).json()
    assert listed["used"] == 1


async def test_a_coupon_for_ever_and_without_a_trial(shop):
    await add(shop, payments=None, is_first_only=False)
    await shop.subscribe("ana", person="7")
    one = await shop.subscribe("bia", person="7", coupon="VERAO20")
    [paid] = (await shop.ask("GET", "/owners/bia/payments")).json() or [None]
    assert paid is None
    first = next(
        i for i in shop.stripe.of.values() if i["id"].startswith("in_") and i["off"]
    )
    await shop.hear("invoice.paid", first)
    [paid] = (await shop.ask("GET", "/owners/bia/payments")).json()
    assert paid["amount"] == 11920
    assert (await shop.pay(one))["off"] == 20


async def test_everything_off_still_gives_the_plan(shop):
    await add(shop, percent=100)
    one = await shop.subscribe("ana", coupon="VERAO20")
    one["status"] = "active"
    await shop.hear("customer.subscription.updated", one)
    assert shop.credits.week("ana") == (6000, 1500)


@pytest.mark.parametrize(
    "changes, plan, months",
    [
        ({"plans": ["solo"]}, "team", 1),
        ({"months": [6]}, "team", 1),
        ({"code": "OTHER"}, "team", 1),
    ],
)
async def test_a_coupon_that_is_not_for_this(shop, changes, plan, months):
    await add(shop, **changes)
    refused = await check(shop, "ana", plan, months)
    assert refused.json()["error"]["code"] == "COUPON_REFUSED"
    assert (await shop.checkout("ana", plan, months, coupon="VERAO20")).is_error


async def test_a_coupon_that_was_turned_off(shop):
    coupon = await add(shop)
    one = await shop.subscribe("ana", coupon="VERAO20")
    await shop.admin("POST", f"/coupons/{coupon['id']}/disable")
    assert (await check(shop, "bia")).status_code == 422
    # Who already has it keeps it
    assert (await shop.pay(one))["off"] == 20
    path = f"/coupons/{coupon['id']}/disable"
    assert (await shop.admin("POST", path, project="other")).status_code == 404


async def test_the_last_use_is_of_only_one(shop):
    await add(shop, most_uses=3)
    answers = await asyncio.gather(
        *(shop.checkout(f"owner-{n}", coupon="VERAO20") for n in range(15))
    )
    assert [answer.is_success for answer in answers].count(True) == 3
    assert (await check(shop, "late")).status_code == 422


async def test_a_coupon_is_used_once_by_each(shop):
    await add(shop, is_first_only=False)
    one = await shop.subscribe("ana", coupon="VERAO20")
    one["status"] = "canceled"
    await shop.hear("customer.subscription.deleted", one)
    assert (await check(shop, "ana")).status_code == 422


async def test_wrong_coupons(shop):
    await add(shop)
    for wrong in (
        {},
        {"code": "A"},
        {"code": "A B C D"},
        {"code": "X1X", "percent": 0},
        {"code": "X1X", "percent": 101},
        {"code": "X1X", "months": [3]},
        {"code": "X1X", "ends_at": "2020-01-01T00:00:00Z"},
    ):
        answer = await shop.admin("POST", "/coupons", {**NEW, **wrong})
        assert answer.status_code == (409 if not wrong else 422)


async def invite(shop, inviter, owner, **who):
    code = (await shop.has(inviter))["code"]
    body = {"code": code.lower(), **who}
    return (await shop.ask("PUT", f"/owners/{owner}", body)).json()


async def test_inviting_someone(shop):
    mine = await shop.subscribe("ana", "solo")
    invited = await invite(shop, "ana", "bia")
    assert invited["trial_days"] == 14
    theirs = await shop.subscribe("bia", "company")
    [seen] = (await shop.has("ana"))["invited"]
    assert (seen["plan"], seen["percent"]) == ("company", 0)

    await shop.pay(theirs)
    # A payment can still be given back
    assert (await shop.has("ana"))["discount"] is None
    assert "friend" not in shop.credits.left("ana")
    await shop.later(8)
    has = await shop.has("ana")
    assert has["discount"] == {"percent": 10, "source": "referrals"}
    assert shop.credits.left("ana")["friend"] == 750
    calls = sum(shop.credits.calls.values())
    await shop.has("ana")
    assert sum(shop.credits.calls.values()) == calls
    assert (await shop.pay(mine))["off"] == 10

    # Only while the other one is paying
    theirs["status"] = "canceled"
    await shop.hear("customer.subscription.deleted", theirs)
    assert (await shop.pay(mine))["off"] == 0
    assert shop.credits.left("ana")["friend"] == 750


async def test_six_months_paid_at_once_give_credits_each_month(shop):
    await shop.subscribe("ana", "solo")
    await invite(shop, "ana", "bia")
    await shop.pay(await shop.subscribe("bia", "solo", 6))
    for month in range(1, 7):
        await shop.later(8 if month == 1 else 30)
        await shop.has("ana")
        assert shop.credits.left("ana")["friend"] == 750 * month
    await shop.later(30)
    await shop.has("ana")
    assert shop.credits.left("ana")["friend"] == 750 * 6


async def test_there_is_a_most_and_the_largest_discount_wins(shop):
    await add(shop, payments=None)
    mine = await shop.subscribe("ana", "solo", coupon="VERAO20")
    for n in range(4):
        await invite(shop, "ana", f"friend-{n}")
        await shop.pay(await shop.subscribe(f"friend-{n}", "company"))
        if n == 0:
            await shop.later(8)
            assert (await shop.has("ana"))["discount"]["source"] == "coupon"
    await shop.later(8)
    has = await shop.has("ana")
    assert has["discount"] == {"percent": 30, "source": "referrals"}
    assert (await shop.pay(mine))["off"] == 30


async def test_what_was_given_back_does_not_count(shop):
    await shop.subscribe("ana", "solo")
    await invite(shop, "ana", "bia")
    paid = await shop.pay(await shop.subscribe("bia", "company"))
    charge = {"id": "ch", "payment_intent": f"pi_{paid['id']}", "refunded": True}
    await shop.hear("charge.refunded", charge)
    await shop.later(8)
    assert (await shop.has("ana"))["discount"] is None
    assert "friend" not in shop.credits.left("ana")


async def test_nobody_invites_itself(shop):
    await shop.ask("PUT", "/owners/ana", {"person": "7"})
    assert (await invite(shop, "ana", "ana"))["trial_days"] == 7
    assert (await invite(shop, "ana", "bia", person="7"))["trial_days"] == 7
    # Two that invite each other
    await invite(shop, "ana", "leo")
    assert (await invite(shop, "leo", "ana"))["trial_days"] == 7
    # The same card is only known later
    await shop.subscribe("ana", "solo", card="same")
    await shop.subscribe("leo", "company", card="same")
    await shop.pay(await shop.subscribe("leo", "company", card="same"))
    await shop.later(8)
    has = await shop.has("ana")
    assert (has["discount"], has["invited"]) == (None, [])


async def test_who_had_a_plan_was_not_invited(shop):
    await shop.subscribe("bia")
    await invite(shop, "ana", "bia")
    assert (await shop.has("ana"))["invited"] == []
    await shop.ask("PUT", "/owners/leo", {"code": "NOBODY99"})
    assert (await shop.has("leo"))["trial_days"] == 7
