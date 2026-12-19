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
        fake = self.redis
        fake.set(bot.BOOMPAY_PENDING_KEY, '[{"oid":"bp-1","provider_submission_state":"not_submitted","provider_idempotency_key":"stable-key"}]')
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertIsNone(bot.claim_boompay_provider_submission_atomic("bp-1", now=1000))

    def test_submission_result_updates_fail_closed_without_redis(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.mark_boompay_submission_uncertain_atomic("bp-1", now=1000))
            self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
                "bp-1", {"code": "provider-1", "status": "QUEUED"}, now=1000
            ))

    def test_accepted_submission_rejects_unknown_provider_status(self):
        self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
            "bp-1", {"code": "provider-1", "status": "MAYBE_DONE"}, now=1000
        ))

    def test_accepted_submission_requires_provider_code_and_status(self):
        self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
            "bp-1", {"status": "QUEUED"}, now=1000
        ))
        self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
            "bp-1", {"code": "provider-1"}, now=1000
        ))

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
