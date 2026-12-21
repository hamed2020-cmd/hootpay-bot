"""Integration tests for BoomPay Lua scripts against an isolated Redis service.

# This suite runs only against the disposable Redis service configured in CI.

These tests exercise the exact Lua strings used by the application. They never
connect to production Redis and use a dedicated test database.
"""
import json
import os
import unittest
from unittest.mock import patch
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
        self.profit_key = self.prefix + ":profit"
        self.marker_key = self.prefix + ":settlement"
        self.client.set(self.user_key, json.dumps({
            "topup": 100, "earnings": 50, "held": 0, "orders": [],
            "wallet_currency": "EGP"
        }))
        self.client.set(self.pending_key, "[]")
        self.client.set(self.catalog_key, json.dumps({"version": "v1"}))
        self.addCleanup(self.client.delete, self.user_key, self.pending_key,
                        self.catalog_key, self.history_key, self.profit_key, self.marker_key)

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
            "EGP", "1", "",
        )

    def settle(self, oid, action, reference="provider-ref", delivery="secret"):
        return self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key, self.profit_key,
            oid, action, reference, delivery, "2000", "manual",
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

    def test_completed_boompay_order_is_counted_as_realized_profit_once(self):
        self.reserve()
        self.assertEqual(self.settle("order-1", "completed"), 1)
        history = json.loads(self.client.get(self.history_key))
        self.assertEqual(history[0]["provider"], "boompay")
        self.assertEqual(history[0]["provider_usd"], "2.00")
        self.assertEqual(history[0]["fx_rate"], "50")
        self.assertEqual(history[0]["price"], 120)

        def fake_db_get(key, default=None):
            return history if key == bot.BOOMPAY_HISTORY_KEY else default

        with patch.object(bot, "db_get", side_effect=fake_db_get):
            totals, count, unclassified = bot.get_boompay_profit_totals()
        self.assertEqual(totals, {"EGP": 20.0, "USD": 0.0})
        self.assertEqual(count, 1)
        self.assertEqual(unclassified, 0)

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

    def test_submission_claim_and_uncertain_retry_reuse_same_idempotency_key(self):
        mode_key = "hootpay:settings:boompay_fulfillment_mode"
        self.client.set(mode_key, "automatic")
        self.addCleanup(self.client.delete, mode_key)
        self.client.set(self.pending_key, json.dumps([{
            "oid": "submit-1",
            "provider_idempotency_key": "stable-provider-key-123",
            "provider_submission_state": "not_submitted",
            "provider_submission_attempts": 0,
        }]))

        first = self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "submit-1", "claim", "1000", "", ""
        )
        first_order = json.loads(first)
        self.assertEqual(first_order["provider_submission_state"], "submitting")
        self.assertEqual(first_order["provider_idempotency_key"], "stable-provider-key-123")
        self.assertEqual(first_order["provider_submission_attempts"], 1)

        # A concurrent worker cannot claim while the first POST is still active.
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "submit-1", "claim", "1050", "", ""
        ), -2)

        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "submit-1", "uncertain", "1060", "", ""
        ), 1)
        # The uncertainty cooldown prevents an immediate duplicate POST.
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "submit-1", "claim", "1089", "", ""
        ), -2)

        # A later retry is allowed only with the original persisted key.
        retry = self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "submit-1", "claim", "1090", "", ""
        )
        retry_order = json.loads(retry)
        self.assertEqual(retry_order["provider_submission_state"], "submitting")
        self.assertEqual(retry_order["provider_idempotency_key"], "stable-provider-key-123")
        self.assertEqual(retry_order["provider_submission_attempts"], 2)

    def test_submission_claim_requires_automatic_mode_and_rejects_terminal_states(self):
        mode_key = "hootpay:settings:boompay_fulfillment_mode"
        self.client.set(mode_key, "manual")
        self.addCleanup(self.client.delete, mode_key)
        self.client.set(self.pending_key, json.dumps([
            {"oid": "manual-order", "provider_idempotency_key": "stable-manual-key",
             "provider_submission_state": "not_submitted"},
            {"oid": "blocked-order", "provider_idempotency_key": "stable-blocked-key",
             "provider_submission_state": "blocked"},
        ]))
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "manual-order", "claim", "2000", "", ""
        ), -4)

        self.client.set(mode_key, "automatic")
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "blocked-order", "claim", "2000", "", ""
        ), -3)

    def test_submission_acceptance_is_idempotent_and_cannot_be_reverted_to_uncertain(self):
        mode_key = "hootpay:settings:boompay_fulfillment_mode"
        self.client.set(mode_key, "automatic")
        self.addCleanup(self.client.delete, mode_key)
        self.client.set(self.pending_key, json.dumps([{
            "oid": "accepted-order",
            "provider_idempotency_key": "stable-accepted-key",
            "provider_submission_state": "submitting",
        }]))
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "accepted-order", "accepted", "3000", "BP-123", "QUEUED"
        ), 1)
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "accepted-order", "accepted", "3010", "BP-123", "QUEUED"
        ), 2)
        self.assertEqual(self.client.eval(
            bot.BOOMPAY_SUBMISSION_LUA, 2, self.pending_key, mode_key,
            "accepted-order", "uncertain", "3020", "", ""
        ), 2)
        order = json.loads(self.client.get(self.pending_key))[0]
        self.assertEqual(order["provider_submission_state"], "accepted")
        self.assertEqual(order["provider_order_code"], "BP-123")
        self.assertEqual(order["provider_order_status"], "QUEUED")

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


    def test_system_completion_requires_matching_provider_code_and_completed_status(self):
        self.reserve()
        pending = json.loads(self.client.get(self.pending_key))
        pending[0]["provider_submission_state"] = "accepted"
        pending[0]["provider_order_code"] = "BP-123"
        pending[0]["provider_order_status"] = "COMPLETED"
        self.client.set(self.pending_key, json.dumps(pending))

        result = self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
            "order-1", "completed", "BP-123", "encrypted-delivery",
            "2000", "system", "BP-123",
        )
        self.assertEqual(result, 1)
        user = json.loads(self.client.get(self.user_key))
        history = json.loads(self.client.get(self.history_key))
        self.assertEqual(user["held"], 0)
        self.assertEqual(len(user["orders"]), 1)
        self.assertEqual(history[0]["provider_order_code"], "BP-123")

    def test_definite_initial_qstash_rejection_can_refund_before_provider_submission(self):
        self.reserve()
        result = self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
            "order-1", "rejected", "QSTASH_INITIAL_SCHEDULE_REJECTED",
            "", "2000", "system", "",
        )
        self.assertEqual(result, 1)
        user = json.loads(self.client.get(self.user_key))
        self.assertEqual(user["held"], 0)
        self.assertEqual(user["topup"], 100)
        self.assertEqual(user["earnings"], 50)

    def test_system_settlement_requires_matching_accepted_provider_order_and_status(self):
        self.reserve()
        pending = json.loads(self.client.get(self.pending_key))
        pending[0]["provider_submission_state"] = "accepted"
        pending[0]["provider_order_code"] = "BP-123"
        pending[0]["provider_order_status"] = "FAILED"
        self.client.set(self.pending_key, json.dumps(pending))

        wrong_code = self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
            "order-1", "rejected", "FAILED", "", "2000", "system", "BP-OTHER",
        )
        self.assertEqual(wrong_code, -5)
        wrong_status = self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
            "order-1", "completed", "BP-123", "encrypted-delivery", "2000", "system", "BP-123",
        )
        self.assertEqual(wrong_status, -4)
        correct = self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
            "order-1", "rejected", "FAILED", "", "2000", "system", "BP-123",
        )
        self.assertEqual(correct, 1)
        user = json.loads(self.client.get(self.user_key))
        self.assertEqual(user["held"], 0)
        self.assertEqual(user["topup"], 100)
        self.assertEqual(user["earnings"], 50)

    def test_manual_settlement_is_blocked_for_submitted_or_uncertain_provider_orders(self):
        for state in ("submitting", "uncertain", "accepted"):
            with self.subTest(state=state):
                self.reserve()
                pending = json.loads(self.client.get(self.pending_key))
                pending[0]["provider_submission_state"] = state
                pending[0]["provider_order_code"] = "BP-123"
                self.client.set(self.pending_key, json.dumps(pending))

                self.assertEqual(
                    self.client.eval(
                        bot.BOOMPAY_SETTLE_LUA, 5,
                        self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
                        "order-1", "rejected", "manual-refund", "", "2000", "manual",
                    ),
                    -4,
                )
                user = json.loads(self.client.get(self.user_key))
                pending_after = json.loads(self.client.get(self.pending_key))
                self.assertEqual(user["held"], 120)
                self.assertEqual(user["topup"], 0)
                self.assertEqual(user["earnings"], 30)
                self.assertEqual(pending_after[0]["provider_submission_state"], state)
                self.assertIsNone(self.client.get(self.marker_key))
                self.assertIsNone(self.client.get(self.history_key))
                self.client.set(self.pending_key, "[]")
                self.client.set(self.user_key, json.dumps({
                    "topup": 100, "earnings": 50, "held": 0, "orders": [],
                    "wallet_currency": "EGP"
                }))

    def test_manual_refund_is_allowed_only_after_provider_confirms_failed_or_cancelled(self):
        for status in ("FAILED", "CANCELLED"):
            with self.subTest(status=status):
                self.reserve()
                pending = json.loads(self.client.get(self.pending_key))
                pending[0]["provider_submission_state"] = "accepted"
                pending[0]["provider_order_code"] = "BP-123"
                pending[0]["provider_order_status"] = status
                self.client.set(self.pending_key, json.dumps(pending))
                result = self.client.eval(
                    bot.BOOMPAY_SETTLE_LUA, 5,
                    self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
                    "order-1", "rejected", "manual-confirmed-" + status, "", "2000", "manual",
                )
                self.assertEqual(result, 1)
                user = json.loads(self.client.get(self.user_key))
                history = json.loads(self.client.get(self.history_key))
                self.assertEqual(user["held"], 0)
                self.assertEqual(user["topup"], 100)
                self.assertEqual(user["earnings"], 50)
                self.assertEqual(history[0]["status"], "rejected")
                self.assertEqual(history[0]["reason"], "manual-confirmed-" + status)
                self.client.set(self.pending_key, "[]")
                self.client.set(self.user_key, json.dumps({
                    "topup": 100, "earnings": 50, "held": 0, "orders": [],
                    "wallet_currency": "EGP"
                }))
                self.client.delete(self.marker_key, self.history_key)

    def test_manual_completion_requires_exact_provider_reference(self):
        self.reserve()
        pending = json.loads(self.client.get(self.pending_key))
        pending[0]["provider_submission_state"] = "accepted"
        pending[0]["provider_order_code"] = "BP-123"
        pending[0]["provider_order_status"] = "COMPLETED"
        self.client.set(self.pending_key, json.dumps(pending))

        result = self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
            "order-1", "completed", "BP-WRONG", "encrypted-delivery", "2000", "manual",
        )
        self.assertEqual(result, -5)
        user = json.loads(self.client.get(self.user_key))
        pending_after = json.loads(self.client.get(self.pending_key))
        self.assertEqual(user["held"], 120)
        self.assertEqual(user["topup"], 0)
        self.assertEqual(user["earnings"], 30)
        self.assertEqual(pending_after[0]["provider_order_status"], "COMPLETED")
        self.assertIsNone(self.client.get(self.marker_key))
        self.assertIsNone(self.client.get(self.history_key))

    def test_manual_completion_can_record_delivery_after_provider_confirms_completed(self):
        self.reserve()
        pending = json.loads(self.client.get(self.pending_key))
        pending[0]["provider_submission_state"] = "accepted"
        pending[0]["provider_order_code"] = "BP-123"
        pending[0]["provider_order_status"] = "COMPLETED"
        self.client.set(self.pending_key, json.dumps(pending))

        result = self.client.eval(
            bot.BOOMPAY_SETTLE_LUA, 5,
            self.marker_key, self.pending_key, self.user_key, self.history_key, self.profit_key,
            "order-1", "completed", "BP-123", "encrypted-delivery", "2000", "manual",
        )
        self.assertEqual(result, 1)
        user = json.loads(self.client.get(self.user_key))
        history = json.loads(self.client.get(self.history_key))
        self.assertEqual(user["held"], 0)
        self.assertEqual(user["orders"][0]["status"], "done")
        self.assertEqual(history[0]["status"], "completed")
        self.assertEqual(history[0]["provider_order_status"], "COMPLETED")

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
