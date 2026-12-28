"""Tests need Postgres and its `billing_test` database: `make test-database check`."""

import os
from hashlib import sha256
from uuid import uuid4


def _hash(key: str) -> str:
    return sha256(key.encode()).hexdigest()


os.environ |= {
    "ENVIRONMENT": "TEST",
    "POSTGRES_DATABASE": os.getenv("POSTGRES_TEST_DATABASE", "billing_test"),
    "DATABASE_ENABLE_CONNECTION_POOLING": "true",
    "DATABASE_URL": "",
    "REDIS_URL": "",
    "ADMIN_KEYS_SHA256": _hash("admin"),
    "PROJECTS": f"gestao:{_hash('gestao')},other:{_hash('other')}",
    "ARTA_CREDITS_URL": "http://credits",
    "ARTA_CREDITS_ADMIN_KEY": "credits-key",
    "STRIPE_SECRET_KEY": "sk_test_x",
    "STRIPE_WEBHOOK_SECRET": "whsec_test",
    "STRIPE_API_URL": "https://stripe.test",
    "HASH_KEY": "h" * 40,
    "NOTIFICATIONS_URL": "http://notifications",
    "NOTIFICATIONS_API_KEY": "notifications-key",
    "LIMITS_MULTIPLIER": "1000",
}

import httpx
import pytest
from sqlalchemy import text

from src.app import get_app
from src.database.engine import engine
from src.gateways import GATEWAYS
from src.services import credits
from src.services import mail as emails
from src.utils import rate_limits
from tests.fakes import DAY, FakeCredits, FakeNotifications, FakeStripe

URLS = {"done_url": "https://app/ok", "back_url": "https://app/plans"}
BUYER = {"email": "ana@example.com", "name": "Guincho Ana", **URLS}


def plan(id, name, week, session, percent, prices=None, **limits):
    return {
        "id": id,
        "name": name,
        "week": week,
        "session": session,
        "referral_percent": percent,
        "prices": prices or {},
        "limits": limits,
    }


OFFER = {
    "mode": "on",
    "week_credits": 1500,
    "referral_credits": 750,
    "packs": [{"id": "small", "price": 2000, "credits": 2000}],
    "plans": [
        plan("free", "Grátis", 0.15, 0.15, 0, people=1),
        plan("solo", "Essencial", 1, 0.5, 3, {1: 5900, 6: 29500}, people=1),
        plan("team", "Equipe", 4, 1, 5, {1: 14900, 6: 74500}, people=3),
        plan("company", "Empresa", 10, 1.5, 10, {1: 34900, 6: 174500}, people=10),
    ],
}


class World:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self.client = client
        self.stripe = FakeStripe()
        self.credits = FakeCredits()
        self.emails = FakeNotifications()
        self.last_event: tuple[bytes, dict] = (b"", {})

    async def ask(self, method, path, body=None, *, key="gestao", project=""):
        headers = {"API-KEY": key, **({"X-PROJECT": project} if project else {})}
        return await self.client.request(method, path, json=body, headers=headers)

    async def admin(self, method, path, body=None, project="gestao"):
        return await self.ask(method, path, body, key="admin", project=project)

    async def offer(self, project="gestao", **changes):
        now = (await self.admin("GET", "/offer", project=project)).json()
        body = {**OFFER, **changes, "number": now["number"], "changed_by": "ari"}
        response = await self.admin("PUT", "/offer", body, project)
        assert response.status_code == 200, response.text
        return response.json()

    async def has(self, owner):
        response = await self.ask("GET", f"/owners/{owner}")
        assert response.status_code == 200, response.text
        return response.json()

    async def hear(self, kind, one, expected=200):
        self.last_event = self.stripe.event(kind, one)
        return await self.again(expected)

    async def again(self, expected=200):
        body, headers = self.last_event
        response = await self.client.post(
            "/webhooks/stripe", content=body, headers=headers
        )
        assert response.status_code == expected, response.text
        return response

    async def checkout(self, owner, plan="team", months=1, **more):
        mail = {"email": f"{owner}@example.com"}
        body = {**BUYER, **mail, "plan": plan, "months": months, **more}
        return await self.ask("POST", f"/owners/{owner}/checkout", body)

    async def page(self, owner, *args, **more) -> str:
        response = await self.checkout(owner, *args, **more)
        assert response.status_code == 200, response.text
        return response.json()["url"].rsplit("/", 1)[1]

    async def subscribe(self, owner, *args, card=None, **more) -> dict:
        page = await self.page(owner, *args, **more)
        one = self.stripe.subscribe(page, card or f"card-{owner}")
        await self.hear("customer.subscription.created", one)
        return one

    async def pay(self, one, **more) -> dict:
        """A month begins: the payment is made, gets its discount and is paid"""
        one["status"] = "active"
        draft = self.stripe.invoice(one, "draft", **more)
        await self.hear("invoice.created", draft)
        await self.hear("invoice.paid", self.stripe.pay(draft))
        return draft

    async def later(self, days, owners=()):
        """Everything here happened some days before"""
        async with engine.begin() as db:
            for statement in (
                "UPDATE payments SET paid_at = paid_at - make_interval(days => :d)",
                "UPDATE subscriptions SET created_at ="
                " created_at - make_interval(days => :d)",
            ):
                await db.execute(text(statement), {"d": days})


@pytest.fixture(scope="session")
def app():
    return get_app()


@pytest.fixture(autouse=True)
async def clean_database():
    async with engine.begin() as db:
        await db.execute(
            text(
                "TRUNCATE owners, offers, coupons, events, projects, project_keys,"
                " switches CASCADE"
            )
        )
    yield


@pytest.fixture(autouse=True, scope="session")
async def close():
    yield
    await engine.dispose()


@pytest.fixture
async def world(app, monkeypatch):
    transport = httpx.ASGITransport(app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        world = World(client)
        gateway = GATEWAYS["stripe"]
        monkeypatch.setattr(gateway, "_client", None)
        _ = gateway._api
        fake = httpx.AsyncClient(transport=httpx.MockTransport(world.stripe.answer))
        monkeypatch.setattr(gateway._client._requestor._client, "_client_async", fake)
        others = httpx.AsyncClient(transport=httpx.MockTransport(world.credits.answer))
        monkeypatch.setattr(credits, "_client", others)
        mail = httpx.AsyncClient(transport=httpx.MockTransport(world.emails.answer))
        monkeypatch.setattr(emails, "_client", mail)
        rate_limits._memory.clear()
        yield world


@pytest.fixture
async def shop(world):
    await world.offer()
    return world


__all__ = ["DAY", "uuid4"]
