"""
Stripe: Checkout for paying, its portal for cards and receipts, and its webhooks for
everything that happens. No card ever comes here.
"""

import json
from collections.abc import Mapping
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

import stripe
from loguru import logger

from src.config.env import Config
from src.exceptions.errors import ApiError, Unavailable
from src.gateways.base import (
    Article,
    Buyer,
    News,
    PaymentNow,
    Receipt,
    SubscriptionNow,
    Whose,
    WrongSignature,
)

STATUS = {
    "incomplete": "begins",
    "trialing": "trial",
    "active": "active",
    "past_due": "late",
    # `paused`, `unpaid`, `canceled` and `incomplete_expired`
}
EVENTS = (
    "checkout.session.completed",
    "checkout.session.async_payment_succeeded",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "invoice.created",
    "invoice.paid",
    "invoice.payment_failed",
    "charge.refunded",
    "charge.dispute.created",
)
"""The ones to choose when the webhook is made"""
BRAND = "ARTA"
"""The shortened descriptor of the account in Stripe, which many projects share"""


class Stripe:
    name = "stripe"

    def __init__(self) -> None:
        self._client: stripe.StripeClient | None = None

    @property
    def is_ready(self) -> bool:
        return bool(Config.STRIPE_SECRET_KEY and Config.STRIPE_WEBHOOK_SECRET)

    @property
    def _api(self) -> Any:
        if not Config.STRIPE_SECRET_KEY:
            raise Unavailable(code="GATEWAY_UNAVAILABLE")
        if not self._client:
            self._client = stripe.StripeClient(
                Config.STRIPE_SECRET_KEY,
                base_addresses={"api": Config.STRIPE_API_URL},
                http_client=stripe.HTTPXClient(timeout=20),
                max_network_retries=2,
            )
        return self._client.v1

    async def _ask(self, request: Any) -> dict[str, Any]:
        try:
            return (await request).to_dict()
        except stripe.StripeError as error:
            # Without the message, which can have what people wrote
            logger.error(f"Stripe refused: {type(error).__name__} {error.code}")
            raise Unavailable(code="GATEWAY_UNAVAILABLE") from None

    async def new_customer(self, whose: Whose, buyer: Buyer) -> str:
        made = await self._ask(
            self._api.customers.create_async(
                {
                    "email": buyer.email,
                    "name": buyer.name,
                    "preferred_locales": [buyer.language],
                    "metadata": _written(whose),
                },
                {"idempotency_key": f"customer:{whose.project}:{whose.owner}"},
            )
        )
        return made["id"]

    async def buyer(self, customer: str) -> Buyer:
        found = await self._ask(self._api.customers.retrieve_async(customer))
        languages = found.get("preferred_locales") or ["pt-BR"]
        return Buyer(found["email"], found.get("name") or "", languages[0])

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
        asked: dict[str, Any] = {
            "customer": customer,
            "locale": language,
            "success_url": done_url,
            "cancel_url": back_url,
            "metadata": _written(whose),
            "expires_at": int(datetime.now(UTC).timestamp()) + 31 * 60,
        }
        if article.months:
            price = await self._price(whose.project, article)
            of_subscription: dict[str, Any] = {"metadata": _written(whose)}
            if trial_days:
                of_subscription["trial_period_days"] = trial_days
            asked |= {
                "mode": "subscription",
                "line_items": [{"price": price, "quantity": 1}],
                "subscription_data": of_subscription,
                # Also in a trial, as it goes on by itself
                "payment_method_collection": "always",
            }
        else:
            one = {
                "currency": article.currency.lower(),
                "unit_amount": article.price,
                "product_data": {"name": article.name},
            }
            asked |= {
                "mode": "payment",
                "line_items": [{"price_data": one, "quantity": 1}],
                "payment_intent_data": {
                    "metadata": _written(whose),
                    "statement_descriptor_suffix": _on_the_card(whose.project),
                },
            }
        if percent_off:
            asked["discounts"] = [{"coupon": await self._off(percent_off)}]
        made = await self._ask(self._api.checkout.sessions.create_async(asked))
        return made["id"], made["url"]

    async def close_checkout(self, id: str) -> bool:
        try:
            await self._api.checkout.sessions.expire_async(id)
        except stripe.InvalidRequestError:
            # It was already paid, or ended by itself
            made = await self._ask(self._api.checkout.sessions.retrieve_async(id))
            return made["status"] != "complete"
        except stripe.StripeError:
            raise Unavailable(code="GATEWAY_UNAVAILABLE") from None
        return True

    async def portal(self, customer: str, back_url: str) -> str:
        asked = {"customer": customer, "return_url": back_url}
        made = await self._ask(self._api.billing_portal.sessions.create_async(asked))
        return made["url"]

    async def change(
        self, whose: Whose, id: str, article: Article, *, is_trial: bool, is_more: bool
    ) -> None:
        price = await self._price(whose.project, article)
        found = await self._ask(self._api.subscriptions.retrieve_async(id))
        item = found["items"]["data"][0]["id"]
        asked: dict[str, Any] = {"items": [{"id": item, "price": price}]}
        if is_trial:
            asked["proration_behavior"] = "none"
        elif is_more:
            # The difference is paid now, and nothing changes if it isn't
            asked["proration_behavior"] = "always_invoice"
            asked["payment_behavior"] = "pending_if_incomplete"
        else:
            asked["proration_behavior"] = "create_prorations"
        try:
            changed = (await self._api.subscriptions.update_async(id, asked)).to_dict()
        except stripe.CardError:
            raise _refused() from None
        except stripe.StripeError as error:
            logger.error(f"Stripe refused: {type(error).__name__} {error.code}")
            raise Unavailable(code="GATEWAY_UNAVAILABLE") from None
        if changed.get("pending_update"):
            # The bank said no, or wants the person to confirm it. It stays as it was
            raise _refused()

    async def end_at_period(self, id: str, ends: bool) -> None:
        asked: dict[str, Any] = {"cancel_at_period_end": ends}
        if not ends:
            found = await self._ask(self._api.subscriptions.retrieve_async(id))
            if found.get("cancel_at") and not found.get("cancel_at_period_end"):
                asked = {"cancel_at": ""}
        await self._ask(self._api.subscriptions.update_async(id, asked))

    async def end_now(self, id: str) -> None:
        await self._ask(self._api.subscriptions.cancel_async(id))

    async def pay_now(self, id: str, percent_off: int) -> None:
        asked: dict[str, Any] = {"trial_end": "now"}
        if percent_off:
            asked["discounts"] = [{"coupon": await self._off(percent_off)}]
        await self._ask(self._api.subscriptions.update_async(id, asked))

    async def discount(self, draft: str, percent_off: int) -> None:
        off = [{"coupon": await self._off(percent_off)}] if percent_off else ""
        await self._ask(self._api.invoices.update_async(draft, {"discounts": off}))

    async def subscription(self, id: str) -> SubscriptionNow:
        found = await self._ask(
            self._api.subscriptions.retrieve_async(
                id, {"expand": ["default_payment_method"]}
            )
        )
        item = found["items"]["data"][0]
        price = item["price"]
        method = found.get("default_payment_method")
        card = (method.get("card") or {}) if isinstance(method, dict) else {}
        return SubscriptionNow(
            external_id=found["id"],
            plan=price["metadata"]["plan"],
            months=int(price["metadata"]["months"]),
            price=price["unit_amount"],
            status=STATUS.get(found["status"], "ended"),
            began_at=_moment(found["created"]),
            trial_ends_at=_maybe(found.get("trial_end")),
            period_ends_at=_maybe(item.get("current_period_end")),
            ends_at_period=bool(
                found.get("cancel_at_period_end") or found.get("cancel_at")
            ),
            card=card.get("fingerprint"),
            whose=_read(found["metadata"]),
            currency=_currency(price),
            customer=found.get("customer"),
            card_ends=card.get("last4"),
        )

    async def payment(self, id: str) -> PaymentNow | None:
        found = await self._ask(
            self._api.invoices.retrieve_async(id, {"expand": ["payments"]})
        )
        whose, subscription = _of_invoice(found)
        if found["status"] != "paid" or found["amount_paid"] <= 0 or not whose:
            return None
        payments = (found.get("payments") or {}).get("data") or []
        paid = next((one for one in payments if one["status"] == "paid"), None)
        times = found.get("status_transitions") or {}
        return PaymentNow(
            external_id=found["id"],
            charge_id=paid["payment"].get("payment_intent") if paid else None,
            subscription_id=subscription,
            amount=found["amount_paid"],
            paid_at=_moment(times.get("paid_at") or found["created"]),
            whose=whose,
            currency=_currency(found),
            is_whole=any(
                not (
                    (line.get("parent") or {}).get("subscription_item_details") or {}
                ).get("proration")
                for line in found["lines"]["data"]
            ),
        )

    async def bought(self, checkout: str) -> PaymentNow | None:
        found = await self._ask(self._api.checkout.sessions.retrieve_async(checkout))
        if found["mode"] != "payment" or found["payment_status"] != "paid":
            return None
        return PaymentNow(
            external_id=found["id"],
            charge_id=found.get("payment_intent"),
            subscription_id=None,
            amount=found["amount_total"],
            paid_at=datetime.now(UTC),
            whose=_read(found["metadata"]),
            currency=_currency(found),
        )

    async def receipt(self, paid: PaymentNow) -> Receipt:
        found: dict[str, Any] = {}
        sold: dict[str, Any] = {}
        with suppress(Unavailable):
            if paid.subscription_id:
                sold = await self._ask(
                    self._api.invoices.retrieve_async(paid.external_id)
                )
                off = sold.get("total_discount_amounts") or []
                found = {
                    "name": sold.get("customer_name"),
                    "email": sold.get("customer_email"),
                    "phone": sold.get("customer_phone"),
                    "invoice": sold.get("number"),
                    "discount": sum(one["amount"] for one in off),
                }
            else:
                sold = await self._ask(
                    self._api.checkout.sessions.retrieve_async(paid.external_id)
                )
                who = sold.get("customer_details") or {}
                found = {key: who.get(key) for key in ("name", "email", "phone")}
                off = sold.get("total_details") or {}
                found["discount"] = off.get("amount_discount") or 0
        charge: dict[str, Any] = {}
        with suppress(Unavailable):
            if paid.charge_id:
                asked = {"expand": ["latest_charge.balance_transaction"]}
                intent = await self._ask(
                    self._api.payment_intents.retrieve_async(paid.charge_id, asked)
                )
                charge = intent.get("latest_charge") or {}
        return _receipt(found, charge, paid.charge_id, sold.get("livemode") is False)

    async def draft(self, id: str) -> str | None:
        found = await self._ask(self._api.invoices.retrieve_async(id))
        return _of_invoice(found)[1] if found["status"] == "draft" else None

    def read(self, body: bytes, headers: Mapping[str, str]) -> News | None:
        try:
            text = body.decode()
            stripe.WebhookSignature.verify_header(
                text,
                headers.get("stripe-signature", ""),
                Config.STRIPE_WEBHOOK_SECRET,
                stripe.Webhook.DEFAULT_TOLERANCE,
            )
            event = json.loads(text)
        except (stripe.SignatureVerificationError, ValueError):
            raise WrongSignature() from None
        kind, one = event["type"], event["data"]["object"]
        if kind not in EVENTS:
            return None
        about, external_id = "", one["id"]
        whose = _read(one.get("metadata") or {})
        match kind.split("."):
            case ["customer", "subscription", _]:
                about = "subscription"
            case ["checkout", "session", _]:
                about = "checkout"
                if one["mode"] == "subscription":
                    about, external_id = "subscription", one["subscription"]
            case ["invoice", what]:
                about = {"created": "draft", "paid": "invoice"}.get(what, "")
                whose, subscription = _of_invoice(one)
                if not about:
                    about, external_id = "subscription", subscription
            case ["charge", *_]:
                about, external_id = "refund", one.get("payment_intent")
                if kind == "charge.refunded" and not one["refunded"]:
                    return None  # Only a part of it
        if not external_id or (about != "refund" and not whose):
            return None  # Something else that is sold with the same account
        return News(event["id"], kind, about, external_id, whose)

    async def _price(self, project: str, article: Article) -> str:
        """The one of this amount, which is made the first time"""
        key = f"{project}-{article.id}-{article.months}-{article.price}"
        if article.currency != "BRL":
            key += f"-{article.currency.lower()}"
        asked = {"lookup_keys": [key], "active": True, "limit": 1}
        found = await self._ask(self._api.prices.list_async(asked))
        if found["data"]:
            return found["data"][0]["id"]
        product = f"{project}-{article.id}"
        try:
            await self._api.products.create_async(
                {
                    "id": product,
                    "name": article.name,
                    # A subscription only takes the whole text, and from its product
                    "statement_descriptor": f"{BRAND} {_on_the_card(project)}",
                },
                {"idempotency_key": f"product:{product}"},
            )
        except stripe.InvalidRequestError as error:
            if error.code != "resource_already_exists":
                raise Unavailable(code="GATEWAY_UNAVAILABLE") from None
        except stripe.StripeError:
            raise Unavailable(code="GATEWAY_UNAVAILABLE") from None
        made = await self._ask(
            self._api.prices.create_async(
                {
                    "product": product,
                    "currency": article.currency.lower(),
                    "unit_amount": article.price,
                    "recurring": {
                        "interval": "month",
                        "interval_count": article.months,
                    },
                    "lookup_key": key,
                    "metadata": {"plan": article.id, "months": str(article.months)},
                },
                {"idempotency_key": f"price:{key}"},
            )
        )
        return made["id"]

    async def _off(self, percent: int) -> str:
        """
        Of one payment. How many payments a coupon is for is counted here, and not by
        Stripe, so that it can be compared with the discount of who invited others.
        """
        id = f"arta-off-{percent}"
        try:
            await self._api.coupons.create_async(
                {
                    "id": id,
                    "percent_off": percent,
                    "duration": "once",
                    "name": f"{percent}%",
                }
            )
        except stripe.InvalidRequestError as error:
            if error.code != "resource_already_exists":
                raise Unavailable(code="GATEWAY_UNAVAILABLE") from None
        except stripe.StripeError:
            raise Unavailable(code="GATEWAY_UNAVAILABLE") from None
        return id


