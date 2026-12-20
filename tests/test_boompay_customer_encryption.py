import base64
import hashlib
import hmac
import inspect
import json
import unittest
from unittest.mock import patch

from cryptography.fernet import Fernet

import api.index as bot


class BoomPayCustomerEncryptionTests(unittest.TestCase):

    def _make_qstash_signature(self, body, key, claims_overrides=None):
        now = 1700000000
        digest = base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode("ascii")
        claims = {
            "iss": "Upstash",
            "sub": "https://example.vercel.app/internal/boompay/qstash-worker",
            "exp": now + 60,
            "nbf": now - 1,
            "iat": now,
            "jti": "msg-test-1",
            "body": digest,
        }
        claims.update(claims_overrides or {})
        encode = lambda value: base64.urlsafe_b64encode(
            json.dumps(value, separators=(",", ":")).encode("utf-8")
        ).decode("ascii").rstrip("=")
        header_part = encode({"alg": "HS256", "typ": "JWT"})
        claims_part = encode(claims)
        signing_input = (header_part + "." + claims_part).encode("ascii")
        signature = base64.urlsafe_b64encode(
            hmac.new(key.encode("utf-8"), signing_input, hashlib.sha256).digest()
        ).decode("ascii").rstrip("=")
        return header_part + "." + claims_part + "." + signature, now

    def test_qstash_signature_accepts_current_and_next_signing_keys(self):
        body = b"{}"
        url = "https://example.vercel.app/internal/boompay/qstash-worker"
        for key in ("current-test-key", "next-test-key"):
            token, now = self._make_qstash_signature(body, key)
            with self.subTest(key=key), patch.object(bot, "QSTASH_CURRENT_SIGNING_KEY", "current-test-key"), patch.object(bot, "QSTASH_NEXT_SIGNING_KEY", "next-test-key"):
                self.assertTrue(bot.verify_qstash_request(body, token, url, now=now))

    def test_qstash_signature_rejects_body_or_destination_mismatch(self):
        body = b"{}"
        url = "https://example.vercel.app/internal/boompay/qstash-worker"
        token, now = self._make_qstash_signature(body, "current-test-key")
        with patch.object(bot, "QSTASH_CURRENT_SIGNING_KEY", "current-test-key"), patch.object(bot, "QSTASH_NEXT_SIGNING_KEY", "next-test-key"):
            self.assertFalse(bot.verify_qstash_request(b'{"changed":true}', token, url, now=now))
            self.assertFalse(bot.verify_qstash_request(body, token, url + "?unexpected=1", now=now))

    def test_qstash_signature_rejects_expired_or_not_yet_valid_tokens(self):
        body = b"{}"
        url = "https://example.vercel.app/internal/boompay/qstash-worker"
        expired, now = self._make_qstash_signature(body, "current-test-key", {"exp": 1700000000})
        future, _ = self._make_qstash_signature(body, "current-test-key", {"nbf": 1700000100})
        with patch.object(bot, "QSTASH_CURRENT_SIGNING_KEY", "current-test-key"), patch.object(bot, "QSTASH_NEXT_SIGNING_KEY", "next-test-key"):
            self.assertFalse(bot.verify_qstash_request(body, expired, url, now=now))
            self.assertFalse(bot.verify_qstash_request(body, future, url, now=now))
    def test_telegram_purchase_callback_id_maps_to_stable_order_id(self):
        first = bot.boompay_telegram_order_id("callback-123")
        second = bot.boompay_telegram_order_id("callback-123")
        self.assertEqual(first, second)
        self.assertEqual(len(first), 16)

    def test_distinct_telegram_purchase_callbacks_get_distinct_order_ids(self):
        self.assertNotEqual(
            bot.boompay_telegram_order_id("callback-123"),
            bot.boompay_telegram_order_id("callback-456"),
        )

    def test_reservation_reconciliation_finds_committed_order_by_oid(self):
        order = {"oid": "bp-known", "uid": "42", "price": 75}
        class FakeRedis:
            def get(self, key):
                self.assert_key = key
                return __import__("json").dumps([order])
        with patch.object(bot, "redis", FakeRedis()):
            recovered, confirmed = bot.find_boompay_reservation_by_oid("42", "bp-known")
        self.assertTrue(confirmed)
        self.assertEqual(recovered, order)

    def test_reservation_reconciliation_distinguishes_confirmed_absence(self):
        class FakeRedis:
            def get(self, key):
                return "[]"
        with patch.object(bot, "redis", FakeRedis()):
            recovered, confirmed = bot.find_boompay_reservation_by_oid("42", "bp-missing")
        self.assertTrue(confirmed)
        self.assertIsNone(recovered)

    def test_reservation_reconciliation_does_not_claim_absence_when_redis_read_fails(self):
        class FakeRedis:
            def get(self, key):
                raise OSError("connection lost")
        with patch.object(bot, "redis", FakeRedis()):
            recovered, confirmed = bot.find_boompay_reservation_by_oid("42", "bp-unknown")
        self.assertFalse(confirmed)
        self.assertIsNone(recovered)

    def test_reservation_stops_if_user_initialization_fell_back_to_memory(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                raise AssertionError("financial Lua must not run after Redis fallback")
        def failed_user_read(uid):
            bot.REDIS_DOWN = True
            return {"id": str(uid)}
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_user", side_effect=failed_user_read):
            order, error = bot.reserve_boompay_order_atomic(
                "42", {"provider_id": "p1"}, "bp-no-write", "catalog-v1"
            )
        self.assertIsNone(order)
        self.assertEqual(error, "database")

    def test_settlement_stops_if_pending_read_falls_back_to_memory(self):
        class FakeRedis:
            def eval(self, *args, **kwargs):
                raise AssertionError("settlement Lua must not run after Redis fallback")
        def failed_pending_read():
            bot.REDIS_DOWN = True
            return [{"oid": "bp-1", "uid": "42", "price": 10}]
        with patch.object(bot, "redis", FakeRedis()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", side_effect=failed_pending_read):
            result = bot.settle_boompay_order_atomic("bp-1", "rejected", reference="reason")
        self.assertEqual(result, 0)

    def test_settlement_binds_balance_key_to_live_pending_order_owner(self):
        class FakeRedis:
            def __init__(self):
                self.call = None
            def get(self, key):
                return None
            def eval(self, script, keys, args):
                self.call = (script, keys, args)
                return 1
        fake = FakeRedis()
        order = {"oid": "bp-2", "uid": "42", "price": 10,
                 "use_top": 10, "use_earn": 0}
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", return_value=[order]):
            result = bot.settle_boompay_order_atomic("bp-2", "rejected", reference="reason")
        self.assertEqual(result, 1)
        self.assertEqual(fake.call[1][2], "hootpay:user:42")
        self.assertEqual(fake.call[2][0], "bp-2")
        self.assertEqual(fake.call[2][5], "42")
        self.assertIn("tostring(order.uid or '')~=ARGV[6]", fake.call[0])

    def test_settlement_requires_matching_manual_or_terminal_provider_state(self):
        lua = bot.BOOMPAY_SETTLE_LUA
        self.assertIn("submission_state=='accepted'", lua)
        self.assertIn("provider_status~='COMPLETED'", lua)
        self.assertIn("provider_status~='FAILED'", lua)
        self.assertIn("provider_status~='CANCELLED'", lua)
        self.assertNotIn("provider_status~='SUPPORT_REQUIRED'", lua)
        self.assertIn("submission_state=='not_submitted'", lua)
        self.assertIn("order.status or '')~='awaiting_manual_fulfillment'", lua)
        self.assertRegex(lua, r"else\s+return -5")

    def test_settlement_replays_saved_journal_when_pending_order_is_missing(self):
        class FakeRedis:
            def __init__(self):
                self.call = None
            def get(self, key):
                self.read_key = key
                return json.dumps({"uid": "42", "action": "rejected",
                                   "reference": "provider failed", "input_hash": "unused",
                                   "pending": "[]", "user": "{}", "history": "[]"})
            def eval(self, script, keys, args):
                self.call = (script, keys, args)
                return 1
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", return_value=[]):
            result = bot.settle_boompay_order_atomic("bp-recovery", "rejected", reference="provider failed")
        self.assertEqual(result, 1)
        self.assertEqual(fake.read_key, "hootpay:boompay:settlement_journal:bp-recovery")
        self.assertEqual(fake.call[1][2], "hootpay:user:42")
        self.assertEqual(fake.call[1][4], fake.read_key)
        self.assertEqual(fake.call[2][5], "42")
        self.assertIn("local journal_raw=redis.call('GET',KEYS[5])", fake.call[0])
        self.assertIn("tostring(journal.action or '')~=ARGV[2]", fake.call[0])
        self.assertIn("tostring(journal.input_hash or '')~=ARGV[7]", fake.call[0])
        self.assertLess(fake.call[0].index("local journal_raw=redis.call('GET',KEYS[5])"),
                        fake.call[0].index("local marker=redis.call('GET',KEYS[1])"))
        self.assertIn("redis.call('SET',KEYS[1],journal.action)", fake.call[0])

    def test_settlement_serializes_all_snapshots_before_journal_write(self):
        lua = bot.BOOMPAY_SETTLE_LUA
        journal_write = lua.index("redis.call('SET',KEYS[5],journal_json)")
        self.assertLess(lua.index("local pending_json=cjson.encode(pending)"), journal_write)
        self.assertLess(lua.index("local user_json=cjson.encode(user)"), journal_write)
        self.assertLess(lua.index("local history_json=cjson.encode(history)"), journal_write)
        self.assertLess(journal_write, lua.index("redis.call('SET',KEYS[2],pending_json)"))
        self.assertLess(lua.index("redis.call('SET',KEYS[1],action)"), lua.rindex("redis.call('DEL',KEYS[5])"))

    def test_settlement_journal_replay_refuses_to_overwrite_later_state(self):
        lua = bot.BOOMPAY_SETTLE_LUA
        self.assertIn("local function can_replay(key,before_value,target_value)", lua)
        self.assertIn("return current==before_value or current==target_value", lua)
        self.assertIn("if not can_replay(KEYS[2],journal.pending_before,journal.pending)", lua)
        self.assertIn("or not can_replay(KEYS[3],journal.user_before,journal.user)", lua)
        self.assertIn("or not can_replay(KEYS[4],journal.history_before,journal.history)", lua)
        self.assertIn("return -4", lua)
        self.assertIn("pending_before=pending_raw or missing", lua)
        self.assertIn("user_before=user_raw", lua)
        self.assertIn("history_before=history_raw or missing", lua)

    def test_settlement_conflict_is_not_reported_as_unchanged_balance(self):
        source = inspect.getsource(bot.handle_text)
        self.assertIn("elif result==-4:", source)
        self.assertIn("لا تعاود معالجة الطلب", source)
        self.assertIn("لا تعاود تنفيذها قبل مراجعة حالة الطلب والرصيد", source)

    def test_sensitive_boompay_input_is_deleted_before_country_gate(self):
        sensitive_steps = (
            "boompay_customer_data", "boompay_api_key",
            "boompay_fulfill", "boompay_reject_reason",
        )
        for step in sensitive_steps:
            with self.subTest(step=step), \
                 patch.object(bot, "is_country_confirmed", return_value=False), \
                 patch.object(bot, "get_state", return_value={"step": step}), \
                 patch.object(bot, "telegram_delete_message") as delete_message, \
                 patch.object(bot, "send_country_prompt") as country_prompt:
                bot.handle_text("42", "42", "sensitive value", "private", 123)
                delete_message.assert_called_once_with("42", 123)
                country_prompt.assert_called_once_with("42")

    def test_non_sensitive_input_is_not_deleted_by_country_gate(self):
        with patch.object(bot, "is_country_confirmed", return_value=False), \
             patch.object(bot, "get_state", return_value={"step": "market_commission"}), \
             patch.object(bot, "telegram_delete_message") as delete_message, \
             patch.object(bot, "send_country_prompt") as country_prompt:
            bot.handle_text("42", "42", "10", "private", 124)
            delete_message.assert_not_called()
            country_prompt.assert_called_once_with("42")

    def test_telegram_sender_reports_api_delivery_failure(self):
        class Response:
            ok = True
            def __init__(self, payload):
                self.payload = payload
            def json(self):
                return self.payload
        with patch.object(bot.requests, "post", return_value=Response({"ok": True})):
            self.assertTrue(bot.tg("sendMessage", {"chat_id": "42", "text": "ok"}))
        with patch.object(bot.requests, "post", return_value=Response({"ok": False})):
            self.assertFalse(bot.tg("sendMessage", {"chat_id": "42", "text": "no"}))
        with patch.object(bot.requests, "post", side_effect=OSError("network")):
            self.assertFalse(bot.tg("sendMessage", {"chat_id": "42", "text": "no"}))

    def test_long_order_history_is_sent_as_plain_text_chunks(self):
        sent = []
        def fake_tg(method, payload):
            sent.append((method, payload))
            return True
        content = ("بيانات طلب\n" + ("<credential>&" * 500))
        with patch.object(bot, "tg", side_effect=fake_tg):
            self.assertTrue(bot.send_long_plain("42", content, max_length=900))
        self.assertGreater(len(sent), 1)
        self.assertTrue(all(method == "sendMessage" for method, _ in sent))
        self.assertTrue(all(len(payload["text"]) <= 900 for _, payload in sent))
        self.assertTrue(all("parse_mode" not in payload for _, payload in sent))
        self.assertEqual("".join(payload["text"] for _, payload in sent), content)

    def test_order_history_is_not_served_from_memory_when_redis_is_unavailable(self):
        with patch.object(bot, "is_country_confirmed", return_value=True), \
             patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user") as get_user, patch.object(bot, "send") as send:
            bot.handle_text("42", "42", "طلباتي", "private", 10)
        get_user.assert_not_called()
        send.assert_called_once()
        self.assertIn("غير متاح", send.call_args.args[1])

    def test_long_order_history_reports_partial_telegram_delivery_failure(self):
        user = {"orders": [], "topup": 0, "earnings": 0, "held": 0}
        with patch.object(bot, "is_country_confirmed", return_value=True), \
             patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user", return_value=user), \
             patch.object(bot, "get_list", return_value=[]), \
             patch.object(bot, "get_boompay_pending", return_value=[]), \
             patch.object(bot, "send_long_plain", return_value=False) as send_history, \
             patch.object(bot, "send") as send_warning:
            bot.handle_text("42", "42", "طلباتي", "private", 10)
        send_history.assert_called_once()
        send_warning.assert_called_once()
        self.assertIn("تعذر إرسال سجل الطلبات كاملًا", send_warning.call_args.args[1])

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


    def test_provider_api_key_is_encrypted_in_redis_and_never_saved_plaintext(self):
        class FakeRedis:
            def __init__(self):
                self.values = {}
            def set(self, key, value):
                self.values[key] = value
            def get(self, key):
                return self.values.get(key)
        fake = FakeRedis()
        cipher = Fernet(Fernet.generate_key())
        secret = "bp_test_provider_key_do_not_log"
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "boompay_fernet", return_value=cipher):
            self.assertTrue(bot.save_boompay_api_key(secret))
            stored = fake.values["hootpay:settings:boompay_api_key_enc"]
            self.assertNotEqual(stored, secret)
            self.assertNotIn(secret, stored)
            self.assertEqual(bot.load_boompay_api_key(), secret)

    def test_provider_api_key_storage_fails_closed_without_encryption_or_redis(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.save_boompay_api_key("provider-key"))
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "boompay_fernet", return_value=None):
            self.assertFalse(bot.save_boompay_api_key("provider-key"))

    def test_fulfillment_mode_cannot_be_changed_to_automatic(self):
        class FakeRedis:
            def __init__(self):
                self.values = {}
            def set(self, key, value):
                self.values[key] = value
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.save_boompay_fulfillment_mode("automatic"))
            self.assertTrue(bot.save_boompay_fulfillment_mode("manual"))
        self.assertEqual(fake.values, {"hootpay:settings:boompay_fulfillment_mode": "manual"})

    def test_provider_submission_claim_is_locked_while_manual_mode_is_active(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.get_boompay_fulfillment_mode(), "manual")
            self.assertIsNone(bot.claim_boompay_provider_submission_atomic("bp-1", now=1000))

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

    def test_worker_stays_manual_and_never_submits_when_mode_is_locked(self):
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), patch.object(bot, "submit_boompay_provider_order") as submit, patch.object(bot, "poll_boompay_provider_orders") as poll:
            result = bot.run_boompay_worker()
        self.assertEqual(result["mode"], "manual")
        submit.assert_not_called()
        poll.assert_not_called()

    def test_submission_worker_due_windows_match_atomic_claim_leases(self):
        self.assertFalse(bot._boompay_submission_is_due(
            {"provider_submission_state": "submitting", "submission_started_at": 950}, 1000
        ))
        self.assertTrue(bot._boompay_submission_is_due(
            {"provider_submission_state": "submitting", "submission_started_at": 910}, 1000
        ))
        self.assertFalse(bot._boompay_submission_is_due(
            {"provider_submission_state": "uncertain", "submission_uncertain_at": 980}, 1000
        ))
        self.assertTrue(bot._boompay_submission_is_due(
            {"provider_submission_state": "uncertain", "submission_uncertain_at": 970}, 1000
        ))
        self.assertFalse(bot._boompay_submission_is_due(
            {"provider_submission_state": "submitting"}, 1000
        ))

    def test_worker_skips_active_submission_leases_before_batch_limit(self):
        active = [
            {"oid": f"active-{i}", "provider_submission_state": "submitting",
             "submission_started_at": 995}
            for i in range(20)
        ]
        due = {"oid": "due-submission", "provider_submission_state": "not_submitted"}
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "time") as clock, \
             patch.object(bot, "get_boompay_pending", return_value=active + [due]), \
             patch.object(bot, "submit_boompay_provider_order", return_value={"status": "accepted"}) as submit, \
             patch.object(bot, "poll_boompay_provider_orders", return_value={"ok": True}):
            clock.time.return_value = 1000
            result = bot.run_boompay_worker(limit=20)
        self.assertEqual(result["submitted"], 1)
        submit.assert_called_once_with("due-submission")

    def test_worker_revisits_inflight_submission_after_possible_crash(self):
        order = {"oid": "bp-inflight", "provider_submission_state": "submitting",
                 "submission_started_at": 900}
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "time") as clock, \
             patch.object(bot, "get_boompay_pending", return_value=[order]), \
             patch.object(bot, "submit_boompay_provider_order", return_value={"status": "not_claimed"}) as submit, \
             patch.object(bot, "poll_boompay_provider_orders", return_value={"ok": True}):
            clock.time.return_value = 1000
            result = bot.run_boompay_worker()
        self.assertEqual(result["not_claimed"], 1)
        submit.assert_called_once_with("bp-inflight")

    def test_automatic_work_detection_keeps_worker_alive_for_inflight_submission(self):
        order = {"oid": "bp-inflight", "provider_submission_state": "submitting",
                 "submission_started_at": 995}
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "time") as clock, \
             patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", return_value=[order]):
            clock.time.return_value = 1000
            self.assertTrue(bot._boompay_has_automatic_work())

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


    def test_polling_skips_recent_first_page_to_reach_due_orders(self):
        recent = [
            {"oid": f"recent-{i}", "provider_submission_state": "accepted",
             "provider_order_code": f"provider-{i}", "last_polled_at": 999}
            for i in range(50)
        ]
        due = {"oid": "due-order", "provider_submission_state": "accepted",
               "provider_order_code": "provider-due", "last_polled_at": 995}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "QUEUED"}}
        with patch.object(bot, "time") as clock, \
             patch.object(bot, "redis", object()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending", return_value=recent + [due]), \
             patch.object(bot, "claim_boompay_poll_atomic", return_value=due) as claim, \
             patch.object(bot, "build_boompay_client", return_value=Client()), \
             patch.object(bot, "update_boompay_provider_status_atomic", return_value=True):
            clock.time.return_value = 1000
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["checked"], 1)
        claim.assert_called_once_with("due-order")

    def test_polling_completes_and_encrypts_delivery_once(self):
        order = {"oid": "bp-2", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-2"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "COMPLETED", "delivery": "DELIVERY-123"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["completed"], 1)
        settle.assert_called_once_with("bp-2", "completed", reference="provider-2", delivery="DELIVERY-123")

    def test_polling_does_not_settle_completed_order_without_delivery(self):
        order = {"oid": "bp-3", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-3"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "COMPLETED"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic") as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["delivery_missing"], 1)
        settle.assert_not_called()

    def test_polling_keeps_activation_info_and_unknown_states_unsettled(self):
        order = {"oid": "bp-activation", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-activation"}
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

    def test_polling_keeps_support_required_unsettled_for_manual_review(self):
        order = {"oid": "bp-support", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-support"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "SUPPORT_REQUIRED"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic") as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["unknown"], 1)
        settle.assert_not_called()


    def test_polling_refunds_failed_provider_order_exactly_once(self):
        order = {"oid": "bp-4", "provider_submission_state": "accepted",
                 "provider_order_code": "provider-4"}
        class Client:
            def get_order(self, code):
                return {"order": {"code": code, "status": "FAILED"}}
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), patch.object(bot, "get_boompay_pending", return_value=[order]), patch.object(bot, "claim_boompay_poll_atomic", return_value=order), patch.object(bot, "build_boompay_client", return_value=Client()), patch.object(bot, "update_boompay_provider_status_atomic", return_value=True), patch.object(bot, "settle_boompay_order_atomic", return_value=1) as settle:
            result = bot.poll_boompay_provider_orders()
        self.assertEqual(result["refunded"], 1)
        settle.assert_called_once_with("bp-4", "rejected", reference="FAILED")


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

    def test_delivery_decryption_distinguishes_missing_from_failure(self):
        self.assertEqual(bot.decrypt_boompay_delivery({}), "")
        with patch.object(bot, "boompay_fernet", return_value=None):
            self.assertIsNone(bot.decrypt_boompay_delivery({"delivery": "ciphertext"}))
        cipher = Fernet(Fernet.generate_key())
        encrypted = cipher.encrypt("DELIVERY-CODE".encode("utf-8")).decode("ascii")
        with patch.object(bot, "boompay_fernet", return_value=cipher):
            self.assertEqual(bot.decrypt_boompay_delivery({"delivery": encrypted}), "DELIVERY-CODE")
            self.assertIsNone(bot.decrypt_boompay_delivery({"delivery": "invalid"}))

    def test_admin_fulfillment_does_not_leave_state_when_customer_decryption_fails(self):
        order = {
            "oid": "bp-encrypted",
            "uid": "42",
            "customer_data_enc": "invalid-ciphertext",
        }
        with patch.object(bot, "is_admin", return_value=True), \
             patch.object(bot, "get_boompay_pending", return_value=[order]), \
             patch.object(bot, "decrypt_boompay_customer_data", return_value=None), \
             patch.object(bot, "clear_state") as clear_state, \
             patch.object(bot, "save_state") as save_state, \
             patch.object(bot, "edit") as edit:
            bot.handle_cb("7", "7", 123, "bp_admin_done:bp-encrypted", "private")
        clear_state.assert_called_once_with("7")
        save_state.assert_not_called()
        self.assertIn("تعذر فك تشفير بيانات العميل", edit.call_args.args[2])


    def test_reservation_journal_is_written_before_either_financial_key(self):
        lua = bot.BOOMPAY_RESERVE_LUA
        journal_write = lua.index("redis.call('SET',KEYS[5]")
        user_write = lua.index("redis.call('SET',KEYS[1],user_after)")
        pending_write = lua.index("redis.call('SET',KEYS[2],pending_after)")
        self.assertLess(journal_write, user_write)
        self.assertLess(journal_write, pending_write)
        self.assertIn("redis.call('EXISTS',KEYS[5])==1", lua)
        self.assertIn("user_before=user_raw", lua)
        self.assertIn("pending_before=pending_raw or missing", lua)

    def test_reservation_recovery_refuses_to_overwrite_unrelated_later_changes(self):
        lua = bot.BOOMPAY_RESERVE_RECOVER_LUA
        self.assertIn("user_now==user_before or user_now==user_after", lua)
        self.assertIn("pending_now==pending_before or pending_now==pending_after", lua)
        self.assertIn("if not user_safe or not pending_safe then return -1 end", lua)
        self.assertIn("redis.call('DEL',KEYS[3])", lua)

    def test_reservation_recovers_committed_journal_before_starting_another_lua(self):
        order = {"oid": "bp-recovered", "uid": "42", "price": 75}
        class FakeRedis:
            def __init__(self):
                self.calls = []
            def eval(self, script, keys, args):
                self.calls.append((script, keys, args))
                return json.dumps(order)
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user", return_value={"id": "42"}):
            recovered, error = bot.reserve_boompay_order_atomic(
                "42", {"provider_id": "p1"}, "bp-recovered", "catalog-v1"
            )
        self.assertEqual(recovered, order)
        self.assertIsNone(error)
        self.assertEqual(len(fake.calls), 1)
        self.assertIs(fake.calls[0][0], bot.BOOMPAY_RESERVE_RECOVER_LUA)

    def test_reservation_recovery_rolls_back_only_when_both_keys_match_journal_snapshots(self):
        lua = bot.BOOMPAY_RESERVE_RECOVER_LUA
        self.assertIn("if user_now==user_after and pending_now==pending_after then", lua)
        self.assertIn("if user_before==missing then redis.call('DEL',KEYS[1])", lua)
        self.assertIn("else redis.call('SET',KEYS[1],user_before) end", lua)
        self.assertIn("if pending_before==missing then redis.call('DEL',KEYS[2])", lua)
        self.assertIn("else redis.call('SET',KEYS[2],pending_before) end", lua)


    def test_checkout_does_not_publish_qstash_while_manual_mode_is_locked(self):
        order = {"oid": "bp-manual"}
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(bot, "publish_boompay_qstash_tick") as publish:
            self.assertTrue(bot.start_boompay_qstash_for_order(order))
        publish.assert_not_called()

    def test_checkout_publishes_initial_qstash_tick_only_for_automatic_mode(self):
        order = {"oid": "bp-auto-123"}
        with patch.object(bot, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(bot, "publish_boompay_qstash_tick", return_value=True) as publish:
            self.assertTrue(bot.start_boompay_qstash_for_order(order))
        publish.assert_called_once_with("boompay-order-bp-auto-123-initial", delay="1s")

if __name__ == "__main__":
    unittest.main()
