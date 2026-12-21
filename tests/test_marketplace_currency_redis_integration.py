"""Redis integration tests for atomic cross-currency marketplace checkout and settlement.

The suite runs only against REDIS_TEST_URL, which must point to a disposable test Redis.
"""
import json
import os
import unittest
from uuid import uuid4

import redis

import api.index as bot


class MarketplaceCurrencyRedisIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.environ.get("REDIS_TEST_URL")
        if not url:
            raise unittest.SkipTest("REDIS_TEST_URL is not configured")
        cls.client = redis.Redis.from_url(url, decode_responses=True)
        cls.client.ping()

    def setUp(self):
        self.prefix = "test:market-currency:" + uuid4().hex
        self.buyer_key = self.prefix + ":buyer"
        self.seller_key = self.prefix + ":seller"
        self.products_key = self.prefix + ":products"
        self.pending_key = self.prefix + ":pending"
        self.marker_key = self.prefix + ":settlement"
        self.commission_key = self.prefix + ":commission:EGP"
        self.ledger_key = self.prefix + ":ledger:EGP"
        self.client.set(self.buyer_key, json.dumps({
            "id": "buyer", "wallet_currency": "USD",
            "topup": 0, "earnings": 5, "held": 0, "orders": []
        }))
        self.client.set(self.seller_key, json.dumps({
            "id": "seller", "wallet_currency": "EGP",
            "topup": 0, "earnings": 0, "held": 0, "orders": []
        }))
        self.client.set(self.products_key, json.dumps([{
            "id": "p1", "name": "Test account", "price": 100,
            "price_currency": "EGP", "stock": 1, "seller": "seller"
        }]))
        self.client.set(self.pending_key, "[]")
        self.addCleanup(self.client.delete, self.buyer_key, self.seller_key,
                        self.products_key, self.pending_key, self.marker_key,
                        self.commission_key, self.ledger_key)

    def purchase(self, *, expected_price="100", seller_id="seller", product_currency="EGP"):
        return self.client.eval(
            bot.MARKETPLACE_PURCHASE_LUA, 4,
            self.buyer_key, self.products_key, self.pending_key, self.seller_key,
            "buyer", "p1", "order-1", "10", "USD", "50", "2026-12-21",
            product_currency, seller_id, expected_price,
        )

    def test_egp_listing_is_reserved_in_usd_and_settled_in_seller_currency(self):
        raw = self.purchase()
        order = json.loads(raw)
        self.assertEqual(order["price"], 2)
        self.assertEqual(order["buyer_currency"], "USD")
        self.assertEqual(order["seller_gross"], 100)
        self.assertEqual(order["seller_currency"], "EGP")
        self.assertEqual(order["fx_rate"], 50)
        buyer = json.loads(self.client.get(self.buyer_key))
        self.assertEqual(buyer["earnings"], 3)
        self.assertEqual(buyer["held"], 2)

        buyer_order = {"name": order["name"], "price": 2, "currency": "USD", "status": "done"}
        settled = self.client.eval(
            bot.MARKETPLACE_SETTLEMENT_LUA, 7,
            self.marker_key, self.buyer_key, self.seller_key,
            self.commission_key, self.ledger_key, self.products_key, self.pending_key,
            "order-1", "done", "100.0", "10.0", "10.0", "90.0",
            json.dumps(buyer_order), "0", "2.0", "2.0", "p1", "seller",
            "2000", "buyer", "EGP", "USD", "50",
        )
        self.assertEqual(settled, 1)
        buyer = json.loads(self.client.get(self.buyer_key))
        seller = json.loads(self.client.get(self.seller_key))
        self.assertEqual(buyer["held"], 0)
        self.assertEqual(seller["earnings"], 90)
        self.assertEqual(float(self.client.get(self.commission_key)), 10)
        ledger = json.loads(self.client.get(self.ledger_key))
        self.assertEqual(ledger[0]["currency"], "EGP")
        self.assertEqual(ledger[0]["buyer_currency"], "USD")
        self.assertIn(json.loads(self.client.get(self.pending_key)), ([], {}))

    def test_changed_listing_price_is_rejected_without_reserving_balance(self):
        self.client.set(self.products_key, json.dumps([{
            "id": "p1", "name": "Test account", "price": 101,
            "price_currency": "EGP", "stock": 1, "seller": "seller"
        }]))
        result = self.purchase(expected_price="100")
        self.assertEqual(result, -9)
        buyer = json.loads(self.client.get(self.buyer_key))
        product = json.loads(self.client.get(self.products_key))[0]
        self.assertEqual(buyer["earnings"], 5)
        self.assertEqual(buyer["held"], 0)
        self.assertEqual(product["stock"], 1)
        self.assertEqual(json.loads(self.client.get(self.pending_key)), [])

    def test_seller_currency_mismatch_is_rejected_without_reservation(self):
        seller = json.loads(self.client.get(self.seller_key))
        seller["wallet_currency"] = "USD"
        self.client.set(self.seller_key, json.dumps(seller))
        result = self.purchase()
        self.assertEqual(result, -7)
        buyer = json.loads(self.client.get(self.buyer_key))
        self.assertEqual(buyer["earnings"], 5)
        self.assertEqual(buyer["held"], 0)

    def test_withdrawal_lua_enforces_admin_scope_and_currency(self):
        user_key = self.prefix + ":withdraw-user"
        pending_key = self.prefix + ":withdraw-pending"
        scope_key = self.prefix + ":withdraw-scope"
        self.addCleanup(self.client.delete, user_key, pending_key, scope_key)

        def submit(country, wallet_currency, scope):
            self.client.set(user_key, json.dumps({
                "id": "withdraw-user", "country_confirmed": True,
                "country_code": country, "wallet_currency": wallet_currency,
                "earnings": 10, "held": 0
            }))
            self.client.set(pending_key, "[]")
            self.client.set(scope_key, scope)
            item = {"oid": "withdraw-" + country + "-" + scope,
                    "uid": "withdraw-user", "amount": 5,
                    "method": "vodafone", "number": "01000000000"}
            return self.client.eval(
                bot.WITHDRAW_SUBMIT_LUA, 3,
                user_key, pending_key, scope_key,
                json.dumps(item), "5"
            )

        self.assertEqual(submit("EG", "EGP", "egypt_only"), 1)
        self.assertEqual(submit("US", "EGP", "egypt_only"), -4)
        self.assertEqual(submit("US", "EGP", "all"), 1)
        self.assertEqual(submit("US", "USD", "all"), -3)

    def test_usd_listing_is_reserved_in_egp_for_egyptian_buyer(self):
        buyer = json.loads(self.client.get(self.buyer_key))
        buyer["wallet_currency"] = "EGP"
        buyer["topup"] = 0
        buyer["earnings"] = 200
        self.client.set(self.buyer_key, json.dumps(buyer))
        seller = json.loads(self.client.get(self.seller_key))
        seller["wallet_currency"] = "USD"
        self.client.set(self.seller_key, json.dumps(seller))
        self.client.set(self.products_key, json.dumps([{
            "id": "p1", "name": "Test account", "price": 2,
            "price_currency": "USD", "stock": 1, "seller": "seller"
        }]))
        raw = self.client.eval(
            bot.MARKETPLACE_PURCHASE_LUA, 4,
            self.buyer_key, self.products_key, self.pending_key, self.seller_key,
            "buyer", "p1", "order-2", "10", "EGP", "50", "2026-12-21",
            "USD", "seller", "2",
        )
        order = json.loads(raw)
        self.assertEqual(order["price"], 100)
        self.assertEqual(order["buyer_currency"], "EGP")
        self.assertEqual(order["seller_gross"], 2)
        self.assertEqual(order["seller_currency"], "USD")


if __name__ == "__main__":
    unittest.main()
