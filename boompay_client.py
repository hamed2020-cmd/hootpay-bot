"""Small, fail-closed BoomPay API adapter.

This module deliberately does not place orders by itself. The caller must make
an explicit fulfillment-mode decision before calling create_order().
"""
from __future__ import annotations

import os
import hashlib
from datetime import date
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, Iterable, Optional

import requests


DEFAULT_BASE_URL = "https://api.boompay.shop"
DEFAULT_TIMEOUT = (4, 12)


def provider_idempotency_key(order_id: Any) -> str:
    """Return a deterministic provider key for one Hoot Pay order ID."""
    if order_id is None:
        raise ValueError("A Hoot Pay order ID is required.")
    value = str(order_id).strip()
    if not value or len(value) > 128:
        raise ValueError("A valid Hoot Pay order ID is required.")
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:48]
    return "hootpay-" + digest


class BoomPayError(Exception):
    """Sanitized provider error; never contains credentials or response bodies."""


class BoomPayNotConfigured(BoomPayError):
    pass


class BoomPayUncertainResult(BoomPayError):
    """A create-order request may have reached the provider; retry only with its same key."""
    pass


class BoomPayConflict(BoomPayError):
    """A documented provider conflict; code is safe to display/log."""

    def __init__(self, code: str = "CONFLICT"):
        self.code = code if code in {
            "PRODUCT_UNAVAILABLE", "OUT_OF_STOCK", "ORDER_ALREADY_PENDING",
            "IDEMPOTENCY_CONFLICT", "IDEMPOTENCY_IN_PROGRESS",
        } else "CONFLICT"
        super().__init__(f"BoomPay order conflict ({self.code}).")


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
        headers = {auth_header: auth_value, "Accept": "application/json", "Accept-Language": "ar-EG,ar;q=0.9,en;q=0.8"}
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
            if method.upper() == "POST" and path == "/v1/orders":
                raise BoomPayUncertainResult("BoomPay order submission outcome is unknown; reuse the same Idempotency-Key.") from None
            raise BoomPayError("BoomPay is temporarily unreachable.") from None
        if 300 <= response.status_code < 400:
            raise BoomPayError("BoomPay returned an unexpected redirect.")
        if response.status_code == 401:
            raise BoomPayError("BoomPay rejected the configured credentials.")
        if response.status_code == 403:
            # Extract a short diagnostic from JSON, plain text, or HTML gateway
            # responses. Never expose credentials or arbitrary response headers.
            import re
            import html
            diagnostic_parts = []
            try:
                payload = response.json()
            except (ValueError, TypeError):
                payload = None

            if isinstance(payload, dict):
                def collect_error_fields(value, depth=0):
                    if depth > 3 or not isinstance(value, dict):
                        return
                    for key in ("code", "error_code", "type", "message", "detail",
                                "error_description", "reason", "title", "error"):
                        item = value.get(key)
                        if isinstance(item, str) and item.strip():
                            diagnostic_parts.append(item.strip())
                        elif isinstance(item, dict):
                            collect_error_fields(item, depth + 1)
                collect_error_fields(payload)
                for nested_key in ("data", "errors", "meta"):
                    nested = payload.get(nested_key)
                    if isinstance(nested, dict):
                        collect_error_fields(nested, 1)
                    elif isinstance(nested, list):
                        for item in nested[:3]:
                            collect_error_fields(item, 1)
            elif isinstance(response.text, str):
                raw = response.text[:1200]
                # Strip markup commonly returned by reverse proxies/WAF pages.
                raw = re.sub(r"(?is)<(script|style).*?</\1>", " ", raw)
                raw = re.sub(r"(?s)<[^>]+>", " ", raw)
                raw = html.unescape(raw)
                raw = re.sub(r"\s+", " ", raw).strip()
                if raw:
                    diagnostic_parts.append(raw[:240])

            safe_parts = []
            for item in diagnostic_parts:
                value = str(item)[:300]
                value = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1[redacted]", value)
                value = re.sub(r"(?i)(api[-_ ]?key\s*[:=]?\s*)[^\s,;]+", r"\1[redacted]", value)
                value = re.sub(r"(?i)bp_[A-Za-z0-9_-]+", "[redacted]", value)
                value = re.sub(r"(?i)(token|secret|password)(\s*[:=]\s*)[^\s,;]+", r"\1\2[redacted]", value)
                value = re.sub(r"[^\w\s.,:;()/_-]", "", value, flags=re.UNICODE)
                value = value.strip()
                if value and value not in safe_parts:
                    safe_parts.append(value)
            content_type = response.headers.get("Content-Type", "").split(";")[0][:48]
            request_id = (response.headers.get("X-Request-ID")
                          or response.headers.get("X-Correlation-ID")
                          or response.headers.get("CF-Ray") or "")
            request_id = re.sub(r"[^A-Za-z0-9_.-]", "", request_id)[:64]
            metadata = []
            if content_type:
                metadata.append("type=" + content_type)
            if request_id:
                metadata.append("request_id=" + request_id)
            details = "; ".join(safe_parts[:2])
            if metadata:
                details = (details + " | " if details else "") + ", ".join(metadata)
            suffix = ": " + details if details else ""
            raise BoomPayError("BoomPay denied this API request (HTTP 403)" + suffix + ".")
        if response.status_code == 402:
            raise BoomPayError("BoomPay reseller wallet has insufficient funds.")
        if response.status_code == 404:
            raise BoomPayError("BoomPay resource was not found.")
        if response.status_code == 409:
            error_code = "CONFLICT"
            try:
                error_payload = response.json()
                candidate = error_payload.get("code") or error_payload.get("error")
                if isinstance(candidate, dict):
                    candidate = candidate.get("code")
                if isinstance(candidate, str):
                    error_code = candidate.upper()
            except (ValueError, AttributeError):
                pass
            raise BoomPayConflict(error_code)
        if response.status_code == 400:
            error_code = "BAD_REQUEST"
            try:
                error_payload = response.json()
                candidate = error_payload.get("code") or error_payload.get("error")
                if isinstance(candidate, str) and candidate.upper() in {
                    "IDEMPOTENCY_KEY_REQUIRED", "INVALID_IDEMPOTENCY_KEY",
                }:
                    error_code = candidate.upper()
            except (ValueError, AttributeError):
                pass
            raise BoomPayError(f"BoomPay rejected the request ({error_code}).")
        if response.status_code >= 500:
            if method.upper() == "POST" and path == "/v1/orders":
                raise BoomPayUncertainResult("BoomPay order submission outcome is unknown; reuse the same Idempotency-Key.")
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

    def get_orders(self, limit: Optional[int] = None) -> Any:
        if limit is None:
            return self._request("GET", "/v1/orders")
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError("BoomPay orders limit must be an integer from 1 to 100.")
        return self._request("GET", f"/v1/orders?limit={limit}")

    def get_order(self, code: str) -> Any:
        if not code or len(str(code)) > 160:
            raise ValueError("A valid BoomPay order code is required.")
        return self._request("GET", f"/v1/orders/{requests.utils.quote(str(code), safe='')}")

    def create_order(self, payload: dict, idempotency_key: str) -> Any:
        if not isinstance(payload, dict) or not payload:
            raise ValueError("A non-empty order payload is required.")
        product_id = payload.get("product_id")
        if product_id is None or str(product_id).strip() == "":
            raise ValueError("A BoomPay product_id is required.")
        quantity = payload.get("quantity")
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            raise ValueError("BoomPay quantity must be a positive integer.")
        if "input" in payload and not isinstance(payload["input"], str):
            raise ValueError("BoomPay input must be a string.")
        if "customer_data" in payload and not isinstance(payload["customer_data"], dict):
            raise ValueError("BoomPay customer_data must be an object.")
        if "input" in payload and "customer_data" in payload:
            raise ValueError("Use input or customer_data, not both.")
        if not isinstance(idempotency_key, str):
            raise ValueError("A stable idempotency key between 8 and 128 characters is required.")
        idempotency_key = idempotency_key.strip()
        if not 8 <= len(idempotency_key) <= 128:
            raise ValueError("A stable idempotency key between 8 and 128 characters is required.")
        return self._request("POST", "/v1/orders", json_body=payload,
                             idempotency_key=idempotency_key)


