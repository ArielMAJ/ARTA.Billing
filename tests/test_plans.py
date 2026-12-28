import asyncio

import pytest

from src.gateways.stripe import BRAND, _on_the_card
from tests.conftest import BUYER, OFFER, URLS


async def test_a_trial_that_becomes_a_plan(shop):
    has = await shop.has("ana")
    assert (has["plan"]["id"], has["status"], has["trial_days"]) == ("free", "free", 7)

    one = await shop.subscribe("ana")
    has = await shop.has("ana")
    assert (has["plan"]["id"], has["status"]) == ("team", "trial")
    assert has["plan"]["limits"] == {"people": 3}
    # The limits are the ones of the plan at once, and the bonus comes with the payment
    assert shop.credits.left("ana") == {}
    assert shop.credits.week("ana") == (6000, 1500)

    one["status"] = "active"
    await shop.hear("customer.subscription.updated", one)
    # Stripe only charges about one hour later
    assert shop.credits.week("ana") == (6000, 1500)
    assert shop.credits.left("ana") == {}
    await shop.pay(one)
    assert shop.credits.week("ana") == (6000, 1500)
    assert shop.credits.left("ana") == {"first": 6000}
    [paid] = (await shop.ask("GET", "/owners/ana/payments")).json()
    assert (paid["plan"], paid["amount"], paid["months"]) == ("team", 14900, 1)

    one["status"] = "past_due"
    await shop.hear("invoice.payment_failed", shop.stripe.invoice(one, "open"))
    assert (await shop.has("ana"))["status"] == "late"
    assert shop.credits.week("ana") == (6000, 1500)
    one["status"] = "canceled"
    await shop.hear("customer.subscription.deleted", one)
    has = await shop.has("ana")
    assert (has["plan"]["id"], has["trial_days"]) == ("free", 0)
    assert shop.credits.week("ana") == (None, None)


async def test_leaving_in_the_trial_ends_its_limits(shop):
    one = await shop.subscribe("ana")
    page = await shop.ask("POST", "/owners/ana/credits", {**BUYER, "pack": "small"})
    bought = shop.stripe.buy(page.json()["url"].rsplit("/", 1)[1])
    await shop.hear("checkout.session.completed", bought)
    assert shop.credits.left("ana") == {"bought": 2000}
    assert shop.credits.week("ana") == (6000, 1500)

    left = (await shop.ask("POST", "/owners/ana/cancel")).json()
    assert (left["ends_at_period"], left["next_plan"]) == (True, "free")
    assert left["plan"]["id"] == "team"
    assert shop.credits.week("ana") == (None, None)
    assert shop.credits.left("ana") == {"bought": 2000}
    back = (await shop.ask("POST", "/owners/ana/resume")).json()
    assert back["ends_at_period"] is False
    assert shop.credits.week("ana") == (6000, 1500)
    await shop.pay(one)
    assert shop.credits.left("ana") == {"first": 6000, "bought": 2000}
    assert shop.credits.week("ana") == (6000, 1500)


async def test_a_larger_plan_in_the_trial_has_its_limits_at_once(shop):
    await shop.subscribe("ana", "solo")
    assert shop.credits.week("ana") == (1500, 750)
    larger = {"plan": "company", "months": 1}
    assert (await shop.ask("POST", "/owners/ana/change", larger)).status_code == 200
    assert shop.credits.week("ana") == (15000, 2250)


async def test_a_trial_that_is_never_paid_loses_the_limits(shop):
    one = await shop.subscribe("ana")
    one["status"] = "past_due"
    await shop.hear("customer.subscription.updated", one)
    assert shop.credits.week("ana") == (None, None)
    assert shop.credits.left("ana") == {}


async def test_leaving_after_paying_keeps_what_was_paid(shop):
    one = await shop.subscribe("ana")
    await shop.pay(one)
    await shop.ask("POST", "/owners/ana/cancel")
    assert shop.credits.left("ana") == {"first": 6000}
    assert shop.credits.week("ana") == (6000, 1500)


async def test_leaving_in_the_page_of_the_gateway(shop):
    one = await shop.subscribe("ana")
    one["cancel_at"] = one["trial_end"]
    await shop.hear("customer.subscription.updated", one)
    assert (await shop.has("ana"))["ends_at_period"] is True
    assert (await shop.ask("POST", "/owners/ana/resume")).json()[
        "ends_at_period"
    ] is False


async def test_six_months_give_one_more_week_after_paying(shop):
    one = await shop.subscribe("ana", "solo", 6)
    assert shop.credits.left("ana") == {}
    await shop.pay(one)
    assert shop.credits.left("ana") == {"first": 1500, "long": 1500}
    await shop.pay(one)
    assert shop.credits.left("ana") == {"first": 1500, "long": 1500}


async def test_starting_before_the_trial_ends(shop):
    one = await shop.subscribe("ana")
    started = (await shop.ask("POST", "/owners/ana/start")).json()
    assert started["status"] == "active"
    await shop.hear("invoice.paid", shop.stripe.invoice(one, "paid"))
    assert shop.credits.week("ana") == (6000, 1500)
    again = await shop.ask("POST", "/owners/ana/start")
    assert again.json()["error"]["code"] == "NOT_A_TRIAL"


