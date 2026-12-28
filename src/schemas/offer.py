"""What a project sells. All of it is changed in the backoffice, without a deploy."""

from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated, Literal

from pydantic import BeforeValidator, Field, field_serializer, model_validator

from src.schemas.fields import Input, text

Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$")]
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Cents = Annotated[int, Field(ge=100, le=10_000_000)]
"""Of the currency. Gateways refuse less than some cents"""
Credits = Annotated[int, Field(ge=0, le=1_000_000)]
Percent = Annotated[int, Field(ge=0, le=100)]
Times = Annotated[Decimal, Field(ge=0, le=1000, decimal_places=2)]
Months = Annotated[
    Literal[1, 6],
    # The keys of a JSON are always texts
    BeforeValidator(lambda value: {"1": 1, "6": 6}.get(value, value)),
]
Currency = Literal["BRL", "USD"]
Mode = Literal["on", "subscribers", "off"]
"""`subscribers`: who has a plan goes on, and nobody else can begin one"""


class Plan(Input):
    id: Slug
    name: text(40, 1)  # type: ignore[valid-type]
    prices: dict[Months, Cents] = {}
    """By how many months are paid at once. Empty in the free one"""
    prices_usd: dict[Months, Cents] = {}
    """The same, for who isn't in Brazil"""
    week: Times
    """How many times `week_credits` the owner has in a week"""
    session: Times
    """The same, for one person in 5 hours"""
    limits: Annotated[
        dict[Key, Annotated[int, Field(ge=0, le=1_000_000)]], Field(max_length=40)
    ] = {}
    """What only the project knows what is, and makes true"""
    referral_percent: Percent = 0
    """What who invited pays less while this plan is paid"""
    is_highlighted: bool = False

    @field_serializer("week", "session")
    def _as_number(self, value: Decimal) -> float:
        return float(value)


class Pack(Input):
    """Credits that are bought once"""

    id: Slug
    price: Cents
    price_usd: Cents | None = None
    credits: Annotated[int, Field(ge=1, le=1_000_000)]


class Offer(Input):
    mode: Mode = "off"
    gateway: Literal["stripe"] = "stripe"
    """For who begins from now on. Who has a plan stays where it is"""
    currency: Currency = "BRL"
    """Of `prices` and `price`"""
    plans: Annotated[list[Plan], Field(max_length=10)] = []
    packs: Annotated[list[Pack], Field(max_length=10)] = []
    week_credits: Credits = 0
    trial_days: Annotated[int, Field(ge=0, le=60)] = 7
    invited_trial_days: Annotated[int, Field(ge=0, le=60)] = 14
    bonus_days: Annotated[int, Field(ge=1, le=366)] = 30
    """How long the credits of the first plan last, and the ones of who was invited"""
    bought_days: Annotated[int, Field(ge=1, le=1830)] = 365
    referral_credits: Credits = 0
    """For each month that someone invited paid"""
    referral_wait_days: Annotated[int, Field(ge=0, le=60)] = 7
    """Before a payment counts, as it can be given back"""
    most_referral_percent: Percent = 30

    @model_validator(mode="after")
    def _makes_sense(self) -> "Offer":
        for many in (self.plans, self.packs):
            if len({one.id for one in many}) != len(many):
                raise ValueError("REPEATED_ID")
        if self.plans and [bool(plan.prices) for plan in self.plans].count(False) != 1:
            raise ValueError("ONE_FREE_PLAN")
        if any(set(one.prices_usd) - set(one.prices) for one in self.plans):
            raise ValueError("DOLLARS_WITHOUT_REAIS")
        if self.mode != "off" and not self.plans:
            raise ValueError("NO_PLANS")
        return self

    @property
    def has_dollars(self) -> bool:
        """Only when all of it has both prices, so that nobody sees two currencies"""
        return (
            bool(self.plans)
            and all(set(plan.prices) == set(plan.prices_usd) for plan in self.plans)
            and all(pack.price_usd for pack in self.packs)
        )

    def sold_in(self, currency: str) -> "Offer":
        """The same, with only the prices of this currency in `prices` and `price`."""
        in_dollars = currency == "USD" and self.has_dollars
        return self.model_copy(
            update={
                "currency": "USD" if in_dollars else "BRL",
                "plans": [
                    one.model_copy(
                        update={
                            "prices": one.prices_usd if in_dollars else one.prices,
                            "prices_usd": {},
                        }
                    )
                    for one in self.plans
                ],
                "packs": [
                    one.model_copy(
                        update={
                            "price": one.price_usd if in_dollars else one.price,
                            "price_usd": None,
                        }
                    )
                    for one in self.packs
                ],
            }
        )

    @property
    def free(self) -> Plan:
        return next(plan for plan in self.plans if not plan.prices)

    def plan(self, id: str) -> Plan | None:
        return next((plan for plan in self.plans if plan.id == id), None)

    def pack(self, id: str) -> Pack | None:
        return next((pack for pack in self.packs if pack.id == id), None)

    def credits_of(self, times: Decimal) -> int:
        whole = (times * self.week_credits).to_integral_value(ROUND_HALF_UP)
        return min(int(whole), 1_000_000)


class OfferIn(Offer):
    changed_by: text(80, 1)  # type: ignore[valid-type]
    number: int
    """The one that was being changed, so that nobody undoes what another one did"""


class OfferOut(Offer):
    number: int
    is_ready: dict[str, bool]
    """Which gateways have their keys here"""
