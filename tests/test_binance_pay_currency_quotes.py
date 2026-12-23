import json
import unittest
from contextlib import ExitStack
from unittest.mock import patch

import api.index as bot


class FakeRedis:
    def __init__(self):
        self.args = None

    def eval(self, script, keys=None, args=None):
        self.args = (script, keys, args)
        return 1


class BinancePayCurrencyQuoteTests(unittest.TestCase):
    def make_request(self, currency, amount, rate=None):
        fake = FakeRedis()
        patches = [
            patch.object(bot, "redis", fake),
            patch.object(bot, "REDIS_DOWN", False),
            patch.object(bot, "get_user_currency", return_value=currency),
            patch.object(bot, "get_user", return_value={"country_code": "EG" if currency == "EGP" else "US"}),
            patch.object(bot, "build_binance_pay_client", return_value=type("Client", (), {"configured": True})()),
            patch.object(bot, "get_minimum_topup", return_value=1.0),
            patch.object(bot, "get_usd_egp_rate_cached", return_value={"rate": str(rate)} if rate is not None else None),
        ]
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            ok, error, pending = bot.create_binance_topup_request("customer", amount)
        self.assertTrue(ok, error)
        stored = json.loads(fake.args[2][0])
        return stored

    def test_egp_wallet_uses_live_rate_and_rounds_usdt_up_to_cent(self):
        pending = self.make_request("EGP", "100", rate="54.137")
        self.assertEqual(pending["wallet_currency"], "EGP")
        self.assertEqual(pending["credit_amount"], "100.00")
        self.assertEqual(pending["expected_amount"], "1.84716553")
        self.assertEqual(pending["fx_rate"], "54.137")
        self.assertEqual(pending["country_code"], "EG")

    def test_usd_wallet_maps_one_usd_to_one_usdt_without_egp_quote(self):
        pending = self.make_request("USD", "12.34", rate=None)
        self.assertEqual(pending["wallet_currency"], "USD")
        self.assertEqual(pending["credit_amount"], "12.34")
        self.assertEqual(pending["expected_amount"], "12.34000000")
        self.assertEqual(pending["fx_rate"], "1")
        self.assertEqual(pending["country_code"], "US")

    def test_egp_wallet_fails_closed_when_fx_quote_is_missing(self):
        fake = FakeRedis()
        patches = [
            patch.object(bot, "redis", fake),
            patch.object(bot, "REDIS_DOWN", False),
            patch.object(bot, "get_user_currency", return_value="EGP"),
            patch.object(bot, "build_binance_pay_client", return_value=type("Client", (), {"configured": True})()),
            patch.object(bot, "get_minimum_topup", return_value=1.0),
            patch.object(bot, "get_usd_egp_rate_cached", return_value=None),
        ]
        with ExitStack() as stack:
            for item in patches:
                stack.enter_context(item)
            ok, error, pending = bot.create_binance_topup_request("customer", "100")
        self.assertFalse(ok)
        self.assertEqual(error, "fx_unavailable")
        self.assertIsNone(pending)
        self.assertIsNone(fake.args)


if __name__ == "__main__":
    unittest.main()
