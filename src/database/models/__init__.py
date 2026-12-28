"""
Everything has the project where it is, as one can't see what is of another. An owner is
who pays, such as a company, with the id that the project gives it.
"""

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True), dict: JSONB, list: JSONB}

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Project(Base):
    __tablename__ = "projects"

    slug: Mapped[str] = mapped_column(String(40), unique=True)
    created_by: Mapped[str] = mapped_column(String(80))


class ProjectKey(Base):
    """Only the hash. Whoever reads this can't use it."""

    __tablename__ = "project_keys"

    project: Mapped[str] = mapped_column(String(40), index=True)
    key_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    created_by: Mapped[str] = mapped_column(String(80))
    revoked_at: Mapped[datetime | None]
    revoked_by: Mapped[str | None] = mapped_column(String(80))


class Offer(Base):
    """What a project sells, and how. One line for each change: the last is in use."""

    __tablename__ = "offers"
    __table_args__ = (Index("ix_offers_project", "project", "number", unique=True),)

    project: Mapped[str] = mapped_column(String(40))
    number: Mapped[int]
    """1, 2, 3... so that two changes at once can't both be the next"""
    values: Mapped[dict]
    changed_by: Mapped[str] = mapped_column(String(80))


class Owner(Base):
    __tablename__ = "owners"
    __table_args__ = (
        UniqueConstraint("project", "owner"),
        UniqueConstraint("project", "code"),
    )

    project: Mapped[str] = mapped_column(String(40))
    owner: Mapped[str] = mapped_column(String(80))
    code: Mapped[str] = mapped_column(String(16))
    """In the link that it gives to others"""
    invited_by: Mapped[UUID | None] = mapped_column(ForeignKey("owners.id"), index=True)
    customers: Mapped[dict] = mapped_column(default=dict)
    """Who it is in each gateway"""
    fingerprints: Mapped[list] = mapped_column(default=list)
    """Hashes of its document, person, email, browsers and cards, to recognize who
    already tried it"""
    looks: Mapped[list] = mapped_column(default=list, server_default="[]")
    """Hashes of its devices and where they are. They only warn, and stop nobody"""
    open_checkout: Mapped[str | None] = mapped_column(String(255))
    """`gateway:id` of the page where it can still pay. Only one at a time"""


class Subscription(Base):
    """As the gateway has it. What it says always replaces what is here."""

    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("gateway", "external_id"),
        # Nobody pays twice for the same thing
        Index(
            "ix_subscriptions_running",
            "owner_id",
            unique=True,
            postgresql_where="ended_at IS NULL",
        ),
    )

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"), index=True)
    gateway: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str] = mapped_column(String(255))
    plan: Mapped[str] = mapped_column(String(40))
    months: Mapped[int]
    """Between one payment and the next"""
    price: Mapped[int]
    """In cents. It stays the same when the one of the plan changes"""
    currency: Mapped[str] = mapped_column(
        String(3), default="BRL", server_default="BRL"
    )
    status: Mapped[str] = mapped_column(String(16))
    """trial, active, late or ended"""
    trial_ends_at: Mapped[datetime | None]
    period_ends_at: Mapped[datetime | None]
    ends_at_period: Mapped[bool] = mapped_column(default=False)
    """It was cancelled, and goes on until what was paid ends"""
    coupon_id: Mapped[UUID | None] = mapped_column(ForeignKey("coupons.id"))
    bonus: Mapped[bool] = mapped_column(default=False)
    """If it is the first one, which gives credits"""
    ended_at: Mapped[datetime | None]


class RefusedTrial(Base):
    """Someone who already had one. A line for each reason, to know if it happens."""

    __tablename__ = "refused_trials"
    __table_args__ = (UniqueConstraint("owner_id", "reason"),)

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"), index=True)
    reason: Mapped[str] = mapped_column(String(16))
    """person, document, email, browser or card"""
    plan: Mapped[str | None] = mapped_column(String(40))
    """Only of a card, which is known after the trial began"""
    refused_at: Mapped[datetime]


class Payment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("gateway", "external_id"),
        CheckConstraint("amount > 0", name="amount"),
    )

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"), index=True)
    gateway: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str] = mapped_column(String(255))
    charge_id: Mapped[str | None] = mapped_column(String(255), index=True)
    """What a refund talks about"""
    subscription_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("subscriptions.id"), index=True
    )
    """Empty when credits were bought"""
    plan: Mapped[str | None] = mapped_column(String(40))
    months: Mapped[int] = mapped_column(default=0)
    credits: Mapped[int] = mapped_column(default=0)
    amount: Mapped[int]
    """In cents"""
    currency: Mapped[str] = mapped_column(
        String(3), default="BRL", server_default="BRL"
    )
    paid_at: Mapped[datetime]
    refunded_at: Mapped[datetime | None]


class Coupon(Base):
    __tablename__ = "coupons"
    __table_args__ = (UniqueConstraint("project", "code"),)

    project: Mapped[str] = mapped_column(String(40))
    code: Mapped[str] = mapped_column(String(24))
    percent: Mapped[int]
    payments: Mapped[int | None]
    """How many payments it makes cheaper. Empty for all of them"""
    plans: Mapped[list] = mapped_column(default=list)
    """Empty for any plan"""
    months: Mapped[list] = mapped_column(default=list)
    """Empty for any interval"""
    most_uses: Mapped[int | None]
    is_first_only: Mapped[bool] = mapped_column(default=True)
    ends_at: Mapped[datetime | None]
    disabled_at: Mapped[datetime | None]
    created_by: Mapped[str] = mapped_column(String(80))


class CouponUse(Base):
    """Kept while someone is paying, so that the last one isn't used twice."""

    __tablename__ = "coupon_uses"
    __table_args__ = (UniqueConstraint("coupon_id", "owner_id"),)

    coupon_id: Mapped[UUID] = mapped_column(ForeignKey("coupons.id"), index=True)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"))
    kept_until: Mapped[datetime | None]
    """Empty once it was really used"""


class Gift(Base):
    """What was already sent to ARTA.Credits, to not send it at each look."""

    __tablename__ = "gifts"
    __table_args__ = (UniqueConstraint("owner_id", "reference"),)

    owner_id: Mapped[UUID] = mapped_column(ForeignKey("owners.id"), index=True)
    reference: Mapped[str] = mapped_column(String(80))
    amount: Mapped[int]
    revoked_at: Mapped[datetime | None]


class Event(Base):
    """What the gateway already said, as it repeats itself."""

    __tablename__ = "events"
    __table_args__ = (UniqueConstraint("gateway", "external_id"),)

    gateway: Mapped[str] = mapped_column(String(20))
    external_id: Mapped[str] = mapped_column(String(255))
    kind: Mapped[str] = mapped_column(String(80))


class Switch(Base):
    """What who takes care of the platform turned on or off. On until then."""

    __tablename__ = "switches"

    name: Mapped[str] = mapped_column(String(40), unique=True)
    is_on: Mapped[bool]
    changed_by: Mapped[str] = mapped_column(String(80))
