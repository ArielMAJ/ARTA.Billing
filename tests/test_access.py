import asyncio

import pytest

from src.config.env import Config
from tests.conftest import BUYER, OFFER


async def test_each_one_with_its_key(shop):
    for key in ("", "wrong"):
        for path in ("/plans", "/owners/ana", "/offer", "/projects"):
            assert (await shop.ask("GET", path, key=key)).status_code == 401
    # A project doesn't change what it sells, not even saying that it is another one
    for method, path in (
        ("GET", "/offer"),
        ("PUT", "/offer"),
        ("GET", "/coupons"),
        ("POST", "/coupons"),
        ("GET", "/subscribers"),
        ("GET", "/overview"),
        ("GET", "/projects"),
        ("POST", "/projects"),
    ):
        answer = await shop.ask(method, path, {}, project="other")
        assert answer.status_code == 401, path
    assert (await shop.admin("GET", "/offer", project="nothing")).status_code == 404


async def test_a_project_sees_only_its_own(shop):
    await shop.offer("other")
    await shop.subscribe("ana")
    seen = await shop.ask("GET", "/owners/ana", key="other", project="gestao")
    assert seen.json()["status"] == "free"
    assert (await shop.ask("GET", "/owners/ana/payments", key="other")).json() == []
    assert (await shop.admin("GET", "/subscribers", project="other")).json() == []
    [one] = (await shop.admin("GET", "/subscribers?search=an")).json()
    assert (one["owner"], one["plan"], one["status"]) == ("ana", "team", "trial")
    # A code of there is not one of here
    code = (await shop.has("ana"))["code"]
    await shop.ask("PUT", "/owners/bia", {"code": code}, key="other")
    seen = await shop.ask("GET", "/owners/bia", key="other")
    assert seen.json()["trial_days"] == 7


async def test_wrong_keys_have_to_wait(shop, monkeypatch):
    monkeypatch.setattr(Config, "LIMITS_MULTIPLIER", 1)
    answers = [await shop.ask("GET", "/plans", key="no") for _ in range(25)]
    assert [answer.status_code for answer in answers].count(401) == 20
    assert answers[-1].status_code == 429
    assert (await shop.ask("GET", "/plans")).status_code == 200


async def test_new_projects(world):
    made = (await world.admin("POST", "/projects", {"id": "app", "by": "ari"})).json()
    assert (await world.ask("GET", "/plans", key=made["key"])).status_code == 200
    again = await world.admin("POST", "/projects", {"id": "app", "by": "ari"})
    assert again.status_code == 409
    listed = (await world.admin("GET", "/projects")).json()
    assert [one["id"] for one in listed] == ["app", "gestao", "other"]
    assert "key" not in listed[0]["keys"][0]
    second = await world.admin("POST", "/projects/app/keys", {"by": "ari"})
    path = f"/projects/app/keys/{made['id']}/revoke"
    assert (await world.admin("POST", path, {"by": "ari"})).status_code == 204
    assert (await world.admin("POST", path, {"by": "ari"})).status_code == 404
    assert (await world.ask("GET", "/plans", key=made["key"])).status_code == 401
    key = second.json()["key"]
    assert (await world.ask("GET", "/plans", key=key)).status_code == 200


async def test_two_changes_at_once_do_not_undo_each_other(world):
    body = {**OFFER, "number": 0, "changed_by": "ari"}
    answers = await asyncio.gather(
        *(world.admin("PUT", "/offer", body) for _ in range(5))
    )
    assert sorted(answer.status_code for answer in answers) == [200, 409, 409, 409, 409]


FREE, SOLO = OFFER["plans"][:2]


@pytest.mark.parametrize(
    "changes",
    [
        {"plans": [FREE, FREE]},
        {"plans": [SOLO]},
        {"plans": [FREE, {**SOLO, "prices": {}}]},
        {"plans": []},
        {"plans": [FREE, {**SOLO, "prices": {1: 0}}]},
        {"plans": [FREE, {**SOLO, "prices": {12: 1000}}]},
        {"plans": [FREE, {**SOLO, "week": "NaN"}]},
        {"plans": [FREE, {**SOLO, "week": 1e308}]},
        {"plans": [FREE, {**SOLO, "limits": {"People!": 1}}]},
        {"packs": [{"id": "x", "price": 1, "credits": 1}]},
        {"mode": "maybe"},
        {"gateway": "other"},
        {"more": 1},
    ],
)
async def test_offers_that_make_no_sense(world, changes):
    body = {**OFFER, **changes, "number": 0, "changed_by": "ari"}
    assert (await world.admin("PUT", "/offer", body)).status_code == 422


async def test_impossible_values(shop):
    good = {**BUYER, "plan": "team", "months": 1}
    for wrong in (
        {"months": 12},
        {"months": 0},
        {"done_url": "http://evil.example"},
        {"done_url": "javascript:alert(1)"},
        {"back_url": "https://app@evil.example/"},
        {"name": "a\x00"},
        {"name": ""},
        {"language": "fr"},
        {"document": "123.456"},
        {"coupon": "' OR 1"},
    ):
        answer = await shop.ask("POST", "/owners/ana/checkout", {**good, **wrong})
        assert answer.status_code == 422, wrong
    for owner in ("a%00", "a b", "a" * 81, ".."):
        answer = await shop.ask("GET", f"/owners/{owner}")
        assert answer.status_code in (404, 422), owner
    huge = {**good, "name": "a" * 600_000}
    assert (await shop.ask("POST", "/owners/ana/checkout", huge)).status_code == 413


async def test_the_numbers_of_the_backoffice(shop):
    await shop.pay(await shop.subscribe("ana", "team"))
    await shop.pay(await shop.subscribe("bia", "solo", 6))
    await shop.subscribe("leo", "solo")
    seen = (await shop.admin("GET", "/overview")).json()
    assert seen == {
        "by_plan": {"team": 1, "solo": 1},
        "trials": 1,
        "late": 0,
        "monthly": 14900 + 29500 // 6,
        "received": 14900 + 29500,
        "ended": 0,
        "monthly_usd": 0,
        "received_usd": 0,
    }


async def test_monitoring(world):
    assert (await world.client.get("/health")).json()["status"] == "ok"
    assert (await world.client.get("/ready")).json()["status"] == "ok"
    answer = await world.client.get("/nothing")
    assert answer.json()["error"]["code"] == "NOT_FOUND"
    assert answer.headers["cache-control"] == "no-store"
    assert (await world.client.get("/openapi.json")).status_code == 404
