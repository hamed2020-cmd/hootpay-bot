"""Safety tests for BoomPay provider polling and settlement decisions."""
import unittest
from unittest.mock import patch

import api.index as bot


class FakeProviderClient:
    def __init__(self, payload):
        self.payload = payload
        self.requested_codes = []

    def get_order(self, code):
        self.requested_codes.append(code)
        return self.payload


class BoomPayPollingSafetyTests(unittest.TestCase):
    def setUp(self):
        self.order = {
            "oid": "hoot-order-1",
            "uid": "user-1",
            "provider_submission_state": "accepted",
            "provider_order_code": "BP-123",
        }

    def run_poll(self, provider_payload):
        client = FakeProviderClient(provider_payload)
        with patch.object(bot, "redis", object()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "get_boompay_pending", return_value=[self.order]), \
             patch.object(bot, "claim_boompay_poll_atomic", return_value=self.order), \
             patch.object(bot, "build_boompay_client", return_value=client), \
             patch.object(bot, "update_boompay_provider_status_atomic") as update, \
             patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        return result, client, update, settle

    def test_completed_without_delivery_never_settles_customer_order(self):
        result, client, update, settle = self.run_poll({
            "ok": True,
            "order": {"code": "BP-123", "status": "COMPLETED"},
        })

        self.assertEqual(client.requested_codes, ["BP-123"])
        self.assertEqual(result["delivery_missing"], 1)
        self.assertEqual(result["completed"], 0)
        settle.assert_not_called()
        update.assert_called_once_with("hoot-order-1", "COMPLETED")

    def test_completed_with_delivery_settles_with_provider_code_and_payload(self):
        delivery = {"email": "customer@example.test", "password": "opaque"}
        result, client, update, settle = self.run_poll({
            "ok": True,
            "order": {
                "code": "BP-123",
                "status": "COMPLETED",
                "delivery": delivery,
            },
        })

        self.assertEqual(result["completed"], 1)
        settle.assert_called_once_with(
            "hoot-order-1", "completed",
            reference="BP-123",
            delivery='{"email":"customer@example.test","password":"opaque"}',
            provider_code="BP-123",
        )

    def test_mismatched_provider_order_code_never_updates_or_settles(self):
        result, client, update, settle = self.run_poll({
            "ok": True,
            "order": {"code": "BP-OTHER", "status": "FAILED"},
        })

        self.assertEqual(result["errors"], 1)
        update.assert_not_called()
        settle.assert_not_called()

    def test_failed_durable_status_update_never_settles(self):
        client = FakeProviderClient({
            "ok": True,
            "order": {"code": "BP-123", "status": "FAILED"},
        })
        with patch.object(bot, "redis", object()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "get_boompay_pending", return_value=[self.order]), \
             patch.object(bot, "claim_boompay_poll_atomic", return_value=self.order), \
             patch.object(bot, "build_boompay_client", return_value=client), \
             patch.object(bot, "update_boompay_provider_status_atomic", return_value=False), \
             patch.object(bot, "settle_boompay_order_atomic") as settle:
            result = bot.poll_boompay_provider_orders()

        self.assertEqual(result["errors"], 1)
        settle.assert_not_called()

    def test_unknown_provider_status_never_refunds(self):
        result, client, update, settle = self.run_poll({
            "ok": True,
            "order": {"code": "BP-123", "status": "NEW_PROVIDER_STATE"},
        })

        self.assertEqual(result["unknown"], 1)
        self.assertEqual(result["refunded"], 0)
        settle.assert_not_called()

    def test_human_action_statuses_are_not_polled_again(self):
        for status in ("AWAITING_ACTIVATION_INFO", "SUPPORT_REQUIRED"):
            with self.subTest(status=status):
                self.order["provider_order_status"] = status
                client = FakeProviderClient({"ok": True, "order": {
                    "code": "BP-123", "status": "QUEUED"
                }})
                with patch.object(bot, "redis", object()), \
                     patch.object(bot, "REDIS_DOWN", False), \
                     patch.object(bot, "get_boompay_pending", return_value=[self.order]), \
                     patch.object(bot, "claim_boompay_poll_atomic") as claim, \
                     patch.object(bot, "build_boompay_client", return_value=client):
                    result = bot.poll_boompay_provider_orders()
                self.assertEqual(result["checked"], 0)
                self.assertEqual(client.requested_codes, [])
                claim.assert_not_called()
        self.order.pop("provider_order_status", None)

    def test_failed_status_refunds_only_matching_order(self):
        result, client, update, settle = self.run_poll({
            "ok": True,
            "order": {"code": "BP-123", "status": "FAILED"},
        })

        self.assertEqual(result["refunded"], 1)
        settle.assert_called_once_with(
            "hoot-order-1", "rejected", reference="FAILED",
            provider_code="BP-123",
        )


if __name__ == "__main__":
    unittest.main()
