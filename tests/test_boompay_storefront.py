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

    def test_first_page_shows_first_twenty_and_next_button(self):
        keyboard = bot.boompay_store_keyboard(self.snapshot, 0)
        product_rows = [row for row in keyboard if row[0]["callback_data"].startswith("bp_item:")]
        self.assertEqual(len(product_rows), 20)
        self.assertEqual(product_rows[0][0]["callback_data"], "bp_item:0:v1234567:0")
        self.assertEqual(product_rows[-1][0]["callback_data"], "bp_item:19:v1234567:0")
        self.assertEqual(
            keyboard[-1],
            [{"text": "التالي ➡️", "callback_data": "bp_page:1:v1234567"}],
        )

    def test_middle_page_keeps_global_product_indexes_and_both_navigation_buttons(self):
        keyboard = bot.boompay_store_keyboard(self.snapshot, 1)
        product_rows = [row for row in keyboard if row[0]["callback_data"].startswith("bp_item:")]
        self.assertEqual(len(product_rows), 20)
        self.assertEqual(product_rows[0][0]["callback_data"], "bp_item:20:v1234567:1")
        self.assertEqual(product_rows[-1][0]["callback_data"], "bp_item:39:v1234567:1")
        self.assertEqual(
            keyboard[-1],
            [
                {"text": "⬅️ السابقة", "callback_data": "bp_page:0:v1234567"},
                {"text": "التالي ➡️", "callback_data": "bp_page:2:v1234567"},
            ],
        )

    def test_last_page_contains_remaining_seventeen_products_and_previous_button(self):
        keyboard = bot.boompay_store_keyboard(self.snapshot, 3)
        product_rows = [row for row in keyboard if len(row) == 1]
        self.assertEqual(len(product_rows), 17)
        self.assertEqual(product_rows[0][0]["callback_data"], "bp_item:60:v1234567:3")
        self.assertEqual(product_rows[-1][0]["callback_data"], "bp_item:76:v1234567:3")
        self.assertEqual(
            keyboard[-1],
            [{"text": "⬅️ السابقة", "callback_data": "bp_page:2:v1234567"}],
        )

    def test_page_button_renders_the_requested_page(self):
        with patch.object(bot, "get_boompay_catalog", return_value=self.snapshot), patch.object(bot, "edit") as edit:
            bot.handle_cb("100", 100, 1, "bp_page:1:v1234567")
        args = edit.call_args.args
        self.assertIn("الصفحة: 2 من 4", args[2])
        self.assertEqual(args[3][0][0]["callback_data"], "bp_item:20:v1234567:1")

    def test_product_back_button_returns_to_the_same_page(self):
        with patch.object(bot, "get_boompay_catalog", return_value=self.snapshot), patch.object(bot, "edit") as edit:
            bot.handle_cb("100", 100, 1, "bp_item:22:v1234567:1")
        keyboard = edit.call_args.args[3]
        self.assertEqual(
            keyboard[-1][0]["callback_data"],
            "bp_page:1:v1234567",
        )


if __name__ == "__main__":
    unittest.main()
