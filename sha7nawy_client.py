"""Sha7nawy Gate API v2 client and webhook verification helpers."""
import hashlib
import hmac
import json
from decimal import Decimal, InvalidOperation
from urllib.parse import urlsplit

import requests

DEFAULT_BASE_URL = "https://gate.sha7nawy.com/api/v2"
METHODS = {"vodafone": "vf_cash", "etisalat": "et_cash"}
MIN_AMOUNT = Decimal("5")
MAX_AMOUNT = Decimal("10000")


class Sha7nawyError(Exception):
    def __init__(self, message, status_code=None, code=None):
        super().__init__(message)
        self.status_code = status_code
        self.code = code


class Sha7nawyNotConfigured(Sha7nawyError):
    pass


def normalize_amount(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError("invalid_amount")
    if not amount.is_finite() or amount != amount.to_integral_value():
        raise ValueError("amount_must_be_integer")
    if amount < MIN_AMOUNT or amount > MAX_AMOUNT:
        raise ValueError("amount_out_of_range")
    return int(amount)


def normalize_phone(value):
    phone = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(phone) != 11 or not phone.startswith(("010", "011", "012", "015")):
        raise ValueError("invalid_phone")
    return phone


def valid_webhook_url(value):
    parts = urlsplit(str(value or ""))
    return parts.scheme == "https" and bool(parts.netloc) and not parts.username and not parts.password


def amount_signature_text(value):
    """Match PHP-style scalar string formatting used by the provider's HMAC example."""
    amount = Decimal(str(value))
    if not amount.is_finite():
        raise ValueError("invalid_amount")
    return format(amount.normalize(), "f")


def webhook_signature(secret, reference, number, amount, method, status):
    message = "|".join((
        str(reference or ""),
        str(number or ""),
        amount_signature_text(amount),
        str(method or ""),
        str(status or ""),
    ))
    return hmac.new(str(secret).encode("utf-8"), message.encode("utf-8"), hashlib.sha256).hexdigest()


def verify_webhook_signature(secret, supplied, data):
    if not secret or not supplied or not isinstance(data, dict):
        return False
    try:
        expected = webhook_signature(
            secret, data.get("reference"), data.get("number"),
            data.get("amount"), data.get("method"), data.get("status"),
        )
    except (ValueError, InvalidOperation, TypeError):
        return False
    supplied = str(supplied).strip()
    if supplied.startswith("sha256="):
        supplied = supplied[7:]
    return hmac.compare_digest(expected, supplied.lower())


class Sha7nawyClient:
    def __init__(self, public_key="", secret_key="", base_url=DEFAULT_BASE_URL, timeout=(5, 20)):
        self.public_key = str(public_key or "").strip()
        self.secret_key = str(secret_key or "").strip()
        self.base_url = str(base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout

    @property
    def configured(self):
        return bool(self.public_key and self.secret_key)

    def _request(self, method, path, payload=None, use_secret=False):
        if not self.configured:
            raise Sha7nawyNotConfigured("Sha7nawy credentials are not configured")
        key = self.secret_key if use_secret else self.public_key
        headers = {
            "Authorization": key,
            "Accept": "application/json",
            "Content-Type": "application/json; charset=utf-8",
            "X-App-Name": "Hoot Pay",
        }
        try:
            response = requests.request(
                method, self.base_url + path, headers=headers,
                json=payload, timeout=self.timeout,
            )
        except requests.RequestException as exc:
            raise Sha7nawyError("Sha7nawy network error: " + type(exc).__name__) from exc
        try:
            body = response.json()
        except ValueError:
            body = {}
        if not response.ok or (isinstance(body, dict) and body.get("success") is False):
            message = body.get("message") if isinstance(body, dict) else None
            code = body.get("code") if isinstance(body, dict) else None
            raise Sha7nawyError(str(message or "Sha7nawy API request failed")[:250], response.status_code, code)
        if not isinstance(body, dict):
            raise Sha7nawyError("Invalid Sha7nawy response", response.status_code)
        return body

    def create_payment(self, *, order_id, number, amount, method, webhook_url, user_id):
        amount = normalize_amount(amount)
        number = normalize_phone(number)
        if method not in METHODS.values():
            raise ValueError("unsupported_method")
        if not valid_webhook_url(webhook_url):
            raise ValueError("invalid_webhook_url")
        payload = {
            "order_id": str(order_id),
            "number": number,
            "amount": amount,
            "method": method,
            "description": "Hoot Pay wallet top-up",
            "webhook_url": webhook_url,
            "metadata": {"user_id": str(user_id), "provider": "hootpay"},
        }
        return self._request("POST", "/payment/create", payload=payload)

    def payment_info(self, reference):
        return self._request("GET", "/payment/info/" + str(reference), use_secret=True)
