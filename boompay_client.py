"""Small, fail-closed BoomPay API adapter.

This module deliberately does not place orders by itself. The caller must make
an explicit fulfillment-mode decision before calling create_order().
"""
from __future__ import annotations

import os
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, Optional

import requests


DEFAULT_BASE_URL = "https://api.boompay.shop"
DEFAULT_TIMEOUT = (4, 12)


class BoomPayError(Exception):
    """Sanitized provider error; never contains credentials or response bodies."""


class BoomPayNotConfigured(BoomPayError):
    pass


class BoomPayClient:
    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        timeout: tuple = DEFAULT_TIMEOUT,
        session: Optional[requests.Session] = None,
        auth_scheme: Optional[str] = None,
    ):
        self.api_key = (api_key if api_key is not None else os.getenv("BOOMPAY_API_KEY", "")).strip()
        self.base_url = (base_url or os.getenv("BOOMPAY_API_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        self.session = session or requests.Session()
        self.auth_scheme = (auth_scheme or os.getenv("BOOMPAY_AUTH_SCHEME", "Bearer")).strip()
        if self.auth_scheme not in ("Bearer", "X-API-Key"):
            raise ValueError("BOOMPAY_AUTH_SCHEME must be Bearer or X-API-Key.")

    @property
    def configured(self) -> bool:
        return bool(self.api_key)

    def _request(self, method: str, path: str, *, json_body: Optional[dict] = None,
                 idempotency_key: Optional[str] = None) -> Any:
        if not self.configured:
            raise BoomPayNotConfigured("BoomPay API credentials are not configured.")
        auth_header = "X-API-Key" if self.auth_scheme == "X-API-Key" else "Authorization"
        auth_value = self.api_key if self.auth_scheme == "X-API-Key" else f"Bearer {self.api_key}"
        headers = {auth_header: auth_value, "Accept": "application/json"}
        if json_body is not None:
            headers["Content-Type"] = "application/json"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            response = self.session.request(
                method, f"{self.base_url}{path}", headers=headers,
                json=json_body, timeout=self.timeout, allow_redirects=False,
            )
        except requests.RequestException:
            raise BoomPayError("BoomPay is temporarily unreachable.") from None
        if 300 <= response.status_code < 400:
            raise BoomPayError("BoomPay returned an unexpected redirect.")
        if response.status_code == 401:
            raise BoomPayError("BoomPay rejected the configured credentials.")
        if response.status_code == 402:
            raise BoomPayError("BoomPay reseller wallet has insufficient funds.")
        if response.status_code == 404:
            raise BoomPayError("BoomPay resource was not found.")
        if response.status_code == 409:
            raise BoomPayError("BoomPay reported a conflict for this request.")
        if response.status_code >= 500:
            raise BoomPayError("BoomPay is temporarily unavailable.")
        if not response.ok:
            raise BoomPayError(f"BoomPay request failed (HTTP {response.status_code}).")
        if not response.content:
            return {}
        try:
            return response.json()
        except ValueError:
            raise BoomPayError("BoomPay returned an invalid response.") from None

    def get_products(self) -> Any:
        return self._request("GET", "/v1/products")

    def get_balance(self) -> Any:
        return self._request("GET", "/v1/balance")

    def get_orders(self) -> Any:
        return self._request("GET", "/v1/orders")

    def get_order(self, code: str) -> Any:
        if not code or len(str(code)) > 160:
            raise ValueError("A valid BoomPay order code is required.")
        return self._request("GET", f"/v1/orders/{requests.utils.quote(str(code), safe='')}")

    def create_order(self, payload: dict, idempotency_key: str) -> Any:
        if not isinstance(payload, dict) or not payload:
            raise ValueError("A non-empty order payload is required.")
        if not idempotency_key or len(idempotency_key) > 200:
            raise ValueError("A stable idempotency key is required.")
        return self._request("POST", "/v1/orders", json_body=payload,
                             idempotency_key=idempotency_key)


def as_decimal(value: Any) -> Decimal:
    try:
        result = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("Invalid monetary value.") from None
    if not result.is_finite():
        raise ValueError("Invalid monetary value.")
    return result


def calculate_customer_price(
    provider_usd: Any,
    usd_egp_rate: Any,
    margin_percent: Any,
    *,
    rounding_quantum: Optional[str] = "0.01",
) -> Decimal:
    """Calculate the customer price in EGP, rounded half-up to the nearest piastre by default."""
    cost = as_decimal(provider_usd)
    rate = as_decimal(usd_egp_rate)
    margin = as_decimal(margin_percent)
    if cost < 0 or rate <= 0 or margin < 0 or margin > 100:
        raise ValueError("Invalid price inputs.")
    exact = cost * rate * (Decimal("1") + margin / Decimal("100"))
    if rounding_quantum is None:
        return exact
    quantum = as_decimal(rounding_quantum)
    if quantum <= 0:
        raise ValueError("Rounding quantum must be positive.")
    steps = (exact / quantum).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return steps * quantum


def extract_product_list(payload: Any) -> list:
    """Accept documented list responses and common data envelopes; reject unknown shapes."""
    if isinstance(payload, list):
        products = payload
    elif isinstance(payload, dict):
        products = payload.get("products")
        if products is None and isinstance(payload.get("data"), dict):
            products = payload["data"].get("products")
        if products is None and isinstance(payload.get("data"), list):
            products = payload["data"]
    else:
        products = None
    if not isinstance(products, list) or any(not isinstance(p, dict) for p in products):
        raise BoomPayError("BoomPay product catalog has an unexpected format.")
    return products


def normalize_product(product: Dict[str, Any]) -> Dict[str, Any]:
    """Normalize documented provider fields without inventing availability or prices."""
    product_id = product.get("id")
    if product_id is None or str(product_id).strip() == "":
        raise BoomPayError("A BoomPay product is missing its provider ID.")
    try:
        price = as_decimal(product.get("price"))
    except ValueError:
        raise BoomPayError("A BoomPay product has an invalid price.") from None
    if price < 0:
        raise BoomPayError("A BoomPay product has an invalid price.")
    return {
        "provider": "boompay",
        "provider_id": str(product_id),
        "name": str(product.get("name") or product.get("title") or "")[:160],
        "price_usd": str(price),
        "currency": str(product.get("currency") or "USD"),
        "available": product.get("available") is True,
        "stock": product.get("stock"),
        "fulfillment": product.get("fulfillment"),
        "delivery_type": product.get("delivery_type"),
        "required_fields": product.get("required_fields") or [],
    }



def fetch_usd_egp_rate(*, session: Optional[requests.Session] = None,
                       max_age_days: int = 3, today: Optional[date] = None) -> tuple:
    """Fetch Frankfurter's USD/EGP reference rate and reject stale observations."""
    if not isinstance(max_age_days, int) or max_age_days < 0:
        raise ValueError("max_age_days must be a non-negative integer.")
    http = session or requests
    try:
        response = http.get(
            "https://api.frankfurter.dev/v2/rate/usd/egp",
            timeout=DEFAULT_TIMEOUT,
        )
        if not response.ok:
            raise BoomPayError("The exchange-rate service is temporarily unavailable.")
        payload = response.json()
        rate = as_decimal(payload.get("rate"))
        observed = date.fromisoformat(str(payload.get("date")))
    except BoomPayError:
        raise
    except (requests.RequestException, ValueError, TypeError, AttributeError):
        raise BoomPayError("A valid USD/EGP reference rate could not be retrieved.") from None
    current = today or date.today()
    age = (current - observed).days
    if rate <= 0 or age < 0 or age > max_age_days:
        raise BoomPayError("The USD/EGP reference rate is stale or invalid.")
    return rate, observed.isoformat()


def margin_for_channel(channel: str) -> Decimal:
    if channel == "telegram":
        return Decimal("5")
    if channel == "api":
        return Decimal("3")
    raise ValueError("Unknown Hoot Pay sales channel.")
