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
            "id": "buyer", "country_confirmed": True, "country_code": "US", "wallet_currency": "USD",
            "topup": 0, "earnings": 5, "held": 0, "orders": []
        }))
        self.client.set(self.seller_key, json.dumps({
            "id": "seller", "country_confirmed": True, "country_code": "EG", "wallet_currency": "EGP",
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

    def test_topup_submit_rejects_amount_below_configured_currency_minimum(self):
        pending_key = self.prefix + ":topup-pending"
        egp_min_key = self.prefix + ":minimum:EGP"
        usd_min_key = self.prefix + ":minimum:USD"
        history_key = "hootpay:financial:history:customer"
        self.addCleanup(self.client.delete, pending_key, egp_min_key, usd_min_key, history_key)
        self.client.set(egp_min_key, "75")
        def submit(amount, currency, proof):
            item = {"uid": "customer", "amount": amount, "currency": currency,
                    "method": "test", "proof": proof}
            return self.client.eval(
                bot.TOPUP_SUBMIT_LUA, 2, pending_key,
                egp_min_key if currency == "EGP" else usd_min_key,
                json.dumps(item),
            )
        self.assertEqual(submit(50, "EGP", "egp-low"), -3)
        self.assertEqual(submit(75, "EGP", "egp-valid"), 1)
        self.assertEqual(submit(0.5, "USD", "usd-low"), -3)
        self.assertEqual(submit(1, "USD", "usd-valid"), 1)
        self.assertEqual(submit("nan", "EGP", "egp-nan"), -3)
        self.assertEqual(submit("inf", "EGP", "egp-infinite"), -3)
        history = json.loads(self.client.get(history_key))
        self.assertEqual(len(history), 2)
        self.assertTrue(all(item["status"] == "pending" for item in history))
        self.assertTrue(all("proof" not in item for item in history))

    def test_regular_platform_product_sales_are_tracked_only_after_successful_settlement(self):
        user_key = self.prefix + ":regular-buyer"
        pending_key = self.prefix + ":regular-pending"
        products_key = self.prefix + ":regular-products"
        marker_key = self.prefix + ":regular-marker"
        sales_key = self.prefix + ":regular-sales:USD"
        commission_key = self.prefix + ":regular-commission:USD"
        self.addCleanup(self.client.delete, user_key, pending_key, products_key,
                        marker_key, sales_key, commission_key)
        self.client.set(user_key, json.dumps({
            "wallet_currency": "USD", "held": 12, "topup": 0,
            "earnings": 0, "orders": []
        }))
        self.client.set(pending_key, json.dumps([{
            "oid": "regular-order", "uid": "regular-buyer", "pid": "service-1",
            "name": "Platform service", "price": 12, "buyer_currency": "USD",
            "use_top": 12, "use_earn": 0
        }]))
        self.client.set(products_key, json.dumps([{"id": "service-1", "stock": 0}]))
        result = self.client.eval(
            bot.REGULAR_ORDER_SETTLEMENT_LUA, 6,
            marker_key, pending_key, user_key, products_key, sales_key, commission_key,
            "regular-order", "done", "", "", "regular-buyer", "service-1", "12", "10"
        )
        self.assertEqual(result, 1)
        self.assertEqual(float(self.client.get(sales_key)), 12)
        self.assertEqual(float(self.client.get(commission_key)), 1.2)
        self.assertEqual(self.client.eval(
            bot.REGULAR_ORDER_SETTLEMENT_LUA, 6,
            marker_key, pending_key, user_key, products_key, sales_key, commission_key,
            "regular-order", "done", "", "", "regular-buyer", "service-1", "12", "10"
        ), 2)
        self.assertEqual(float(self.client.get(sales_key)), 12)
        self.assertEqual(float(self.client.get(commission_key)), 1.2)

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

    def test_settlement_rejects_wallets_that_are_no_longer_financially_eligible(self):
        order = self.account_purchase(now=1000)
        buyer = json.loads(self.client.get(self.buyer_key))
        buyer["wallet_currency_migration_required"] = True
        self.client.set(self.buyer_key, json.dumps(buyer))
        self.assertEqual(self.settle_account(order, now=87400), -7)
        buyer["wallet_currency_migration_required"] = False
        self.client.set(self.buyer_key, json.dumps(buyer))

        seller = json.loads(self.client.get(self.seller_key))
        seller["country_confirmed"] = False
        self.client.set(self.seller_key, json.dumps(seller))
        self.assertEqual(self.settle_account(order, now=87400), -6)

        buyer = json.loads(self.client.get(self.buyer_key))
        seller = json.loads(self.client.get(self.seller_key))
        self.assertEqual(buyer["held"], 2)
        self.assertEqual(seller["earnings"], 0)
        self.assertEqual(len(json.loads(self.client.get(self.pending_key))), 1)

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
        seller["country_code"] = "US"
        seller["wallet_currency"] = "USD"
        self.client.set(self.seller_key, json.dumps(seller))
        result = self.purchase()
        self.assertEqual(result, -7)
        buyer = json.loads(self.client.get(self.buyer_key))
        self.assertEqual(buyer["earnings"], 5)
        self.assertEqual(buyer["held"], 0)

    def test_purchase_rejects_unconfirmed_or_migration_required_buyer_atomically(self):
        original = json.loads(self.client.get(self.buyer_key))
        for field, value in (("country_confirmed", False),
                             ("wallet_currency_migration_required", True)):
            with self.subTest(field=field):
                buyer = dict(original)
                buyer[field] = value
                self.client.set(self.buyer_key, json.dumps(buyer))
                result = self.purchase()
                self.assertEqual(result, -7)
                stored = json.loads(self.client.get(self.buyer_key))
                product = json.loads(self.client.get(self.products_key))[0]
                self.assertEqual(stored["held"], 0)
                self.assertEqual(stored["earnings"], 5)
                self.assertEqual(product["stock"], 1)
                self.assertEqual(json.loads(self.client.get(self.pending_key)), [])
        self.client.set(self.buyer_key, json.dumps(original))

    def test_purchase_rejects_unconfirmed_or_migration_required_seller_atomically(self):
        original = json.loads(self.client.get(self.seller_key))
        for field, value in (("country_confirmed", False),
                             ("wallet_currency_migration_required", True)):
            with self.subTest(field=field):
                seller = dict(original)
                seller[field] = value
                self.client.set(self.seller_key, json.dumps(seller))
                result = self.purchase()
                self.assertEqual(result, -7)
                buyer = json.loads(self.client.get(self.buyer_key))
                product = json.loads(self.client.get(self.products_key))[0]
                self.assertEqual(buyer["held"], 0)
                self.assertEqual(buyer["earnings"], 5)
                self.assertEqual(product["stock"], 1)
                self.assertEqual(json.loads(self.client.get(self.pending_key)), [])
        self.client.set(self.seller_key, json.dumps(original))

    def test_purchase_rejects_wallet_currency_that_conflicts_with_country(self):
        buyer = json.loads(self.client.get(self.buyer_key))
        buyer["country_code"] = "EG"
        self.client.set(self.buyer_key, json.dumps(buyer))
        self.assertEqual(self.purchase(), -7)
        self.assertEqual(json.loads(self.client.get(self.buyer_key))["held"], 0)

        buyer["country_code"] = "US"
        self.client.set(self.buyer_key, json.dumps(buyer))
        seller = json.loads(self.client.get(self.seller_key))
        seller["country_code"] = "US"
        self.client.set(self.seller_key, json.dumps(seller))
        self.assertEqual(self.purchase(), -7)
        self.assertEqual(json.loads(self.client.get(self.buyer_key))["held"], 0)

    def account_purchase(self, order_id="account-order", now=1000):
        self.client.set(self.products_key, json.dumps([{
            "id": "p1", "name": "Facebook account", "price": 100,
            "price_currency": "EGP", "stock": 1, "seller": "seller",
            "seller_platform": "Facebook", "account_code": "ACC-123",
            "account_credentials_enc": "encrypted-credentials"
        }]))
        raw = self.client.eval(
            bot.MARKETPLACE_PURCHASE_LUA, 4,
            self.buyer_key, self.products_key, self.pending_key, self.seller_key,
            "buyer", "p1", order_id, "10", "USD", "50", "2026-12-21",
            "EGP", "seller", "100", str(now),
        )
        return json.loads(raw)

    def settle_account(self, order, action="done", now=87400, force="0"):
        gross = float(order["seller_gross"])
        buyer_amount = float(order["price"])
        fee = round(gross * 0.10, 2)
        seller_net = round(gross - fee, 2)
        buyer_order = {
            "name": order["name"], "price": buyer_amount, "currency": "USD",
            "status": "done", "account_sale": True,
            "account_code": order["account_code"],
            "account_delivery_enc": order["account_delivery_enc"],
        }
        return self.client.eval(
            bot.MARKETPLACE_SETTLEMENT_LUA, 7,
            self.marker_key, self.buyer_key, self.seller_key,
            self.commission_key, self.ledger_key, self.products_key, self.pending_key,
            order["oid"], action, str(gross), "10", str(fee), str(seller_net),
            json.dumps(buyer_order), str(order["use_top"]), str(order["use_earn"]),
            str(buyer_amount), order["pid"], order["seller"], str(now),
            order["uid"], order["seller_currency"], order["buyer_currency"],
            str(order["fx_rate"]), force,
        )

    def test_account_escrow_blocks_release_before_24_hours(self):
        order = self.account_purchase(now=1000)
        self.assertTrue(order["account_sale"])
        self.assertEqual(order["escrow_until"], 87400)
        self.assertEqual(order["escrow_status"], "held")
        self.assertEqual(self.settle_account(order, now=87400 - 1), -9)
        buyer = json.loads(self.client.get(self.buyer_key))
        seller = json.loads(self.client.get(self.seller_key))
        self.assertEqual(buyer["held"], 2)
        self.assertEqual(seller["earnings"], 0)
        self.assertEqual(len(json.loads(self.client.get(self.pending_key))), 1)

    def test_account_dispute_atomically_blocks_automatic_release_until_admin_resolution(self):
        order = self.account_purchase(now=1000)
        reported = self.client.eval(
            bot.MARKETPLACE_ACCOUNT_DISPUTE_LUA, 1, self.pending_key,
            order["oid"], "buyer", "2000",
        )
        self.assertEqual(reported, 1)
        self.assertEqual(self.settle_account(order, now=90000), -8)
        resolved = self.client.eval(
            bot.MARKETPLACE_ACCOUNT_DISPUTE_RESOLVE_LUA, 1, self.pending_key,
            order["oid"],
        )
        self.assertEqual(resolved, 1)
        self.assertEqual(self.settle_account(order, now=87400 - 1), -9)
        self.assertEqual(self.settle_account(order, now=87400), 1)
        buyer = json.loads(self.client.get(self.buyer_key))
        seller = json.loads(self.client.get(self.seller_key))
        self.assertEqual(buyer["held"], 0)
        self.assertEqual(seller["earnings"], 90)
        self.assertEqual(buyer["orders"][0]["account_delivery_enc"], "encrypted-credentials")

    def test_failed_escrow_schedule_refund_restores_unsold_listing(self):
        order = self.account_purchase(now=1000)
        self.assertEqual(self.settle_account(order, action="rejected", now=1001, force="1"), 1)
        buyer = json.loads(self.client.get(self.buyer_key))
        product = json.loads(self.client.get(self.products_key))[0]
        self.assertEqual(buyer["held"], 0)
        self.assertEqual(buyer["earnings"], 5)
        self.assertEqual(product["stock"], 1)

    def test_disputed_account_refund_does_not_restock_exposed_credentials(self):
        order = self.account_purchase(now=1000)
        self.assertEqual(self.client.eval(
            bot.MARKETPLACE_ACCOUNT_DISPUTE_LUA, 1, self.pending_key,
            order["oid"], "buyer", "2000",
        ), 1)
        self.assertEqual(self.settle_account(order, action="rejected", now=3000, force="1"), 1)
        buyer = json.loads(self.client.get(self.buyer_key))
        product = json.loads(self.client.get(self.products_key))[0]
        self.assertEqual(buyer["held"], 0)
        self.assertEqual(buyer["earnings"], 5)
        self.assertEqual(product["stock"], 0)

    def test_seller_delete_lua_rejects_another_sellers_account(self):
        self.client.set(self.products_key, json.dumps([{
            "id": "seller-account", "seller": "seller", "cat": "Facebook", "stock": 1
        }]))
        result = self.client.eval(
            bot.PRODUCT_DELETE_LUA, 2,
            self.products_key, self.pending_key,
            "id", "seller-account", "not-the-owner",
        )
        self.assertEqual(result, -2)
        products = json.loads(self.client.get(self.products_key))
        self.assertEqual(len(products), 1)
        self.assertEqual(products[0]["seller"], "seller")

    def test_withdrawal_lua_enforces_admin_scope_currency_and_amount_rules(self):
        user_key = self.prefix + ":withdraw-user"
        pending_key = self.prefix + ":withdraw-pending"
        scope_key = self.prefix + ":withdraw-scope"
        history_key = "hootpay:financial:history:withdraw-user"
        self.addCleanup(self.client.delete, user_key, pending_key, scope_key, history_key)

        def submit(country, wallet_currency, scope, amount=100, earnings=150):
            self.client.set(user_key, json.dumps({
                "id": "withdraw-user", "country_confirmed": True,
                "country_code": country, "wallet_currency": wallet_currency,
                "earnings": earnings, "held": 0
            }))
            self.client.set(pending_key, "[]")
            self.client.set(scope_key, scope)
            item = {"oid": "withdraw-" + country + "-" + scope + "-" + str(amount),
                    "uid": "withdraw-user", "amount": amount,
                    "method": "vodafone", "number": "01000000000"}
            return self.client.eval(
                bot.WITHDRAW_SUBMIT_LUA, 3,
                user_key, pending_key, scope_key,
                json.dumps(item), str(amount)
            )

        self.assertEqual(submit("EG", "EGP", "egypt_only"), 1)
        self.assertEqual(json.loads(self.client.get(user_key))["earnings"], 50)
        self.assertEqual(submit("EG", "EGP", "all", 200, earnings=150), -2)
        self.assertEqual(json.loads(self.client.get(user_key))["earnings"], 150)
        self.assertEqual(json.loads(self.client.get(pending_key)), [])
        self.assertEqual(submit("US", "EGP", "egypt_only"), -4)
        self.assertEqual(submit("US", "EGP", "all"), -3)
        self.assertEqual(submit("US", "USD", "all"), -3)

        for invalid in (99, 150, 175, 199, 201, 250, 299, 100.5, 0, "nan", "inf"):
            self.assertEqual(submit("EG", "EGP", "all", invalid), -5)
            self.assertEqual(json.loads(self.client.get(user_key))["earnings"], 150)
            self.assertEqual(json.loads(self.client.get(pending_key)), [])

        for valid in (100, 200, 300, 400):
            self.assertEqual(submit("EG", "EGP", "all", valid, earnings=500), 1)
            saved = json.loads(self.client.get(pending_key))
            self.assertEqual(saved[0]["amount"], valid)
        history = json.loads(self.client.get(history_key))
        self.assertEqual(len(history), 5)
        self.assertTrue(all(item["status"] == "pending" for item in history))
        self.assertTrue(all("number" not in item for item in history))

        self.client.set(user_key, json.dumps({
            "id": "withdraw-user", "country_confirmed": True,
            "country_code": "EG", "wallet_currency": "EGP",
            "wallet_currency_migration_required": True,
            "earnings": 150, "held": 0
        }))
        self.client.set(pending_key, "[]")
        self.client.set(scope_key, "all")
        item = {"oid": "withdraw-migrating", "uid": "withdraw-user",
                "amount": 100, "method": "vodafone", "number": "01000000000"}
        result = self.client.eval(
            bot.WITHDRAW_SUBMIT_LUA, 3,
            user_key, pending_key, scope_key, json.dumps(item), "100"
        )
        self.assertEqual(result, -3)
        self.assertEqual(json.loads(self.client.get(user_key))["earnings"], 150)


    def test_financial_review_rejects_topup_for_unconfirmed_or_migrating_wallet(self):
        user_key = self.prefix + ":review-user"
        pending_key = self.prefix + ":review-topups"
        marker_key = self.prefix + ":review-marker"
        self.addCleanup(self.client.delete, user_key, pending_key, marker_key)
        for country_confirmed, migration_required in ((False, False), (True, True)):
            self.client.set(user_key, json.dumps({
                "id": "review-user", "country_confirmed": country_confirmed,
                "country_code": "EG", "wallet_currency": "EGP",
                "wallet_currency_migration_required": migration_required,
                "topup": 0, "earnings": 0, "held": 0, "orders": []
            }))
            self.client.set(pending_key, json.dumps([{
                "oid": "topup-review", "uid": "review-user", "amount": 20
            }]))
            result = self.client.eval(
                bot.FINANCIAL_REVIEW_LUA, 3,
                marker_key, pending_key, user_key,
                "topup-review", "approve", "topup"
            )
            self.assertEqual(result, -2)
            self.assertEqual(json.loads(self.client.get(user_key))["topup"], 0)
            self.assertEqual(len(json.loads(self.client.get(pending_key))), 1)


    def test_financial_review_updates_private_history_after_approval(self):
        user_key = self.prefix + ":history-review-user"
        pending_key = self.prefix + ":history-review-pending"
        marker_key = self.prefix + ":history-review-marker"
        history_key = "hootpay:financial:history:history-review-user"
        self.addCleanup(self.client.delete, user_key, pending_key, marker_key, history_key)
        self.client.set(user_key, json.dumps({
            "id": "history-review-user", "country_confirmed": True,
            "country_code": "EG", "wallet_currency": "EGP",
            "topup": 0, "earnings": 0, "held": 0, "orders": []
        }))
        self.client.set(pending_key, json.dumps([{
            "oid": "topup-approved-1", "uid": "history-review-user",
            "amount": 125, "currency": "EGP", "method": "vodafone",
            "proof": "PRIVATE_PROOF"
        }]))
        result = self.client.eval(
            bot.FINANCIAL_REVIEW_LUA, 3,
            marker_key, pending_key, user_key,
            "topup-approved-1", "approve", "topup"
        )
        self.assertEqual(result, 1)
        self.assertEqual(json.loads(self.client.get(user_key))["topup"], 125)
        history = json.loads(self.client.get(history_key))
        self.assertEqual(history[0]["status"], "approved")
        self.assertEqual(history[0]["oid"], "topup-approved-1")
        self.assertNotIn("proof", history[0])

    def test_usd_listing_is_reserved_in_egp_for_egyptian_buyer(self):
        buyer = json.loads(self.client.get(self.buyer_key))
        buyer["country_code"] = "EG"
        buyer["wallet_currency"] = "EGP"
        buyer["topup"] = 0
        buyer["earnings"] = 200
        self.client.set(self.buyer_key, json.dumps(buyer))
        seller = json.loads(self.client.get(self.seller_key))
        seller["country_code"] = "US"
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