def extract_order(payload: Any) -> Dict[str, Any]:
    """Extract one documented BoomPay order from common response envelopes."""
    candidate = payload
    if isinstance(candidate, dict) and isinstance(candidate.get("order"), dict):
        candidate = candidate["order"]
    elif isinstance(candidate, dict) and isinstance(candidate.get("data"), dict):
        nested = candidate["data"]
        candidate = nested.get("order", nested)
    if not isinstance(candidate, dict):
        raise BoomPayError("BoomPay order response has an unexpected format.")
    code = candidate.get("code")
    status = candidate.get("status")
    if code is None or not str(code).strip() or not isinstance(status, str) or not status.strip():
        raise BoomPayError("BoomPay order response is missing its code or status.")
    normalized = dict(candidate)
    normalized["code"] = str(code)
    normalized["status"] = status.strip().upper()
    delivery = normalized.get("delivery")
    if delivery is not None and not isinstance(delivery, (str, dict, list)):
        raise BoomPayError("BoomPay order delivery has an unexpected format.")
    return normalized


BOOMPAY_PENDING_STATUSES = frozenset({
    "QUEUED", "PAID_PENDING_DELIVERY", "MANUAL_PENDING",
    "AWAITING_ACTIVATION_INFO",
})
BOOMPAY_TERMINAL_SUCCESS_STATUSES = frozenset({"COMPLETED"})
BOOMPAY_TERMINAL_FAILURE_STATUSES = frozenset({
    "FAILED", "CANCELLED",
})


