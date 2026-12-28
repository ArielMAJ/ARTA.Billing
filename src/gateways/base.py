"""
Who receives the money, behind one interface. The rest of the system doesn't know which
one it is, and each subscription remembers the one where it began, so that another one
can be used for the new ones at any time.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol


class WrongSignature(Exception):
    """This didn't come from the gateway"""


@dataclass(frozen=True)
class Whose:
    """Goes to the gateway and comes back in everything that it says"""

    project: str
    owner: str
    more: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class News:
    """Something happened. What it says can be old, so only the ids are used"""

    id: str
    kind: str
    about: str
    """subscription, invoice, draft, checkout or refund"""
    external_id: str
    whose: Whose | None


@dataclass(frozen=True)
class SubscriptionNow:
    external_id: str
    plan: str
    months: int
    price: int
    status: str
    """begins, trial, active, late or ended"""
    began_at: datetime
    trial_ends_at: datetime | None
    period_ends_at: datetime | None
    ends_at_period: bool
    card: str | None
    """The same for the same card, in any account"""
    whose: Whose
    currency: str = "BRL"
    customer: str | None = None
    card_ends: str | None = None
    """Its last four digits, to say which one it is"""


@dataclass(frozen=True)
class PaymentNow:
    external_id: str
    charge_id: str | None
    subscription_id: str | None
    amount: int
    paid_at: datetime
    whose: Whose
    currency: str = "BRL"
    is_whole: bool = True
    """False for only the difference between two plans"""


@dataclass(frozen=True)
class Receipt:
    """What only the gateway knows of a payment. It is told once, and never kept here"""

    name: str | None = None
    email: str | None = None
    phone: str | None = None
    place: str | None = None
    method: str | None = None
    """Such as visa 4242, credit"""
    discount: int = 0
    fee: int | None = None
    net: int | None = None
    fee_currency: str = ""
    invoice: str | None = None
    statement: str | None = None
    risk: str | None = None
    link: str | None = None
    """Where who takes care of it sees all of it"""
    is_test: bool = False


@dataclass(frozen=True)
class Buyer:
    email: str
    name: str
    language: str


@dataclass(frozen=True)
class Article:
    """A plan for some months, or a pack of credits when `months` is zero"""

    id: str
    name: str
    price: int
    currency: str
    months: int = 0


class Gateway(Protocol):
    name: str

    @property
    def is_ready(self) -> bool: ...

    async def new_customer(self, whose: Whose, buyer: Buyer) -> str: ...

    async def buyer(self, customer: str) -> Buyer: ...

    async def checkout(
        self,
        whose: Whose,
        customer: str,
        article: Article,
        *,
        language: str,
        done_url: str,
        back_url: str,
        trial_days: int = 0,
        percent_off: int = 0,
    ) -> tuple[str, str]:
        """Its id, and where to send the person"""
        ...

    async def close_checkout(self, id: str) -> bool:
        """False when it was already paid"""
        ...

    async def portal(self, customer: str, back_url: str) -> str:
        """Where people change the card and see the receipts"""
        ...

    async def change(
        self, whose: Whose, id: str, article: Article, *, is_trial: bool, is_more: bool
    ) -> None: ...

    async def end_at_period(self, id: str, ends: bool) -> None: ...

    async def end_now(self, id: str) -> None: ...

    async def pay_now(self, id: str, percent_off: int) -> None:
        """Ends the trial"""
        ...

    async def discount(self, draft: str, percent_off: int) -> None:
        """In a payment that wasn't charged yet"""
        ...

    async def receipt(self, paid: PaymentNow) -> Receipt:
        """As much as can be known now. It never fails"""
        ...

    async def subscription(self, id: str) -> SubscriptionNow: ...

    async def payment(self, id: str) -> PaymentNow | None: ...

    async def bought(self, checkout: str) -> PaymentNow | None: ...

    async def draft(self, id: str) -> str | None:
        """The subscription that it is of, while it can still change"""
        ...

    def read(self, body: bytes, headers: Mapping[str, str]) -> News | None: ...
