import unittest
from unittest.mock import patch

import api.index as bot


class BoomPayHistoryRetrievalTests(unittest.TestCase):
    def _run_history(self, history, decrypted, pending=None):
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
             patch.object(bot, "get_boompay_pending", return_value=pending or []), \
             patch.object(bot, "decrypt_boompay_delivery", return_value=decrypted) as decrypt, \
             patch.object(bot, "send_long_plain", side_effect=lambda chat, value: sent.append(value) or True), \
             patch.object(bot, "send") as warning:
            bot.handle_text("42", "42", "طلباتي", "private", 10)
        warning.assert_not_called()
        self.assertEqual(len(sent), 1)
        return sent[0], decrypt

    def test_history_retrieval_includes_decrypted_delivery_for_own_completed_order(self):
        history = [{
            "uid": "42", "oid": "bp-own", "name": "Premium", "price": 75,
            "status": "completed", "delivery": "encrypted-value",
        }]
        message, _ = self._run_history(history, "CUSTOMER-DELIVERY-SECRET")
        self.assertIn("bp-own", message)
        self.assertIn("CUSTOMER-DELIVERY-SECRET", message)

    def test_history_retrieval_never_displays_delivery_when_decryption_fails(self):
        history = [{
            "uid": "42", "oid": "bp-own", "name": "Premium", "price": 75,
            "status": "completed", "delivery": "invalid-ciphertext",
        }]
        message, _ = self._run_history(history, None)
        self.assertIn("تعذر فك تشفير بيانات تسليم", message)
        self.assertNotIn("invalid-ciphertext", message)

    def test_history_never_displays_or_decrypts_another_users_order(self):
        history = [{
            "uid": "99", "oid": "bp-other", "name": "Private Product", "price": 120,
            "status": "completed", "delivery": "another-users-ciphertext",
        }]
        message, decrypt = self._run_history(history, "SHOULD-NOT-APPEAR")
        self.assertNotIn("bp-other", message)
        self.assertNotIn("Private Product", message)
        self.assertNotIn("SHOULD-NOT-APPEAR", message)
        decrypt.assert_not_called()

    def test_pending_history_is_filtered_to_the_current_user(self):
        pending = [
            {"uid": "42", "oid": "bp-own-pending", "name": "Own", "price": 10},
            {"uid": "99", "oid": "bp-other-pending", "name": "Other", "price": 20},
        ]
        message, _ = self._run_history([], "")
        # Exercise the same handler with the pending orders supplied by Redis.
        user = {"orders": [], "topup": 0, "earnings": 0, "held": 0}
        sent = []
        with patch.object(bot, "is_country_confirmed", return_value=True), \
             patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user", return_value=user), \
             patch.object(bot, "get_list", return_value=[]), \
             patch.object(bot, "get_boompay_pending", return_value=pending), \
             patch.object(bot, "send_long_plain", side_effect=lambda chat, value: sent.append(value) or True), \
             patch.object(bot, "send"):
            bot.handle_text("42", "42", "طلباتي", "private", 11)
        self.assertIn("bp-own-pending", sent[0])
        self.assertNotIn("bp-other-pending", sent[0])


if __name__ == "__main__":
    unittest.main()
