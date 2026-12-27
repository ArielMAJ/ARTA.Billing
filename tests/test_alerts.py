"""The email to who takes care of the platform at each new payment."""

import pytest

from src.config.env import Config
from tests.conftest import BUYER

CHARGE = {
    "billing_details": {
        "name": "Ana  Card\nHolder",
        "address": {"city": "Salvador", "state": "BA", "country": "BR"},
    },
    "payment_method_details": {
        "type": "card",
        "card": {"brand": "visa", "last4": "4242", "funding": "credit"},
    },
    "balance_transaction": {"fee": 633, "net": 14267, "currency": "brl"},
    "calculated_statement_descriptor": "ARTA GESTAO",
    "outcome": {"risk_level": "normal"},
}


def rows(email) -> dict[str, str]:
    return {name: value for part in email["parts"] for name, value in part["rows"]}


async def buy(shop) -> dict:
    page = await shop.ask("POST", "/owners/ana/credits", {**BUYER, "pack": "small"})
    one = shop.stripe.buy(page.json()["url"].rsplit("/", 1)[1])
    one["customer_details"] = {"name": "Guincho Ana", "email": "ana@example.com"}
    one["livemode"] = True
    await shop.hear("checkout.session.completed", one)
    return one


async def test_a_payment_is_told_once_with_all_of_it(shop):
    shop.stripe.charge = CHARGE
    one = await shop.subscribe("ana")
    assert not shop.emails.sent, "Nothing is paid in a trial"
    one["status"] = "active"
    draft = shop.stripe.invoice(one, "draft")
    draft |= {
        "customer_name": "Guincho Ana",
        "customer_email": "ana@example.com",
        "number": "A-1",
        "livemode": False,
        "total_discount_amounts": [{"amount": 500}],
    }
    await shop.hear("invoice.paid", shop.stripe.pay(draft))
    await shop.again()
    [email] = shop.emails.sent
    assert email["subject"] == (
        "[Test] New payment: R$ 149.00 from Guincho Ana (gestao)"
    )
    said = rows(email)
    assert said["Item"] == "Equipe (monthly)"
    assert said["Type"] == "First payment of the plan"
    assert (said["Discount"], said["Stripe fee"]) == ("R$ 5.00", "R$ 6.33")
    assert (said["Net amount"], said["Total paid to date"]) == (
        "R$ 142.67",
        "R$ 149.00",
    )
    assert (said["Email"], said["Company ID"]) == ("ana@example.com", "ana")
    assert said["Location"] == "Salvador, BA, BR"
    assert said["Payment method"] == "visa 4242 credit"
    assert (said["Card statement"], said["Invoice"]) == ("ARTA GESTAO", "A-1")
    assert said["Environment"] == "Test"
    assert email["link"].startswith("https://dashboard.stripe.com/test/payments/pi_")

    await shop.pay(one)
    assert rows(shop.emails.sent[-1])["Type"] == "Renewal"
    assert rows(shop.emails.sent[-1])["Total paid to date"] == "R$ 298.00"


async def test_credits_are_told_too(shop, monkeypatch):
    monkeypatch.setattr(Config, "OWNER_LANGUAGE", "pt-BR")
    await shop.subscribe("ana")
    await buy(shop)
    [email] = shop.emails.sent
    assert email["subject"] == "Novo pagamento: R$ 20,00 de Guincho Ana (gestao)"
    assert rows(email)["Item"] == "2.000 créditos"
    assert rows(email)["Ambiente"] == "Real"
    assert "/test/" not in email["link"]


async def test_the_backoffice_turns_them_off_and_on(shop):
    await shop.subscribe("ana")
    for method in ("GET", "PUT"):
        body = {"payments": False, "by": "ari"}
        assert (await shop.ask(method, "/alerts", body)).status_code == 401
    assert (await shop.admin("GET", "/alerts", project="")).json() == {"payments": True}
    off = await shop.admin("PUT", "/alerts", {"payments": False, "by": "ari"}, "")
    assert off.json() == {"payments": False}
    await buy(shop)
    assert not shop.emails.sent
    on = await shop.admin("PUT", "/alerts", {"payments": True, "by": "ari"}, "")
    assert on.json() == {"payments": True}
    await buy(shop)
    assert len(shop.emails.sent) == 1


async def test_nothing_is_sent_without_where_to_send(shop, monkeypatch):
    monkeypatch.setattr(Config, "NOTIFICATIONS_API_KEY", "")
    assert (await shop.admin("GET", "/alerts", project="")).json() == {"payments": None}
    await shop.subscribe("ana")
    await buy(shop)
    assert not shop.emails.sent


@pytest.mark.parametrize("problem", ["refused", "down", "no details"])
async def test_a_problem_with_the_email_is_not_one_of_the_payment(shop, problem):
    await shop.subscribe("ana")
    if problem == "refused":
        shop.emails.status = 503
    elif problem == "down":
        shop.emails.is_down = True
    else:
        shop.stripe.refuse["GET /payment_intents"] = (500, {"type": "api_error"})
    await buy(shop)
    assert shop.credits.left("ana") == {"bought": 2000}
    if problem == "no details":
        assert rows(shop.emails.sent[0])["Name"] == "Guincho Ana"
