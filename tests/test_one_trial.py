"""One trial for each person, however many accounts they make."""

import pytest

from src.services.owners import same_mailbox

BROWSER = "b" * 32
LOOKS = "l" * 43


@pytest.mark.parametrize(
    ("one", "other", "is_same"),
    [
        ("ana.b+2@gmail.com", " AnaB@Gmail.com ", True),
        ("ana@googlemail.com", "ana@gmail.com", True),
        ("ana+work@outlook.com", "ana@outlook.com", True),
        # Only Gmail ignores the dots
        ("ana.b@outlook.com", "anab@outlook.com", False),
        ("ana@gmail.com", "ana@outlook.com", False),
        ("+1@example.com", "+2@example.com", False),
    ],
)
def test_the_same_mailbox(one, other, is_same):
    assert (same_mailbox(one) == same_mailbox(other)) is is_same


@pytest.mark.parametrize(
    ("reason", "first", "second"),
    [
        ("person", {"person": "7"}, {"person": "7"}),
        ("document", {"document": "11222333000181"}, {"document": "11222333000181"}),
        ("email", {"email": "ana.b@gmail.com"}, {"email": "anab+2@gmail.com"}),
        ("browser", {"browser": BROWSER}, {"browser": BROWSER}),
    ],
)
async def test_the_second_one_is_refused_before_it_begins(shop, reason, first, second):
    await shop.subscribe("ana", **first)
    await shop.ask("PUT", "/owners/bia", second)
    assert (await shop.has("bia"))["trial_days"] == 0
    one = await shop.subscribe("bia", **second)
    assert one["status"] == "active"
    # Nothing began to be refused, so there is nothing to tell
    assert (await shop.has("bia"))["refused_trial"] is None
    seen = (await shop.admin("GET", "/trials")).json()
    assert seen["refused"] == {reason: 1}


async def test_only_a_trial_that_began_counts(shop):
    for owner in ("ana", "bia"):
        await shop.ask("PUT", f"/owners/{owner}", {"browser": BROWSER})
    # Opening the page isn't having it
    await shop.page("ana", browser=BROWSER)
    assert (await shop.has("bia"))["trial_days"] == 7
    assert (await shop.admin("GET", "/trials")).json()["refused"] == {}


async def test_two_pages_opened_at_once_do_not_give_two(shop):
    pages = [await shop.page(owner, browser=BROWSER) for owner in ("ana", "bia")]
    first, second = (
        shop.stripe.subscribe(page, card)
        for page, card in zip(pages, "12", strict=True)
    )
    for one in (first, second):
        await shop.hear("customer.subscription.created", one)
    assert (first["status"], second["status"]) == ("trialing", "canceled")
    refused = (await shop.has("bia"))["refused_trial"]
    # It wasn't the card, so it isn't what the person is told
    assert refused["reason"] == "person"


async def test_another_project_has_its_own(shop):
    await shop.offer("other")
    await shop.subscribe("ana", browser=BROWSER)
    body = {"browser": BROWSER, "email": "ana@example.com"}
    other = await shop.ask("PUT", "/owners/ana", body, key="other")
    assert other.json()["trial_days"] == 7
    assert (await shop.admin("GET", "/trials", project="other")).json() == {
        "refused": {},
        "alike": [],
    }


async def test_the_same_device_only_warns(shop):
    for owner in ("ana", "bia"):
        one = await shop.subscribe(owner, looks=LOOKS, browser=owner * 8)
        assert one["status"] == "trialing"
    await shop.subscribe("leo", looks="x" * 43)
    seen = (await shop.admin("GET", "/trials")).json()
    [alike] = seen["alike"]
    assert alike["owners"] == ["ana", "bia"]
    assert len(alike["began_at"]) == 2
    assert seen["refused"] == {}


async def test_only_the_backoffice_sees_them(shop):
    assert (await shop.ask("GET", "/trials")).status_code in (401, 403, 404)


@pytest.mark.parametrize(
    "wrong", [{"browser": "short"}, {"looks": "a b" * 10}, {"country": "Brazil"}]
)
async def test_what_is_refused(shop, wrong):
    assert (await shop.ask("PUT", "/owners/ana", wrong)).status_code == 422


async def test_nothing_that_identifies_a_device_is_kept(shop):
    from sqlalchemy import text

    from src.database.engine import engine

    await shop.subscribe("ana", looks=LOOKS, browser=BROWSER)
    async with engine.begin() as db:
        rows = await db.execute(text("SELECT to_jsonb(o)::text FROM owners o"))
        whole = " ".join(row[0] for row in rows)
    assert LOOKS not in whole
    assert BROWSER not in whole


async def test_nobody_pays_today_what_was_told_as_a_trial(shop):
    await shop.subscribe("ana", browser=BROWSER)
    asked = await shop.checkout("bia", browser=BROWSER, trial=True)
    assert (asked.status_code, asked.json()["error"]["code"]) == (409, "TRIAL_USED")
    # It is known from now on, so the person sees the right thing and chooses again
    assert (await shop.has("bia"))["trial_days"] == 0
    assert (await shop.checkout("bia", browser=BROWSER)).status_code == 200


async def test_who_pays_now_has_no_trial(shop):
    assert (await shop.has("ana"))["trial_days"] == 7
    one = await shop.subscribe("ana", pays_now=True)
    assert one["status"] == "active"
    assert (await shop.has("ana"))["status"] == "active"


async def test_a_page_can_be_closed_until_it_is_paid(shop):
    close = "/owners/ana/checkout/close"
    # Also when there is none
    assert (await shop.ask("POST", close)).status_code == 204
    page = await shop.page("ana", pays_now=True)
    assert (await shop.ask("POST", close)).status_code == 204
    assert shop.stripe.of[page]["status"] == "expired"

    page = await shop.page("ana", pays_now=True)
    one = shop.stripe.subscribe(page)
    # Stripe knows that it was paid before it says so
    for _ in range(2):
        refused = await shop.ask("POST", close)
        assert refused.json()["error"]["code"] == "ALREADY_HAS_PLAN"
        await shop.hear("customer.subscription.created", one)