def _receipt(
    found: dict[str, Any], charge: dict[str, Any], id: str | None, is_test: bool
) -> Receipt:
    who = charge.get("billing_details") or {}
    where = who.get("address") or {}
    how = charge.get("payment_method_details") or {}
    card = how.get("card") or {}
    parts = [card.get("brand"), card.get("last4"), card.get("funding")]
    cost = charge.get("balance_transaction") or {}
    place = [where.get(key) for key in ("city", "state", "country")]
    if not any(place):
        place = [card.get("country")]
    base = f"https://dashboard.stripe.com/{'test/' if is_test else ''}payments"
    return Receipt(
        name=found.get("name") or who.get("name"),
        email=found.get("email") or who.get("email"),
        phone=found.get("phone") or who.get("phone"),
        place=", ".join(filter(None, place)) or None,
        method=" ".join(filter(None, parts)) or how.get("type"),
        discount=found.get("discount") or 0,
        fee=cost.get("fee"),
        net=cost.get("net"),
        fee_currency=(cost.get("currency") or "").upper(),
        invoice=found.get("invoice"),
        statement=charge.get("calculated_statement_descriptor"),
        risk=(charge.get("outcome") or {}).get("risk_level"),
        link=f"{base}/{id}" if id else None,
        is_test=is_test,
    )


