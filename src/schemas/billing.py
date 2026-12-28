from datetime import datetime
from typing import Annotated, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BeforeValidator, Field

from src.schemas.fields import Input, Output, clean_text, text
from src.schemas.offer import Mode, Months, Pack, Plan, Slug

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_:@-][A-Za-z0-9_.:@-]{0,79}$")]
"""Of an owner or a person: an id that doesn't change, and never a name or an email"""
Status = Literal["free", "trial", "active", "late"]


def _address(value: str) -> str:
    parts = urlsplit(value)
    is_local = parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1")
    if not (parts.scheme == "https" or is_local) or not parts.hostname or "@" in value:
        raise ValueError("WRONG_ADDRESS")
    return value


Address = Annotated[
    str,
    BeforeValidator(clean_text),
    Field(max_length=500),
    AfterValidator(_address),
]
Code = Annotated[
    str,
    BeforeValidator(lambda value: value.strip().upper() if value else value),
    Field(pattern=r"^[A-Z0-9-]{3,24}$"),
]


class Who(Input):
    """To recognize someone who already tried it. Only hashes of them are kept"""

    person: Name | None = None
    document: Annotated[str, Field(pattern=r"^[A-Z0-9]{5,20}$")] | None = None


class RegisterIn(Who):
    code: Code | None = None
    """Of who invited it. A wrong one is ignored"""


class CheckoutIn(Who):
    plan: Slug
    months: Months
    coupon: Code | None = None
    app: text(60, 1) | None = None  # type: ignore[valid-type]
    plan_url: Address | None = None
    """The name of the app and where its plan is cancelled, for the email of a trial"""
    email: text(255, 3)  # type: ignore[valid-type]
    name: text(255, 1)  # type: ignore[valid-type]
    language: Literal["pt-BR", "en", "es"] = "pt-BR"
    done_url: Address
    back_url: Address


class PackIn(Input):
    pack: Slug
    email: text(255, 3)  # type: ignore[valid-type]
    name: text(255, 1)  # type: ignore[valid-type]
    language: Literal["pt-BR", "en", "es"] = "pt-BR"
    done_url: Address
    back_url: Address


class PortalIn(Input):
    back_url: Address


class ChangeIn(Input):
    plan: Slug
    months: Months


class CouponCheckIn(Input):
    coupon: Code
    plan: Slug
    months: Months


class GoTo(Output):
    url: str


class PlansOut(Output):
    mode: Mode
    currency: str
    plans: list[Plan]
    packs: list[Pack]
    most_referral_percent: int
    bought_days: int
    """How long the credits of a pack last"""


class Discount(Output):
    percent: int
    source: Literal["coupon", "referrals"]


class Invited(Output):
    """Without saying who it is"""

    since: datetime
    plan: str
    percent: int
    """Zero until its payment counts"""


class BillingOut(Output):
    """What an owner has now"""

    mode: Mode
    plan: Plan
    status: Status
    months: Months | None = None
    price: int | None = None
    trial_ends_at: datetime | None = None
    period_ends_at: datetime | None = None
    ends_at_period: bool = False
    next_plan: str | None = None
    trial_days: int
    """That it would have now. Zero for who already tried it"""
    discount: Discount | None = None
    """In the next payment"""
    code: str
    invited: list[Invited] = []


class PaymentOut(Output):
    plan: str | None
    months: int
    credits: int
    amount: int
    paid_at: datetime
    refunded_at: datetime | None


class ByIn(Input):
    by: text(80, 1)  # type: ignore[valid-type]


class AlertsOut(Output):
    payments: bool | None
    """An email at each new payment. None when there is no way to send it"""


class AlertsIn(ByIn):
    """What is missing stays as it is"""

    payments: bool | None = None


class CouponIn(Input):
    code: Code
    percent: Annotated[int, Field(ge=1, le=100)]
    payments: Annotated[int, Field(ge=1, le=60)] | None = 1
    plans: Annotated[list[Slug], Field(max_length=10)] = []
    months: Annotated[list[Months], Field(max_length=2)] = []
    most_uses: Annotated[int, Field(ge=1, le=100_000)] | None = None
    is_first_only: bool = True
    ends_at: AwareDatetime | None = None
    created_by: text(80, 1)  # type: ignore[valid-type]


class CouponOut(Output):
    id: UUID
    code: str
    percent: int
    payments: int | None
    plans: list[str]
    months: list[int]
    most_uses: int | None
    is_first_only: bool
    ends_at: datetime | None
    disabled_at: datetime | None
    created_by: str
    created_at: datetime
    used: int = 0


class SubscriberOut(Output):
    owner: str
    plan: str
    months: int
    price: int
    status: str
    ends_at_period: bool
    created_at: datetime
    period_ends_at: datetime | None
    ended_at: datetime | None


class OverviewOut(Output):
    by_plan: dict[str, int]
    trials: int
    late: int
    monthly: int
    """In cents, what the running plans give in a month, without discounts"""
    received: int
    """In cents, in the last 30 days, without what was given back"""
    ended: int
    """In the last 30 days"""


class ProjectIn(Input):
    id: Annotated[str, Field(pattern=r"^[a-z0-9-]{1,40}$")]
    by: text(80, 1)  # type: ignore[valid-type]


class KeyOut(Output):
    id: UUID
    created_by: str
    created_at: datetime


class NewKeyOut(KeyOut):
    key: str


class ProjectOut(Output):
    id: str
    in_settings: bool
    keys: list[KeyOut]
    owners: int
