import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

import api.index as bot


class BoomPayCustomerEncryptionTests(unittest.TestCase):
    def test_customer_data_round_trip(self):
        cipher = Fernet(Fernet.generate_key())
        with patch.object(bot, "boompay_fernet", return_value=cipher):
            encrypted = bot.encrypt_boompay_customer_data({
                "email": "customer@example.com",
                "region": "EU",
            })
            self.assertTrue(encrypted)
            self.assertEqual(
                bot.decrypt_boompay_customer_value(encrypted),
                {"email": "customer@example.com", "region": "EU"},
            )

    def test_decryption_failure_is_not_treated_as_empty_customer_data(self):
        cipher = Fernet(Fernet.generate_key())
        with patch.object(bot, "boompay_fernet", return_value=cipher):
            self.assertIsNone(bot.decrypt_boompay_customer_value("not-valid-ciphertext"))
        with patch.object(bot, "boompay_fernet", return_value=None):
            self.assertIsNone(bot.decrypt_boompay_customer_value("encrypted-value"))

    def test_missing_customer_data_remains_an_empty_value(self):
        self.assertEqual(bot.decrypt_boompay_customer_value(""), {})


    def test_provider_submission_claim_is_locked_while_manual_mode_is_active(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.get_boompay_fulfillment_mode(), "manual")
            self.assertIsNone(bot.claim_boompay_provider_submission_atomic("bp-1", now=1000))

    def test_submission_result_updates_fail_closed_without_redis(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.mark_boompay_submission_uncertain_atomic("bp-1", now=1000))
            self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
                "bp-1", {"code": "provider-1", "status": "QUEUED"}, now=1000
            ))

    def test_accepted_submission_preserves_unknown_provider_status_for_safe_polling(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                return 1
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False):
            self.assertTrue(bot.mark_boompay_submission_accepted_atomic(
                "bp-1", {"code": "provider-1", "status": "MAYBE_DONE"}, now=1000
            ))

    def test_provider_submission_dispatcher_is_locked_in_manual_mode(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "build_boompay_client") as build_client:
            self.assertEqual(bot.submit_boompay_provider_order("bp-1"), {"status": "locked_manual"})
        build_client.assert_not_called()

    def test_accepted_submission_requires_provider_code_and_status(self):
        self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
            "bp-1", {"status": "QUEUED"}, now=1000
        ))
        self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
            "bp-1", {"code": "provider-1"}, now=1000
        ))


    def test_polling_requires_durable_storage(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(
                bot.poll_boompay_provider_orders(),
                {"ok": False, "error": "storage_unavailable"},
            )


    def test_polling_completes_and_encrypts_delivery_once(self):
        order = {"oid": "bp-2", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-2"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "COMPLETED", "delivery": "DELIVERY-123"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["completed"], 1)
        settle.assert_called_once_with("bp-2", "completed", reference="provider-2", delivery="DELIVERY-123")

    def test_polling_does_not_settle_completed_order_without_delivery(self):
        order = {"oid": "bp-3", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-3"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "COMPLETED"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic") as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["delivery_missing"], 1)
        settle.assert_not_called()

    def test_polling_refunds_failed_provider_order_exactly_once(self):
        order = {"oid": "bp-4", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-4"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "FAILED"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["refunded"], 1)
        settle.assert_called_once_with("bp-4", "rejected", reference="FAILED")

    def test_poll_endpoint_requires_configured_secret_and_authentication(self):
        client = bot.app.test_client()
        with patch.object(bot, "CRON_SECRET", ""):
            self.assertEqual(client.post("/internal/boompay/poll").status_code, 503)
        with patch.object(bot, "CRON_SECRET", "c" * 40):
            self.assertEqual(client.post("/internal/boompay/poll").status_code, 403)

    def test_delivery_decryption_distinguishes_missing_from_failure(self):
        self.assertEqual(bot.decrypt_boompay_delivery({}), "")
        with patch.object(bot, "boompay_fernet", return_value=None):
            self.assertIsNone(bot.decrypt_boompay_delivery({"delivery": "ciphertext"}))
        cipher = Fernet(Fernet.generate_key())
        encrypted = cipher.encrypt("DELIVERY-CODE".encode("utf-8")).decode("ascii")
        with patch.object(bot, "boompay_fernet", return_value=cipher):
            self.assertEqual(bot.decrypt_boompay_delivery({"delivery": encrypted}), "DELIVERY-CODE")
            self.assertIsNone(bot.decrypt_boompay_delivery({"delivery": "invalid"}))

if __name__ == "__main__":
    unittest.main()
