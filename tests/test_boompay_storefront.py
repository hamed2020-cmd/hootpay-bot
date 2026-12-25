import time
import unittest
from unittest.mock import patch

import api.index as bot


class UserNotificationBadgeTests(unittest.TestCase):
    def test_unread_count_excludes_notifications_already_read(self):
        notifications = [
            {"id": "1", "read": False},
            {"id": "2", "read": True},
            {"id": "3"},
            {"id": "4", "read": False},
        ]
        with patch.object(bot, "get_user_notifications", return_value=notifications):
            self.assertEqual(bot.unread_user_notification_count("12345"), 3)

    def test_keyboard_displays_unread_count_and_keeps_plain_label_at_zero(self):
        with patch.object(bot, "can_access_withdrawal", return_value=False), \
             patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}):
            with patch.object(bot, "unread_user_notification_count", return_value=3):
                keyboard = bot.bottom_keyboard("12345")
        self.assertEqual(keyboard["keyboard"][1][0]["text"], "🔔 إشعاراتي (3)")
        with patch.object(bot, "can_access_withdrawal", return_value=False), \
             patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}):
            with patch.object(bot, "unread_user_notification_count", return_value=0):
                keyboard = bot.bottom_keyboard("12345")
        self.assertEqual(keyboard["keyboard"][1][0]["text"], "🔔 إشعاراتي")


    def test_selling_button_is_hidden_when_admin_scope_excludes_user(self):
        with patch.object(bot, "can_user_sell", return_value=False), \
             patch.object(bot, "can_access_withdrawal", return_value=False), \
             patch.object(bot, "unread_user_notification_count", return_value=0):
            keyboard = bot.bottom_keyboard("foreign-user")
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertNotIn("💸 بيع", labels)
        self.assertNotIn("➕ شحن", labels)

    def test_selling_button_is_visible_when_admin_scope_allows_user(self):
        with patch.object(bot, "can_user_sell", return_value=True), \
             patch.object(bot, "can_access_withdrawal", return_value=False), \
             patch.object(bot, "unread_user_notification_count", return_value=0):
            keyboard = bot.bottom_keyboard("allowed-user")
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertIn("💸 بيع", labels)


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
        self.assertEqual(bot.boompay_product_category(item, {"p1": "custom_productivity"}), "custom_productivity")
        self.assertEqual(bot.boompay_product_category(item, {"p1": "provider_gemini"}), "provider_gemini")


    def test_provider_product_title_is_not_translated_or_rewritten(self):
        item = {"provider_id": "p1", "name": "ᴄʀᴜɴᴄʜʏʀᴏʟʟ  Premium 12 Months"}
        with patch.object(bot, "get_boompay_product_display_overrides", return_value={"p1": {"name": "Invented title", "emoji": "🎨"}}):
            self.assertEqual(bot.boompay_product_display(item), ("ᴄʀᴜɴᴄʜʏʀᴏʟʟ  Premium 12 Months", ""))
            self.assertEqual(bot.provider_product_name(item), "ᴄʀᴜɴᴄʜʏʀᴏʟʟ  Premium 12 Months")

    def test_category_display_override_changes_only_category_label(self):
        snapshot = {"products": [{"provider_id": "p1", "name": "ChatGPT Plus"}]}
        with patch.object(bot, "get_boompay_category_overrides", return_value={}), \
             patch.object(bot, "get_boompay_category_display_overrides", return_value={"provider_chatgpt": {"name": "My AI Section", "emoji": "🧠"}}):
            self.assertEqual(bot.boompay_category_labels(snapshot)["provider_chatgpt"], "🧠 My AI Section")
            self.assertEqual(bot.boompay_product_category(snapshot["products"][0], {}), "provider_chatgpt")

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
            bot.handle_cb("1", 1, 1, "bp_admin_set:0:v1234567:provider_gemini_advanced")
        self.assertEqual(saved, {"product-0": "provider_gemini_advanced"})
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
        self.assertIn("Price:", args[2])
        self.assertNotIn("سعر المزود", args[2])
        self.assertNotIn("price_usd", args[2])
        self.assertTrue(args[3][0][0]["callback_data"].startswith("bp_buy:22:v1234567"))
        self.assertIn("Buy now", args[3][0][0]["text"])
        self.assertIn("82.00", args[3][0][0]["text"])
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
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}), patch.object(bot, "get_boompay_catalog", return_value=self.snapshot), patch.object(bot, "edit") as edit:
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
        self.assertNotIn("⚠️ مهم قبل الشراء: اقرأ وصف المنتج جيدًا", message)
        self.assertNotIn("⚡ عند تأكيد الشراء يتم خصم الرصيد ويبدأ تجهيز طلبك مباشرة.", message)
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


    def test_arabic_canva_product_is_grouped_under_canonical_canva_category(self):
        item = {"provider_id": "canva-ar", "name": "كانفا برو دعوه اشتراك مدرس"}
        self.assertEqual(bot.boompay_service_details(item), ("Canva", "🎨"))
        self.assertEqual(bot.boompay_product_category(item, {}), "provider_canva")
        snapshot = {"products": [item]}
        self.assertEqual(bot.boompay_category_labels(snapshot)["provider_canva"], "🎨 Canva")
        self.assertEqual(bot.boompay_categories_for_snapshot(snapshot), {"provider_canva": 1})

    def test_numeric_category_id_and_decorative_service_name_use_product_name(self):
        item = {"provider_id": "p2", "name": "ᴄʀᴜɴᴄʜʏʀᴏʟʟ Premium", "category_name": "1", "category": "1"}
        self.assertEqual(bot.provider_category_name(item), None)
        self.assertEqual(bot.normalize_provider_service_text(item["name"]), "crunchyroll Premium")
        self.assertEqual(bot.boompay_product_category(item, {}), "provider_crunchyroll")
        snapshot = {"products": [item]}
        self.assertEqual(bot.boompay_category_labels(snapshot)["provider_crunchyroll"], "Crunchyroll")


    def test_opaque_category_key_displays_real_facebook_ads_category_in_list_and_header(self):
        item = {
            "provider_id": "214",
            "name": "Facebook Ads Account 30 Days",
            "category_name": "938E9045842D",
            "category": "938E9045842D",
            "price_usd": "1.00",
            "customer_price_egp": 54.14,
            "available": True,
        }
        snapshot = {"version": "v1", "updated_at": int(bot.time.time()), "products": [item]}
        category = bot.boompay_product_category(item, {})
        self.assertEqual(bot.safe_boompay_category_label(snapshot, category, {}), "Facebook Ads")
        with (
            patch.object(bot, "get_products", return_value=[]),
            patch.object(bot, "get_hidden_cats", return_value=[]),
            patch.object(bot, "get_custom_cats", return_value={}),
            patch.object(bot, "get_boompay_catalog", return_value=snapshot),
            patch.object(bot, "get_boompay_category_overrides", return_value={}),
        ):
            keyboard = bot.cats_kb()
        button_texts = [button["text"] for row in keyboard for button in row]
        self.assertTrue(any("Facebook Ads" in value for value in button_texts))
        self.assertFalse(any("938E9045842D" in value for value in button_texts))
        with patch.object(bot, "get_boompay_catalog", return_value=snapshot), patch.object(bot, "edit") as edit:
            bot.handle_cb("100", 100, 1, "bp_cat:" + category)
        self.assertIn("Facebook Ads", edit.call_args.args[2])
        self.assertNotIn("938E9045842D", edit.call_args.args[2])

    def test_hex_provider_values_never_become_category_or_product_labels(self):
        item = {"provider_id": "938E9045842D", "name": "938E9045842D",
                "category_name": "938E9045842D", "category": "938E9045842D"}
        self.assertIsNone(bot.provider_category_name(item))
        self.assertIsNone(bot.provider_product_name(item))
        self.assertEqual(bot.boompay_product_category(item, {}), "provider_other")
        self.assertEqual(bot.boompay_category_labels({"products": [item]}, {})["provider_other"], "Other services")
        keyboard = bot.boompay_store_keyboard({"version": "v1", "products": [item]}, 0)
        self.assertIn("Product name unavailable", keyboard[0][0]["text"])
        self.assertNotIn("938E9045842D", keyboard[0][0]["text"])

    def test_provider_product_name_accepts_alternative_display_fields(self):
        item = {"provider_id": "938E9045842D", "name": "938E9045842D",
                "product_name": "Prime Video Premium"}
        self.assertEqual(bot.provider_product_name(item), "Prime Video Premium")

    def test_bottom_keyboard_does_not_reveal_provider_name(self):
        with patch.object(bot, "can_access_withdrawal", return_value=True):
            keyboard = bot.bottom_keyboard("test-user")
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertNotIn("🏪 BoomPay", labels)



    def test_category_product_buttons_use_same_primary_style_as_categories_back_button(self):
        snapshot = {"version": "v1", "products": [
            {"provider_id": "p1", "name": "Apple Music 5 Months", "price_usd": "1.00",
             "customer_price_egp": "60", "available": True}
        ]}
        with patch.object(bot, "get_boompay_category_overrides", return_value={}):
            keyboard = bot.boompay_store_keyboard(snapshot, 0, "provider_apple_music")
        product_button = next(row[0] for row in keyboard if row[0]["callback_data"].startswith("bp_item:"))
        back_button = next(row[0] for row in keyboard if row[0]["callback_data"] == "menu_shop")
        self.assertEqual(product_button.get("style"), "primary")
        self.assertEqual(back_button.get("style"), "primary")

    def test_all_products_keep_their_original_default_button_style(self):
        snapshot = {"version": "v1", "products": [
            {"provider_id": "p1", "name": "Apple Music 5 Months", "price_usd": "1.00",
             "customer_price_egp": "60", "available": True}
        ]}
        keyboard = bot.boompay_store_keyboard(snapshot, 0)
        product_button = next(row[0] for row in keyboard if row[0]["callback_data"].startswith("bp_item:"))
        self.assertNotIn("style", product_button)

    def test_provider_description_keeps_unsupported_markup_visible(self):
        rendered = bot.boompay_provider_description_html("Before <custom-tag>inside</custom-tag> after")
        self.assertIn("&lt;custom-tag&gt;", rendered)
        self.assertIn("inside", rendered)
        self.assertIn("&lt;/custom-tag&gt;", rendered)

    def test_provider_value_renders_structured_provider_instructions(self):
        rendered = bot.boompay_provider_value_html({"steps": ["one", "two"]})
        self.assertIn('"steps"', rendered)
        self.assertIn('"one"', rendered)
        self.assertIn('"two"', rendered)

    def test_provider_description_strips_html_and_decodes_nested_entities(self):
        rendered = bot.boompay_provider_description_html(
            "&amp;lt;b&amp;gt;Benefits&amp;lt;/b&amp;gt;&lt;blockquote&gt;Over 100 songs&lt;/blockquote&gt;"
            "<br>Ad-free listening"
        )
        self.assertIn("<b>Benefits</b>", rendered)
        self.assertIn("<blockquote>Over 100 songs</blockquote>", rendered)
        self.assertIn("Ad-free listening", rendered)
        self.assertIn("\n", rendered)

if __name__ == "__main__":
    unittest.main()