def classify_order_status(status: Any) -> str:
    """Return pending/completed/failed/unknown without guessing unknown provider states."""
    if not isinstance(status, str):
        return "unknown"
    value = status.strip().upper()
    if value in BOOMPAY_PENDING_STATUSES:
        return "pending"
    if value in BOOMPAY_TERMINAL_SUCCESS_STATUSES:
        return "completed"
    if value in BOOMPAY_TERMINAL_FAILURE_STATUSES:
        return "failed"
    return "unknown"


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
    if product_id is None:
        product_id = product.get("product_id")
    if product_id is None or str(product_id).strip() == "":
        raise BoomPayError("A BoomPay product is missing its provider ID.")
    raw_price = product.get("price")
    if raw_price is None and product.get("price_cents") is not None:
        try:
            price = as_decimal(product.get("price_cents")) / Decimal("100")
        except ValueError:
            raise BoomPayError("A BoomPay product has an invalid price.") from None
    else:
        try:
            price = as_decimal(raw_price)
        except ValueError:
            raise BoomPayError("A BoomPay product has an invalid price.") from None
    if price < 0:
        raise BoomPayError("A BoomPay product has an invalid price.")
    # Preserve the provider's customer-facing metadata instead of reducing a
    # catalog item to name/price only. Optional fields remain absent when the
    # provider does not supply them; no descriptive text is invented.
    normalized = {
        "provider": "boompay",
        "provider_id": str(product_id),
        "name": product.get("name") or product.get("title") or product.get("product_name") or product.get("display_name") or product.get("service_name") or product.get("label") or "",
        "price_usd": str(price),
        "currency": str(product.get("currency") or "USD"),
        "available": product.get("available") is True,
        "stock": product.get("stock"),
        "fulfillment": product.get("fulfillment"),
        "delivery_type": product.get("delivery_type"),
        "input_key": product.get("input_key"),
        "required_fields": product.get("required_fields") or [],
    }
    # BoomPay's dashboard can expose localized product copy. Prefer the
    # Arabic provider-authored variant when it is present, then fall back to
    # the generic description exactly as returned by the API.
    description = None
    for key in ("description_ar", "description_arabic", "arabic_description"):
        candidate = product.get(key)
        if isinstance(candidate, str) and candidate.strip():
            description = candidate
            break
    if description is None:
        localized = product.get("translations") or product.get("localized") or product.get("localizations")
        if isinstance(localized, dict):
            for key in ("ar", "ar-EG", "ar_EG", "arabic"):
                entry = localized.get(key)
                if isinstance(entry, dict):
                    candidate = entry.get("description")
                else:
                    candidate = entry
                if isinstance(candidate, str) and candidate.strip():
                    description = candidate
                    break
    generic_description = product.get("description")
    if description is None and isinstance(generic_description, dict):
        for key in ("ar", "ar-EG", "ar_EG", "arabic"):
            candidate = generic_description.get(key)
            if isinstance(candidate, str) and candidate.strip():
                description = candidate
                break
    if description is None and generic_description is not None and generic_description != "":
        description = generic_description
    if description is not None and description != "":
        normalized["description"] = description

    for field in (
        "duration", "warranty", "category", "category_name",
        "category_id", "categoryId", "category_slug", "category_path",
        "service_category", "service_category_id", "service_category_name",
        "instructions", "delivery_instructions", "usage_instructions",
        "how_to_use", "terms", "notes",
    ):
        value = product.get(field)
        if value is not None and value != "":
            normalized[field] = value
    return normalized



