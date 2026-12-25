import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

import api.index as bot


class BoomPayCustomerEncryptionTests(unittest.TestCase):
    def test_customer_data_round_trip(self):
        cipher = Fernet(Fernet.generate_key())
        with patch.object(bot, "boompay_fernet", return_value=cipher):
            encrypted = bot.encrypt_boompay_customer_data({
                "email": "customer@example.com",
                "region": "EU",
            })
            self.assertTrue(encrypted)
            self.assertEqual(
                bot.decrypt_boompay_customer_value(encrypted),
                {"email": "customer@example.com", "region": "EU"},
            )

    def test_decryption_failure_is_not_treated_as_empty_customer_data(self):
        cipher = Fernet(Fernet.generate_key())
        with patch.object(bot, "boompay_fernet", return_value=cipher):
            self.assertIsNone(bot.decrypt_boompay_customer_value("not-valid-ciphertext"))
        with patch.object(bot, "boompay_fernet", return_value=None):
            self.assertIsNone(bot.decrypt_boompay_customer_value("encrypted-value"))

    def test_missing_customer_data_remains_an_empty_value(self):
        self.assertEqual(bot.decrypt_boompay_customer_value(""), {})


    def test_provider_submission_claim_is_locked_while_manual_mode_is_active(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.get_boompay_fulfillment_mode(), "manual")
            self.assertIsNone(bot.claim_boompay_provider_submission_atomic("bp-1", now=1000))

    def test_admin_approval_can_submit_once_while_global_mode_remains_manual(self):
        order = {
            "oid": "bp-admin-approved", "provider_id": "product-approval",
            "provider_usd": "2.00", "provider_idempotency_key": "saved-approval-key",
            "delivery_type": "supplier", "input_key": "email",
            "required_fields": ["email"], "required_fields_json": "[\"email\"]",
            "customer_data_enc": "encrypted",
        }
        class Client:
            def __init__(self):
                self.calls = []
            def get_balance(self):
                return {"currency": "USD", "balance": "10.00"}
            def create_order(self, payload, key):
                self.calls.append((payload, key))
                return {"order": {"code": "BP-APPROVED", "status": "QUEUED"}}
        client = Client()
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "_qstash_configuration_ready", return_value=True), \
             patch.object(bot, "claim_boompay_provider_submission_atomic", return_value=order) as claim, \
             patch.object(bot, "decrypt_boompay_customer_data", return_value={"email": "buyer@example.com"}), \
             patch.object(bot, "build_boompay_client", return_value=client), \
             patch.object(bot, "mark_boompay_submission_accepted_atomic", return_value=True), \
             patch.object(bot, "publish_boompay_qstash_tick", return_value="accepted") as publish:
            result = bot.submit_boompay_provider_order("bp-admin-approved", admin_approved=True)
        self.assertEqual(result, {
            "status": "accepted", "provider_status": "QUEUED", "poll_scheduled": True
        })
        claim.assert_called_once_with("bp-admin-approved", admin_approved=True)
        self.assertEqual(client.calls, [(
            {"product_id": "product-approval", "quantity": 1, "input": "buyer@example.com"},
            "saved-approval-key",
        )])
        publish.assert_called_once()

    def test_admin_approval_blocks_provider_post_when_provider_wallet_is_underfunded(self):
        order = {
            "oid": "bp-underfunded", "provider_id": "product-approval",
            "provider_usd": "3.50", "provider_idempotency_key": "saved-key",
            "delivery_type": "supplier", "input_key": "email",
            "required_fields_json": "[\"email\"]", "customer_data_enc": "encrypted",
        }
        class Client:
            def __init__(self):
                self.create_calls = 0
            def get_balance(self):
                return {"currency": "USD", "balance": "0.00"}
            def create_order(self, payload, key):
                self.create_calls += 1
                raise AssertionError("provider POST must not run with insufficient balance")
        client = Client()
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "_qstash_configuration_ready", return_value=True), \
             patch.object(bot, "claim_boompay_provider_submission_atomic", return_value=order), \
             patch.object(bot, "decrypt_boompay_customer_data", return_value={"email": "buyer@example.com"}), \
             patch.object(bot, "build_boompay_client", return_value=client), \
             patch.object(bot, "mark_boompay_submission_blocked_atomic", return_value=True) as blocked:
            result = bot.submit_boompay_provider_order("bp-underfunded", admin_approved=True)
        self.assertEqual(result, {"status": "blocked", "reason": "provider_balance_insufficient"})
        blocked.assert_called_once_with("bp-underfunded", "PROVIDER_INSUFFICIENT_BALANCE")
        self.assertEqual(client.create_calls, 0)

    def test_admin_approval_fails_closed_without_qstash_before_provider_post(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "_qstash_configuration_ready", return_value=False), \
             patch.object(bot, "claim_boompay_provider_submission_atomic") as claim, \
             patch.object(bot, "build_boompay_client") as client:
            result = bot.submit_boompay_provider_order("bp-no-scheduler", admin_approved=True)
        self.assertEqual(result, {"status": "scheduler_not_configured"})
        claim.assert_not_called()
        client.assert_not_called()

    def test_submission_result_updates_fail_closed_without_redis(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.mark_boompay_submission_uncertain_atomic("bp-1", now=1000))
            self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
                "bp-1", {"code": "provider-1", "status": "QUEUED"}, now=1000
            ))

    def test_accepted_submission_preserves_unknown_provider_status_for_safe_polling(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                return 1
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False):
            self.assertTrue(bot.mark_boompay_submission_accepted_atomic(
                "bp-1", {"code": "provider-1", "status": "MAYBE_DONE"}, now=1000
            ))


    def test_supplier_submission_uses_saved_idempotency_key_and_customer_input(self):
        order = {
            "oid": "bp-supplier", "provider_id": "product-9",
            "provider_idempotency_key": "saved-stable-key",
            "delivery_type": "supplier", "input_key": "email",
            "required_fields": ["email"], "required_fields_json": "[\"email\"]", "customer_data_enc": "encrypted",
        }
        class Client:
            def __init__(self):
                self.call = None
            def create_order(self, payload, key):
                self.call = (payload, key)
                return {"order": {"code": "provider-9", "status": "QUEUED"}}
        client = Client()
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), patch.object(bot, "claim_boompay_provider_submission_atomic", return_value=order), patch.object(bot, "decrypt_boompay_customer_data", return_value={"email": "buyer@example.com"}), patch.object(bot, "build_boompay_client", return_value=client), patch.object(bot, "mark_boompay_submission_accepted_atomic", return_value=True):
            result = bot.submit_boompay_provider_order("bp-supplier")
        self.assertEqual(result, {"status": "accepted", "provider_status": "QUEUED"})
        self.assertEqual(client.call, (
            {"product_id": "product-9", "quantity": 1, "input": "buyer@example.com"},
            "saved-stable-key",
        ))

    def test_uncertain_submission_reuses_saved_key_and_marks_uncertain(self):
        order = {
            "oid": "bp-uncertain", "provider_id": "product-10",
            "provider_idempotency_key": "same-key",
            "delivery_type": "supplier", "input_key": "email",
            "required_fields": ["email"], "customer_data_enc": "encrypted",
        }
        class Client:
            def create_order(self, payload, key):
                self.key = key
                raise bot.BoomPayUncertainResult("uncertain")
        client = Client()
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), patch.object(bot, "claim_boompay_provider_submission_atomic", return_value=order), patch.object(bot, "decrypt_boompay_customer_data", return_value={"email": "buyer@example.com"}), patch.object(bot, "build_boompay_client", return_value=client), patch.object(bot, "mark_boompay_submission_uncertain_atomic", return_value=True) as uncertain:
            result = bot.submit_boompay_provider_order("bp-uncertain")
        self.assertEqual(result, {"status": "uncertain"})
        self.assertEqual(client.key, "same-key")
        uncertain.assert_called_once_with("bp-uncertain")

    def test_uncertain_retry_reuses_identical_payload_and_idempotency_key(self):
        order = {
            "oid": "bp-uncertain-retry", "provider_id": "product-12",
            "provider_idempotency_key": "persisted-same-key",
            "delivery_type": "supplier", "input_key": "email",
            "required_fields": ["email"], "required_fields_json": "[\"email\"]",
            "customer_data_enc": "encrypted",
        }

        class Client:
            def __init__(self):
                self.calls = []

            def create_order(self, payload, key):
                self.calls.append((payload.copy(), key))
                if len(self.calls) == 1:
                    raise bot.BoomPayUncertainResult("response timed out")
                return {"order": {"code": "BP-RECOVERED", "status": "QUEUED"}}

        client = Client()
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "claim_boompay_provider_submission_atomic", return_value=order), \
             patch.object(bot, "decrypt_boompay_customer_data", return_value={"email": "buyer@example.com"}), \
             patch.object(bot, "build_boompay_client", return_value=client), \
             patch.object(bot, "mark_boompay_submission_uncertain_atomic", return_value=True) as uncertain, \
             patch.object(bot, "mark_boompay_submission_accepted_atomic", return_value=True) as accepted:
            first = bot.submit_boompay_provider_order("bp-uncertain-retry")
            second = bot.submit_boompay_provider_order("bp-uncertain-retry")

        self.assertEqual(first, {"status": "uncertain"})
        self.assertEqual(second, {"status": "accepted", "provider_status": "QUEUED"})
        self.assertEqual(len(client.calls), 2)
        self.assertEqual(client.calls[0], client.calls[1])
        self.assertEqual(client.calls[0], (
            {"product_id": "product-12", "quantity": 1, "input": "buyer@example.com"},
            "persisted-same-key",
        ))
        uncertain.assert_called_once_with("bp-uncertain-retry")
        accepted.assert_called_once_with(
            "bp-uncertain-retry", {"code": "BP-RECOVERED", "status": "QUEUED"}
        )

    def test_submission_blocks_on_customer_data_decryption_failure_before_provider_call(self):
        order = {
            "oid": "bp-bad-data", "provider_id": "product-11",
            "provider_idempotency_key": "stable-key",
            "delivery_type": "supplier", "input_key": "email",
            "required_fields": ["email"], "customer_data_enc": "bad-cipher",
        }
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), patch.object(bot, "claim_boompay_provider_submission_atomic", return_value=order), patch.object(bot, "decrypt_boompay_customer_data", return_value=None), patch.object(bot, "mark_boompay_submission_blocked_atomic", return_value=True) as blocked, patch.object(bot, "build_boompay_client") as build_client:
            result = bot.submit_boompay_provider_order("bp-bad-data")
        self.assertEqual(result["status"], "blocked")
        blocked.assert_called_once_with("bp-bad-data", "CUSTOMER_DATA_DECRYPTION_FAILED")
        build_client.assert_not_called()

    def test_automatic_reservation_refunds_if_initial_qstash_publish_fails(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                return '{"oid":"bp-schedule-fail","uid":"123","price":25}'
        with patch.object(bot, "redis", FakeRedis()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user"), \
             patch.object(bot, "get_user_currency", return_value="USD"), \
             patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "provider_idempotency_key", return_value="stable-key-123"), \
             patch.object(bot, "publish_boompay_qstash_tick", return_value="rejected"), \
             patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            order, error = bot.reserve_boompay_order_atomic(
                "123", {"provider_id": "product-1", "required_fields": []},
                "bp-schedule-fail", "catalog-v1"
            )
        self.assertIsNone(order)
        self.assertEqual(error, "scheduler")
        settle.assert_called_once_with(
            "bp-schedule-fail", "rejected",
            reference="QSTASH_INITIAL_SCHEDULE_REJECTED"
        )

    def test_automatic_reservation_surfaces_failed_schedule_rollback(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                return '{"oid":"bp-schedule-rollback","uid":"123","price":25}'
        with patch.object(bot, "redis", FakeRedis()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user"), \
             patch.object(bot, "get_user_currency", return_value="USD"), \
             patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "provider_idempotency_key", return_value="stable-key-456"), \
             patch.object(bot, "publish_boompay_qstash_tick", return_value="rejected"), \
             patch.object(bot, "settle_boompay_order_atomic", return_value=0):
            order, error = bot.reserve_boompay_order_atomic(
                "123", {"provider_id": "product-1", "required_fields": []},
                "bp-schedule-rollback", "catalog-v1"
            )
        self.assertIsNone(order)
        self.assertEqual(error, "scheduler_rollback_failed")

    def test_telegram_helper_requires_successful_api_acknowledgement(self):
        class Response:
            ok = True
            def json(self):
                return {"ok": True}
        with patch.object(bot.requests, "post", return_value=Response()):
            self.assertTrue(bot.tg("sendMessage", {"chat_id": "1", "text": "test"}))

        class RejectedResponse:
            ok = True
            def json(self):
                return {"ok": False, "description": "chat not found"}
        with patch.object(bot.requests, "post", return_value=RejectedResponse()):
            self.assertFalse(bot.tg("sendMessage", {"chat_id": "1", "text": "test"}))

        class HttpErrorResponse:
            ok = False
            def json(self):
                raise AssertionError("JSON must not be parsed for HTTP errors")
        with patch.object(bot.requests, "post", return_value=HttpErrorResponse()):
            self.assertFalse(bot.tg("sendMessage", {"chat_id": "1", "text": "test"}))

    def test_telegram_helper_reports_network_errors(self):
        with patch.object(bot.requests, "post", side_effect=TimeoutError("offline")):
            self.assertFalse(bot.tg("sendMessage", {"chat_id": "1", "text": "test"}))

    def test_admin_order_actions_follow_provider_submission_safety(self):
        self.assertEqual(
            bot.boompay_admin_order_actions({"provider_submission_state": "not_submitted"}),
            (True, True),
        )
        self.assertEqual(
            bot.boompay_admin_order_actions({"provider_submission_state": "blocked"}),
            (True, True),
        )
        for state in ("submitting", "uncertain"):
            self.assertEqual(
                bot.boompay_admin_order_actions({"provider_submission_state": state}),
                (False, False),
            )
        self.assertEqual(
            bot.boompay_admin_order_actions({
                "provider_submission_state": "accepted",
                "provider_order_status": "QUEUED",
            }),
            (False, False),
        )
        self.assertEqual(
            bot.boompay_admin_order_actions({
                "provider_submission_state": "accepted",
                "provider_order_status": "COMPLETED",
            }),
            (True, False),
        )
        for status in ("FAILED", "CANCELLED"):
            self.assertEqual(
                bot.boompay_admin_order_actions({
                    "provider_submission_state": "accepted",
                    "provider_order_status": status,
                }),
                (False, True),
            )

    def test_admin_order_status_labels_show_human_action_states(self):
        self.assertEqual(
            bot.boompay_admin_order_status_label({
                "provider_submission_state": "accepted",
                "provider_order_status": "AWAITING_ACTIVATION_INFO",
            }),
            "يحتاج بيانات تفعيل",
        )
        self.assertEqual(
            bot.boompay_admin_order_status_label({
                "provider_submission_state": "accepted",
                "provider_order_status": "SUPPORT_REQUIRED",
            }),
            "يتطلب مراجعة دعم المزود",
        )

    def test_qstash_admin_alert_reports_telegram_delivery_failure(self):
        with patch.object(bot, "send", return_value=False):
            self.assertFalse(bot.notify_boompay_qstash_admin_attention(
                "customer-123", "order-999", {"name": "Test Product"}, "rollback_failed"
            ))

    def test_qstash_admin_alert_covers_uncertain_and_failed_rollback(self):
        from unittest.mock import patch
        with patch.object(bot, "send") as send_admin:
            self.assertTrue(bot.notify_boompay_qstash_admin_attention(
                "customer-123", "order-456", {"name": "Test Product"}, "uncertain"
            ))
            self.assertTrue(bot.notify_boompay_qstash_admin_attention(
                "customer-123", "order-789", {"name": "Test Product"}, "rollback_failed"
            ))
        self.assertEqual(send_admin.call_count, 2)
        uncertain_message = send_admin.call_args_list[0].args[1]
        rollback_message = send_admin.call_args_list[1].args[1]
        self.assertIn("customer-123", uncertain_message)
        self.assertIn("order-456", uncertain_message)
        self.assertIn("Test Product", uncertain_message)
        self.assertIn("استرداد الحجز لم يتأكد", rollback_message)
        self.assertIn("order-789", rollback_message)

    def test_automatic_reservation_keeps_hold_when_qstash_publish_is_uncertain(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                return '{"oid":"bp-schedule-uncertain","uid":"123","price":25}'
        with patch.object(bot, "redis", FakeRedis()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user"), \
             patch.object(bot, "get_user_currency", return_value="USD"), \
             patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "provider_idempotency_key", return_value="stable-key-789"), \
             patch.object(bot, "publish_boompay_qstash_tick", return_value="uncertain"), \
             patch.object(bot, "settle_boompay_order_atomic") as settle:
            order, error = bot.reserve_boompay_order_atomic(
                "123", {"provider_id": "product-1", "required_fields": []},
                "bp-schedule-uncertain", "catalog-v1"
            )
        self.assertIsNone(order)
        self.assertEqual(error, "scheduler_uncertain")
        settle.assert_not_called()

    def test_worker_stays_manual_and_never_submits_when_mode_is_locked(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), patch.object(bot, "submit_boompay_provider_order") as submit, patch.object(bot, "poll_boompay_provider_orders") as poll:
            result = bot.run_boompay_worker()
        self.assertEqual(result["mode"], "manual")
        submit.assert_not_called()
        poll.assert_not_called()

    def test_manual_worker_polls_only_orders_already_approved_by_admin(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "_boompay_has_automatic_work", return_value=True), \
             patch.object(bot, "poll_boompay_provider_orders", return_value={"ok": True, "checked": 1}) as poll, \
             patch.object(bot, "submit_boompay_provider_order") as submit:
            result = bot.run_boompay_worker()
        self.assertEqual(result["mode"], "admin_approved")
        self.assertEqual(result["poll"], {"ok": True, "checked": 1})
        poll.assert_called_once()
        submit.assert_not_called()

    def test_automatic_worker_submits_only_orders_created_in_automatic_mode(self):
        pending = [
            {"oid": "auto-order", "fulfillment_mode": "automatic",
             "provider_submission_state": "not_submitted"},
            {"oid": "manual-order", "fulfillment_mode": "admin_approval",
             "provider_submission_state": "not_submitted"},
        ]
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "get_boompay_pending", return_value=pending), \
             patch.object(bot, "submit_boompay_provider_order", return_value={"status": "accepted"}) as submit, \
             patch.object(bot, "poll_boompay_provider_orders", return_value={"ok": True}) as poll:
            result = bot.run_boompay_worker()
        self.assertEqual(result["submitted"], 1)
        submit.assert_called_once_with("auto-order")
        poll.assert_called_once()

    def test_manual_worker_continues_polling_provider_orders_already_accepted(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "_boompay_has_automatic_work", return_value=True), \
             patch.object(bot, "poll_boompay_provider_orders", return_value={"ok": True, "checked": 1}) as poll, \
             patch.object(bot, "submit_boompay_provider_order") as submit:
            result = bot.run_boompay_worker()
        self.assertEqual(result["mode"], "admin_approved")
        poll.assert_called_once()
        submit.assert_not_called()

    def test_provider_submission_dispatcher_is_locked_in_manual_mode(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "build_boompay_client") as build_client:
            self.assertEqual(bot.submit_boompay_provider_order("bp-1"), {"status": "locked_manual"})
        build_client.assert_not_called()

    def test_accepted_submission_requires_provider_code_and_status(self):
        self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
            "bp-1", {"status": "QUEUED"}, now=1000
        ))
        self.assertFalse(bot.mark_boompay_submission_accepted_atomic(
            "bp-1", {"code": "provider-1"}, now=1000
        ))


    def test_polling_requires_durable_storage(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(
                bot.poll_boompay_provider_orders(),
                {"ok": False, "error": "storage_unavailable"},
            )


    def test_polling_skips_provider_terminal_failure_orders_for_manual_refund_recovery(self):
        for status in ("FAILED", "CANCELLED"):
            order = {
                "oid": "bp-terminal-" + status.lower(),
                "provider_submission_state": "accepted",
                "provider_order_code": "BP-" + status,
                "fulfillment_mode": "admin_approved",
                "provider_order_status": status,
            }
            with self.subTest(status=status), \
                 patch.object(bot, "redis", object()), \
                 patch.object(bot, "REDIS_DOWN", False), \
                 patch.object(bot, "get_boompay_pending", return_value=[order]), \
                 patch.object(bot, "build_boompay_client") as build_client:
                result = bot.poll_boompay_provider_orders()
                self.assertEqual(result["checked"], 0)
                build_client.assert_not_called()

    def test_polling_completes_and_encrypts_delivery_once(self):
        order = {"oid": "bp-2", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-2", "fulfillment_mode": "admin_approved"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "COMPLETED", "delivery": "DELIVERY-123"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["completed"], 1)
        settle.assert_called_once_with(
            "bp-2", "completed", reference="provider-2",
            delivery="DELIVERY-123", provider_code="provider-2"
        )

    def test_admin_approved_polling_releases_hold_when_provider_delivers_directly(self):
        order = {"oid": "bp-3", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-3", "fulfillment_mode": "admin_approved"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "COMPLETED"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["completed"], 1)
        settle.assert_called_once_with(
            "bp-3", "completed", reference="provider-3",
            delivery="", provider_code="provider-3"
        )

    def test_polling_keeps_activation_info_and_unknown_states_unsettled(self):
        order = {"oid": "bp-activation", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-activation", "fulfillment_mode": "admin_approved"}
        class Client:
            def __init__(self, status):
                self.status = status
            def get_order(self, code):
                return {"order": {"code": code, "status": self.status}}
        for status, expected_key in (
            ("AWAITING_ACTIVATION_INFO", "pending"),
            ("FUTURE_PROVIDER_STATE", "unknown"),
        ):
            with self.subTest(status=status), patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client(status)), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic") as settle:
                result = bot.poll_boompay_provider_orders()
            self.assertEqual(result[expected_key], 1)
            settle.assert_not_called()

    def test_polling_refunds_failed_provider_order_exactly_once(self):
        order = {"oid": "bp-4", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-4", "fulfillment_mode": "admin_approved"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "FAILED"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["refunded"], 1)
        settle.assert_called_once_with(
            "bp-4", "rejected", reference="FAILED",
            provider_code="provider-4"
        )


    def test_worker_endpoint_invokes_only_after_valid_cron_auth(self):
        client = bot.app.test_client()
        secret = "worker-secret-" + ("x" * 40)
        with patch.object(bot, "CRON_SECRET", secret), patch.object(
            bot, "run_boompay_worker",
            return_value={"ok": True, "mode": "manual", "submitted": 0},
        ) as worker:
            response = client.post(
                "/internal/boompay/worker",
                headers={"Authorization": "Bearer " + secret},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["mode"], "manual")
        worker.assert_called_once_with()

    def test_worker_endpoint_fails_closed_without_strong_secret_or_valid_auth(self):
        client = bot.app.test_client()
        with patch.object(bot, "run_boompay_worker") as worker:
            for secret, headers, expected in (
                ("", {}, 503),
                ("too-short", {"Authorization": "Bearer too-short"}, 503),
                ("s" * 40, {}, 403),
                ("s" * 40, {"Authorization": "Bearer " + ("x" * 40)}, 403),
            ):
                with self.subTest(expected=expected, secret_length=len(secret)), patch.object(bot, "CRON_SECRET", secret):
                    response = client.post("/internal/boompay/worker", headers=headers)
                    self.assertEqual(response.status_code, expected)
            worker.assert_not_called()

    def test_poll_endpoint_requires_configured_secret_and_authentication(self):
        client = bot.app.test_client()
        with patch.object(bot, "CRON_SECRET", ""):
            self.assertEqual(client.post("/internal/boompay/poll").status_code, 503)
        with patch.object(bot, "CRON_SECRET", "c" * 40):
            self.assertEqual(client.post("/internal/boompay/poll").status_code, 403)


    def test_settlement_fails_closed_without_redis(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending") as pending:
            self.assertEqual(bot.settle_boompay_order_atomic("bp-no-redis", "rejected"), 0)
            pending.assert_not_called()

    def test_completed_settlement_fails_closed_if_delivery_encryption_is_unavailable(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                raise AssertionError("Redis settlement must not run without encryption")
        order = {"oid": "bp-no-cipher", "uid": "123", "price": 50}
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", return_value=[order]), \
             patch.object(bot, "boompay_fernet", return_value=None):
            self.assertEqual(
                bot.settle_boompay_order_atomic(
                    "bp-no-cipher", "completed", reference="provider-1",
                    delivery="private-delivery"
                ),
                0,
            )

    def test_manual_settlement_passes_manual_guard_to_atomic_ledger(self):
        class FakeRedis:
            def eval(self, script, keys, args):
                self.args = args
                return -4
        fake = FakeRedis()
        order = {"oid": "bp-manual-guard", "uid": "123", "price": 50}
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", return_value=[order]):
            result = bot.settle_boompay_order_atomic(
                "bp-manual-guard", "rejected", reference="manual", manual=True
            )
        self.assertEqual(result, -4)
        self.assertEqual(fake.args[5], "manual")

    def test_settlement_rejects_unsupported_action_before_redis_access(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending") as pending:
            self.assertEqual(bot.settle_boompay_order_atomic("bp-invalid", "unknown"), 0)
            pending.assert_not_called()

    def test_completed_settlement_rejects_oversized_delivery_without_mutation(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                raise AssertionError("Oversized delivery must not reach Redis settlement")
        order = {"oid": "bp-large", "uid": "123", "price": 50}
        cipher = Fernet(Fernet.generate_key())
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", return_value=[order]), \
             patch.object(bot, "boompay_fernet", return_value=cipher):
            self.assertEqual(
                bot.settle_boompay_order_atomic(
                    "bp-large", "completed", reference="provider-large",
                    delivery="D" * 2001
                ),
                0,
            )

    def test_delivery_decryption_distinguishes_missing_from_failure(self):
        self.assertEqual(bot.decrypt_boompay_delivery({}), "")
        with patch.object(bot, "boompay_fernet", return_value=None):
            self.assertIsNone(bot.decrypt_boompay_delivery({"delivery": "ciphertext"}))
        cipher = Fernet(Fernet.generate_key())
        encrypted = cipher.encrypt("DELIVERY-CODE".encode("utf-8")).decode("ascii")
        with patch.object(bot, "boompay_fernet", return_value=cipher):
            self.assertEqual(bot.decrypt_boompay_delivery({"delivery": encrypted}), "DELIVERY-CODE")
            self.assertIsNone(bot.decrypt_boompay_delivery({"delivery": "invalid"}))

if __name__ == "__main__":
    unittest.main()
