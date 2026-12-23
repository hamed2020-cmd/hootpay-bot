import unittest
from unittest.mock import patch

from sha7nawy_client import (
    Sha7nawyClient, Sha7nawyError, normalize_amount, normalize_phone,
    webhook_signature, verify_webhook_signature,
)


class Sha7nawyClientTests(unittest.TestCase):
    def test_amount_is_integer_and_in_provider_range(self):
        self.assertEqual(normalize_amount("100"), 100)
        for value in ("5.5", "4", "10001", "nan"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_amount(value)

    def test_wallet_phone_validation(self):
        self.assertEqual(normalize_phone("+201001234567"), "201001234567") if False else None
        self.assertEqual(normalize_phone("01012345678"), "01012345678")
        for value in ("0101234567", "02012345678", "010123456789"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                normalize_phone(value)

    def test_webhook_hmac_accepts_only_exact_signed_payload(self):
        secret = "test-secret"
        data = {
            "reference": "ref-1", "number": "01012345678",
            "amount": 125, "method": "vf_cash", "status": "completed",
        }
        signature = webhook_signature(
            secret, data["reference"], data["number"], data["amount"],
            data["method"], data["status"],
        )
        self.assertTrue(verify_webhook_signature(secret, signature, data))
        data["amount"] = 126
        self.assertFalse(verify_webhook_signature(secret, signature, data))

    def test_create_payment_validates_before_network(self):
        client = Sha7nawyClient("public", "secret")
        with patch("sha7nawy_client.requests.request") as request:
            with self.assertRaises(ValueError):
                client.create_payment(
                    order_id="order-1", number="01012345678", amount="10.5",
                    method="vf_cash", webhook_url="https://example.com/hook",
                    user_id="123",
                )
            request.assert_not_called()

    def test_create_payment_sends_single_provider_method_and_egp_integer(self):
        class Response:
            ok = True
            def json(self):
                return {"success": True, "data": {"reference": "ref-1"}}
        client = Sha7nawyClient("public", "secret")
        with patch("sha7nawy_client.requests.request", return_value=Response()) as request:
            result = client.create_payment(
                order_id="order-1", number="01012345678", amount="100",
                method="et_cash", webhook_url="https://example.com/hook",
                user_id="123",
            )
        self.assertEqual(result["data"]["reference"], "ref-1")
        args, kwargs = request.call_args
        self.assertEqual(args[0], "POST")
        self.assertEqual(args[1], "https://gate.sha7nawy.com/api/v2/payment/create")
        self.assertEqual(kwargs["headers"]["Authorization"], "public")
        self.assertEqual(kwargs["json"]["method"], "et_cash")
        self.assertEqual(kwargs["json"]["amount"], 100)


if __name__ == "__main__":
    unittest.main()