def _refused() -> ApiError:
    return ApiError("The payment was refused.", code="PAYMENT_REFUSED", status=402)


def _on_the_card(project: str) -> str:
    """
    What people read in the statement of the card, so that they know what they paid.
    Stripe writes "ARTA* " before it, and all of it has 22 letters at most.
    """
    return project.replace("-", " ").upper()[: 22 - len(f"{BRAND}* ")].strip()


def _currency(one: dict[str, Any]) -> str:
    """The one of the price. Stripe can have shown another one to who paid"""
    return (one.get("currency") or "brl").upper()


def _moment(seconds: int) -> datetime:
    return datetime.fromtimestamp(seconds, UTC)


def _maybe(seconds: int | None) -> datetime | None:
    return _moment(seconds) if seconds else None


def _written(whose: Whose) -> dict[str, str]:
    return {**whose.more, "project": whose.project, "owner": whose.owner}


def _read(metadata: Mapping[str, str]) -> Whose | None:
    more = dict(metadata)
    project, owner = more.pop("project", ""), more.pop("owner", "")
    return Whose(project, owner, more) if project and owner else None


def _of_invoice(invoice: dict[str, Any]) -> tuple[Whose | None, str | None]:
    parent = (invoice.get("parent") or {}).get("subscription_details") or {}
    return _read(parent.get("metadata") or {}), parent.get("subscription")
