import unittest
from unittest.mock import patch

import api.index as bot


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.ping_ok = True

    def ping(self):
        if not self.ping_ok:
            raise RuntimeError("redis_unavailable")
        return "PONG"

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
            patch.object(
                bot,
                "BOOMPAY_ENCRYPTION_SECRET",
                "test-boompay-encryption-secret-long-enough-123456",
            ),
            patch.object(bot, "CRON_SECRET", "test-cron-secret-that-is-long-enough-123456"),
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

    def test_short_encryption_secret_disables_storage(self):
        with patch.object(bot, "BOOMPAY_ENCRYPTION_SECRET", "too-short"):
            self.assertFalse(bot.save_boompay_api_key("secret"))
            self.assertIsNone(bot.load_boompay_api_key())

    def test_redis_unavailable_fails_closed_without_memory_fallback(self):
        with patch.object(bot, "redis", None):
            self.assertFalse(bot.save_boompay_api_key("secret"))
            self.assertIsNone(bot.load_boompay_api_key())

    def test_global_fulfillment_mode_can_switch_between_manual_and_automatic(self):
        self.assertEqual(bot.get_boompay_fulfillment_mode(), "manual")
        self.assertTrue(bot.save_boompay_fulfillment_mode("automatic"))
        self.assertEqual(
            self.redis.get("hootpay:settings:boompay_fulfillment_mode"), "automatic"
        )
        self.assertEqual(bot.get_boompay_fulfillment_mode(), "automatic")
        self.assertTrue(bot.save_boompay_fulfillment_mode("manual"))
        self.assertEqual(bot.get_boompay_fulfillment_mode(), "manual")
        self.assertFalse(bot.save_boompay_fulfillment_mode("invalid"))
        self.assertEqual(bot.get_boompay_fulfillment_mode(), "manual")

    def test_global_fulfillment_mode_fails_closed_without_redis(self):
        with patch.object(bot, "redis", None):
            self.assertEqual(bot.get_boompay_fulfillment_mode(), "manual")
            self.assertFalse(bot.save_boompay_fulfillment_mode("manual"))
            self.assertFalse(bot.save_boompay_fulfillment_mode("automatic"))

    def test_automatic_readiness_report_is_informational_and_mode_is_switchable(self):
        self.assertTrue(bot.save_boompay_api_key("boompay-test-key"))
        checks = bot.get_boompay_automatic_readiness()
        self.assertTrue(checks["storage"])
        self.assertTrue(checks["encryption"])
        self.assertTrue(checks["cron_secret"])
        self.assertTrue(checks["provider_key"])
        self.assertFalse(checks["scheduler"])
        self.assertIsNone(checks["provider_wallet"])
        self.assertFalse(checks["live_lifecycle"])
        self.assertFalse(checks["activation_info_schema"])
        self.assertEqual(checks["effective_mode"], "manual")
        self.assertTrue(bot.save_boompay_fulfillment_mode("automatic"))
        self.assertEqual(bot.get_boompay_fulfillment_mode(), "automatic")

    def test_readiness_requires_a_successful_redis_ping(self):
        self.redis.ping_ok = False
        checks = bot.get_boompay_automatic_readiness()
        self.assertFalse(checks["storage"])
        self.assertFalse(checks["provider_key"])

    def test_readiness_report_does_not_expose_secrets(self):
        self.assertTrue(bot.save_boompay_api_key("private-provider-key"))
        report = bot.format_boompay_readiness()
        self.assertNotIn("private-provider-key", report)
        self.assertNotIn("test-cron-secret", report)
        self.assertIn("الوضع الحالي", report)

    def test_auth_scheme_is_persisted_and_validated(self):
        self.assertEqual(bot.get_boompay_auth_scheme(), "Bearer")
        self.assertTrue(bot.save_boompay_auth_scheme("X-API-Key"))
        self.assertEqual(bot.get_boompay_auth_scheme(), "X-API-Key")
        self.assertFalse(bot.save_boompay_auth_scheme("Basic"))

    def test_base_url_requires_https_public_host_and_is_persisted(self):
        self.assertTrue(bot.save_boompay_base_url("https://sandbox.boompay.example/v1"))
        self.assertEqual(bot.get_boompay_base_url(), "https://sandbox.boompay.example")
        self.assertTrue(bot.save_boompay_base_url("https://sandbox.boompay.example/"))
        self.assertEqual(bot.get_boompay_base_url(), "https://sandbox.boompay.example")
        self.assertFalse(bot.save_boompay_base_url("https://sandbox.boompay.example/custom"))
        self.assertFalse(bot.save_boompay_base_url("http://api.example.com"))
        self.assertFalse(bot.save_boompay_base_url("https://user:pass@api.example.com"))
        self.assertFalse(bot.save_boompay_base_url("https://localhost"))
        self.assertFalse(bot.save_boompay_base_url("https://127.0.0.1"))
        self.assertFalse(bot.save_boompay_base_url("https://169.254.169.254"))

    def test_connection_settings_fail_closed_when_redis_is_unavailable(self):
        with patch.object(bot, "redis", None):
            self.assertFalse(bot.save_boompay_auth_scheme("X-API-Key"))
            self.assertFalse(bot.save_boompay_base_url("https://api.example.com"))

    def test_qstash_worker_url_is_not_confused_with_regional_api_url(self):
        with patch.object(bot, "QSTASH_TOKEN", "test-token"), patch.object(bot, "QSTASH_CURRENT_SIGNING_KEY", "current-signing-key"), patch.object(bot, "QSTASH_NEXT_SIGNING_KEY", "next-signing-key"), patch.object(bot, "QSTASH_WORKER_URL", "https://hootpay-bot.vercel.app/internal/boompay/qstash-worker"):
            self.assertTrue(bot._qstash_configuration_ready())
        with patch.object(bot, "QSTASH_TOKEN", "test-token"), patch.object(bot, "QSTASH_CURRENT_SIGNING_KEY", "current-signing-key"), patch.object(bot, "QSTASH_NEXT_SIGNING_KEY", "next-signing-key"), patch.object(bot, "QSTASH_WORKER_URL", "https://qstash-eu-central-1.upstash.io"):
            self.assertFalse(bot._qstash_configuration_ready())

    def test_qstash_api_uses_the_configured_regional_endpoint(self):
        with patch.dict("os.environ", {"QSTASH_URL": "https://qstash-eu-central-1.upstash.io"}):
            self.assertEqual(bot._qstash_api_base_url(), "https://qstash-eu-central-1.upstash.io")

    def test_worker_endpoint_rejects_missing_or_invalid_secret(self):
        client = bot.app.test_client()
        with patch.object(bot, "CRON_SECRET", ""):
            response = client.post("/internal/boompay/worker")
            self.assertEqual(response.status_code, 503)
        response = client.post(
            "/internal/boompay/worker",
            headers={"Authorization": "Bearer wrong-secret"},
        )
        self.assertEqual(response.status_code, 403)

    def test_worker_endpoint_invokes_worker_only_after_authentication(self):
        client = bot.app.test_client()
        with patch.object(
            bot, "run_boompay_worker", return_value={"ok": True, "mode": "manual"}
        ) as run:
            response = client.post(
                "/internal/boompay/worker",
                headers={"Authorization": "Bearer " + bot.CRON_SECRET},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["mode"], "manual")
        run.assert_called_once_with()

    def test_worker_is_strict_noop_in_manual_mode(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "get_boompay_pending") as pending, \
             patch.object(bot, "submit_boompay_provider_order") as submit, \
             patch.object(bot, "poll_boompay_provider_orders") as poll:
            result = bot.run_boompay_worker()
        self.assertEqual(result, {
            "ok": True, "mode": "manual", "submitted": 0,
            "uncertain": 0, "blocked": 0, "poll": None,
        })
        pending.assert_called_once_with()
        submit.assert_not_called()
        poll.assert_not_called()


if __name__ == "__main__":
    unittest.main()
