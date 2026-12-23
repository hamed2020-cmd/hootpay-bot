import hashlib
import hmac
import unittest
from urllib.parse import parse_qs, urlsplit

from binance_pay_client import (
    BinancePayClient, BinancePayError, BinancePayNotConfigured,
    MAX_HISTORY_WINDOW_MS, validate_pay_transaction,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.kwargs = None

    def get(self, url, **kwargs):
        self.kwargs = (url, kwargs)
        return self.response


class BinancePayClientTests(unittest.TestCase):
    def test_signed_history_request_uses_hmac_sha256_and_api_key_header(self):
        session = FakeSession(FakeResponse(200, {
            "code": "000000", "message": "success", "success": True,
            "data": [{"transactionId": "tx-1", "amount": "12.5", "currency": "USDT"}],
        }))
        client = BinancePayClient(
            api_key="public-key", api_secret="private-secret",
            session=session, clock=lambda: 1700000000000,
        )
        result = client.get_pay_transactions(
            start_time=1699990000000, end_time=1700000000000, limit=25,
        )
        url, kwargs = session.kwargs
        query = parse_qs(urlsplit(url).query)
        supplied_signature = query.pop("signature")[0]
        unsigned_query = urlsplit(url).query.rsplit("&signature=", 1)[0]
        expected = hmac.new(
            b"private-secret", unsigned_query.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        self.assertEqual(supplied_signature, expected)
        self.assertEqual(kwargs["headers"]["X-MBX-APIKEY"], "public-key")
        self.assertEqual(query["timestamp"], ["1700000000000"])
        self.assertEqual(query["startTime"], ["1699990000000"])
        self.assertEqual(query["endTime"], ["1700000000000"])
        self.assertEqual(query["limit"], ["25"])
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["records"][0]["transactionId"], "tx-1")

    def test_order_id_amount_currency_recipient_and_time_must_all_match(self):
        now = 1700000100000
        record = {
            "orderId": "pay-order-12345",
            "transactionId": "not-the-order-id",
            "transactionTime": now - 1000,
            "amount": "2.50",
            "currency": "USDT",
            "receiverInfo": {"accountId": "99887766", "binanceId": "123456"},
        }
        valid, reason = validate_pay_transaction(
            record, order_id="pay-order-12345", expected_amount="2.50",
            expected_currency="USDT", recipient_id="99887766",
            created_at_ms=now - 60000, now_ms=now,
        )
        self.assertTrue(valid)
        self.assertEqual(reason, "verified")

    def test_transaction_id_is_never_accepted_as_order_id(self):
        now = 1700000100000
        record = {
            "transactionId": "pay-order-12345",
            "transactionTime": now - 1000,
            "amount": "2.50", "currency": "USDT",
            "receiverInfo": {"accountId": "99887766"},
        }
        valid, reason = validate_pay_transaction(
            record, order_id="pay-order-12345", expected_amount="2.50",
            expected_currency="USDT", recipient_id="99887766",
            created_at_ms=now - 60000, now_ms=now,
        )
        self.assertFalse(valid)
        self.assertEqual(reason, "order_id_mismatch")

    def test_rejects_wrong_amount_currency_recipient_and_explicit_failed_status(self):
        now = 1700000100000
        base = {
            "orderId": "pay-order-12345", "transactionTime": now - 1000,
            "amount": "2.50", "currency": "USDT",
            "receiverInfo": {"accountId": "99887766"},
        }
        kwargs = dict(order_id="pay-order-12345", expected_amount="2.50",
                      expected_currency="USDT", recipient_id="99887766",
                      created_at_ms=now - 60000, now_ms=now)
        for mutate, expected_reason in (
            ({"amount": "2.49"}, "amount_mismatch"),
            ({"currency": "BNB"}, "currency_mismatch"),
            ({"receiverInfo": {"accountId": "111"}}, "recipient_mismatch"),
            ({"status": "FAILED"}, "transaction_not_successful"),
            ({"status": 0}, "transaction_not_successful"),
            ({"orderStatus": "PENDING"}, "transaction_not_successful"),
            ({"transactionTime": now - 1200000}, "transaction_time_out_of_range"),
        ):
            record = dict(base)
            record.update(mutate)
            valid, reason = validate_pay_transaction(record, **kwargs)
            self.assertFalse(valid)
            self.assertEqual(reason, expected_reason)

    def test_funds_detail_does_not_override_a_non_usdt_transaction_currency(self):
        now = 1700000100000
        record = {
            "orderId": "pay-order-12345", "transactionTime": now - 1000,
            "amount": "0.01", "currency": "BNB",
            "fundsDetail": [{"currency": "USDT", "amount": "2.50"}],
            "receiverInfo": {"binanceId": "99887766"},
        }
        valid, reason = validate_pay_transaction(
            record, order_id="pay-order-12345", expected_amount="2.50",
            expected_currency="USDT", recipient_id="99887766",
            created_at_ms=now - 60000, now_ms=now,
        )
        self.assertFalse(valid)
        self.assertEqual(reason, "currency_mismatch")

    def test_default_session_does_not_use_environment_proxy_settings(self):
        client = BinancePayClient(api_key="key", api_secret="secret")
        self.assertFalse(client.session.trust_env)

    def test_missing_credentials_fail_closed(self):
        client = BinancePayClient(api_key="", api_secret="")
        with self.assertRaises(BinancePayNotConfigured):
            client.get_pay_transactions()

    def test_http_451_is_reported_as_region_restriction_not_bad_credentials(self):
        client = BinancePayClient(
            api_key="key", api_secret="secret",
            session=FakeSession(FakeResponse(451, {})),
        )
        with self.assertRaises(BinancePayError) as ctx:
            client.get_pay_transactions()
        self.assertIn("451", str(ctx.exception))
        self.assertIn("regional", str(ctx.exception))

    def test_rate_limit_is_reported_without_retrying(self):
        session = FakeSession(FakeResponse(429, {}))
        client = BinancePayClient(api_key="key", api_secret="secret", session=session)
        with self.assertRaises(BinancePayError) as ctx:
            client.get_pay_transactions()
        self.assertIn("429", str(ctx.exception))

    def test_rejects_invalid_limits_and_windows_over_90_days(self):
        client = BinancePayClient(api_key="key", api_secret="secret",
                                  session=FakeSession(FakeResponse(200, {
                                      "code": "000000", "success": True, "data": []
                                  })))
        for limit in (0, 101, True, "10"):
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    client.get_pay_transactions(limit=limit)
        now = 1700000000000
        with self.assertRaises(ValueError):
            client.get_pay_transactions(
                start_time=now - MAX_HISTORY_WINDOW_MS - 1, end_time=now
            )
        with self.assertRaises(ValueError):
            client.get_pay_transactions(start_time=now)

    def test_api_success_flag_and_code_are_both_required(self):
        client = BinancePayClient(
            api_key="key", api_secret="secret",
            session=FakeSession(FakeResponse(200, {
                "code": "000000", "success": False, "data": []
            })),
        )
        with self.assertRaises(BinancePayError):
            client.get_pay_transactions()


if __name__ == "__main__":
    unittest.main()