@pytest.mark.parametrize(
    "first, second",
    [
        ({"person": "7"}, {"person": "7"}),
        ({"document": "12345678000195"}, {"document": "12345678000195"}),
    ],
)
async def test_one_trial_for_each_person_and_document(shop, first, second):
    await shop.subscribe("ana", **first)
    await shop.ask("PUT", "/owners/bia", second)
    assert (await shop.has("bia"))["trial_days"] == 0
    page = shop.stripe.of[await shop.page("bia", **second)]
    assert "trial_period_days" not in page["subscription_data"]
    one = await shop.subscribe("bia", **second)
    assert one["status"] == "active"
    assert "first" not in shop.credits.left("bia")


async def test_a_card_has_only_one_trial(shop):
    await shop.subscribe("ana", card="same")
    again = await shop.subscribe(
        "bia", card="same", app="ARTA", plan_url="https://a.example/plan"
    )
    # It ended before anything was charged, and nobody is told that it began
    assert again["status"] == "canceled"
    assert not shop.emails.to_people
    has = await shop.has("bia")
    assert (has["status"], has["trial_days"]) == ("free", 0)
    at = has["refused_trial"].pop("at")
    assert at
    assert has["refused_trial"] == {"plan": "team", "reason": "card"}
    assert shop.credits.week("bia") == (None, None)
    # What Stripe says of it later changes nothing
    await shop.again()
    await shop.hear("customer.subscription.deleted", again)
    assert (await shop.has("bia"))["refused_trial"]

    # And it can have the plan without the trial, but not the bonus
    await shop.page("bia")
    assert (await shop.has("bia"))["refused_trial"] is None
    one = await shop.subscribe("bia", card="same")
    assert one["status"] == "active"
    has = await shop.has("bia")
    assert (has["status"], has["refused_trial"]) == ("active", None)
    assert shop.credits.week("bia") == (6000, 1500)
    assert shop.credits.left("bia") == {}
    # Who came first keeps its own
    assert (await shop.has("ana"))["status"] == "trial"


async def test_nothing_that_identifies_people_is_kept(shop):
    from sqlalchemy import text

    from src.database.engine import engine

    await shop.subscribe("ana", person="777", document="12345678000195", card="cc-9")
    async with engine.begin() as db:
        rows = await db.execute(text("SELECT to_jsonb(o)::text FROM owners o"))
        whole = " ".join(row[0] for row in rows)
    for secret in ("777", "12345678000195", "cc-9", "ana@example.com"):
        assert f'"{secret}"' not in whole


async def test_changing_the_plan(shop):
    one = await shop.subscribe("ana", "solo")
    await shop.pay(one)
    path = "/owners/ana/change"
    has = (await shop.ask("POST", path, {"plan": "company", "months": 1})).json()
    assert (has["plan"]["id"], has["price"]) == ("company", 34900)
    assert shop.credits.week("ana") == (15000, 2250)
    sent = shop.stripe.asked
    more = next(body for m, p, body in reversed(sent) if "items" in body)
    assert more["payment_behavior"] == "pending_if_incomplete"
    # The difference is not another month
    extra = shop.stripe.invoice(one, "paid", proration=True, amount=900)
    await shop.hear("invoice.paid", extra)
    payments = (await shop.ask("GET", "/owners/ana/payments")).json()
    assert sorted(payment["months"] for payment in payments) == [0, 1]

    await shop.ask("POST", path, {"plan": "solo", "months": 1})
    less = next(body for m, p, body in reversed(sent) if "items" in body)
    assert less["proration_behavior"] == "create_prorations"
    assert shop.credits.week("ana") == (1500, 750)
    count = len(sent)
    await shop.ask("POST", path, {"plan": "solo", "months": 1})
    assert len(sent) == count
    for wrong in ("free", "nothing"):
        answer = await shop.ask("POST", path, {"plan": wrong, "months": 1})
        assert answer.status_code == 404


@pytest.mark.parametrize("how", ["at once", "later"])
async def test_a_refused_payment_changes_nothing(shop, how):
    one = await shop.subscribe("ana", "solo")
    await shop.pay(one)
    if how == "later":
        shop.stripe.bank_says_no = True
    else:
        error = {"type": "card_error", "code": "card_declined"}
        shop.stripe.refuse["POST /subscriptions"] = (402, error)
    answer = await shop.ask("POST", "/owners/ana/change", {"plan": "team", "months": 1})
    assert answer.json()["error"]["code"] == "PAYMENT_REFUSED"
    assert (await shop.has("ana"))["plan"]["id"] == "solo"
    assert shop.credits.week("ana") == (1500, 750)


