"""Redis integration tests for Binance Pay top-up atomicity.

Runs only against REDIS_TEST_URL, which must point to a disposable test Redis.
No Binance requests or real balance credits are made by these tests.
"""
import json
import os
import unittest
from uuid import uuid4

import redis

import api.index as bot


class BinancePayRedisIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.environ.get("REDIS_TEST_URL")
        if not url:
            raise unittest.SkipTest("REDIS_TEST_URL is not configured")
        cls.client = redis.Redis.from_url(url, decode_responses=True)
        cls.client.ping()

    def setUp(self):
        self.prefix = "test:binance-pay:" + uuid4().hex
        self.pending_key = self.prefix + ":pending"
        self.state_key = self.prefix + ":state"
        self.user_key = self.prefix + ":user"
        self.used_key = self.prefix + ":used"
        self.order_id = "binance-order-" + uuid4().hex
        self.request_id = uuid4().hex
        self.pending = {
            "request_id": self.request_id, "uid": "customer",
            "country_code": "EG", "wallet_currency": "EGP", "credit_amount": "125.00", "expected_amount": "2.50",
            "expected_currency": "USDT", "created_at_ms": 1700000000000,
            "expires_at_ms": 1700000000000 + 86400000,
        }
        self.user = {
            "id": "customer", "country_confirmed": True, "country_code": "EG",
            "wallet_currency": "EGP", "wallet_currency_migration_required": False,
            "topup": 10.0, "earnings": 0.0, "held": 0.0, "orders": [],
        }
        self.client.set(self.pending_key, json.dumps(self.pending))
        self.client.set(self.state_key, json.dumps({
            "step": "binance_topup_order_id", "payment_request_id": self.request_id
        }))
        self.client.set(self.user_key, json.dumps(self.user))
        self.addCleanup(
            self.client.delete, self.pending_key, self.state_key,
            self.user_key, self.used_key,
        )

    def credit(self, pending_key=None, state_key=None, user_key=None, used_key=None):
        ledger = {
            "order_id": self.order_id, "uid": "customer",
            "request_id": self.request_id, "wallet_currency": "EGP", "credit_amount": "125.00",
        }
        return self.client.eval(
            bot.BINANCE_TOPUP_CREDIT_LUA, 4,
            pending_key or self.pending_key, used_key or self.used_key,
            user_key or self.user_key, state_key or self.state_key,
            self.request_id, json.dumps(ledger),
        )

    def test_credit_is_atomic_and_repeated_attempt_cannot_credit_twice(self):
        self.assertEqual(self.credit(), 1)
        stored_user = json.loads(self.client.get(self.user_key))
        self.assertEqual(stored_user["topup"], 135.0)
        self.assertIsNotNone(self.client.get(self.used_key))
        self.assertIsNone(self.client.get(self.pending_key))
        self.assertIsNone(self.client.get(self.state_key))
        self.assertEqual(self.credit(), -1)
        self.assertEqual(json.loads(self.client.get(self.user_key))["topup"], 135.0)

    def test_same_order_id_cannot_credit_a_second_users_wallet(self):
        self.assertEqual(self.credit(), 1)
        second_pending = self.prefix + ":second-pending"
        second_state = self.prefix + ":second-state"
        second_user = self.prefix + ":second-user"
        self.addCleanup(self.client.delete, second_pending, second_state, second_user)
        pending = dict(self.pending, uid="second-customer", request_id=uuid4().hex)
        user = dict(self.user, id="second-customer", topup=50.0)
        self.client.set(second_pending, json.dumps(pending))
        self.client.set(second_state, json.dumps({"step": "binance_topup_order_id"}))
        self.client.set(second_user, json.dumps(user))
        ledger = {"order_id": self.order_id, "uid": "second-customer"}
        result = self.client.eval(
            bot.BINANCE_TOPUP_CREDIT_LUA, 4,
            second_pending, self.used_key, second_user, second_state,
            pending["request_id"], json.dumps(ledger),
        )
        self.assertEqual(result, 2)
        self.assertEqual(json.loads(self.client.get(second_user))["topup"], 50.0)
        self.assertIsNotNone(self.client.get(second_pending))

    def test_unconfirmed_or_wrong_currency_wallet_fails_closed(self):
        user = dict(self.user, country_confirmed=False)
        self.client.set(self.user_key, json.dumps(user))
        self.assertEqual(self.credit(), -4)
        self.assertEqual(json.loads(self.client.get(self.user_key))["topup"], 10.0)
        self.assertIsNotNone(self.client.get(self.pending_key))
        user.update(country_confirmed=True, wallet_currency="USD")
        self.client.set(self.user_key, json.dumps(user))
        self.assertEqual(self.credit(), -4)
        self.assertEqual(json.loads(self.client.get(self.user_key))["topup"], 10.0)

    def test_usd_wallet_receives_usd_credit_after_usdt_payment(self):
        pending = dict(self.pending, country_code="US", wallet_currency="USD", credit_amount="25.00")
        user = dict(self.user, country_code="US", wallet_currency="USD", topup=7.0)
        self.client.set(self.pending_key, json.dumps(pending))
        self.client.set(self.user_key, json.dumps(user))
        self.assertEqual(self.credit(), 1)
        stored_user = json.loads(self.client.get(self.user_key))
        self.assertEqual(stored_user["topup"], 32.0)
        self.assertEqual(stored_user["wallet_currency"], "USD")

    def test_expired_request_cleanup_only_deletes_the_matching_request(self):
        replacement = dict(self.pending, request_id=uuid4().hex)
        self.client.set(self.pending_key, json.dumps(replacement))
        self.assertEqual(self.client.eval(
            bot.BINANCE_TOPUP_EXPIRE_LUA, 2,
            self.pending_key, self.state_key, self.request_id,
        ), 0)
        self.assertIsNotNone(self.client.get(self.pending_key))
        self.assertEqual(self.client.eval(
            bot.BINANCE_TOPUP_EXPIRE_LUA, 2,
            self.pending_key, self.state_key, replacement["request_id"],
        ), 1)
        self.assertIsNone(self.client.get(self.pending_key))
        self.assertIsNone(self.client.get(self.state_key))

    def test_pending_creation_uses_atomic_set_nx(self):
        pending = json.dumps(self.pending)
        state = json.dumps({"step": "binance_topup_order_id"})
        result = self.client.eval(
            bot.BINANCE_TOPUP_CREATE_LUA, 2,
            self.prefix + ":new-pending", self.prefix + ":new-state",
            pending, state, 86400,
        )
        self.addCleanup(self.client.delete, self.prefix + ":new-pending", self.prefix + ":new-state")
        self.assertEqual(result, 1)
        self.assertEqual(self.client.eval(
            bot.BINANCE_TOPUP_CREATE_LUA, 2,
            self.prefix + ":new-pending", self.prefix + ":new-state",
            pending, state, 86400,
        ), 2)


if __name__ == "__main__":
    unittest.main()
