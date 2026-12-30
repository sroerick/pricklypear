"""pp_stripe_lib: Zero-dependency reusable Stripe Checkout, Portal & Webhook library.

Pure Python 3 stdlib (zero external pip dependencies). Designed to be imported by
`pp-billing` or any other capability-separated SaaS billing sidecar:
  - Constant-time Stripe webhook signature verification (`t=...,v1=...` HMAC-SHA256)
    with configurable replay-window tolerance.
  - Pure Stripe Price <-> Plan ID mapping & webhook event -> entitlement extraction
    (`checkout.session.completed`, `customer.subscription.*`, `invoice.payment_failed`).
  - Minimal stdlib HTTPS client for Stripe REST API (`/v1/checkout/sessions`,
    `/v1/billing_portal/sessions`, `/v1/subscriptions/{id}`).
"""

from __future__ import annotations

import base64
import dataclasses
import hashlib
import hmac
import http.client
import json
import ssl
import time
import urllib.parse
from typing import Any


@dataclasses.dataclass(frozen=True)
class PlanUpdate:
    """Normalized entitlement change derived from a verified Stripe webhook event."""

    event_id: str
    event_type: str
    user: str
    plan: str
    status: str
    customer_id: str = ""
    subscription_id: str = ""


class PlanPriceMap:
    """Bidirectional mapping between Pricklypear plan IDs and Stripe Price IDs."""

    def __init__(self, plan_to_price: dict[str, str] | None = None) -> None:
        self._plan_to_price: dict[str, str] = {}
        self._price_to_plan: dict[str, str] = {}
        for plan, price_id in (plan_to_price or {}).items():
            p = (plan or "").strip().lower()
            pid = (price_id or "").strip()
            if p and pid:
                self._plan_to_price[p] = pid
                self._price_to_plan[pid] = p

    @classmethod
    def from_env(cls, env: dict[str, str] | Any) -> "PlanPriceMap":
        mapping = {
            "seedling": (env.get("STRIPE_PRICE_SEEDLING") or "").strip(),
            "pro": (env.get("STRIPE_PRICE_PRO") or "").strip(),
            "pro_annual": (env.get("STRIPE_PRICE_PRO_ANNUAL") or "").strip(),
            "power": (env.get("STRIPE_PRICE_POWER") or "").strip(),
            "power_annual": (env.get("STRIPE_PRICE_POWER_ANNUAL") or "").strip(),
            "dedicated": (env.get("STRIPE_PRICE_DEDICATED") or "").strip(),
        }
        inst = cls(mapping)
        # Normalize annual price aliases back to base plan IDs on reverse lookup
        for alias, base in (("pro_annual", "pro"), ("power_annual", "power")):
            pid = mapping.get(alias)
            if pid:
                inst._price_to_plan[pid] = base
        return inst

    def price_for_plan(self, plan: str) -> str:
        return self._plan_to_price.get((plan or "").strip().lower(), "")

    def plan_for_price(self, price_id: str) -> str:
        return self._price_to_plan.get((price_id or "").strip(), "")

    def configured_plans(self) -> list[str]:
        return sorted(self._plan_to_price.keys())


def sign_stripe_payload(payload: bytes, secret: str, timestamp: int | None = None) -> str:
    """Create a valid `Stripe-Signature` header (`t=<ts>,v1=<hex>`)."""
    ts = int(time.time()) if timestamp is None else int(timestamp)
    signed = f"{ts}.".encode("utf-8") + payload
    sig = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def parse_stripe_signature(sig_header: str) -> tuple[int | None, list[str]]:
    ts: int | None = None
    v1_sigs: list[str] = []
    for part in (sig_header or "").split(","):
        part = part.strip()
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k == "t":
            try:
                ts = int(v)
            except ValueError:
                return None, []
        elif k == "v1" and v:
            v1_sigs.append(v)
    return ts, v1_sigs


