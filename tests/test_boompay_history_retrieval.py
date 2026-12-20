import unittest
from unittest.mock import patch

import api.index as bot


class BoomPayHistoryRetrievalTests(unittest.TestCase):
    def _run_history(self, history, decrypted):
        user = {"orders": [], "topup": 0, "earnings": 0, "held": 0}
        sent = []
        def lists(key):
            if key == bot.BOOMPAY_HISTORY_KEY:
                return history
            return []
        with patch.object(bot, "is_country_confirmed", return_value=True), \
             patch.object(bot, "redis", object()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user", return_value=user), \
             patch.object(bot, "get_list", side_effect=lists), \
             patch.object(bot, "get_boompay_pending", return_value=[]), \
             patch.object(bot, "decrypt_boompay_delivery", return_value=decrypted), \
             patch.object(bot, "send_long_plain", side_effect=lambda chat, value: sent.append(value) or True), \
             patch.object(bot, "send") as warning:
            bot.handle_text("42", "42", "طلباتي", "private", 10)
        warning.assert_not_called()
        self.assertEqual(len(sent), 1)
        return sent[0]

    def test_history_retrieval_includes_decrypted_delivery_for_own_completed_order(self):
        history = [{
            "uid": "42", "oid": "bp-own", "name": "Premium", "price": 75,
            "status": "completed", "delivery": "encrypted-value",
        }]
        message = self._run_history(history, "CUSTOMER-DELIVERY-SECRET")
        self.assertIn("bp-own", message)
        self.assertIn("CUSTOMER-DELIVERY-SECRET", message)

    def test_history_retrieval_never_displays_delivery_when_decryption_fails(self):
        history = [{
            "uid": "42", "oid": "bp-own", "name": "Premium", "price": 75,
            "status": "completed", "delivery": "invalid-ciphertext",
        }]
        message = self._run_history(history, None)
        self.assertIn("تعذر فك تشفير بيانات تسليم", message)
        self.assertNotIn("invalid-ciphertext", message)


if __name__ == "__main__":
    unittest.main()