def extract_balance_usd(payload: Any) -> Decimal:
    """Read the documented reseller USD balance without assuming a wallet schema."""
    candidate = payload
    if isinstance(candidate, dict) and isinstance(candidate.get("data"), dict):
        candidate = candidate["data"]
    if not isinstance(candidate, dict):
        raise BoomPayError("BoomPay balance response has an unexpected format.")
    currency = str(candidate.get("currency") or "USD").upper()
    if currency != "USD":
        raise BoomPayError("BoomPay returned an unsupported wallet currency.")
    value = candidate.get("balance")
    if value is None:
        raise BoomPayError("BoomPay balance response is missing its balance.")
    try:
        balance = as_decimal(value)
    except ValueError:
        raise BoomPayError("BoomPay returned an invalid wallet balance.") from None
    if balance < 0:
        raise BoomPayError("BoomPay returned an invalid wallet balance.")
    return balance


def customer_input_fields(product: Dict[str, Any]) -> list:
    """Validate customer-input metadata without guessing supplier input semantics."""
    if not isinstance(product, dict):
        raise ValueError("A normalized BoomPay product is required.")
    raw_required = product.get("required_fields") or []
    if not isinstance(raw_required, list) or any(
        not isinstance(field, str) or not field.strip() for field in raw_required
    ):
        raise ValueError("Product required_fields metadata is invalid.")
    required = [field.strip() for field in raw_required]
    if len(set(required)) != len(required):
        raise ValueError("Product required_fields metadata contains duplicates.")
    raw_input_key = product.get("input_key")
    if raw_input_key is not None and (
        not isinstance(raw_input_key, str) or not raw_input_key.strip()
    ):
        raise ValueError("Product input_key metadata is invalid.")
    input_key = raw_input_key.strip() if isinstance(raw_input_key, str) else ""
    delivery_type = str(product.get("delivery_type") or "").strip().lower()
    supplier_product = delivery_type == "supplier" or bool(input_key)
    if supplier_product:
        if not input_key:
            raise ValueError("Supplier product is missing its documented input_key.")
        if required and required != [input_key]:
            raise ValueError("Supplier required_fields must match its single input_key.")
        return [input_key]
    return required

