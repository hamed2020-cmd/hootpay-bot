import time
import unittest
from unittest.mock import patch

import api.index as bot


class BoomPayStorefrontPaginationTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = {
            "version": "v1234567",
            "updated_at": int(time.time()),
            "products": [
                {
                    "provider_id": f"product-{index}",
                    "name": f"Product {index}",
                    "price_usd": "1.00",
                    "customer_price_egp": str(60 + index),
                    "fx_date": "2026-12-20",
                }
                for index in range(77)
            ],
        }

    def test_all_products_are_paginated_in_groups_of_twenty(self):
        keyboard = bot.boompay_store_keyboard(self.snapshot, 0)
        rows = [row for row in keyboard if row[0]["callback_data"].startswith("bp_item:")]
        self.assertEqual(len(rows), 20)
        self.assertEqual(rows[0][0]["callback_data"], "bp_item:0:v1234567:0:all")
        self.assertEqual(rows[-1][0]["callback_data"], "bp_item:19:v1234567:0:all")
        self.assertEqual(keyboard[-1][0]["callback_data"], "bp_cat_page:1:v1234567:all")

    def test_category_filters_products_and_preserves_original_indexes(self):
        products = self.snapshot["products"]
        products[2]["name"] = "ChatGPT Plus"
        products[5]["name"] = "Gemini Advanced"
        with patch.object(bot, "get_boompay_category_overrides", return_value={}):
            keyboard = bot.boompay_store_keyboard(self.snapshot, 0, "provider_chatgpt")
            rows = [row for row in keyboard if row[0]["callback_data"].startswith("bp_item:")]
            self.assertEqual([row[0]["callback_data"] for row in rows],
                             ["bp_item:2:v1234567:0:provider_chatgpt"])

    def test_category_auto_classification_and_manual_override(self):
        item = {"provider_id": "p1", "name": "ChatGPT Plus"}
        self.assertEqual(bot.boompay_product_category(item, {}), "provider_chatgpt")
        self.assertEqual(bot.boompay_product_category(item, {"p1": "productivity"}), "productivity")
        self.assertEqual(bot.boompay_product_category(item, {"p1": "invalid"}), "provider_chatgpt")

    def test_admin_category_override_is_saved_by_provider_id(self):
        snapshot = self.snapshot
        snapshot["products"][0]["name"] = "ChatGPT Plus"
        snapshot["products"][1]["name"] = "Gemini Advanced"
        saved = {}
        with patch.object(bot, "is_admin", return_value=True), \
             patch.object(bot, "get_boompay_catalog", return_value=snapshot), \
             patch.object(bot, "get_boompay_category_overrides", return_value={}), \
             patch.object(bot, "save_boompay_category_overrides", side_effect=lambda value: saved.update(value) or True), \
             patch.object(bot, "edit") as edit:
            bot.handle_cb("1", 1, 1, "bp_admin_set:0:v1234567:provider_gemini")
        self.assertEqual(saved, {"product-0": "provider_gemini"})
        self.assertIn("تم تحديث تصنيف المنتج", edit.call_args.args[2])

    def test_admin_can_reset_category_to_automatic(self):
        snapshot = self.snapshot
        saved = {"product-0": "design"}
        with patch.object(bot, "is_admin", return_value=True), \
             patch.object(bot, "get_boompay_catalog", return_value=snapshot), \
             patch.object(bot, "get_boompay_category_overrides", return_value=saved.copy()), \
             patch.object(bot, "save_boompay_category_overrides", side_effect=lambda value: saved.clear() or saved.update(value) or True), \
             patch.object(bot, "edit"):
            bot.handle_cb("1", 1, 1, "bp_admin_set:0:v1234567:auto")
        self.assertEqual(saved, {})

    def test_product_details_hide_provider_cost_and_return_to_same_category_page(self):
        with patch.object(bot, "get_boompay_catalog", return_value=self.snapshot), patch.object(bot, "edit") as edit:
            bot.handle_cb("100", 100, 1, "bp_item:22:v1234567:1:provider_chatgpt")
        args = edit.call_args.args
        self.assertIn("السعر", args[2])
        self.assertNotIn("سعر المزود", args[2])
        self.assertNotIn("price_usd", args[2])
        self.assertEqual(args[3][-1][0]["callback_data"], "bp_cat_page:1:v1234567:provider_chatgpt")


    def test_product_details_show_full_provider_text_and_boompay_copy(self):
        product = self.snapshot["products"][22]
        product.update({
            "duration": "1 شهر",
            "warranty": "3 يوم",
            "available": True,
            "stock": 3,
            "description": "التنسيق: البريد الإلكتروني|كلمة المرور|2FA",
            "instructions": "📌 تعليمات الحصول على 2FA OTP\\n1️⃣ الدخول إلى الموقع: 2FA.LIVE\\n2️⃣ انسخ سر المصادقة الثنائية.",
            "notes": "⚠️ ملاحظات المنتج\\n• اقرأ الشروط جيدًا.",
        })
        with patch.object(bot, "get_boompay_catalog", return_value=self.snapshot), patch.object(bot, "edit") as edit:
            bot.handle_cb("100", 100, 1, "bp_item:22:v1234567:1:provider_chatgpt")
        message = edit.call_args.args[2]
        self.assertIn("💎 <b>Product 22</b>", message)
        self.assertIn("💵 السعر:", message)
        self.assertIn("⏳ مدة الاشتراك: 1 شهر", message)
        self.assertIn("🛡️ الضمان: 3 يوم", message)
        self.assertIn("📦 المتاح: 3", message)
        self.assertIn("التنسيق: البريد الإلكتروني|كلمة المرور|2FA", message)
        self.assertIn("2FA.LIVE", message)
        self.assertIn("⚠️ ملاحظات المنتج", message)
        self.assertIn("⚠️ <b>مهم قبل الشراء:</b>", message)
        self.assertIn("⚡ عند تأكيد الشراء يتم حجز المبلغ من رصيدك، ثم يُرسل الطلب للإدارة للمراجعة والتنفيذ اليدوي.", message)
        self.assertNotIn("price_usd", message)
        self.assertNotIn("BoomPay", message)


    def test_admin_metadata_diagnostic_reports_raw_elevenlabs_fields_without_guessing(self):
        payload = {"ok": True, "products": [{
            "id": 77,
            "name": "ElevenLabs Creator 12m FW",
            "price": "71.50",
            "currency": "USD",
            "available": True,
            "duration": "12 شهر",
            "warranty": "300 يوم",
            "stock": 1,
            "description": "كود خصم رسمي\\nخطوات التفعيل كاملة",
            "bonus_points": 100,
        }]}
        report = bot.boompay_catalog_metadata_diagnostic(payload)
        self.assertIn("duration: 12 شهر", report)
        self.assertIn("warranty: 300 يوم", report)
        self.assertIn("stock: 1", report)
        self.assertIn("description: موجود", report)
        self.assertIn("bonus_points=100", report)
        self.assertIn("مفاتيح المنتج الخام", report)

    def test_admin_metadata_diagnostic_identifies_fields_missing_from_api_response(self):
        report = bot.boompay_catalog_metadata_diagnostic({
            "products": [{"id": 1, "name": "ElevenLabs Starter"}]
        })
        self.assertIn("duration: غير موجود في رد API", report)
        self.assertIn("warranty: غير موجود في رد API", report)
        self.assertIn("stock: غير موجود في رد API", report)
        self.assertIn("description: غير موجود أو ليس نصًا", report)
        self.assertIn("حقول واضحة للبونص/النقاط/الكوبون: غير موجودة", report)


    def test_numeric_category_id_and_decorative_service_name_use_product_name(self):
        item = {"provider_id": "p2", "name": "ᴄʀᴜɴᴄʜʏʀᴏʟʟ Premium", "category_name": "1", "category": "1"}
        self.assertEqual(bot.provider_category_name(item), None)
        self.assertEqual(bot.normalize_provider_service_text(item["name"]), "crunchyroll Premium")
        self.assertEqual(bot.boompay_product_category(item, {}), "provider_crunchyroll")
        snapshot = {"products": [item]}
        self.assertEqual(bot.boompay_category_labels(snapshot)["provider_crunchyroll"], "Crunchyroll")

    def test_admin_boompay_order_list_is_private_only(self):
        with patch.object(bot, "is_admin", return_value=True), \
             patch.object(bot, "redis", object()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_boompay_pending") as get_pending, \
             patch.object(bot, "edit") as edit:
            bot.handle_cb("42", -100123, 7, "admin_boompay_orders", chat_type="supergroup")
        get_pending.assert_not_called()
        self.assertIn("المحادثة الخاصة فقط", edit.call_args.args[2])

    def test_bottom_keyboard_does_not_reveal_provider_name(self):
        labels = [button["text"] for row in bot.BOTTOM_KB["keyboard"] for button in row]
        self.assertNotIn("🏪 BoomPay", labels)


    def test_atomic_reservation_uses_authoritative_catalog_product_metadata(self):
        lua = bot.BOOMPAY_RESERVE_LUA
        self.assertIn("local requested_product=cjson.decode(ARGV[2])", lua)
        self.assertIn("for _,candidate in ipairs(catalog.products or {}) do", lua)
        self.assertIn("tostring(candidate.provider_id or '')==tostring(requested_product.provider_id or '')", lua)
        self.assertIn("if not product or product.available ~= true then return -5 end", lua)
        self.assertIn("local price=tonumber(product.customer_price_egp)", lua)
        self.assertIn("required_fields_json=cjson.encode(product.required_fields or {})", lua)
        self.assertNotIn("required_fields_json=ARGV[8]", lua)

    def test_unavailable_product_cannot_start_checkout_or_reserve_balance(self):
        snapshot = {
            "version": "v-unavailable",
            "updated_at": int(time.time()),
            "products": [{
                "provider_id": "unavailable-1",
                "name": "Unavailable product",
                "price_usd": "1.00",
                "customer_price_egp": "60",
                "available": False,
                "required_fields": ["email"],
            }],
        }
        with patch.object(bot, "get_boompay_catalog", return_value=snapshot), \
             patch.object(bot, "edit") as edit, \
             patch.object(bot, "save_state") as save_state, \
             patch.object(bot, "reserve_boompay_order_atomic") as reserve:
            bot.handle_cb(
                "42", 42, 100,
                "bp_buy:0:v-unavailable",
                chat_type="private",
                callback_id="callback-unavailable",
            )
        self.assertIn("غير متاح", edit.call_args.args[2])
        save_state.assert_not_called()
        reserve.assert_not_called()
        self.assertIn(
            "if not product or product.available ~= true then return -5 end",
            bot.BOOMPAY_RESERVE_LUA,
        )


    def test_reservation_journal_is_written_before_either_financial_mutation(self):
        lua = bot.BOOMPAY_RESERVE_LUA
        journal_write = lua.index("redis.call('SET',KEYS[5]")
        user_write = lua.index("redis.call('SET',KEYS[1],user_after)")
        pending_write = lua.index("redis.call('SET',KEYS[2],pending_after)")
        self.assertLess(lua.index("redis.call('EXISTS',KEYS[5])"), journal_write)
        self.assertLess(journal_write, user_write)
        self.assertLess(user_write, pending_write)
        self.assertIn("if redis.call('EXISTS',KEYS[5])==1 then return -6 end", lua)

    def test_reservation_recovery_only_restores_exact_before_or_after_snapshots(self):
        lua = bot.BOOMPAY_RESERVE_RECOVER_LUA
        self.assertIn("if user_now==user_after and pending_now==pending_after then", lua)
        self.assertIn("local user_safe=(user_now==user_before or user_now==user_after)", lua)
        self.assertIn("local pending_safe=(pending_now==pending_before or pending_now==pending_after)", lua)
        conflict_check = lua.index("if not user_safe or not pending_safe then return -1 end")
        first_restore = min(lua.index("redis.call('DEL',KEYS[1])"), lua.index("redis.call('SET',KEYS[1],user_before)"))
        self.assertLess(conflict_check, first_restore)
        self.assertIn("redis.call('DEL',KEYS[3])", lua)


if __name__ == "__main__":
    unittest.main()