def verify_stripe_signature(
    payload: bytes,
    sig_header: str,
    secret: str,
    tolerance_s: int = 300,
    now_s: int | None = None,
) -> bool:
    """Verify a Stripe webhook `Stripe-Signature` header in constant time."""
    if not secret or not sig_header:
        return False
    ts, v1_sigs = parse_stripe_signature(sig_header)
    if ts is None or not v1_sigs:
        return False
    now = int(time.time()) if now_s is None else int(now_s)
    if tolerance_s > 0 and abs(now - ts) > tolerance_s:
        return False
    signed = f"{ts}.".encode("utf-8") + payload
    expected = hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, cand) for cand in v1_sigs)


def _normalize_stripe_status(raw: str) -> str:
    s = (raw or "").strip().lower()
    if s in ("active", "trialing", "past_due", "canceled", "unpaid", "incomplete"):
        return s
    if s in ("incomplete_expired", "paused"):
        return "canceled"
    return "active"


def _extract_sub_price_id(obj: dict[str, Any]) -> str:
    items = (obj.get("items") or {}).get("data")
    if isinstance(items, list) and items:
        first = items[0] if isinstance(items[0], dict) else {}
        price = first.get("price")
        if isinstance(price, dict) and price.get("id"):
            return str(price["id"]).strip()
        plan = first.get("plan")
        if isinstance(plan, dict) and plan.get("id"):
            return str(plan["id"]).strip()
    return ""


def extract_plan_update_from_event(
    event: dict[str, Any],
    price_map: PlanPriceMap,
) -> PlanUpdate | None:
    """Purely extract a `PlanUpdate` from a parsed Stripe event dict, or None if irrelevant."""
    if not isinstance(event, dict):
        return None
    ev_id = str(event.get("id") or "").strip()
    ev_type = str(event.get("type") or "").strip()
    data = event.get("data")
    obj = data.get("object") if isinstance(data, dict) else None
    if not isinstance(obj, dict):
        return None
    meta = obj.get("metadata") if isinstance(obj.get("metadata"), dict) else {}

    if ev_type == "checkout.session.completed":
        user = str(meta.get("pp_user") or obj.get("client_reference_id") or "").strip()
        plan = str(meta.get("pp_plan") or "").strip().lower()
        if not plan:
            price_id = str(meta.get("pp_price_id") or "").strip()
            plan = price_map.plan_for_price(price_id)
        if not user or not plan:
            return None
        pay_status = str(obj.get("payment_status") or "").strip().lower()
        status = "active" if pay_status in ("paid", "no_payment_required", "") else "incomplete"
        return PlanUpdate(
            event_id=ev_id,
            event_type=ev_type,
            user=user,
            plan=plan,
            status=status,
            customer_id=str(obj.get("customer") or "").strip(),
            subscription_id=str(obj.get("subscription") or "").strip(),
        )

    if ev_type in (
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    ):
        user = str(meta.get("pp_user") or "").strip()
        price_id = _extract_sub_price_id(obj)
        plan = price_map.plan_for_price(price_id) or str(meta.get("pp_plan") or "").strip().lower()
        if not user or not plan:
            return None
        status = "canceled" if ev_type == "customer.subscription.deleted" else _normalize_stripe_status(str(obj.get("status") or "active"))
        return PlanUpdate(
            event_id=ev_id,
            event_type=ev_type,
            user=user,
            plan=plan,
            status=status,
            customer_id=str(obj.get("customer") or "").strip(),
            subscription_id=str(obj.get("id") or "").strip(),
        )

    if ev_type == "invoice.payment_failed":
        sub_details = obj.get("subscription_details") if isinstance(obj.get("subscription_details"), dict) else {}
        sub_meta = sub_details.get("metadata") if isinstance(sub_details.get("metadata"), dict) else {}
        user = str(sub_meta.get("pp_user") or meta.get("pp_user") or "").strip()
        plan = str(sub_meta.get("pp_plan") or meta.get("pp_plan") or "").strip().lower()
        if not user or not plan:
            return None
        return PlanUpdate(
            event_id=ev_id,
            event_type=ev_type,
            user=user,
            plan=plan,
            status="past_due",
            customer_id=str(obj.get("customer") or "").strip(),
            subscription_id=str(obj.get("subscription") or "").strip(),
        )

    return None


