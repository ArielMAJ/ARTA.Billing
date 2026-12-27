import asyncio
import json
import time

from tests.conftest import BUYER
from tests.fakes import sign


async def test_only_with_the_signature(shop):
    one = shop.stripe.subscribe(await shop.page("ana"))
    body, _ = shop.stripe.event("customer.subscription.created", one)
    for signature in (
        "",
        "x",
        sign(body, "whsec_other"),
        # An old one can be of someone who listened
        sign(body, at=int(time.time()) - 3600),
        sign(body + b" "),
    ):
        answer = await shop.client.post(
            "/webhooks/stripe", content=body, headers={"stripe-signature": signature}
        )
        assert answer.json()["error"]["code"] == "WRONG_SIGNATURE"
    assert (await shop.has("ana"))["status"] == "free"
    assert (await shop.client.post("/webhooks/other")).status_code == 404


async def test_the_same_news_many_times_at_once(shop):
    await shop.subscribe("ana")
    page = await shop.ask("POST", "/owners/ana/credits", {**BUYER, "pack": "small"})
    bought = shop.stripe.buy(page.json()["url"].rsplit("/", 1)[1])
    shop.last_event = shop.stripe.event("checkout.session.completed", bought)
    before = len(shop.stripe.asked)
    await asyncio.gather(*(shop.again() for _ in range(20)))
    # What was bought, and once more with its charge for the email
    assert len(shop.stripe.asked) == before + 3
    assert len(shop.emails.sent) == 1
    # Another event about the same payment
    await shop.hear("checkout.session.async_payment_succeeded", bought)
    assert shop.credits.left("ana")["bought"] == 2000
    [paid] = (await shop.ask("GET", "/owners/ana/payments")).json()
    assert paid["credits"] == 2000


async def test_a_page_that_was_not_paid_gives_nothing(shop):
    await shop.subscribe("ana")
    page = await shop.ask("POST", "/owners/ana/credits", {**BUYER, "pack": "small"})
    open_page = shop.stripe.of[page.json()["url"].rsplit("/", 1)[1]]
    # Pix and boleto are completed before being paid
    lie = {**open_page, "payment_status": "paid"}
    await shop.hear("checkout.session.completed", lie)
    assert "bought" not in shop.credits.left("ana")


async def test_news_in_any_order(shop):
    one = shop.stripe.subscribe(await shop.page("ana", "solo"))
    as_it_was = json.loads(json.dumps(one))
    one["status"] = "active"
    await shop.hear("invoice.paid", shop.stripe.invoice(one, "paid"))
    assert (await shop.has("ana"))["status"] == "active"
    # Old news arrives later, and doesn't take it back in time
    await shop.hear("customer.subscription.created", as_it_was)
    assert (await shop.has("ana"))["status"] == "active"
    assert shop.credits.week("ana") == (1500, 750)


async def test_nothing_is_saved_when_the_credits_do_not_answer(shop):
    one = shop.stripe.subscribe(await shop.page("ana"))
    shop.credits.is_down = True
    await shop.hear("customer.subscription.created", one, expected=503)
    assert (await shop.has("ana"))["status"] == "free"
    # The gateway says it again
    shop.credits.is_down = False
    await shop.again()
    assert (await shop.has("ana"))["status"] == "trial"
    assert shop.credits.week("ana") == (6000, 1500)


async def test_the_gateway_down(shop):
    error = {"type": "api_error", "message": "secret of someone"}
    shop.stripe.refuse["POST /customers"] = (500, error)
    answer = await shop.checkout("ana")
    assert answer.json()["error"]["code"] == "GATEWAY_UNAVAILABLE"
    assert "secret" not in answer.text
    shop.stripe.refuse.clear()
    assert (await shop.checkout("ana")).is_success


async def test_what_is_given_back(shop):
    one = await shop.subscribe("ana")
    page = await shop.ask("POST", "/owners/ana/credits", {**BUYER, "pack": "small"})
    bought = shop.stripe.buy(page.json()["url"].rsplit("/", 1)[1])
    await shop.hear("checkout.session.completed", bought)
    charge = {"id": "ch_1", "payment_intent": bought["payment_intent"]}
    await shop.hear("charge.refunded", {**charge, "refunded": False})
    assert shop.credits.left("ana")["bought"] == 2000
    await shop.hear("charge.refunded", {**charge, "refunded": True})
    assert "bought" not in shop.credits.left("ana")
    [paid] = (await shop.ask("GET", "/owners/ana/payments")).json()
    assert paid["refunded_at"]

    month = await shop.pay(one)
    charge = {"id": "dp_1", "payment_intent": f"pi_{month['id']}"}
    await shop.hear("charge.dispute.created", charge)
    assert shop.credits.week("ana") == (None, None)


async def test_what_is_of_something_else_is_ignored(shop):
    other = {"id": "sub_x", "metadata": {}}
    await shop.hear("customer.subscription.created", other)
    await shop.hear(
        "charge.refunded", {"id": "c", "payment_intent": None, "refunded": True}
    )
    lost = {"id": "c", "payment_intent": "pi_lost", "refunded": True}
    await shop.hear("charge.refunded", lost)
    await shop.hear("customer.created", {"id": "cus_9"})
    assert not [one for one in shop.stripe.asked if one[0] == "GET"]
