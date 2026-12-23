import unittest
from unittest.mock import patch

import api.index as bot


class FakeRedis:
    def __init__(self):
        self.values = {}

    def set(self, key, value):
        self.values[key] = value
        return True

    def get(self, key):
        return self.values.get(key)

    def delete(self, *keys):
        for key in keys:
            self.values.pop(key, None)
        return len(keys)


class AdminBinanceSettingsTests(unittest.TestCase):
    def setUp(self):
        self.redis = FakeRedis()
        self.patches = [
            patch.object(bot, "redis", self.redis),
            patch.object(bot, "REDIS_DOWN", False),
            patch.object(
                bot,
                "BOOMPAY_ENCRYPTION_SECRET",
                "test-encryption-root-secret-for-binance-123456",
            ),
        ]
        for item in self.patches:
            item.start()

    def tearDown(self):
        for item in reversed(self.patches):
            item.stop()

    def test_credentials_are_encrypted_at_rest_and_load_correctly(self):
        api_key = "binance-public-api-key"
        api_secret = "binance-private-api-secret"
        self.assertTrue(bot.save_binance_api_key(api_key))
        self.assertTrue(bot.save_binance_api_secret(api_secret))
        stored_key = self.redis.get("hootpay:settings:binance_api_key_enc")
        stored_secret = self.redis.get("hootpay:settings:binance_api_secret_enc")
        self.assertIsNotNone(stored_key)
        self.assertIsNotNone(stored_secret)
        self.assertNotIn(api_key, stored_key)
        self.assertNotIn(api_secret, stored_secret)
        self.assertEqual(bot.load_binance_api_credentials(), (api_key, api_secret))

    def test_saved_credentials_are_used_by_client(self):
        self.assertTrue(bot.save_binance_api_key("admin-key"))
        self.assertTrue(bot.save_binance_api_secret("admin-secret"))
        client = bot.build_binance_pay_client()
        self.assertEqual(client.api_key, "admin-key")
        self.assertEqual(client.api_secret, "admin-secret")
        self.assertTrue(client.configured)

    def test_partial_admin_configuration_does_not_mix_with_environment(self):
        self.assertTrue(bot.save_binance_api_key("admin-key-only"))
        with patch.dict("os.environ", {
            "BINANCE_API_KEY": "environment-key",
            "BINANCE_API_SECRET": "environment-secret",
        }):
            self.assertEqual(bot.load_binance_api_credentials(), ("admin-key-only", ""))
            self.assertFalse(bot.build_binance_pay_client().configured)

    def test_environment_fallback_is_used_only_when_no_admin_credentials_exist(self):
        with patch.dict("os.environ", {
            "BINANCE_API_KEY": "environment-key",
            "BINANCE_API_SECRET": "environment-secret",
        }):
            self.assertEqual(
                bot.load_binance_api_credentials(),
                ("environment-key", "environment-secret"),
            )

    def test_credentials_can_be_deleted(self):
        self.assertTrue(bot.save_binance_api_key("key-to-delete"))
        self.assertTrue(bot.save_binance_api_secret("secret-to-delete"))
        self.assertTrue(bot.delete_binance_api_credentials())
        self.assertIsNone(self.redis.get("hootpay:settings:binance_api_key_enc"))
        self.assertIsNone(self.redis.get("hootpay:settings:binance_api_secret_enc"))

    def test_short_encryption_root_disables_storage(self):
        with patch.object(bot, "BOOMPAY_ENCRYPTION_SECRET", "too-short"):
            self.assertFalse(bot.save_binance_api_key("key"))
            self.assertFalse(bot.save_binance_api_secret("secret"))
            self.assertEqual(bot.load_binance_api_credentials(), ("", ""))

    def test_redis_unavailable_fails_closed(self):
        with patch.object(bot, "redis", None), patch.dict("os.environ", {
            "BINANCE_API_KEY": "environment-key",
            "BINANCE_API_SECRET": "environment-secret",
        }):
            self.assertFalse(bot.save_binance_api_key("key"))
            self.assertFalse(bot.save_binance_api_secret("secret"))
            self.assertEqual(bot.load_binance_api_credentials(), ("", ""))
            self.assertFalse(bot.build_binance_pay_client().configured)


if __name__ == "__main__":
    unittest.main()
