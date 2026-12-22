import json
import os
import unittest
from unittest.mock import Mock, patch

import ai_support
import api.index as bot_app


class FakeRedis:
    def __init__(self, values=None):
        self.values = dict(values or {})
        self.read_keys = []
        self.deleted = []
        self.eval_calls = []

    def get(self, key):
        self.read_keys.append(key)
        return self.values.get(key)

    def set(self, key, value, ex=None):
        self.values[key] = value
        return True

    def expire(self, key, ttl):
        return True

    def delete(self, key):
        self.deleted.append(key)
        self.values.pop(key, None)
        return 1

    def eval(self, script, keys=None, args=None):
        self.eval_calls.append((script, keys, args))
        key = keys[0]
        current = int(self.values.get(key, 0))
        if "INCR" in script:
            current += 1
            if current > int(args[1]):
                current -= 1
                self.values[key] = current
                return 0
            self.values[key] = current
            return current
        if "DECR" in script:
            current = max(0, current - 1)
            self.values[key] = current
            return current
        raise AssertionError("Unexpected Lua script")


class BotStub:
    def __init__(self, redis):
        self.redis = redis
        self.REDIS_DOWN = False
        self.SUPPORT = "@hamedanany"
        self.VOD_NUMBER = "01001399284"
        self.ETS_NUMBER = "01116335907"
        self.requests = Mock()
        self.sent = []
        self.telegram_language = Mock(return_value="ar")

    @staticmethod
    def esc(value):
        import html
        return html.escape(str(value), quote=False)

    def send(self, chat_id, message, keyboard=None, bottom=False):
        self.sent.append((str(chat_id), message, keyboard, bottom))
        return True


def j(value):
    return json.dumps(value, ensure_ascii=False)


