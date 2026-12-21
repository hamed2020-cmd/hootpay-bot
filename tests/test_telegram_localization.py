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


if __name__ == "__main__":
    unittest.main()