class StripeError(RuntimeError):
    def __init__(self, status: int, message: str, payload: dict[str, Any] | None = None) -> None:
        super().__init__(f"Stripe HTTP {status}: {message}")
        self.status = status
        self.payload = payload or {}


class StripeClient:
    """Minimal zero-dependency HTTPS Stripe API client."""

    def __init__(
        self,
        secret_key: str,
        api_base: str = "https://api.stripe.com",
        timeout_s: float = 20.0,
    ) -> None:
        self.secret_key = (secret_key or "").strip()
        self.api_base = api_base.rstrip("/")
        self.timeout_s = timeout_s

    def _request(self, method: str, path: str, form: dict[str, str] | None = None) -> dict[str, Any]:
        if not self.secret_key:
            raise StripeError(500, "stripe_secret_key_not_configured")
        parsed = urllib.parse.urlsplit(self.api_base + path)
        use_tls = parsed.scheme == "https"
        host = parsed.hostname or "api.stripe.com"
        port = parsed.port or (443 if use_tls else 80)
        req_path = parsed.path + (f"?{parsed.query}" if parsed.query else "")

        auth_b64 = base64.b64encode(f"{self.secret_key}:".encode("utf-8")).decode("ascii")
        headers = {
            "Authorization": f"Basic {auth_b64}",
            "Accept": "application/json",
            "User-Agent": "pricklypear-billing/0.1",
        }
        body = b""
        if form is not None:
            body = urllib.parse.urlencode(form).encode("utf-8")
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["Content-Length"] = str(len(body))

        conn: http.client.HTTPConnection
        if use_tls:
            conn = http.client.HTTPSConnection(host, port, timeout=self.timeout_s, context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(host, port, timeout=self.timeout_s)
        try:
            conn.request(method, req_path, body=body, headers=headers)
            resp = conn.getresponse()
            raw = resp.read()
        finally:
            conn.close()

        try:
            doc = json.loads(raw.decode("utf-8")) if raw else {}
        except Exception:
            doc = {"raw": raw[:300].decode("utf-8", "replace")}
        if resp.status < 200 or resp.status >= 300:
            err = doc.get("error") if isinstance(doc, dict) else None
            msg = str(err.get("message") if isinstance(err, dict) else doc)
            raise StripeError(resp.status, msg, doc if isinstance(doc, dict) else {})
        return doc if isinstance(doc, dict) else {}

    def create_checkout_session(
        self,
        *,
        user: str,
        plan: str,
        price_id: str,
        success_url: str,
        cancel_url: str,
        customer_id: str = "",
    ) -> dict[str, Any]:
        form: dict[str, str] = {
            "mode": "subscription",
            "line_items[0][price]": price_id,
            "line_items[0][quantity]": "1",
            "client_reference_id": user,
            "success_url": success_url,
            "cancel_url": cancel_url,
            "metadata[pp_user]": user,
            "metadata[pp_plan]": plan,
            "metadata[pp_price_id]": price_id,
            "subscription_data[metadata][pp_user]": user,
            "subscription_data[metadata][pp_plan]": plan,
        }
        if customer_id:
            form["customer"] = customer_id
        return self._request("POST", "/v1/checkout/sessions", form=form)

    def create_portal_session(self, *, customer_id: str, return_url: str) -> dict[str, Any]:
        return self._request(
            "POST",
            "/v1/billing_portal/sessions",
            form={"customer": customer_id, "return_url": return_url},
        )
