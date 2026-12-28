"""Stripe and ARTA.Credits, as much of them as is used here."""

import hmac
import json
import re
import time
from collections import Counter
from datetime import datetime
from hashlib import sha256
from itertools import count
from urllib.parse import parse_qsl

import httpx

DAY = 86400
SECRET = "whsec_test"


def unpack(form: str) -> dict:
    """`items[0][price]=x` as Stripe reads it"""
    whole: dict = {}
    for name, value in parse_qsl(form, keep_blank_values=True):
        keys = re.findall(r"[^\[\]]+", name)
        place = whole
        for key in keys[:-1]:
            place = place.setdefault(key, {})
        place[keys[-1]] = value

    def lists(one):
        if not isinstance(one, dict):
            return one
        if one and all(key.isdigit() for key in one):
            return [lists(one[key]) for key in sorted(one, key=int)]
        return {key: lists(value) for key, value in one.items()}

    return lists(whole)


class FakeStripe:
    def __init__(self) -> None:
        self.ids = count(1)
        self.now = int(time.time())
        self.of: dict[str, dict] = {}
        self.asked: list[tuple[str, str, dict]] = []
        self.refuse: dict[str, tuple[int, dict]] = {}
        """By the method and the beginning of the path"""
        self.bank_says_no = False
        self.charge: dict = {}
        """What it says of every charge"""

    def new(self, kind: str, **fields) -> dict:
        id = fields.pop("id", None) or f"{kind}_{next(self.ids)}"
        self.of[id] = {"id": id, "created": self.now, **fields}
        return self.of[id]

    def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/v1")
        body = unpack(request.content.decode() or request.url.query.decode())
        self.asked.append((request.method, path, body))
        for begin, (status, error) in self.refuse.items():
            if f"{request.method} {path}".startswith(begin):
                return httpx.Response(status, json={"error": error})
        found = self._answer(request.method, path, body)
        if found is None:
            error = {"code": "resource_missing", "type": "invalid_request_error"}
            return httpx.Response(404, json={"error": error})
        return httpx.Response(200, json=found)

    def _answer(self, method: str, path: str, body: dict) -> dict | None:
        match [method, *path.strip("/").split("/")]:
            case ["POST", "customers"]:
                return self.new("cus", **body)
            case ["POST", "coupons"]:
                return self.new("off", **body)
            case ["POST", "products"]:
                return self.new("prod", **body)
            case ["GET", "prices"]:
                [key] = body["lookup_keys"]
                data = [one for one in self.of.values() if one.get("lookup_key") == key]
                return {"object": "list", "data": data, "has_more": False}
            case ["POST", "prices"]:
                body["unit_amount"] = int(body["unit_amount"])
                return self.new("price", **body)
            case ["POST", "checkout", "sessions"]:
                made = self.new("cs", payment_status="unpaid", status="open", **body)
                made["url"] = f"https://pay.example/{made['id']}"
                return made
            case ["POST", "checkout", "sessions", id, "expire"]:
                if self.of[id]["status"] != "open":
                    return None
                self.of[id]["status"] = "expired"
                return self.of[id]
            case ["POST", "billing_portal", "sessions"]:
                return {"id": "bps", "url": f"https://portal/{body['customer']}"}
            case ["GET", "payment_intents", id]:
                return {"id": id, "latest_charge": self.charge}
            case ["GET", "checkout", "sessions", id] | ["GET", _, id]:
                return self.of.get(id)
            case ["DELETE", "subscriptions", id]:
                self.of[id]["status"] = "canceled"
                return self.of[id]
            case ["POST", "invoices", id]:
                self.of[id]["off"] = self._off(body)
                return self.of[id]
            case ["POST", "subscriptions", id]:
                return self._change(self.of[id], body)
        raise AssertionError(f"{method} {path}")

    def _off(self, body: dict) -> int:
        coupons = body.get("discounts") or []
        return sum(int(self.of[one["coupon"]]["percent_off"]) for one in coupons)

    def _change(self, one: dict, body: dict) -> dict:
        if "cancel_at_period_end" in body:
            one["cancel_at_period_end"] = body["cancel_at_period_end"] == "true"
        if body.get("cancel_at") == "":
            one["cancel_at"] = None
        if "items" in body and self.bank_says_no:
            return {**one, "pending_update": {"expires_at": self.now + DAY}}
        if "items" in body:
            one["items"]["data"][0]["price"] = self.of[body["items"][0]["price"]]
        if body.get("trial_end") == "now":
            one |= {"trial_end": self.now, "status": "active"}
            one["next_off"] = self._off(body)
        return one

    # What people do in its pages, and what time does

    def subscribe(self, checkout: str, card: str = "card-1") -> dict:
        page = self.of[checkout]
        data = page["subscription_data"]
        days = int(data.get("trial_period_days", 0))
        price = self.of[page["line_items"][0]["price"]]
        months = int(price["recurring"]["interval_count"])
        ends = self.now + (days or 30 * months) * DAY
        one = self.new(
            "sub",
            status="trialing" if days else "active",
            trial_end=ends if days else None,
            cancel_at_period_end=False,
            cancel_at=None,
            metadata=data["metadata"],
            customer=page["customer"],
            default_payment_method={
                "id": "pm",
                "card": {"fingerprint": card, "last4": "4242"},
            },
            items={"data": [{"id": "si", "price": price, "current_period_end": ends}]},
        )
        page |= {"status": "complete", "subscription": one["id"]}
        if not days:
            self.invoice(one, "paid", off=self._off(page))
        return one

    def invoice(
        self, one: dict, status: str, off: int = 0, proration=False, amount=None
    ) -> dict:
        price = one["items"]["data"][0]["price"]["unit_amount"]
        made = self.new(
            "in",
            status=status,
            off=off,
            full=amount or price,
            currency=one["items"]["data"][0]["price"]["currency"],
            amount_paid=0,
            parent={
                "subscription_details": {
                    "subscription": one["id"],
                    "metadata": one["metadata"],
                }
            },
            lines={
                "data": [
                    {"parent": {"subscription_item_details": {"proration": proration}}}
                ]
            },
        )
        if status == "paid":
            self.pay(made)
        return made

    def pay(self, invoice: dict) -> dict:
        charge = f"pi_{invoice['id']}"
        invoice |= {
            "status": "paid",
            "amount_paid": invoice["full"] * (100 - invoice["off"]) // 100,
            "status_transitions": {"paid_at": self.now},
            "payments": {
                "data": [{"status": "paid", "payment": {"payment_intent": charge}}]
            },
        }
        return invoice

    def buy(self, checkout: str) -> dict:
        page = self.of[checkout]
        amount = int(page["line_items"][0]["price_data"]["unit_amount"])
        page |= {
            "payment_status": "paid",
            "amount_total": amount,
            "currency": page["line_items"][0]["price_data"]["currency"],
            "payment_intent": f"pi_{checkout}",
        }
        return page

    def event(self, kind: str, one: dict) -> tuple[bytes, dict]:
        id = f"evt_{next(self.ids)}"
        body = json.dumps({"id": id, "type": kind, "data": {"object": one}}).encode()
        return body, {"stripe-signature": sign(body)}


