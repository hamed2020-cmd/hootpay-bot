"""Telegram locale selection and bot-owned UI translation tests."""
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
                "text": "افتح 🏠 القائمة لاختيار القسم والمنتج.",
                "reply_markup": {"inline_keyboard": [[{
                    "text": "🛒 شراء الآن",
                    "callback_data": "bp_buy:12:v3",
                }]]},
            })
        self.assertIn("Accueil", payload["text"])
        button = payload["reply_markup"]["inline_keyboard"][0][0]
        self.assertIn("Acheter", button["text"])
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
            translated = bot.localize_telegram_payload("123", (
                "✅ <b>تم اكتمال طلبك!</b>",
                "💰 تم بيع حسابك: Example",
            ))
        self.assertEqual(translated[0], "✅ <b>Deine Bestellung ist abgeschlossen!</b>")
        self.assertTrue(translated[1].startswith("💰 Dein Konto wurde verkauft: "))
        self.assertIn("Example", translated[1])

    def test_user_supplied_description_is_not_modified(self):
        description = "حساب ممتاز - contact me at example@example.com"
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "en"}):
            self.assertEqual(bot.localize_telegram_payload("123", description), description)


if __name__ == "__main__":
    unittest.main()
