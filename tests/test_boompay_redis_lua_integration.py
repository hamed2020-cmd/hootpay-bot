"""Integration tests for BoomPay Lua scripts against an isolated Redis service.

These tests exercise the exact Lua strings used by the application. They never
connect to production Redis and use a dedicated test database.
"""
import json
import os
import unittest
from uuid import uuid4

import redis

import api.index as bot


class BoomPayRedisLuaIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = os.environ.get("REDIS_TEST_URL")
        if not url:
            raise unittest.SkipTest("REDIS_TEST_URL is not configured")
        cls.client = redis.Redis.from_url(url, decode_responses=True)
        cls.client.ping()

    def setUp(self):
        self.prefix = "test:boompay:" + uuid4().hex
        self.user_key = self.prefix + ":user"
        self.pending_key = self.prefix + ":pending"
        self.catalog_key = self.prefix + ":catalog"
        self.history_key = self.prefix + ":history"
        self.marker_key = self.prefix + ":settlement"
        self.client.set(self.user_key, json.dumps({
            "topup": 100, "earnings": 50, "held": 0, "orders": []
        }))
        self.client.set(self.pending_key, "[]")
        self.client.set(self.catalog_key, json.dumps({"version": "v1"}))
        self.addCleanup(self.client.delete, self.user_key, self.pending_key,
                        self.catalog_key, self.history_key, self.marker_key)

    def reserve(self, oid="order-1"):
        product = {
            "provider_id": "svc-1", "name": "Test service",
            "customer_price_egp": 120, "price_usd": "2.00",
            "fx_rate": "50", "fx_date": "2026-12-20",
            "delivery_type": "account",
        }
        return self.client.eval(
            bot.BOOMPAY_RESERVE_LUA, 3,
            self.user_key, self.pending_key, self.catalog_key,
            "user-1", json.dumps(product), oid, "1000", "v1",
            "idempotency-" + oid, "encrypted-customer-data", "[]",
        )

    def settle(self, oid, action, reference="provider-ref", delivery="secret"):
        return self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 4,
            self.marker_key, self.pending_key, self.user_key, self.history_key,
            oid, action, reference, delivery, "2000",
        )

    def test_rejection_refunds_original_balance_sources_once(self):
        reserved = self.reserve()
        self.assertIsInstance(reserved, str)
        user = json.loads(self.client.get(self.user_key))
        self.assertEqual(user["topup"], 0)
        self.assertEqual(user["earnings"], 30)
        self.assertEqual(user["held"], 120)

        self.assertEqual(self.settle("order-1", "rejected"), 1)
        user = json.loads(self.client.get(self.user_key))
        self.assertEqual(user["topup"], 100)
        self.assertEqual(user["earnings"], 50)
        self.assertEqual(user["held"], 0)
        self.assertEqual(self.settle("order-1", "rejected"), 2)
        self.assertEqual(json.loads(self.client.get(self.history_key))[0]["status"], "rejected")

    def test_completion_moves_order_to_history_and_is_idempotent(self):
        self.reserve()
        self.assertEqual(self.settle("order-1", "completed"), 1)
        user = json.loads(self.client.get(self.user_key))
        self.assertEqual(user["held"], 0)
        self.assertEqual(len(user["orders"]), 1)
        self.assertEqual(user["orders"][0]["status"], "done")
        self.assertEqual(self.settle("order-1", "completed"), 2)
        self.assertEqual(len(json.loads(self.client.get(self.history_key))), 1)

    def test_duplicate_provider_product_is_rejected_without_second_hold(self):
        self.reserve("order-1")
        duplicate = self.reserve("order-2")
        self.assertEqual(duplicate, -2)
        user = json.loads(self.client.get(self.user_key))
        self.assertEqual(user["held"], 120)
        self.assertEqual(len(json.loads(self.client.get(self.pending_key))), 1)

    def test_poll_claim_requires_accepted_order_and_enforces_interval(self):
        self.client.set(self.pending_key, json.dumps([
            {"oid": "accepted-1", "provider_submission_state": "accepted",
             "provider_order_code": "provider-1", "last_polled_at": 100},
            {"oid": "not-accepted", "provider_submission_state": "not_submitted",
             "provider_order_code": "provider-2"},
            {"oid": "missing-code", "provider_submission_state": "accepted"},
        ]))
        keys = [self.pending_key]
        first = self.client.eval(
            bot.BOOMPAY_POLL_LUA, 1, *keys,
            "accepted-1", "claim", "120", "10", ""
        )
        self.assertEqual(json.loads(first)["last_polled_at"], 120)
        too_soon = self.client.eval(
            bot.BOOMPAY_POLL_LUA, 1, *keys,
            "accepted-1", "claim", "125", "10", ""
        )
        self.assertEqual(too_soon, 0)
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_POLL_LUA, 1, *keys,
            "not-accepted", "claim", "200", "10", ""
        ), 0)
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_POLL_LUA, 1, *keys,
            "missing-code", "claim", "200", "10", ""
        ), 0)

    def test_poll_status_update_changes_only_matching_order(self):
        self.client.set(self.pending_key, json.dumps([
            {"oid": "accepted-2", "provider_submission_state": "accepted",
             "provider_order_code": "provider-2"}
        ]))
        result = self.client.eval(
            bot.BOOMPAY_POLL_LUA, 1, self.pending_key,
            "accepted-2", "status", "300", "0", "PAID_PENDING_DELIVERY"
        )
        self.assertEqual(result, 1)
        order = json.loads(self.client.get(self.pending_key))[0]
        self.assertEqual(order["provider_order_status"], "PAID_PENDING_DELIVERY")
        self.assertEqual(order["provider_status_checked_at"], 300)


    def test_settlement_refuses_insufficient_held_balance_without_mutation(self):
        self.reserve()
        user = json.loads(self.client.get(self.user_key))
        user["held"] = 0
        self.client.set(self.user_key, json.dumps(user))

        self.assertEqual(self.settle("order-1", "rejected"), -3)
        user_after = json.loads(self.client.get(self.user_key))
        pending_after = json.loads(self.client.get(self.pending_key))
        self.assertEqual(user_after["topup"], 0)
        self.assertEqual(user_after["earnings"], 30)
        self.assertEqual(user_after["held"], 0)
        self.assertEqual(len(pending_after), 1)
        self.assertIsNone(self.client.get(self.marker_key))
        self.assertIsNone(self.client.get(self.history_key))


if __name__ == "__main__":
    unittest.main()