def build_order_payload(
    product: Dict[str, Any],
    *,
    quantity: int = 1,
    customer_input: Optional[str] = None,
    customer_data: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Build only documented provider payloads and reject missing required customer data."""
    if not isinstance(product, dict) or not product.get("provider_id"):
        raise ValueError("A normalized BoomPay product is required.")
    if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
        raise ValueError("Quantity must be a positive integer.")
    required = customer_input_fields(product)
    payload: Dict[str, Any] = {"product_id": product["provider_id"], "quantity": quantity}
    delivery_type = str(product.get("delivery_type") or "").strip().lower()
    input_key = str(product.get("input_key") or "").strip()
    supplier_product = delivery_type == "supplier" or bool(input_key)
    if supplier_product:
        if customer_data is not None:
            raise ValueError("Supplier products accept input, not customer_data.")
        if required and (not isinstance(input_key, str) or input_key not in required):
            raise ValueError("Supplier input_key does not match required_fields.")
        if not isinstance(customer_input, str) or not customer_input.strip():
            raise ValueError("Customer input is required for this supplier product.")
        payload["input"] = customer_input.strip()
    else:
        if customer_input is not None:
            raise ValueError("Local products accept customer_data, not input.")
        if required:
            if not isinstance(customer_data, dict):
                raise ValueError("Customer data is required for this product.")
            missing = [field for field in required
                       if field not in customer_data
                       or customer_data[field] is None
                       or not str(customer_data[field]).strip()]
            if missing:
                raise ValueError("Required customer fields are missing.")
        if customer_data is not None:
            if not isinstance(customer_data, dict):
                raise ValueError("customer_data must be an object.")
            payload["customer_data"] = customer_data
    return payload


def fetch_usd_egp_rate(*, session: Optional[requests.Session] = None,
                       max_age_days: int = 7, max_future_days: int = 1,
                       today: Optional[date] = None) -> tuple:
    """Fetch Frankfurter's USD/EGP reference rate.

    Allow seven calendar days of publication gaps and at most one day of
    clock/time-zone skew between the rate service and the application server.
    """

    if not isinstance(max_age_days, int) or isinstance(max_age_days, bool) or max_age_days < 0:
        raise ValueError("max_age_days must be a non-negative integer.")
    if not isinstance(max_future_days, int) or isinstance(max_future_days, bool) or max_future_days < 0:
        raise ValueError("max_future_days must be a non-negative integer.")
    http = session or requests
    try:
        response = http.get(
            "https://api.frankfurter.dev/v2/rate/usd/egp",
            timeout=DEFAULT_TIMEOUT,
        )
        if not response.ok:
            raise BoomPayError("FX_SERVICE_UNAVAILABLE: The exchange-rate service is temporarily unavailable.")
        payload = response.json()
    except BoomPayError:
        raise
    except (requests.RequestException, ValueError, TypeError):
        raise BoomPayError("FX_RESPONSE_INVALID: A valid USD/EGP reference response could not be retrieved.") from None

    if not isinstance(payload, dict):
        raise BoomPayError("FX_RESPONSE_INVALID: The exchange-rate response was not an object.")
    try:
        rate = as_decimal(payload.get("rate"))
    except ValueError:
        raise BoomPayError("FX_RATE_INVALID: The exchange-rate service returned a missing or invalid numeric rate.") from None
    try:
        observed = date.fromisoformat(str(payload.get("date")))
    except (ValueError, TypeError):
        raise BoomPayError("FX_DATE_INVALID: The exchange-rate service returned a missing or invalid observation date.") from None

    current = today or date.today()
    if rate <= 0:
        raise BoomPayError("FX_RATE_NON_POSITIVE: The exchange-rate service returned a zero or negative rate.")
    age = (current - observed).days
    if age < -max_future_days:
        raise BoomPayError(
            f"FX_DATE_IN_FUTURE: Observation date {observed.isoformat()} is more than {max_future_days} day(s) after server date {current.isoformat()}."
        )
    if age > max_age_days:
        raise BoomPayError(
            f"FX_RATE_TOO_OLD: Latest observation is {age} days old (date {observed.isoformat()}; server date {current.isoformat()}; allowed {max_age_days} days)."
        )
    return rate, observed.isoformat()


def margin_for_channel(channel: str) -> Decimal:
    if channel == "telegram":
        return Decimal("10")
    if channel == "api":
        return Decimal("3")
    raise ValueError("Unknown Hoot Pay sales channel.")
