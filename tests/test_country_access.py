"""Country eligibility tests for seller and withdrawal features."""
import unittest
from unittest.mock import patch

import api.index as bot


class CountryAccessTests(unittest.TestCase):
    def test_confirmed_egyptian_user_can_sell_and_withdraw(self):
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": True, "country_code": "EG"
        }):
            self.assertTrue(bot.is_egyptian_user("user-eg"))

    def test_non_egyptian_user_cannot_sell_or_withdraw(self):
        for code in ("US", "SA", "AE", ""):
            with self.subTest(country_code=code):
                with patch.object(bot, "get_user", return_value={
                    "country_confirmed": True, "country_code": code
                }):
                    self.assertFalse(bot.is_egyptian_user("user"))

    def test_unconfirmed_egyptian_country_is_not_eligible(self):
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": False, "country_code": "EG"
        }):
            self.assertFalse(bot.is_egyptian_user("user-eg"))

    def test_country_lookup_failure_fails_closed(self):
        with patch.object(bot, "get_user", side_effect=RuntimeError("storage unavailable")):
            self.assertFalse(bot.is_egyptian_user("user"))
