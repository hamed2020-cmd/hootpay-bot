"""Country eligibility and configurable marketplace selling scope tests."""
import unittest
from unittest.mock import patch

import api.index as bot


class CountryAccessTests(unittest.TestCase):
    def test_country_confirmation_uses_trusted_edge_country_not_client_country(self):
        client = bot.app.test_client()
        saved = {}
        with patch.object(bot, "verify_telegram_webapp_init_data", return_value=True), \
             patch.object(bot, "save_confirmed_country", side_effect=lambda uid, country: saved.update(uid=uid, country=country) or True), \
             patch.object(bot, "get_user_currency", return_value="USD"), \
             patch.object(bot, "send"):
            response = client.post("/country-confirmation", json={
                "init_data": "user=%7B%22id%22%3A%22123%22%7D&hash=x&auth_date=1",
                "country_code": "EG",
                "country_name": "Egypt",
                "currency": "EGP",
            }, headers={"X-Vercel-IP-Country": "US"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(saved["country"]["country_code"], "US")

    def test_country_confirmation_fails_closed_without_trusted_edge_country(self):
        client = bot.app.test_client()
        with patch.object(bot, "verify_telegram_webapp_init_data", return_value=True), \
             patch.object(bot, "save_confirmed_country") as save_country:
            response = client.post("/country-confirmation", json={
                "init_data": "user=%7B%22id%22%3A%22123%22%7D&hash=x&auth_date=1",
                "country_code": "EG",
                "country_name": "Egypt",
                "currency": "EGP",
            })
        self.assertEqual(response.status_code, 503)
        save_country.assert_not_called()

    def test_confirmed_egyptian_user_can_withdraw(self):
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": True, "country_code": "EG"
        }):
            self.assertTrue(bot.is_egyptian_user("user-eg"))

    def test_non_egyptian_user_cannot_withdraw(self):
        for code in ("US", "SA", "AE", ""):
            with self.subTest(country_code=code):
                with patch.object(bot, "get_user", return_value={
                    "country_confirmed": True, "country_code": code
                }):
                    self.assertFalse(bot.is_egyptian_user("user"))

    def test_unconfirmed_egyptian_country_cannot_withdraw(self):
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": False, "country_code": "EG"
        }):
            self.assertFalse(bot.is_egyptian_user("user-eg"))

    def test_country_lookup_failure_fails_closed(self):
        with patch.object(bot, "get_user", side_effect=RuntimeError("storage unavailable")):
            self.assertFalse(bot.is_egyptian_user("user"))


    def test_first_country_confirmation_notifies_admin_once(self):
        client = bot.app.test_client()
        class FakeRedis:
            def __init__(self):
                self.values = {}
            def set(self, key, value, nx=False, ex=None):
                if nx and key in self.values:
                    return None
                self.values[key] = value
                return True
            def delete(self, key):
                self.values.pop(key, None)
        fake_redis = FakeRedis()
        with (
            patch.object(bot, "verify_telegram_webapp_init_data", return_value=True),
            patch.object(bot, "get_user", return_value={"country_confirmed": False}),
            patch.object(bot, "save_confirmed_country", return_value=True),
            patch.object(bot, "get_user_currency", return_value="USD"),
            patch.object(bot, "redis", fake_redis),
            patch.object(bot, "REDIS_DOWN", False),
            patch.object(bot, "ADMIN_ID", 999),
            patch.object(bot, "send", return_value=True) as send_message,
        ):
            response = client.post("/country-confirmation", json={
                "init_data": "user=%7B%22id%22%3A%22123%22%2C%22first_name%22%3A%22Test%22%2C%22username%22%3A%22tester%22%7D&hash=x&auth_date=1",
                "country_name": "United States",
                "currency": "USD",
            }, headers={"X-Vercel-IP-Country": "US"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json["ok"])
        admin_calls = [call for call in send_message.call_args_list if call.args[0] == 999]
        self.assertEqual(len(admin_calls), 1)
        self.assertIn("123", admin_calls[0].args[1])
        self.assertIn("United States", admin_calls[0].args[1])

    def test_existing_confirmed_user_does_not_trigger_new_user_alert(self):
        client = bot.app.test_client()
        class FakeRedis:
            def set(self, *args, **kwargs):
                raise AssertionError("notification marker should not be written")
        with (
            patch.object(bot, "verify_telegram_webapp_init_data", return_value=True),
            patch.object(bot, "get_user", return_value={"country_confirmed": True}),
            patch.object(bot, "save_confirmed_country", return_value=True),
            patch.object(bot, "get_user_currency", return_value="USD"),
            patch.object(bot, "redis", FakeRedis()),
            patch.object(bot, "REDIS_DOWN", False),
            patch.object(bot, "ADMIN_ID", 999),
            patch.object(bot, "send", return_value=True) as send_message,
        ):
            response = client.post("/country-confirmation", json={
                "init_data": "user=%7B%22id%22%3A%22123%22%7D&hash=x&auth_date=1",
                "country_name": "United States",
                "currency": "USD",
            }, headers={"X-Vercel-IP-Country": "US"})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(any(call.args[0] == 999 for call in send_message.call_args_list))


class MarketplaceSellingScopeTests(unittest.TestCase):
    def test_scope_defaults_to_egypt_only_when_missing(self):
        class FakeRedis:
            def get(self, key):
                return None
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.get_marketplace_selling_scope(), "egypt_only")

    def test_scope_fails_closed_when_redis_unavailable(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", True):
            self.assertEqual(bot.get_marketplace_selling_scope(), "egypt_only")

    def test_scope_can_be_saved_as_all_and_read_back(self):
        class FakeRedis:
            value = None
            def set(self, key, value):
                self.value = value
            def get(self, key):
                return self.value
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertTrue(bot.save_marketplace_selling_scope("all"))
            self.assertEqual(bot.get_marketplace_selling_scope(), "all")
            self.assertTrue(bot.save_marketplace_selling_scope("egypt_only"))
            self.assertEqual(bot.get_marketplace_selling_scope(), "egypt_only")

    def test_invalid_scope_is_not_saved(self):
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.save_marketplace_selling_scope("worldwide"))

    def test_all_scope_allows_confirmed_non_egyptian_seller(self):
        with (
            patch.object(bot, "is_country_confirmed", return_value=True),
            patch.object(bot, "get_marketplace_selling_scope", return_value="all"),
        ):
            self.assertTrue(bot.can_user_sell("user-us"))

    def test_egypt_only_scope_blocks_non_egyptian_seller(self):
        with (
            patch.object(bot, "is_country_confirmed", return_value=True),
            patch.object(bot, "get_marketplace_selling_scope", return_value="egypt_only"),
            patch.object(bot, "is_egyptian_user", return_value=False),
        ):
            self.assertFalse(bot.can_user_sell("user-us"))

    def test_all_scope_still_requires_country_confirmation(self):
        with (
            patch.object(bot, "is_country_confirmed", return_value=False),
            patch.object(bot, "get_marketplace_selling_scope", return_value="all"),
        ):
            self.assertFalse(bot.can_user_sell("unconfirmed"))