async def test_what_is_paid_now_when_the_plan_changes(shop):
    async def pays_now(plan: str, months: int) -> bool:
        body = {"plan": plan, "months": months}
        changed = await shop.ask("POST", "/owners/ana/change", body)
        assert changed.is_success
        sent = next(one for *_, one in reversed(shop.stripe.asked) if "items" in one)
        return sent["proration_behavior"] == "always_invoice"

    await shop.pay(await shop.subscribe("ana", "solo"))
    # Paying for longer, and then something larger, also when it is for less time
    assert await pays_now("solo", 6)
    assert await pays_now("team", 1)
    # Back to paying each month, and a smaller one for longer, use what was paid
    assert await pays_now("team", 6)
    assert not await pays_now("team", 1)
    assert not await pays_now("solo", 6)


async def test_an_old_price_stays_for_who_has_it(shop):
    one = await shop.subscribe("ana")
    dearer = [dict(plan) for plan in OFFER["plans"]]
    dearer[2] = {**dearer[2], "prices": {1: 19900, 6: 99500}}
    await shop.offer(plans=dearer)
    await shop.pay(one)
    assert (await shop.has("ana"))["price"] == 14900
    await shop.subscribe("bia")
    assert (await shop.has("bia"))["price"] == 19900


async def test_only_one_plan_at_a_time(shop):
    pages = await asyncio.gather(*(shop.page("ana") for _ in range(3)))
    open_ones = [id for id in pages if shop.stripe.of[id]["status"] == "open"]
    assert len(open_ones) == 1
    await shop.hear(
        "customer.subscription.created", shop.stripe.subscribe(open_ones[0], "c")
    )
    refused = await shop.checkout("ana")
    assert refused.json()["error"]["code"] == "ALREADY_HAS_PLAN"
    # And if someone manages to pay for two, the second one ends
    second = shop.stripe.subscribe(pages[0], "c")
    await shop.hear("customer.subscription.created", second)
    assert second["status"] == "canceled"
    assert (await shop.has("ana"))["plan"]["id"] == "team"
    assert shop.credits.week("ana") == (6000, 1500)


async def test_turning_it_off(shop):
    one = await shop.subscribe("ana")
    await shop.offer(mode="subscribers")
    assert (await shop.checkout("bia")).json()["error"]["code"] == "BILLING_OFF"
    pack = {**BUYER, "pack": "small"}
    assert (await shop.ask("POST", "/owners/ana/credits", pack)).status_code == 200
    changed = {"plan": "solo", "months": 1}
    assert (await shop.ask("POST", "/owners/ana/change", changed)).is_success
    await shop.offer(mode="off")
    assert (await shop.ask("POST", "/owners/ana/credits", pack)).status_code == 403
    # What the gateway says still counts, and leaving is always possible
    await shop.pay(one)
    assert (await shop.has("ana"))["status"] == "active"
    assert (await shop.ask("POST", "/owners/ana/cancel")).is_success
    assert (await shop.ask("GET", "/plans")).json()["mode"] == "off"


async def test_without_an_offer_there_is_nothing(world):
    assert (await world.ask("GET", "/plans")).json()["mode"] == "off"
    assert (await world.ask("GET", "/owners/ana")).status_code == 403
    assert (await world.checkout("ana")).status_code == 403


async def test_how_long_bought_credits_last_is_said_before_buying(shop):
    await shop.offer(bought_days=180)
    assert (await shop.ask("GET", "/plans")).json()["bought_days"] == 180


async def test_credits_only_with_a_plan(shop):
    pack = {**BUYER, "pack": "small"}
    refused = await shop.ask("POST", "/owners/ana/credits", pack)
    assert refused.json()["error"]["code"] == "NEEDS_PLAN"
    await shop.subscribe("ana")
    wrong = {**pack, "pack": "other"}
    assert (await shop.ask("POST", "/owners/ana/credits", wrong)).status_code == 404


async def test_the_statement_of_the_card_says_what_was_paid(shop):
    await shop.subscribe("ana")
    [product] = [
        body
        for how, path, body in shop.stripe.asked
        if (how, path) == ("POST", "/products")
    ]
    assert product["statement_descriptor"] == "ARTA GESTAO"
    pack = {**BUYER, "pack": "small"}
    assert (await shop.ask("POST", "/owners/ana/credits", pack)).status_code == 200
    page = shop.stripe.asked[-1][2]
    assert page["payment_intent_data"]["statement_descriptor_suffix"] == "GESTAO"


@pytest.mark.parametrize(
    "project, name",
    [("gestao", "GESTAO"), ("my-app", "MY APP"), ("a" * 40, "A" * 16)],
)
def test_the_name_of_a_project_fits_in_the_statement(project, name):
    assert _on_the_card(project) == name
    assert len(f"{BRAND}* {name}") <= 22


async def test_the_page_of_the_gateway(shop):
    path = "/owners/ana/portal"
    body = {"back_url": URLS["back_url"]}
    assert (await shop.ask("POST", path, body)).status_code == 404
    await shop.subscribe("ana")
    url = (await shop.ask("POST", path, body)).json()["url"]
    assert url.startswith("https://portal/cus_")
