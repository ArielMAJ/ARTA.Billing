"""Reais in Brazil, and dollars everywhere else."""

import copy

import pytest

from tests.conftest import OFFER

DOLLARS = {"solo": 1500, "team": 4900, "company": 9900}


def in_dollars() -> dict:
    offer = copy.deepcopy(OFFER)
    for plan in offer["plans"]:
        if one := DOLLARS.get(plan["id"]):
            plan["prices_usd"] = {1: one, 6: one * 5}
    offer["packs"][0]["price_usd"] = 700
    return offer


@pytest.fixture
async def abroad(world):
    await world.offer(**in_dollars())
    return world


async def prices(world, **query) -> tuple:
    asked = "&".join(f"{key}={value}" for key, value in query.items())
    seen = (await world.ask("GET", f"/plans?{asked}")).json()
    team = next(one for one in seen["plans"] if one["id"] == "team")
    assert team["prices_usd"] == {}
    return seen["currency"], team["prices"]["1"], seen["packs"][0]["price"]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ({}, ("BRL", 14900, 2000)),
        ({"country": "BR"}, ("BRL", 14900, 2000)),
        ({"country": "br"}, ("BRL", 14900, 2000)),
        ({"country": "PT"}, ("USD", 4900, 700)),
        ({"country": "US"}, ("USD", 4900, 700)),
    ],
)
async def test_the_price_of_each_place(abroad, query, expected):
    assert await prices(abroad, **query) == expected


async def test_without_all_the_prices_everyone_pays_in_reais(world):
    offer = in_dollars()
    del offer["plans"][3]["prices_usd"]
    await world.offer(**offer)
    assert await prices(world, country="US") == ("BRL", 14900, 2000)


async def test_dollars_need_reais_too(world):
    offer = in_dollars()
    offer["plans"][0]["prices_usd"] = {1: 100}
    body = {**offer, "number": 0, "changed_by": "ari"}
    assert (await world.admin("PUT", "/offer", body)).status_code == 422


async def test_a_plan_in_dollars(abroad):
    one = await abroad.subscribe("ana", country="US")
    price = one["items"]["data"][0]["price"]
    assert (price["currency"], price["unit_amount"]) == ("usd", 4900)
    assert price["lookup_key"].endswith("-usd")
    await abroad.pay(one)
    has = await abroad.has("ana")
    assert (has["currency"], has["price"], has["plan"]["prices"]["1"]) == (
        "USD",
        4900,
        4900,
    )
    [paid] = (await abroad.ask("GET", "/owners/ana/payments")).json()
    assert (paid["currency"], paid["amount"]) == ("USD", 4900)
    assert "US$ 49.00" in abroad.emails.sent[0]["subject"]


async def test_the_currency_stays_while_the_plan_does(abroad):
    await abroad.pay(await abroad.subscribe("ana", country="US"))
    await abroad.pay(await abroad.subscribe("bia", country="BR"))
    # Wherever they are now
    assert (await prices(abroad, country="BR", owner="ana"))[0] == "USD"
    assert (await prices(abroad, country="US", owner="bia"))[0] == "BRL"
    path = "/owners/ana/change"
    changed = await abroad.ask("POST", path, {"plan": "company", "months": 1})
    assert (changed.json()["price"], changed.json()["currency"]) == (9900, "USD")
    body = {"pack": "small", "country": "BR", "email": "ana@example.com"}
    body |= {"name": "Ana", "done_url": "https://a/ok", "back_url": "https://a/no"}
    made = await abroad.ask("POST", "/owners/ana/credits", body)
    page = abroad.stripe.of[made.json()["url"].rsplit("/", 1)[1]]
    sold = page["line_items"][0]["price_data"]
    assert (sold["currency"], sold["product_data"]["name"]) == ("usd", "2000 créditos")
    await abroad.hear("checkout.session.completed", abroad.stripe.buy(page["id"]))
    bought = (await abroad.ask("GET", "/owners/ana/payments")).json()
    assert ("USD", 700) in [(one["currency"], one["amount"]) for one in bought]


async def test_before_a_plan_the_place_decides(abroad):
    assert (await abroad.has("ana"))["currency"] == "BRL"
    seen = (await abroad.ask("GET", "/owners/ana?country=AR")).json()
    assert (seen["currency"], seen["status"]) == ("USD", "free")


async def test_the_backoffice_never_adds_one_to_the_other(abroad):
    await abroad.pay(await abroad.subscribe("ana", country="US"))
    await abroad.pay(await abroad.subscribe("bia", country="BR"))
    seen = (await abroad.admin("GET", "/overview")).json()
    assert (seen["monthly"], seen["received"]) == (14900, 14900)
    assert (seen["monthly_usd"], seen["received_usd"]) == (4900, 4900)
    listed = (await abroad.admin("GET", "/subscribers")).json()
    assert {one["owner"]: one["currency"] for one in listed} == {
        "ana": "USD",
        "bia": "BRL",
    }


async def test_the_email_of_a_trial_says_dollars(abroad):
    app = {"app": "ARTA Gestão", "plan_url": "https://gestao.example.com/plan"}
    await abroad.subscribe("ana", "solo", country="US", **app)
    trial = abroad.emails.to_people[0]["trial"]
    assert (trial["currency"], trial["first_amount"]) == ("USD", 1500)
