"""The email to who began a trial."""

import pytest

APP = {"app": "ARTA Gestão", "plan_url": "https://gestao.example.com/plan"}


async def test_what_was_agreed_is_told_once(shop):
    one = await shop.subscribe("ana", "solo", language="es", **APP)
    await shop.again()
    await shop.hear("customer.subscription.updated", one)
    [email] = shop.emails.to_people
    assert not shop.emails.sent
    assert email["template"] == "trial-started"
    assert email["app"] == {"name": "ARTA Gestão", "url": "https://gestao.example.com"}
    assert (email["to"], email["language"]) == ("ana@example.com", "es")
    assert email["link"] == APP["plan_url"]
    trial = email["trial"]
    ends_on = trial.pop("ends_on")
    assert ends_on
    assert trial == {
        "plan": "Essencial",
        "account": "Guincho Ana",
        "first_amount": 5900,
        "amount": 5900,
        "currency": "BRL",
        "months": 1,
        "card": "4242",
    }


async def test_the_day_is_the_one_of_brazil(shop):
    from datetime import UTC, datetime

    page = await shop.page("ana", **APP)
    one = shop.stripe.subscribe(page)
    # At 1:00 in UTC it is still the day before
    one["trial_end"] = int(datetime(2027, 1, 5, 1, tzinfo=UTC).timestamp())
    await shop.hear("customer.subscription.created", one)
    assert shop.emails.to_people[0]["trial"]["ends_on"] == "2027-01-04"


async def test_the_first_payment_has_its_discount(shop):
    coupon = {"code": "TEN", "percent": 10, "created_by": "ari"}
    made = await shop.admin("POST", "/coupons", coupon)
    assert made.is_success, made.text
    await shop.subscribe("ana", coupon="TEN", **APP)
    trial = shop.emails.to_people[0]["trial"]
    assert (trial["first_amount"], trial["amount"]) == (13410, 14900)


async def test_only_for_a_trial_and_with_where_to_cancel(shop):
    await shop.subscribe("ana")
    await shop.offer(trial_days=0)
    await shop.subscribe("bia", **APP)
    assert not shop.emails.to_people


@pytest.mark.parametrize("problem", ["refused", "down", "nobody"])
async def test_a_problem_with_the_email_is_not_one_of_the_trial(shop, problem):
    if problem == "refused":
        shop.emails.status = 502
    elif problem == "down":
        shop.emails.is_down = True
    else:
        shop.stripe.refuse["GET /customers"] = (500, {"type": "api_error"})
    await shop.subscribe("ana", **APP)
    assert (await shop.has("ana"))["status"] == "trial"
    assert shop.credits.week("ana") == (6000, 1500)