def sign(body: bytes, secret: str = SECRET, at: int | None = None) -> str:
    at = at or int(time.time())
    signed = hmac.new(secret.encode(), f"{at}.".encode() + body, sha256).hexdigest()
    return f"t={at},v1={signed}"


class FakeNotifications:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.to_people: list[dict] = []
        self.status = 200
        self.is_down = False

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self.is_down:
            raise httpx.ConnectError("down")
        assert request.url.host == "notifications"
        assert request.headers["api-key"] == "notifications-key"
        kept = {"/reports": self.sent, "/emails": self.to_people}
        kept[request.url.path].append(json.loads(request.content))
        return httpx.Response(self.status, json={"status": "sent"})


class FakeCredits:
    def __init__(self) -> None:
        self.rules: dict[str, dict] = {}
        self.grants: dict[str, dict[str, dict]] = {}
        self.calls: Counter = Counter()
        self.is_down = False

    def answer(self, request: httpx.Request) -> httpx.Response:
        if self.is_down:
            return httpx.Response(500)
        assert request.headers["api-key"] == "credits-key"
        project = request.headers["x-project"]
        body = json.loads(request.content or b"{}")
        self.calls[request.method] += 1
        _, _, owner, *rest = request.url.path.split("/")
        owner = f"{project}/{owner}"
        base = {"allowance": None, "daily_limit": None, "unlimited": False}
        match rest:
            case []:
                own = self.rules.get(owner, base)
                return httpx.Response(200, json={"own_rules": own})
            case ["rules"]:
                body.pop("changed_by")
                if body["session_allowance"] is None:
                    del body["session_allowance"]
                self.rules[owner] = body
            case ["grants"]:
                grants = self.grants.setdefault(owner, {})
                grants.setdefault(body["reference"], {**body, "revoked": False})
            case ["grants", reference, "revoke"]:
                self.grants[owner][reference]["revoked"] = True
        return httpx.Response(204)

    def left(self, owner: str, project: str = "gestao") -> dict[str, int]:
        """By the first word of the reference"""
        found: Counter = Counter()
        for reference, one in self.grants.get(f"{project}/{owner}", {}).items():
            assert datetime.fromisoformat(one["expires_at"]).tzinfo
            if not one["revoked"]:
                found[reference.split(":")[0]] += one["amount"]
        return dict(found)

    def week(self, owner: str, project: str = "gestao") -> tuple:
        own = self.rules.get(f"{project}/{owner}", {})
        return own.get("allowance"), own.get("session_allowance")