class AISupportTests(unittest.TestCase):
    def setUp(self):
        self.uid = "10001"
        self.redis = FakeRedis({
            f"hootpay:user:{self.uid}": j({
                "id": self.uid, "country_confirmed": True, "country_code": "EG",
                "wallet_currency": "EGP", "topup": 120, "earnings": 35,
                "held": 20, "orders": [],
            }),
            "hootpay:pending_orders": j([]),
            "hootpay:boompay:pending_orders": j([]),
            "hootpay:boompay:orders": j([]),
            "hootpay:pending_topup": j([]),
            "hootpay:pending_withdraw": j([]),
            "hootpay:products": j([]),
            "hootpay:boompay:catalog": j({"products": []}),
        })
        self.bot = BotStub(self.redis)
        self.assertTrue(ai_support.start_session(self.bot, self.uid, self.uid, "private"))

    def test_welcome_starts_separate_persistent_session_and_end_button(self):
        self.assertTrue(ai_support.session_active(self.redis, self.uid))
        session = json.loads(self.redis.get(ai_support.session_key(self.uid)))
        self.assertTrue(session["active"])
        self.assertEqual(self.bot.sent[0][2][0][0]["callback_data"], "support:end")

    def test_end_session_removes_only_support_session_and_context(self):
        self.redis.set(ai_support.history_key(self.uid), j([{"role": "user", "content": "hi"}]))
        self.assertTrue(ai_support.end_session(self.redis, self.uid))
        self.assertFalse(ai_support.session_active(self.redis, self.uid))
        self.assertIn(ai_support.history_key(self.uid), self.redis.deleted)

    def test_account_currency_query_returns_only_confirmed_currency(self):
        self.bot.telegram_language.return_value = "en"
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "What is my account currency?", "private"))
        answer = self.bot.sent[-1][1]
        self.assertIn("EGP", answer)
        self.assertNotIn("120.00", answer)
        self.bot.requests.post.assert_not_called()

    def test_balance_uses_real_current_users_database_values_without_calling_groq(self):
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "عايز اعرف رصيدي", "private"))
        answer = self.bot.sent[-1][1]
        self.assertIn("120.00 ج.م", answer)
        self.assertIn("35.00 ج.م", answer)
        self.assertIn("155.00 ج.م", answer)
        self.assertIn("20.00 ج.م", answer)
        self.bot.requests.post.assert_not_called()

    def test_other_users_records_are_never_read_or_returned(self):
        other = "20002"
        self.redis.set(f"hootpay:user:{other}", j({
            "id": other, "country_confirmed": True, "wallet_currency": "EGP",
            "topup": 99999, "earnings": 99999, "held": 0, "orders": [],
        }))
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "balance", "private"))
        answer = self.bot.sent[-1][1]
        self.assertNotIn("99999", answer)
        self.assertNotIn(f"hootpay:user:{other}", self.redis.read_keys)

    def test_order_lookup_filters_all_lists_to_current_telegram_uid(self):
        self.redis.set("hootpay:pending_orders", j([
            {"uid": self.uid, "oid": "MY-ORDER-1", "name": "My service", "price": 50, "buyer_currency": "EGP"},
            {"uid": "20002", "oid": "OTHER-ORDER", "name": "Secret order", "price": 999},
        ]))
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "آخر طلب عندي", "private"))
        answer = self.bot.sent[-1][1]
        self.assertIn("MY-ORDER-1", answer)
        self.assertNotIn("OTHER-ORDER", answer)
        self.assertNotIn("Secret order", answer)

    def test_completed_financial_history_is_read_from_current_users_private_history_key(self):
        self.redis.set(f"hootpay:financial:history:{self.uid}", j([
            {"uid": self.uid, "oid": "TOP-DONE-1", "kind": "topup", "amount": 150, "currency": "EGP", "method": "Vodafone Cash", "status": "approved"},
            {"uid": self.uid, "oid": "WITHDRAW-1", "kind": "withdraw", "amount": 100, "currency": "EGP", "method": "Vodafone Cash", "status": "approved"},
            {"uid": "20002", "oid": "TOP-OTHER", "kind": "topup", "amount": 999, "status": "approved"},
        ]))
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "حالة عملية الشحن", "private"))
        answer = self.bot.sent[-1][1]
        self.assertIn("TOP-DONE-1", answer)
        self.assertIn("approved", answer)
        self.assertNotIn("WITHDRAW-1", answer)
        self.assertNotIn("TOP-OTHER", answer)

    def test_withdrawal_status_reads_only_own_withdrawal_history(self):
        self.redis.set(f"hootpay:financial:history:{self.uid}", j([
            {"uid": self.uid, "oid": "TOPUP-123", "kind": "topup", "amount": 100, "currency": "EGP", "status": "approved"},
            {"uid": self.uid, "oid": "WITHDRAW-123", "kind": "withdraw", "amount": 100, "currency": "EGP", "status": "rejected"},
        ]))
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "حالة السحب", "private"))
        answer = self.bot.sent[-1][1]
        self.assertIn("WITHDRAW-123", answer)
        self.assertNotIn("TOPUP-123", answer)
        self.assertIn("rejected", answer)

    def test_topup_status_reads_only_own_pending_records_and_excludes_proof(self):
        self.redis.set("hootpay:pending_topup", j([
            {"uid": self.uid, "oid": "TOP-1", "amount": 100, "currency": "EGP", "method": "Vodafone Cash", "status": "pending", "proof": "PRIVATE_IMAGE"},
            {"uid": "20002", "oid": "TOP-OTHER", "amount": 500, "proof": "OTHER_SECRET"},
        ]))
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "حالة عملية الشحن", "private"))
        answer = self.bot.sent[-1][1]
        self.assertIn("TOP-1", answer)
        self.assertNotIn("TOP-OTHER", answer)
        self.assertNotIn("PRIVATE_IMAGE", answer)
        self.assertNotIn("OTHER_SECRET", answer)

    def test_daily_limit_is_ten_successful_support_replies(self):
        for _ in range(10):
            self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "رصيدي", "private"))
        self.assertFalse(ai_support.handle_message(self.bot, self.uid, self.uid, "رصيدي", "private"))
        self.assertIn("10", self.bot.sent[-1][1])

    def test_failed_groq_call_does_not_consume_quota(self):
        response = Mock()
        response.ok = False
        self.bot.requests.post.return_value = response
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key", "AI_SUPPORT_PROVIDER": "groq"}):
            self.assertFalse(ai_support.handle_message(self.bot, self.uid, self.uid, "How do I create an order?", "private"))
        usage_key = ai_support._daily_usage_key(self.uid)
        self.assertEqual(int(self.redis.get(usage_key) or 0), 0)
        self.assertEqual(self.bot.requests.post.call_args.kwargs["headers"]["Authorization"], "Bearer test-key")

    def test_selling_and_withdrawal_audience_uses_current_admin_policy(self):
        self.redis.set("hootpay:settings:withdrawal_scope", j("egypt_only"))
        context = ai_support._public_help_context(self.bot, self.uid, self.redis, "Can I sell an account?")
        facts = context["verified_public_facts"]
        self.assertEqual(facts["selling_audience"], "egypt_only")
        self.assertIn("EGP only", facts["withdrawal_policy_note"])

    def test_catalog_matches_named_service_and_uses_exact_viewer_price(self):
        self.redis.set("hootpay:products", j([
            {"name": "ElevenLabs Creator", "cat": "Subscriptions", "price": 75, "price_currency": "EGP", "desc": "Creator subscription"}
        ]))
        self.redis.set("hootpay:boompay:catalog", j({"products": [
            {"name": "Canva Pro", "category_name": "Design", "customer_price_egp": 100, "description": "Design service"}
        ]}))
        self.bot.product_price_label = lambda item, uid: "75.00 EGP"
        self.bot.boompay_display_price = lambda item, uid: "100.00 EGP"
        context = ai_support._public_help_context(self.bot, self.uid, self.redis, "Is ElevenLabs Creator available?")
        facts = context["verified_public_facts"]
        self.assertEqual(facts["store_products"][0]["name"], "ElevenLabs Creator")
        self.assertEqual(facts["store_products"][0]["display_price"], "75.00 EGP")
        self.assertEqual(facts["boompay_services"], [])

    def test_generic_groq_request_uses_public_context_only_and_no_tools(self):
        response = Mock()
        response.ok = True
        response.json.return_value = {"choices": [{"message": {"content": "Choose a category, then a service."}}]}
        self.bot.requests.post.return_value = response
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key", "GROQ_MODEL": "openai/gpt-oss-20b"}):
            self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "How do I create an order?", "private"))
        payload = self.bot.requests.post.call_args.kwargs["json"]
        self.assertEqual(payload["model"], "openai/gpt-oss-20b")
        self.assertEqual(self.bot.requests.post.call_args.kwargs["timeout"], (2, 5))
        self.assertNotIn("tools", payload)
        prompt = payload["messages"][0]["content"]
        self.assertIn("strictly read-only", prompt)
        self.assertNotIn("120.00", prompt)
        self.assertNotIn("hootpay:user:", prompt)

    def test_sensitive_values_are_redacted_before_groq(self):
        response = Mock()
        response.ok = True
        response.json.return_value = {"choices": [{"message": {"content": "Please do not share passwords."}}]}
        self.bot.requests.post.return_value = response
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}):
            self.assertTrue(ai_support.handle_message(
                self.bot, self.uid, self.uid,
                "My password: SecretPass123 and email me@example.com. How do I order?",
                "private",
            ))
        prompt = self.bot.requests.post.call_args.kwargs["json"]["messages"][-1]["content"]
        self.assertNotIn("SecretPass123", prompt)
        self.assertNotIn("me@example.com", prompt)
        self.assertIn("[REDACTED_PRIVATE_VALUE]", prompt)

    def test_private_account_turns_are_not_replayed_to_groq_later(self):
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "رصيدي", "private"))
        response = Mock()
        response.ok = True
        response.json.return_value = {"choices": [{"message": {"content": "I can explain the order process."}}]}
        self.bot.requests.post.return_value = response
        with patch.dict(os.environ, {"GROQ_API_KEY": "test-key"}):
            self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "How do I place an order?", "private"))
        model_messages = self.bot.requests.post.call_args.kwargs["json"]["messages"]
        self.assertFalse(any("120.00" in item["content"] for item in model_messages))

    def test_telegram_handlers_start_support_route_messages_and_exit_to_main_menu(self):
        with (
            patch.object(bot_app, "redis", self.redis),
            patch.object(bot_app, "REDIS_DOWN", False),
            patch.object(bot_app, "is_country_confirmed", return_value=True),
            patch.object(bot_app, "get_state", return_value={}),
            patch.object(bot_app, "telegram_language", return_value="en"),
            patch.object(bot_app, "send", return_value=True),
            patch.object(bot_app, "screen_send", return_value=True),
        ):
            bot_app.handle_text(self.uid, self.uid, "🆘 Support", "private")
            self.assertTrue(ai_support.session_active(self.redis, self.uid))

            with patch.object(ai_support, "handle_message", return_value=True) as handle_message:
                bot_app.handle_text(self.uid, self.uid, "Hello, I need help", "private")
                handle_message.assert_called_once_with(bot_app, self.uid, self.uid, "Hello, I need help", "private")

            with (
                patch.object(bot_app, "cats_kb", return_value=[]),
                patch.object(bot_app, "send", return_value=True),
                patch.object(bot_app, "screen_send", return_value=True),
                patch.object(ai_support, "handle_message") as handle_message,
            ):
                bot_app.handle_text(self.uid, self.uid, "🏠 Home", "private")
                self.assertFalse(ai_support.session_active(self.redis, self.uid))
                handle_message.assert_not_called()

            bot_app.handle_text(self.uid, self.uid, "🆘 Support", "private")
            self.assertTrue(ai_support.session_active(self.redis, self.uid))
            with patch.object(bot_app, "edit") as edit_message, patch.object(bot_app, "send", return_value=True) as send_message:
                bot_app.handle_cb(self.uid, self.uid, 77, "support:end", "private")
                self.assertFalse(ai_support.session_active(self.redis, self.uid))
                edit_message.assert_called_once()
                send_message.assert_not_called()

    def test_support_session_does_not_start_in_group_chat(self):
        other_bot = BotStub(self.redis)
        ai_support.end_session(self.redis, self.uid)
        self.assertFalse(ai_support.start_session(other_bot, self.uid, -100, "group"))
        self.assertFalse(ai_support.session_active(self.redis, self.uid))

    def test_localized_main_menu_buttons_map_back_to_existing_bot_actions(self):
        translations = {
            "🏠 القائمة": {"en": "🏠 Home", "fr": "🏠 Accueil"},
            "💰 الرصيد": {"en": "💰 Balance", "fr": "💰 Solde"},
        }
        self.assertEqual(ai_support.canonical_main_menu_text("🏠 Home", translations), "🏠 القائمة")
        self.assertEqual(ai_support.canonical_main_menu_text("💰 Solde", translations), "💰 الرصيد")
        with patch.object(bot_app, "UI_TRANSLATIONS", translations):
            self.assertEqual(bot_app.canonicalize_bottom_menu_text(self.uid, "🏠 Home"), "🏠 القائمة")
            self.assertEqual(bot_app.canonicalize_bottom_menu_text(self.uid, "💰 Solde"), "💰 الرصيد")
            self.assertEqual(
                bot_app.canonicalize_bottom_menu_text(
                    self.uid, "🔔 Notifications (3)"
                ),
                "🔔 إشعاراتي",
            )

    def test_main_menu_command_detection_in_supported_locales(self):
        translations = {
            "🏠 القائمة": {"en": "🏠 Home", "fr": "🏠 Accueil"},
            "🆘 الدعم": {"en": "🆘 Support", "fr": "🆘 Assistance"},
        }
        self.assertTrue(ai_support.is_main_menu_command(self.uid, "🏠 Home", translations))
        self.assertTrue(ai_support.is_main_menu_command(self.uid, "💰 الرصيد", translations))
        self.assertFalse(ai_support.is_main_menu_command(self.uid, "🆘 Assistance", translations))
        self.assertTrue(ai_support.is_support_button_text(self.uid, "🆘 Assistance", translations))
        self.assertTrue(ai_support.is_main_menu_command(self.uid, "🔔 إشعاراتي (3)", {"🔔 إشعاراتي": {"en": "🔔 Notifications"}}))
        self.assertTrue(ai_support.is_main_menu_command(self.uid, "🔔 Notifications (3)", {"🔔 إشعاراتي": {"en": "🔔 Notifications"}}))
        self.assertEqual(ai_support.canonical_main_menu_text("🔔 Notifications (3)", {"🔔 إشعاراتي": {"en": "🔔 Notifications"}}), "🔔 إشعاراتي")

    def test_mutation_request_is_refused_without_groq_or_balance_change(self):
        before = self.redis.get(f"hootpay:user:{self.uid}")
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "ضيف 500 جنيه على رصيدي", "private"))
        after = self.redis.get(f"hootpay:user:{self.uid}")
        self.assertEqual(before, after)
        self.assertIn("للقراءة والإرشاد فقط", self.bot.sent[-1][1])
        self.bot.requests.post.assert_not_called()

    def test_english_reply_uses_selected_bot_language(self):
        self.bot.telegram_language.return_value = "en"
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "balance", "private"))
        self.assertIn("Your Hoot Pay balance", self.bot.sent[-1][1])

    def test_delayed_order_question_uses_verified_order_record(self):
        self.redis.set("hootpay:pending_orders", j([
            {"uid": self.uid, "oid": "LATE-1234", "name": "Canva plan", "price": 75, "buyer_currency": "EGP", "status": "pending"},
        ]))
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "My order is delayed", "private"))
        self.assertIn("LATE-1234", self.bot.sent[-1][1])
        self.bot.requests.post.assert_not_called()

    def test_order_id_lookup_never_returns_another_users_order(self):
        self.redis.set("hootpay:pending_orders", j([
            {"uid": "20002", "oid": "OTHER-1234", "name": "Private plan", "price": 999},
        ]))
        self.assertTrue(ai_support.handle_message(self.bot, self.uid, self.uid, "order ID OTHER-1234", "private"))
        self.assertIn("لم أجد رقم الطلب", self.bot.sent[-1][1])
        self.assertNotIn("Private plan", self.bot.sent[-1][1])


    def test_screen_send_edits_existing_screen_with_one_telegram_request(self):
        response = Mock(ok=True, content=b'{"ok":true}', status_code=200)
        response.json.return_value = {"ok": True, "result": {"message_id": 77}}
        with (
            patch.object(bot_app, "_get_screen_message_id", return_value=77),
            patch.object(bot_app, "_remember_screen_message") as remember,
            patch.object(bot_app, "normalize_telegram_payload", side_effect=lambda value: value),
            patch.object(bot_app, "localize_telegram_payload", side_effect=lambda _chat, value: value),
            patch.object(bot_app.requests, "post", return_value=response) as post,
        ):
            self.assertTrue(bot_app.screen_send(123, "Updated page", [[{"text": "Back", "callback_data": "back"}]]))
        post.assert_called_once()
        self.assertTrue(post.call_args.args[0].endswith("/editMessageText"))
        self.assertEqual(post.call_args.kwargs["json"]["message_id"], 77)
        remember.assert_called_once_with(123, 77)

    def test_screen_send_falls_back_to_new_message_only_if_edit_fails(self):
        failed = Mock(ok=False, content=b'{"ok":false}', status_code=400)
        failed.json.return_value = {"ok": False, "description": "message to edit not found"}
        sent = Mock(ok=True, content=b'{"ok":true}', status_code=200)
        sent.json.return_value = {"ok": True, "result": {"message_id": 88}}
        with (
            patch.object(bot_app, "_get_screen_message_id", return_value=77),
            patch.object(bot_app, "_remember_screen_message") as remember,
            patch.object(bot_app, "normalize_telegram_payload", side_effect=lambda value: value),
            patch.object(bot_app, "localize_telegram_payload", side_effect=lambda _chat, value: value),
            patch.object(bot_app, "bottom_keyboard", return_value=[]),
            patch.object(bot_app.requests, "post", side_effect=[failed, sent]) as post,
        ):
            self.assertTrue(bot_app.screen_send(123, "Replacement page"))
        self.assertEqual(post.call_count, 2)
        self.assertTrue(post.call_args_list[0].args[0].endswith("/editMessageText"))
        self.assertTrue(post.call_args_list[1].args[0].endswith("/sendMessage"))
        remember.assert_called_once_with(123, 88)


    def test_screen_message_pointer_is_persisted_without_expiry(self):
        fake_redis = Mock()
        with (
            patch.object(bot_app, "MEM", {}),
            patch.object(bot_app, "redis", fake_redis),
            patch.object(bot_app, "REDIS_DOWN", False),
        ):
            bot_app._remember_screen_message(123, 77)
            self.assertEqual(bot_app.MEM["hootpay:ui:screen:123"], "77")
        fake_redis.set.assert_called_once_with("hootpay:ui:screen:123", "77")


if __name__ == "__main__":
    unittest.main()
