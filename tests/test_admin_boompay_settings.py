import unittest
from unittest.mock import patch

import api.index as bot


class FakeRedis:
    def __init__(self):
        self.values = {}
    def set(self, key, value):
        self.values[key] = value
        return "OK"
    def get(self, key):
        return self.values.get(key)
    def delete(self, key):
        self.values.pop(key, None)
        return 1


class AdminBoomPaySettingsTests(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.patches = [
            patch.object(bot, "redis", self.redis),
            patch.object(bot, "REDIS_DOWN", False),
            patch.object(bot, "WEBHOOK_SECRET", "test-webhook-secret-that-is-long-enough-123456"),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()

    def test_api_key_is_encrypted_at_rest_and_can_be_loaded(self):
        api_key = "boompay-private-api-key-value"
        self.assertTrue(bot.save_boompay_api_key(api_key))
        stored = self.redis.get("hootpay:settings:boompay_api_key_enc")
        self.assertIsNotNone(stored)
        self.assertNotIn(api_key, stored)
        self.assertEqual(bot.load_boompay_api_key(), api_key)

    def test_api_key_can_be_deleted(self):
        self.assertTrue(bot.save_boompay_api_key("secret"))
        self.assertTrue(bot.delete_boompay_api_key())
        self.assertIsNone(bot.load_boompay_api_key())

    def test_short_webhook_secret_disables_storage(self):
        with patch.object(bot, "WEBHOOK_SECRET", "too-short"):
            self.assertFalse(bot.save_boompay_api_key("secret"))
            self.assertIsNone(bot.load_boompay_api_key())

    def test_redis_unavailable_fails_closed_without_memory_fallback(self):
        with patch.object(bot, "redis", None):
            self.assertFalse(bot.save_boompay_api_key("secret"))
            self.assertIsNone(bot.load_boompay_api_key())


if __name__ == "__main__":
    unittest.main()
