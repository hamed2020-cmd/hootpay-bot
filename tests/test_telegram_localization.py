"""Telegram locale selection and bot-owned UI translation tests."""
import json
import re
import unittest
from unittest.mock import patch

import api.index as bot


class TelegramLocalizationTests(unittest.TestCase):
    def test_supported_languages_translate_menu_and_buttons(self):
        expected = {
            "ar": "🏠 القائمة",
            "en": "🏠 Home",
            "fr": "🏠 Accueil",
            "de": "🏠 Startseite",
            "es": "🏠 Inicio",
            "tr": "🏠 Ana sayfa",
            "pt": "🏠 Início",
            "ru": "🏠 Главная",
        }
        for language, label in expected.items():
            with self.subTest(language=language), patch.object(
                bot, "get_user", return_value={"telegram_language_code": language}
            ):
                payload = bot.localize_telegram_payload("123", {
                    "chat_id": 123,
                    "text": "🏠 القائمة",
                    "reply_markup": {"keyboard": [[{"text": "💰 الرصيد"}]]},
                })
                self.assertEqual(payload["text"], label)
                if language == "ar":
                    self.assertEqual(payload["reply_markup"]["keyboard"][0][0]["text"], "💰 الرصيد")
                else:
                    self.assertNotEqual(payload["reply_markup"]["keyboard"][0][0]["text"], "💰 الرصيد")

    def test_unsupported_locale_falls_back_to_english(self):
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "ja-JP"}):
            self.assertEqual(bot.localize_telegram_payload("123", "🏠 القائمة"), "🏠 Home")

    def test_arabic_locale_keeps_arabic_text(self):
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "ar-EG"}):
            self.assertEqual(bot.localize_telegram_payload("123", "🏠 القائمة"), "🏠 القائمة")

    def test_callback_data_and_user_credentials_are_not_translated(self):
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "fr"}):
            payload = bot.localize_telegram_payload("123", {
                "chat_id": 123,
                "text": "🏠 القائمة",
                "reply_markup": {"inline_keyboard": [[{
                    "text": "🛒 شراء الآن",
                    "callback_data": "bp_buy:12:v3",
                }]]},
            })
        self.assertEqual(payload["text"], "🏠 Accueil")
        button = payload["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(button["text"], "🛒 Acheter")
        self.assertEqual(button["callback_data"], "bp_buy:12:v3")


    def test_selling_and_withdrawal_prompts_are_localized(self):
        samples = {
            "en": ("Enter Vodafone or Etisalat:", "💸 <b>Sell an account</b>"),
            "fr": ("Saisissez Vodafone ou Etisalat :", "💸 <b>Vendre un compte</b>"),
            "de": ("Gib Vodafone oder Etisalat ein:", "💸 <b>Konto verkaufen</b>"),
            "es": ("Escribe Vodafone o Etisalat:", "💸 <b>Vender una cuenta</b>"),
            "tr": ("Vodafone veya Etisalat yazın:", "💸 <b>Hesap sat</b>"),
            "pt": ("Digite Vodafone ou Etisalat:", "💸 <b>Vender uma conta</b>"),
            "ru": ("Введите Vodafone или Etisalat:", "💸 <b>Продать аккаунт</b>"),
        }
        for language, expected in samples.items():
            with self.subTest(language=language), patch.object(
                bot, "get_user", return_value={"telegram_language_code": language}
            ):
                translated = bot.localize_telegram_payload("123", [
                    "اكتب فودافون أو اتصالات:",
                    "💸 <b>بيع حساب</b>",
                ])
                self.assertEqual(tuple(translated), expected)

    def test_order_status_and_seller_message_are_localized(self):
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "de"}):
            translated = bot.localize_telegram_payload("123", [
                "✅ <b>تم اكتمال طلبك!</b>",
                "💰 تم بيع حسابك: Example",
            ])
        self.assertEqual(translated[0], "✅ <b>Deine Bestellung ist abgeschlossen!</b>")
        self.assertEqual(translated[1], "💰 Dein Konto wurde verkauft: Example")

    def test_user_supplied_description_is_not_modified(self):
        description = "حساب ممتاز - contact me at example@example.com"
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "en"}):
            localized = bot.localize_telegram_payload("123", description)
        self.assertEqual(localized, description)
        self.assertNotIn("[Text unavailable in this language]", localized)


    def test_final_telegram_sender_applies_localization_and_newline_normalization(self):
        response = type("Response", (), {"ok": True, "json": lambda self: {"ok": True}})()
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "fr"}), patch.object(
            bot.requests, "post", return_value=response
        ) as post:
            self.assertTrue(bot.tg("sendMessage", {
                "chat_id": 123,
                "text": "🏠 القائمة",
                "reply_markup": {"inline_keyboard": [[{
                    "text": "🛒 شراء الآن",
                    "callback_data": "buy:product:7",
                }]]},
            }))
        payload = post.call_args.kwargs["json"]
        self.assertEqual(payload["text"], "🏠 Accueil")
        normalized = bot.normalize_telegram_payload({"text": "line one\\n\\nline two"})
        self.assertEqual(normalized["text"], "line one\n\nline two")
        button = payload["reply_markup"]["inline_keyboard"][0][0]
        self.assertEqual(button["text"], "🛒 Acheter")
        self.assertEqual(button["callback_data"], "buy:product:7")

    def test_notification_text_is_localized_without_translating_admin_custom_message(self):
        custom_message = "Your custom promotion: SUPER-SALE-20"
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "es"}):
            payload = bot.localize_telegram_payload("123", {
                "chat_id": 123,
                "text": "🔔 <b>رسالة من إدارة Hoot Pay</b>\\n" + custom_message,
            })
            header = bot.localize_telegram_payload("123", "🔔 <b>رسالة من إدارة Hoot Pay</b>")
        self.assertIn(custom_message, payload["text"])
        self.assertNotIn("رسالة من إدارة Hoot Pay", payload["text"])
        self.assertEqual(header, "🔔 <b>Mensaje de la administración de Hoot Pay</b>")
        self.assertEqual(bot.localize_telegram_payload("123", custom_message), custom_message)


    def test_customer_text_with_arabic_is_sanitized_without_translating_embedded_words(self):
        description = "This is a customer description containing 💰 الرصيد and مكتمل."
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "en"}):
            localized = bot.localize_telegram_payload("123", description)
        self.assertEqual(localized, description)
        self.assertNotIn("[Text unavailable in this language]", localized)


    def test_common_store_and_account_messages_localize_in_all_supported_languages(self):
        expected = {
            "en": ("Something went wrong. Please try again.", "The product was not found."),
            "fr": ("Une erreur s’est produite. Veuillez réessayer.", "Produit introuvable."),
            "de": ("Ein Fehler ist aufgetreten. Bitte versuche es erneut.", "Das Produkt wurde nicht gefunden."),
            "es": ("Se produjo un error. Inténtalo de nuevo.", "No se encontró el producto."),
            "tr": ("Bir sorun oluştu. Lütfen tekrar deneyin.", "Ürün bulunamadı."),
            "pt": ("Ocorreu um erro. Tente novamente.", "Produto não encontrado."),
            "ru": ("Произошла ошибка. Попробуйте ещё раз.", "Товар не найден."),
        }
        for language, phrases in expected.items():
            with self.subTest(language=language), patch.object(
                bot, "get_user", return_value={"telegram_language_code": language}
            ):
                self.assertEqual(bot.localize_telegram_payload("123", "حصلت مشكلة، جرب تاني"), phrases[0])
                self.assertEqual(bot.localize_telegram_payload("123", "المنتج مش موجود."), phrases[1])

    def test_boompay_duration_localizes_permanent_and_arabic_day_spellings(self):
        expected = {
            "en": ("Permanent", "3 days"),
            "fr": ("Permanent", "3 jours"),
            "de": ("Dauerhaft", "3 Tage"),
            "es": ("Permanente", "3 días"),
            "tr": ("Kalıcı", "3 gün"),
            "pt": ("Permanente", "3 dias"),
            "ru": ("Постоянно", "3 дней"),
        }
        for language, values in expected.items():
            with self.subTest(language=language), patch.object(
                bot, "get_user", return_value={"telegram_language_code": language}
            ):
                self.assertEqual(bot.localize_boompay_duration("123", "دائم"), values[0])
                self.assertEqual(bot.localize_boompay_duration("123", "3 ايام"), values[1])

    def test_muse_product_content_is_localized_line_by_line(self):
        description = (
            "حساب Muse جاهز للاستخدام يحتوي على 30 مليار توكن.\n"
            "✅ 30 مليار توكن\n"
            "✅ تم إنشاء الحساب يدويًا\n"
            "✅ الحساب مستقر\n"
            "✅ جاهز للدخول والاستخدام\n"
            "✅ يتم تسليم بيانات الحساب بعد الشراء\n\n"
            "🛡 الضمان\n\n"
            "ضمان لمدة 3 أيام من وقت التسليم.\n"
            "الضمان يشمل عمل الحساب ووجود الرصيد المعلن خلال فترة الضمان.\n"
            "بعد انتهاء مدة الضمان لا يوجد استبدال أو استرجاع."
        )
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "fr"}):
            translated = bot.localize_boompay_content("123", description)
            title = bot.localize_boompay_content("123", "حساب Muse جاهز — 30 مليار توكن")
        self.assertIn("Compte Muse prêt à l’emploi", translated)
        self.assertIn("30 milliards de jetons", translated)
        self.assertIn("Une garantie de 3 jours", translated)
        self.assertIn("Aucun remplacement ni remboursement", translated)
        self.assertIn("Compte Muse prêt — 30 milliards de jetons", title)
        self.assertNotIn("الحساب مستقر", translated)

    def test_dynamic_boompay_description_uses_ai_translation_and_cache(self):
        source = "حساب جديد مع ضمان لمدة 30 يومًا"
        translated = "New account with a 30-day warranty"
        cache = {}
        response = type("Response", (), {
            "ok": True,
            "json": lambda self: {"choices": [{"message": {"content": translated}}]},
        })()
        with (
            patch.object(bot, "get_user", return_value={"telegram_language_code": "en"}),
            patch.object(bot, "db_get", side_effect=lambda key, default=None: cache.get(key, default)),
            patch.object(bot, "db_set", side_effect=lambda key, value: cache.update({key: value})) as save,
            patch.object(bot.requests, "post", return_value=response) as completion,
            patch.dict("os.environ", {"GROQ_API_KEY": "test-key", "AI_SUPPORT_PROVIDER": "groq"}),
        ):
            first = bot.localize_boompay_content("123", source)
            second = bot.localize_boompay_content("123", source)
        self.assertEqual(first, translated)
        self.assertEqual(second, translated)
        completion.assert_called_once()
        self.assertEqual(completion.call_args.kwargs["timeout"], (5, 20))
        save.assert_called_once()

    def test_dynamic_boompay_translation_keeps_arabic_user_locale_unchanged(self):
        source = "وصف المنتج بالعربية"
        with (
            patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}),
            patch.object(bot.ai_support, "_groq_completion") as completion,
        ):
            self.assertEqual(bot.localize_boompay_content("123", source), source)
        completion.assert_not_called()

    def test_unknown_provider_description_never_leaks_arabic_when_translation_fails(self):
        description = "وصف عربي غير موجود في قاموس الترجمة"
        expected = {
            "en": "Product information temporarily unavailable in your language.",
            "fr": "Informations sur le produit temporairement indisponibles dans votre langue.",
            "de": "Produktinformationen sind in deiner Sprache vorübergehend nicht verfügbar.",
            "es": "Información del producto no disponible temporalmente en tu idioma.",
            "tr": "Ürün bilgileri dilinizde geçici olarak kullanılamıyor.",
            "pt": "Informações do produto temporariamente indisponíveis no seu idioma.",
            "ru": "Информация о товаре временно недоступна на вашем языке.",
        }
        for language, message in expected.items():
            with self.subTest(language=language), patch.object(
                bot, "get_user", return_value={"telegram_language_code": language}
            ), patch.object(
                bot, "translate_dynamic_boompay_content", side_effect=lambda _uid, text, _lang: text
            ):
                localized = bot.localize_boompay_content("123", description)
                self.assertEqual(localized, message)
                self.assertNotRegex(localized, r"[\\u0600-\\u06FF]")

    def test_country_confirmation_webapp_contains_supported_locales(self):
        page = bot.country_confirmation_page()
        self.assertIn('id="pageTitle"', page)
        self.assertIn("Confirm your country", page)
        self.assertIn("Confirmez votre pays", page)
        self.assertIn("Land bestätigen", page)
        self.assertIn("Подтвердите страну", page)


    def test_product_card_localizes_labels_but_preserves_description(self):
        product = {
            "id": "p1", "name": "My Product", "emoji": "📦",
            "stock": 2, "cat": "Tools",
            "desc": "Customer-authored description: 💰 الرصيد",
        }
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "es"}), patch.object(
            bot, "product_price_label", return_value="10 USD"
        ):
            card = bot.product_card(product, viewer_uid="123")
        self.assertIn("Precio:", card)
        self.assertIn("Existencias:", card)
        self.assertIn(product["desc"], card)
        self.assertIn("My Product", card)

    def test_account_delivery_labels_localize_but_credentials_stay_exact(self):
        with patch.object(bot, "decrypt_account_credentials", return_value={
            "username": "UserName-123",
            "password": "Secret-Pass-456",
            "recovery": "Recovery-789",
        }), patch.object(bot, "get_user", return_value={"telegram_language_code": "fr"}):
            delivery = bot.account_delivery_text({
                "account_delivery_enc": "encrypted",
                "account_platform": "Example Platform",
                "account_desc": "Customer description",
            }, "123")
        self.assertIn("Nom d’utilisateur", delivery)
        self.assertIn("Mot de passe", delivery)
        self.assertIn("UserName-123", delivery)
        self.assertIn("Secret-Pass-456", delivery)
        self.assertIn("Recovery-789", delivery)
        self.assertIn("Customer description", delivery)


    def test_boompay_category_overrides_cannot_expose_hex_ids(self):
        item = {
            "provider_id": "214",
            "category_name": "938E9045842D",
            "category": "الحسابات الإعلانية",
            "name": "Facebook Ads Account",
        }
        snapshot = {"products": [item]}
        overrides = {"214": "provider_938E9045842D"}
        category = bot.boompay_product_category(item, overrides)
        self.assertNotEqual(category, "provider_938E9045842D")
        self.assertEqual(bot.boompay_category_labels(snapshot, overrides)[category], "الحسابات الإعلانية")

    def test_arabic_category_source_name_is_shown_instead_of_hash_key(self):
        item = {"provider_id": "p-1", "name": "الحسابات الإعلانية", "category_name": "938E9045842D"}
        snapshot = {"products": [item]}
        labels = bot.boompay_category_labels(snapshot, {})
        category = bot.boompay_product_category(item, {})
        self.assertEqual(labels[category], "الحسابات الإعلانية")
        self.assertNotIn("938E9045842D", labels[category])

    def test_boompay_category_name_skips_opaque_hex_ids_and_uses_human_label(self):
        item = {
            "category_name": "938E9045842D",
            "category": "الحسابات الإعلانية",
            "name": "Facebook Ads Account",
        }
        self.assertEqual(bot.provider_category_name(item), "الحسابات الإعلانية")
        id_only = {"category_name": "938E9045842D", "category": "A1B2C3D4E5F6"}
        self.assertIsNone(bot.provider_category_name(id_only))

    def test_prefixed_hex_provider_category_id_is_never_a_display_label(self):
        item = {
            "provider_id": "p-2",
            "category_name": "provider_938E9045842D",
            "category": "46EAB93F3F8",
            "name": "Spotify Premium 12 Months",
        }
        self.assertTrue(bot.is_opaque_provider_identifier("provider_938E9045842D"))
        self.assertIsNone(bot.provider_category_name(item))
        snapshot = {"products": [item]}
        labels = bot.boompay_category_labels(snapshot, {})
        category = bot.boompay_product_category(item, {})
        self.assertNotIn("938E9045842D", labels[category])
        self.assertNotIn("46EAB93F3F8", labels[category])
        self.assertEqual(labels[category], "Spotify")

    def test_boompay_category_headers_localize_dynamic_count_and_page_labels(self):
        expected = {
            "en": ("Available products:", "Page:", "Available: ", "Warranty:"),
            "fr": ("Produits disponibles :", "Page :", "Disponible : ", "Garantie :"),
            "de": ("Verfügbare Produkte:", "Seite:", "Verfügbar: ", "Garantie:"),
            "es": ("Productos disponibles:", "Página:", "Disponible: ", "Garantía:"),
            "tr": ("Mevcut ürünler:", "Sayfa:", "Mevcut: ", "Garanti:"),
            "pt": ("Produtos disponíveis:", "Página:", "Disponível: ", "Garantia:"),
            "ru": ("Доступные товары:", "Страница:", "Доступно: ", "Гарантия:"),
        }
        for language, labels in expected.items():
            with self.subTest(language=language), patch.object(
                bot, "get_user", return_value={"telegram_language_code": language}
            ):
                actual = tuple(bot.localize_telegram_payload("123", value) for value in (
                    "المنتجات المتاحة:", "الصفحة:", "المتاح: ", "الضمان:"
                ))
                self.assertEqual(actual, labels)



    def test_untranslated_provider_text_is_preserved_without_placeholder(self):
        payload = {
            "text": "💎 Muse — 30 مليار توكن | Warranty: 3 ايام",
            "reply_markup": {"inline_keyboard": [[
                {"text": "متابعة الشراء", "callback_data": "purchase:123"},
                {"text": "Buy now", "callback_data": "buy:123"},
            ]]},
        }
        for language in ("en", "fr", "de", "es", "tr", "pt", "ru"):
            with self.subTest(language=language), patch.object(
                bot, "get_user", return_value={"telegram_language_code": language}
            ):
                localized = bot.localize_telegram_payload("123", payload)
                rendered = json.dumps(localized, ensure_ascii=False)
                self.assertIn("30 مليار توكن", rendered)
                self.assertIn("3 ايام", rendered)
                self.assertIn("purchase:123", rendered)
                self.assertNotIn("unavailable in this language", rendered)
                self.assertNotIn("indisponible dans cette langue", rendered)

    def test_arabic_locale_keeps_arabic_payload_unchanged(self):
        payload = {"text": "المنتجات المتاحة: 3"}
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}):
            self.assertEqual(bot.localize_telegram_payload("123", payload), payload)


if __name__ == "__main__":
    unittest.main()
