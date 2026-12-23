"""Read-only Binance Pay history client for Hoot Pay.

Uses Binance's signed Spot/SAPI USER_DATA authentication (HMAC-SHA256).
This adapter intentionally exposes history only; it never transfers funds.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from typing import Any, Dict, Optional
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

import requests


BASE_URL = "https://api.binance.com"
DEFAULT_TIMEOUT = (4, 12)
MAX_HISTORY_WINDOW_MS = 90 * 24 * 60 * 60 * 1000
MAX_LIMIT = 100


class BinancePayError(Exception):
    """Sanitized Binance API error safe for admin display."""


class BinancePayNotConfigured(BinancePayError):
    pass


class BinancePayClient:
    def __init__(
        self,
        api_key: Optional[str] = None,
        api_secret: Optional[str] = None,
        *,
        session: Optional[requests.Session] = None,
        timeout: tuple = DEFAULT_TIMEOUT,
        base_url: str = BASE_URL,
        clock=None,
    ):
        self.api_key = (api_key if api_key is not None else os.getenv("BINANCE_API_KEY", "")).strip()
        self.api_secret = (api_secret if api_secret is not None else os.getenv("BINANCE_API_SECRET", "")).strip()
        self.session = session or requests.Session()
        if session is None:
            self.session.trust_env = False  # Never inherit proxy settings for Binance calls.
        self.timeout = timeout
        self.base_url = base_url.rstrip("/")
        self.clock = clock or (lambda: int(time.time() * 1000))

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret)

    @staticmethod
    def _validate_window(start_time: Optional[int], end_time: Optional[int]) -> None:
        if start_time is None and end_time is None:
            return
        if start_time is None or end_time is None:
            raise ValueError("Both startTime and endTime are required together.")
        if isinstance(start_time, bool) or isinstance(end_time, bool):
            raise ValueError("Invalid history time range.")
        if int(start_time) < 0 or int(end_time) < int(start_time):
            raise ValueError("Invalid history time range.")
        if int(end_time) - int(start_time) > MAX_HISTORY_WINDOW_MS:
            raise ValueError("Binance history windows cannot exceed 90 days.")

    def get_pay_transactions(
        self,
        *,
        start_time: Optional[int] = None,
        end_time: Optional[int] = None,
        limit: int = MAX_LIMIT,
        recv_window: int = 5000,
    ) -> Dict[str, Any]:
        if not self.configured:
            raise BinancePayNotConfigured("Binance API credentials are not configured.")
        self._validate_window(start_time, end_time)
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
            raise ValueError("limit must be an integer from 1 to 100.")
        if isinstance(recv_window, bool) or not isinstance(recv_window, int) or not 1 <= recv_window <= 60000:
            raise ValueError("recvWindow must be an integer from 1 to 60000.")

        params = {}
        if start_time is not None:
            params["startTime"] = int(start_time)
            params["endTime"] = int(end_time)
        params["limit"] = limit
        params["recvWindow"] = recv_window
        params["timestamp"] = int(self.clock())
        query = urlencode(params)
        signature = hmac.new(
            self.api_secret.encode("utf-8"),
            query.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()
        url = f"{self.base_url}/sapi/v1/pay/transactions?{query}&signature={signature}"
        headers = {"X-MBX-APIKEY": self.api_key, "Accept": "application/json"}
        try:
            response = self.session.get(url, headers=headers, timeout=self.timeout)
        except requests.RequestException:
            raise BinancePayError("Binance API is temporarily unreachable.") from None

        if response.status_code == 451:
            raise BinancePayError("Binance returned HTTP 451 (regional eligibility restriction); credentials are not classified as invalid.")
        if response.status_code == 429 or response.status_code == 418:
            raise BinancePayError(f"Binance rate limit response: HTTP {response.status_code}. Try again later.")
        if response.status_code in (401, 403):
            raise BinancePayError(f"Binance rejected the signed request: HTTP {response.status_code}. Check API permissions, IP restrictions, timestamp, and signature.")
        if response.status_code >= 400:
            raise BinancePayError(f"Binance API returned HTTP {response.status_code}.")

        try:
            payload = response.json()
        except (ValueError, TypeError):
            raise BinancePayError("Binance returned an invalid JSON response.") from None
        if not isinstance(payload, dict):
            raise BinancePayError("Binance returned an unexpected response format.")
        if payload.get("success") is not True or str(payload.get("code", "")) != "000000":
            code = str(payload.get("code", "unknown"))[:32]
            message = str(payload.get("message", "request_failed"))[:160]
            # Only documented short code/message fields are surfaced. Never show
            # the signed URL, signature, request headers, or credentials.
            raise BinancePayError(f"Binance API error {code}: {message}")
        records = payload.get("data")
        if not isinstance(records, list):
            raise BinancePayError("Binance response did not contain a transaction list.")
        return {"records": records, "count": len(records), "code": "000000"}



def validate_pay_transaction(
    record: Dict[str, Any],
    *,
    order_id: str,
    expected_amount: str,
    expected_currency: str,
    recipient_id: str,
    created_at_ms: int,
    now_ms: int,
) -> tuple:
    """Strictly validate one Pay history record; never infer orderId from transactionId."""
    if not isinstance(record, dict):
        return False, "invalid_record"
    supplied_order_id = str(record.get("orderId") or "").strip()
    if not supplied_order_id or supplied_order_id != str(order_id).strip():
        return False, "order_id_mismatch"

    # The Pay trade-history response represents completed Pay history entries.
    # If a deployment/API variant includes a per-record status, require success.
    explicit_status = record.get("status") or record.get("transactionStatus")
    if explicit_status is not None:
        status = str(explicit_status).strip().upper()
        if status not in {"SUCCESS", "COMPLETED", "PAID", "FINISHED"}:
            return False, "transaction_not_successful"

    try:
        transaction_time = int(record.get("transactionTime") or record.get("createTime") or 0)
    except (TypeError, ValueError, OverflowError):
        transaction_time = 0
    if transaction_time <= 0 or transaction_time < int(created_at_ms) - 120000 or transaction_time > int(now_ms) + 120000:
        return False, "transaction_time_out_of_range"

    # Current Binance Pay history schema uses receiverInfo. payeeInfo is
    # accepted only as a backwards-compatible alias; transactionId is never used.
    receiver = record.get("receiverInfo")
    if not isinstance(receiver, dict):
        receiver = record.get("payeeInfo")
    if not isinstance(receiver, dict):
        return False, "recipient_missing"
    expected_recipient = str(recipient_id or "").strip()
    receiver_ids = {
        str(receiver.get("accountId") or "").strip(),
        str(receiver.get("binanceId") or "").strip(),
    }
    receiver_ids.discard("")
    if not expected_recipient or expected_recipient not in receiver_ids:
        return False, "recipient_mismatch"

    currency = str(record.get("currency") or "").strip().upper()
    amount_value = record.get("amount")
    if currency != str(expected_currency).upper():
        matching_funds = []
        funds = record.get("fundsDetail")
        if isinstance(funds, list):
            for item in funds:
                if isinstance(item, dict) and str(item.get("currency") or "").upper() == str(expected_currency).upper():
                    matching_funds.append(item.get("amount"))
        if len(matching_funds) != 1:
            return False, "currency_mismatch"
        currency = str(expected_currency).upper()
        amount_value = matching_funds[0]

    try:
        actual = Decimal(str(amount_value))
        expected = Decimal(str(expected_amount))
        if not actual.is_finite() or not expected.is_finite() or actual <= 0 or expected <= 0:
            return False, "amount_invalid"
        if abs(actual - expected) > Decimal("0.00000001"):
            return False, "amount_mismatch"
    except (InvalidOperation, TypeError, ValueError, OverflowError):
        return False, "amount_invalid"
    return True, "verified"
