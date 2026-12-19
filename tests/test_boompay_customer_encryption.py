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
