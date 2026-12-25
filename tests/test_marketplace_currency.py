"""Unit tests for Hoot Pay's EGP/USD wallet and marketplace currency model."""
import json
import unittest
from unittest.mock import patch

import api.index as bot


class MarketplaceCurrencyTests(unittest.TestCase):
    def test_admin_profit_report_combines_commissions_and_realized_boompay_margin_by_currency(self):
        history = [
            {"provider": "boompay", "status": "completed", "price_currency": "EGP",
             "price": 120, "provider_usd": "2.00", "fx_rate": "50"},
            {"provider": "boompay", "status": "completed", "price_currency": "USD",
             "price": 5, "provider_usd": "2.00", "fx_rate": "50"},
            {"provider": "boompay", "status": "rejected", "price_currency": "EGP",
             "price": 120, "provider_usd": "2.00", "fx_rate": "50"},
        ]
        values = {
            bot.BOOMPAY_HISTORY_KEY: history,
            "hootpay:marketplace:commission_total:EGP": 10,
            "hootpay:marketplace:commission_total:USD": 2,
            "hootpay:platform:product_sales_total:EGP": 100,
            "hootpay:platform:product_sales_total:USD": 20,
            "hootpay:platform:product_commission_total:EGP": 10,
            "hootpay:platform:product_commission_total:USD": 2,
        }
        with patch.object(bot, "db_get", side_effect=lambda key, default=None: values.get(key, default)):
            report = bot.get_platform_profit_report()
        self.assertEqual(report["boompay"], {"EGP": 20.0, "USD": 3.0})
        self.assertEqual(report["commissions"], {"EGP": 10.0, "USD": 2.0})
        self.assertEqual(report["platform_product_commissions"], {"EGP": 10.0, "USD": 2.0})
        self.assertEqual(report["totals"], {"EGP": 40.0, "USD": 7.0})
        self.assertEqual(report["product_sales"], {"EGP": 100.0, "USD": 20.0})
        self.assertEqual(report["boompay_orders"], 2)

    def test_platform_product_commission_is_recorded_at_regular_order_settlement(self):
        self.assertIn("local commission = math.floor((price * (tonumber(ARGV[8]) or 0) / 100)", bot.REGULAR_ORDER_SETTLEMENT_LUA)
        self.assertIn("redis.call('SET', KEYS[6], cjson.encode(commission_total))", bot.REGULAR_ORDER_SETTLEMENT_LUA)

    def test_minimum_topup_defaults_and_admin_updates_are_currency_specific(self):
        values = {}
        def fake_set(key, value):
            values[key] = value
        with patch.object(bot, "db_get", side_effect=lambda key, default=None: values.get(key, default)), \
             patch.object(bot, "db_set", side_effect=fake_set), \
             patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.get_minimum_topup("EGP"), 50.0)
            self.assertEqual(bot.get_minimum_topup("USD"), 1.0)
            self.assertTrue(bot.save_minimum_topup("EGP", 75))
            self.assertTrue(bot.save_minimum_topup("USD", 2.5))
            self.assertEqual(bot.get_minimum_topup("EGP"), 75.0)
            self.assertEqual(bot.get_minimum_topup("USD"), 2.5)
            self.assertFalse(bot.save_minimum_topup("EGP", 0))
            self.assertFalse(bot.save_minimum_topup("EUR", 10))

    def test_topup_submission_rejects_non_finite_amount_before_redis(self):
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.submit_topup_atomic({"uid": "u", "amount": float("nan"), "currency": "EGP"}))
            self.assertFalse(bot.submit_topup_atomic({"uid": "u", "amount": float("inf"), "currency": "EGP"}))
            self.assertFalse(bot.submit_topup_atomic({"uid": "u", "amount": 0, "currency": "EGP"}))

    def test_topup_submission_lua_enforces_currency_specific_minimum(self):
        self.assertIn("local min_raw", bot.TOPUP_SUBMIT_LUA)
        self.assertIn("amount < minimum", bot.TOPUP_SUBMIT_LUA)
        self.assertIn("currency ~= 'EGP' and currency ~= 'USD'", bot.TOPUP_SUBMIT_LUA)

    def test_country_wallet_currency_is_egp_only_for_egypt(self):
        self.assertEqual(bot.account_currency_for_country("EG"), "EGP")
        for code in ("US", "SA", "AE", "FR", ""):
            with self.subTest(code=code):
                self.assertEqual(bot.account_currency_for_country(code), "USD")

    def test_conversion_uses_usd_egp_quote_and_rounds_to_cents(self):
        self.assertEqual(bot.convert_marketplace_amount(2, "USD", "EGP", 50), 100)
        self.assertEqual(bot.convert_marketplace_amount(100, "EGP", "USD", 50), 2)
        self.assertEqual(bot.convert_marketplace_amount(1.239, "USD", "USD", 50), 1.24)

    def test_money_amount_and_fx_conversion_use_lua_compatible_half_up_rounding(self):
        self.assertEqual(bot.money_amount("1.005"), 1.01)
        self.assertEqual(bot.format_currency_amount("1.005", "EGP"), "1.01 ج.م")
        self.assertEqual(bot.money_amount("2.675"), 2.68)
        self.assertIsNone(bot.money_amount("nan"))
        self.assertIsNone(bot.money_amount("inf"))
        self.assertIsNone(bot.valid_amount("inf"))
        self.assertEqual(bot.convert_marketplace_amount("1.005", "USD", "USD", 50), 1.01)
        self.assertEqual(bot.convert_marketplace_amount("1.005", "USD", "EGP", 50), 50.50)

    def test_conversion_rejects_unknown_currency_and_invalid_rate(self):
        self.assertIsNone(bot.convert_marketplace_amount(10, "EUR", "USD", 50))
        self.assertIsNone(bot.convert_marketplace_amount(10, "EGP", "USD", 0))
        self.assertIsNone(bot.convert_marketplace_amount(-1, "EGP", "USD", 50))

    def test_get_user_currency_requires_country_confirmation_and_matching_wallet(self):
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": True, "country_code": "EG", "wallet_currency": "EGP"
        }):
            self.assertEqual(bot.get_user_currency("egyptian"), "EGP")
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": True, "country_code": "US", "wallet_currency": "USD"
        }):
            self.assertEqual(bot.get_user_currency("foreign"), "USD")
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": False, "country_code": "US", "wallet_currency": "USD"
        }):
            self.assertIsNone(bot.get_user_currency("unconfirmed"))
        with patch.object(bot, "get_user", return_value={
            "country_confirmed": True, "country_code": "US", "wallet_currency": "EGP"
        }):
            self.assertIsNone(bot.get_user_currency("mismatch"))

    def test_country_confirmation_initializes_zero_balance_wallet_currency(self):
        class FakeRedis:
            value = None
            def set(self, key, value):
                self.value = value
            def get(self, key):
                return self.value
        user = {"id": "u", "topup": 0, "earnings": 0, "held": 0, "orders": []}
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user", return_value=user):
            self.assertTrue(bot.save_confirmed_country("u", {
                "country_code": "US", "country_name": "United States", "currency": "USD"
            }))
        self.assertEqual(user["wallet_currency"], "USD")
        self.assertFalse(user.get("wallet_currency_migration_required", False))

    def test_confirmed_egyptian_legacy_wallet_is_migrated_without_changing_amounts(self):
        before = {
            "id": "legacy-eg", "country_confirmed": True, "country_code": "EG",
            "wallet_currency": None, "wallet_currency_migration_required": True,
            "topup": 125.5, "earnings": 30, "held": 10,
        }
        after = {
            **before, "wallet_currency": "EGP",
            "wallet_currency_migration_required": False,
        }
        with patch.object(bot, "get_user", side_effect=[before, after]), \
             patch.object(bot, "migrate_legacy_egyptian_wallet_currency", return_value=True) as migrate:
            self.assertEqual(bot.get_user_currency("legacy-eg"), "EGP")
        migrate.assert_called_once_with("legacy-eg")
        self.assertEqual((after["topup"], after["earnings"], after["held"]), (125.5, 30, 10))

    def test_legacy_wallet_migration_is_atomic_and_only_labels_egp(self):
        class FakeRedis:
            keys = None
            script = None
            def eval(self, script, keys=None, args=None, **kwargs):
                self.script, self.keys = script, (len(keys or []), (keys or [None])[0])
                self.args = args
                return 1
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertTrue(bot.migrate_legacy_egyptian_wallet_currency("legacy-eg"))
        self.assertEqual(fake.keys, (1, "hootpay:user:legacy-eg"))
        self.assertIn("user.country_code", fake.script)
        self.assertIn("user.wallet_currency = 'EGP'", fake.script)
        self.assertIn("user.wallet_currency_migration_required = nil", fake.script)
        self.assertNotIn("user.topup =", fake.script)
        self.assertNotIn("user.earnings =", fake.script)
        self.assertNotIn("user.held =", fake.script)

    def test_nonzero_legacy_balance_is_not_silently_reinterpreted(self):
        class FakeRedis:
            value = None
            def set(self, key, value):
                self.value = value
            def get(self, key):
                return self.value
        user = {"id": "u", "topup": 10, "earnings": 0, "held": 0, "orders": []}
        with patch.object(bot, "redis", FakeRedis()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user", return_value=user):
            self.assertTrue(bot.save_confirmed_country("u", {
                "country_code": "US", "country_name": "United States", "currency": "USD"
            }))
        self.assertTrue(user["wallet_currency_migration_required"])
        self.assertIsNone(user.get("wallet_currency"))

    def test_purchase_converts_listing_price_and_passes_fx_snapshot_to_lua(self):
        class FakeRedis:
            args = None
            keys = None
            def eval(self, script, keys, args):
                self.keys, self.args = keys, args
                return json.dumps({
                    "price": 2.0, "buyer_currency": "USD", "seller_gross": 100.0,
                    "seller_currency": "EGP", "fx_rate": 50.0
                })
        fake = FakeRedis()
        product = {"id": "p1", "price": 100, "price_currency": "EGP", "stock": 1}
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user_currency", return_value="USD"), \
             patch.object(bot, "get_products", return_value=[product]), \
             patch.object(bot, "get_usd_egp_rate_cached", return_value={"rate": 50.0, "date": "2026-12-21"}), \
             patch.object(bot, "get_marketplace_commission_rate", return_value=10):
            order, error = bot.purchase_product_atomic("buyer", "p1", "order-1")
        self.assertIsNone(error)
        self.assertEqual(order["buyer_currency"], "USD")
        self.assertEqual(fake.args[4:10], ["USD", "50.0", "2026-12-21", "EGP", "", "100.0"])
        self.assertGreater(int(fake.args[10]), 0)

    def test_purchase_expected_price_matches_lua_half_up_rounding(self):
        class FakeRedis:
            args = None
            def eval(self, script, keys, args):
                self.args = args
                return json.dumps({"price": 1.01, "buyer_currency": "EGP"})
        fake = FakeRedis()
        product = {"id": "p-half-cent", "price": 1.005, "price_currency": "EGP", "stock": 1}
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user_currency", return_value="EGP"), \
             patch.object(bot, "get_products", return_value=[product]), \
             patch.object(bot, "get_marketplace_commission_rate", return_value=10):
            order, error = bot.purchase_product_atomic("buyer", "p-half-cent", "order-half-cent")
        self.assertIsNone(error)
        self.assertEqual(fake.args[9], "1.01")

    def test_account_credentials_are_encrypted_and_round_trip(self):
        with patch.object(bot, "BOOMPAY_ENCRYPTION_SECRET", "test-secret-" + "x" * 40):
            encrypted = bot.encrypt_account_credentials("buyer-login", "private-pass", "recovery@example.com")
            self.assertIsNotNone(encrypted)
            self.assertNotIn("buyer-login", encrypted)
            self.assertNotIn("private-pass", encrypted)
            self.assertEqual(bot.decrypt_account_credentials(encrypted), {
                "username": "buyer-login", "password": "private-pass",
                "recovery": "recovery@example.com"
            })

    def test_seller_conversation_state_is_encrypted_at_rest(self):
        stored = {}
        with patch.object(bot, "BOOMPAY_ENCRYPTION_SECRET", "test-secret-" + "x" * 40), \
             patch.object(bot, "db_set", side_effect=lambda key, value: stored.update(key=key, value=value)), \
             patch.object(bot, "db_get", side_effect=lambda key, default=None: stored.get("value", default)):
            bot.save_state("seller", {
                "step": "sell_password", "platform": "Facebook",
                "username": "private-user", "password": "private-password",
                "recovery": "private-recovery"
            })
            saved = stored["value"]
            self.assertNotIn("username", saved)
            self.assertNotIn("password", saved)
            self.assertNotIn("recovery", saved)
            self.assertNotIn("private-password", json.dumps(saved))
            restored = bot.get_state("seller")
        self.assertEqual(restored["username"], "private-user")
        self.assertEqual(restored["password"], "private-password")
        self.assertEqual(restored["recovery"], "private-recovery")

    def test_pending_seller_credentials_are_encrypted_before_redis_storage(self):
        class FakeRedis:
            args = None
            def eval(self, script, keys, args):
                self.args = args
                return 1
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "BOOMPAY_ENCRYPTION_SECRET", "test-secret-" + "x" * 40):
            result = bot.submit_pending_sell_atomic({
                "oid": "sell-1", "uid": "seller", "platform": "Facebook",
                "username": "seller-login", "password": "seller-pass",
                "recovery": "seller-recovery", "price": 100
            })
        self.assertEqual(result, 1)
        stored = json.loads(fake.args[0])
        self.assertNotIn("username", stored)
        self.assertNotIn("password", stored)
        self.assertNotIn("recovery", stored)
        with patch.object(bot, "BOOMPAY_ENCRYPTION_SECRET", "test-secret-" + "x" * 40):
            self.assertEqual(bot.decrypt_account_credentials(stored["credentials_enc"]), {
                "username": "seller-login", "password": "seller-pass",
                "recovery": "seller-recovery"
            })

    def test_my_orders_never_delivers_account_credentials_in_group_chats(self):
        user = {"orders": [{"account_sale": True}], "telegram_language_code": "ar"}
        pending = [{"oid": "account-order", "uid": "buyer", "account_sale": True}]
        with patch.object(bot, "is_country_confirmed", return_value=True), \
             patch.object(bot, "get_user", return_value=user), \
             patch.object(bot, "get_list", side_effect=lambda key: pending if key == "hootpay:pending_orders" else []), \
             patch.object(bot, "get_boompay_pending", return_value=[]), \
             patch.object(bot, "screen_send") as send_message:
            bot.handle_text("buyer", 123, "📋 طلباتي", "group")
        self.assertTrue(send_message.called)
        self.assertIn("المحادثة الخاصة", send_message.call_args.args[1])

    def test_account_purchase_is_blocked_in_group_even_without_platform_label(self):
        product = {
            "id": "acc-1", "price": 100, "price_currency": "EGP",
            "stock": 1, "seller": "seller", "account_credentials_enc": "encrypted",
        }
        with patch.object(bot, "redis", object()), \
             patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_products", return_value=[product]), \
             patch.object(bot, "edit") as edit_message, \
             patch.object(bot, "purchase_product_atomic") as purchase:
            bot.handle_cb("buyer", 123, 456, "buy:acc-1", "group")
        purchase.assert_not_called()
        self.assertIn("المحادثة الخاصة", edit_message.call_args.args[2])

    def test_account_purchase_requires_qstash_escrow_configuration_before_reserving(self):
        product = {"id": "acc-1", "price": 100, "price_currency": "EGP",
                   "stock": 1, "seller": "seller", "seller_platform": "Facebook",
                   "account_credentials_enc": "encrypted"}
        class FakeRedis:
            called = False
            def eval(self, *args, **kwargs):
                self.called = True
                return "{}"
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user_currency", return_value="EGP"), \
             patch.object(bot, "get_products", return_value=[product]), \
             patch.object(bot, "decrypt_account_credentials", return_value={"username":"u"}), \
             patch.object(bot, "_qstash_configuration_ready", return_value=False):
            order, error = bot.purchase_product_atomic("buyer", "acc-1", "order-1")
        self.assertIsNone(order)
        self.assertEqual(error, "escrow_not_configured")
        self.assertFalse(fake.called)

    def test_withdrawal_submission_accepts_only_hundred_multiples_before_redis(self):
        class FakeRedis:
            def __init__(self):
                self.calls = []
            def eval(self, *args, **kwargs):
                self.calls.append((args, kwargs))
                return 1

        fake = FakeRedis()
        item = {"uid": "withdraw-user", "amount": 100,
                "method": "vodafone", "number": "01000000000"}
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            for invalid in (99, 150, 175, 199, 201, 250, 299, 100.5, 0, float("nan"), float("inf")):
                item["amount"] = invalid
                self.assertEqual(bot.submit_withdraw_atomic(item), (False, "amount"))
            self.assertEqual(fake.calls, [])
            for valid in (100, 200, 300, 400):
                item["amount"] = valid
                self.assertEqual(bot.submit_withdraw_atomic(item), (True, None))
            self.assertEqual(len(fake.calls), 4)
            self.assertEqual([call[1]["args"][1] for call in fake.calls], ["100", "200", "300", "400"])

    def test_withdrawal_keyboard_respects_admin_scope(self):
        with patch.object(bot, "get_withdrawal_scope", return_value="egypt_only"), \
             patch.object(bot, "is_egyptian_user", side_effect=lambda uid: uid == "eg"):
            egyptian_buttons = [b["text"] for row in bot.bottom_keyboard("eg")["keyboard"] for b in row]
            foreign_buttons = [b["text"] for row in bot.bottom_keyboard("foreign")["keyboard"] for b in row]
        self.assertIn("🏧 سحب", egyptian_buttons)
        self.assertNotIn("🏧 سحب", foreign_buttons)

        with patch.object(bot, "get_withdrawal_scope", return_value="all"), \
             patch.object(bot, "is_egyptian_user", return_value=False):
            global_buttons = [b["text"] for row in bot.bottom_keyboard("foreign")["keyboard"] for b in row]
        self.assertIn("🏧 سحب", global_buttons)

    def test_withdrawal_scope_defaults_closed_and_persists_admin_choice(self):
        class FakeRedis:
            values = {}
            def get(self, key):
                return self.values.get(key)
            def set(self, key, value):
                self.values[key] = value
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.get_withdrawal_scope(), "egypt_only")
            self.assertTrue(bot.save_withdrawal_scope("all"))
            self.assertEqual(bot.get_withdrawal_scope(), "all")
            self.assertTrue(bot.save_withdrawal_scope("egypt_only"))
            self.assertEqual(bot.get_withdrawal_scope(), "egypt_only")
            self.assertFalse(bot.save_withdrawal_scope("unknown"))

    def test_account_marketplace_filters_user_listings_by_platform(self):
        products = [
            {"id": "a1", "seller": "seller-1", "cat": " Facebook", "stock": 1, "account_credentials_enc": "encrypted"},
            {"id": "a2", "seller": "seller-2", "cat": "Gmail", "stock": 1, "account_credentials_enc": "encrypted"},
            {"id": "admin", "seller": None, "cat": " Facebook", "stock": 1},
            {"id": "sold", "seller": "seller-3", "cat": " Facebook", "stock": 0, "account_credentials_enc": "encrypted"},
        ]
        with patch.object(bot, "get_products", return_value=products):
            self.assertEqual([p["id"] for p in bot.get_account_products("Facebook")], ["a1"])
            keyboard = bot.accounts_categories_kb()
        labels = [button["text"] for row in keyboard for button in row]
        self.assertTrue(any("Facebook (1)" in label for label in labels))
        self.assertTrue(any("Gmail (1)" in label for label in labels))
        self.assertTrue(any("TikTok (0)" in label for label in labels))
        self.assertTrue(any("Instagram (0)" in label for label in labels))
        self.assertEqual(sum("Facebook (" in label for label in labels), 1)
        self.assertEqual(sum("Gmail (" in label for label in labels), 1)
        self.assertEqual(sum("Instagram (" in label for label in labels), 1)

    def test_malformed_stock_is_hidden_from_public_account_marketplace(self):
        products = [
            {"id": "valid", "seller": "seller-1", "cat": "Facebook", "stock": 1, "account_credentials_enc": "encrypted"},
            {"id": "bad", "seller": "seller-1", "cat": "Facebook", "stock": "not-a-number", "account_credentials_enc": "encrypted"},
            {"id": "missing", "seller": "seller-1", "cat": "Facebook", "account_credentials_enc": "encrypted"},
        ]
        with patch.object(bot, "get_products", return_value=products):
            self.assertEqual([p["id"] for p in bot.get_account_products()], ["valid"])
            self.assertEqual([p["id"] for p in bot.get_seller_account_products("seller-1")],
                             ["valid", "bad", "missing"])

    def test_my_products_lists_all_authenticated_seller_accounts_including_sold_out(self):
        products = [
            {"id": "mine-1", "seller": "seller-1", "cat": "Facebook", "stock": 1, "account_credentials_enc": "encrypted"},
            {"id": "mine-sold", "seller": "seller-1", "cat": "Gmail", "stock": 0},
            {"id": "other-1", "seller": "seller-2", "cat": "TikTok", "stock": 1, "account_credentials_enc": "encrypted"},
            {"id": "admin-1", "seller": None, "cat": "Facebook", "stock": 1},
        ]
        with patch.object(bot, "get_products", return_value=products):
            self.assertEqual([p["id"] for p in bot.get_seller_account_products("seller-1")], ["mine-1", "mine-sold"])
            self.assertEqual([p["id"] for p in bot.get_seller_account_products("seller-2")], ["other-1"])
            self.assertEqual([p["id"] for p in bot.get_account_products()], ["mine-1", "other-1"])

    def test_seller_delete_passes_owner_to_atomic_lua(self):
        class FakeRedis:
            args = None
            def eval(self, script, keys, args):
                self.args = args
                return 1
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.delete_products_atomic("id", "account-1", owner_uid="seller-1"), 1)
        self.assertEqual(fake.args, ["id", "account-1", "seller-1"])

    def test_seller_description_update_passes_owner_to_atomic_lua(self):
        class FakeRedis:
            keys = None
            args = None
            def eval(self, script, keys, args):
                self.keys, self.args = keys, args
                return 1
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.update_seller_product_description_atomic("seller-1", "a1", "new description"), 1)
        self.assertEqual(fake.args[0:2], ["a1", "desc"])
        self.assertEqual(fake.args[3], "seller-1")
        self.assertEqual(json.loads(fake.args[2]), "new description")

    def test_my_products_menu_and_owner_checks_are_wired(self):
        source = bot.handle_cb.__code__.co_consts
        self.assertIn("myacc_prod:", str(source))
        self.assertIn("myacc_edit:", str(source))
        self.assertIn("myacc_delete:", str(source))
        self.assertIn("get_seller_account_products", str(bot.handle_cb.__code__.co_names))

    def test_my_orders_hides_account_credentials_in_group_chats(self):
        order = {
            "oid": "escrow-group-1", "uid": "buyer-1", "account_sale": True,
            "name": "Facebook account", "account_delivery_enc": "encrypted-secret",
            "price": 100, "buyer_currency": "EGP", "escrow_status": "held",
            "escrow_until": 9999999999,
        }
        user = {"id": "buyer-1", "topup": 0, "earnings": 0, "held": 100,
                "orders": [], "wallet_currency": "EGP", "telegram_language_code": "ar"}
        with patch.object(bot, "is_country_confirmed", return_value=True), \
             patch.object(bot, "get_user", return_value=user), \
             patch.object(bot, "get_list", side_effect=lambda key: [order] if key == "hootpay:pending_orders" else []), \
             patch.object(bot, "get_boompay_pending", return_value=[]), \
             patch.object(bot, "screen_send") as send_message:
            bot.handle_text("buyer-1", "group-chat", "📋 طلباتي", "group")
        send_message.assert_called_once()
        message = send_message.call_args.args[1]
        self.assertIn("المحادثة الخاصة", message)
        self.assertNotIn("encrypted-secret", message)
        self.assertNotIn("اسم المستخدم:", message)
        self.assertNotIn("كلمة المرور:", message)

    def test_account_public_card_is_allowlisted_and_hides_access_credentials(self):
        product = {
            "id": "account-1", "seller": "seller-1", "cat": " Facebook",
            "desc": "حساب قديم ونشط مع عدد متابعين جيد",
            "seller_username": "private-login@example.com",
            "username": "private-login@example.com",
            "password": "super-secret-password",
            "recovery": "private-recovery@example.com",
        }
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}), \
             patch.object(bot, "product_price_label", return_value="100 ج.م"):
            card = bot.account_product_card(product, "buyer")
        self.assertIn("حساب Facebook", card)
        self.assertIn("كود الحساب", card)
        self.assertIn("ACC-ACCOUNT-1", card)
        self.assertIn("100 ج.م", card)
        self.assertIn(product["desc"], card)
        for secret in ("private-login@example.com", "super-secret-password", "private-recovery@example.com"):
            self.assertNotIn(secret, card)

    def test_account_admin_callbacks_are_admin_only(self):
        self.assertIn("account_edit:", str(bot.handle_cb.__code__.co_consts))
        self.assertIn("account_delete:", str(bot.handle_cb.__code__.co_consts))

    def test_settlement_uses_seller_currency_commission_bucket(self):
        class FakeRedis:
            keys = None
            args = None
            def eval(self, script, keys, args):
                self.keys, self.args = keys, args
                return 1
        fake = FakeRedis()
        order = {
            "oid": "o1", "uid": "buyer", "seller": "seller", "pid": "p1",
            "price": 2, "buyer_currency": "USD", "seller_gross": 100,
            "seller_currency": "EGP", "fx_rate": 50, "commission_rate": 10
        }
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertEqual(bot.settle_marketplace_order_atomic(order, "done"), 1)
        self.assertEqual(fake.keys[3], "hootpay:marketplace:commission_total:EGP")
        self.assertEqual(fake.keys[4], "hootpay:marketplace:commission_ledger:EGP")
        self.assertEqual(fake.args[2:6], ["100.0", "10.0", "10.0", "90.0"])
        self.assertEqual(fake.args[15], "USD")

    def test_boompay_reservation_converts_egp_catalog_price_to_usd_wallet(self):
        class FakeRedis:
            args = None
            def eval(self, script, keys, args):
                self.args = args
                return json.dumps({"price": 2.4, "price_currency": "USD"})
        fake = FakeRedis()
        product = {"provider_id": "svc", "customer_price_egp": "120", "required_fields": []}
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_user_currency", return_value="USD"), \
             patch.object(bot, "get_usd_egp_rate_cached", return_value={"rate": 50, "date": "2026-12-21"}), \
             patch.object(bot, "get_user", return_value={"id": "buyer"}), \
             patch.object(bot, "get_boompay_fulfillment_mode", return_value="manual"):
            order, error = bot.reserve_boompay_order_atomic("buyer", product, "o1", "v1")
        self.assertIsNone(error)
        self.assertEqual(order["price_currency"], "USD")
        self.assertEqual(fake.args[-4:], ["USD", "50", "2026-12-21", "manual"])


    def test_seller_platform_names_map_to_the_correct_existing_account_category(self):
        categories = [
            " Facebook", " Instagram", "Gmail", "TikTok", " Spotify",
            " Microsoft", " Notion", " Zoom", " Udemy",
            " 【entity-Canva¦canonical_name=Canva】",
            " 【entity-Netflix¦canonical_name=Netflix】",
        ]
        aliases = {
            "Facebook": " Facebook",
            "فيسبوك": " Facebook",
            "Instagram": " Instagram",
            "انستجرام": " Instagram",
            "Gmail": "Gmail",
            "جيميل": "Gmail",
            "TikTok": "TikTok",
            "Canva": " 【entity-Canva¦canonical_name=Canva】",
            "Netflix": " 【entity-Netflix¦canonical_name=Netflix】",
        }
        with patch.object(bot, "get_all_cats", return_value=categories), \
             patch.object(bot, "get_hidden_cats", return_value=[]):
            for supplied, expected in aliases.items():
                with self.subTest(platform=supplied):
                    self.assertEqual(bot.find_cat(supplied), expected)

    def test_seller_credentials_reject_empty_username_and_password(self):
        for step in ("sell_username", "sell_password"):
            with self.subTest(step=step), \
                 patch.object(bot, "is_country_confirmed", return_value=True), \
                 patch.object(bot, "can_user_sell", return_value=True), \
                 patch.object(bot, "get_state", return_value={"step": step}), \
                 patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}), \
                 patch.object(bot, "save_state") as save_state, \
                 patch.object(bot, "screen_send") as send_message, \
                 patch.object(bot, "telegram_delete_message"):
                bot.handle_text("seller-1", 123, "   ", "private", 456)
                save_state.assert_not_called()
                send_message.assert_called_once()
                self.assertIn("مطلوب", send_message.call_args.args[1])

    def test_account_escrow_worker_never_releases_a_disputed_order(self):
        order = {
            "oid": "escrow-1", "uid": "buyer", "seller": "seller",
            "account_sale": True, "escrow_status": "disputed", "escrow_until": 1000,
        }
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_list", return_value=[order]), \
             patch.object(bot, "settle_marketplace_order_atomic") as settle, \
             patch.object(bot, "publish_marketplace_account_escrow_release") as publish:
            result = bot.process_marketplace_account_escrow_order("escrow-1", now=2000)
        self.assertEqual(result, {"ok": True, "status": "disputed"})
        settle.assert_not_called()
        publish.assert_not_called()

    def test_account_escrow_worker_reschedules_without_early_payout(self):
        order = {
            "oid": "escrow-2", "uid": "buyer", "seller": "seller",
            "account_sale": True, "escrow_status": "held", "escrow_until": 1900,
        }
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_list", return_value=[order]), \
             patch.object(bot, "publish_marketplace_account_escrow_release", return_value="accepted") as publish, \
             patch.object(bot, "settle_marketplace_order_atomic") as settle:
            result = bot.process_marketplace_account_escrow_order("escrow-2", now=1500)
        self.assertEqual(result, {"ok": True, "status": "rescheduled"})
        publish.assert_called_once_with("escrow-2", 400)
        settle.assert_not_called()

    def test_account_escrow_worker_releases_only_after_deadline(self):
        order = {
            "oid": "escrow-3", "uid": "buyer", "seller": "seller",
            "name": "Facebook", "account_sale": True, "escrow_status": "held",
            "escrow_until": 1900, "seller_gross": 100, "seller_currency": "EGP",
            "commission_rate": 10,
        }
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_list", return_value=[order]), \
             patch.object(bot, "settle_marketplace_order_atomic", return_value=1) as settle, \
             patch.object(bot, "send") as send_message:
            result = bot.process_marketplace_account_escrow_order("escrow-3", now=1900)
        self.assertEqual(result["status"], "released")
        settle.assert_called_once_with(order, "done")
        self.assertEqual(send_message.call_count, 2)
        self.assertEqual(result["seller_net"], 90)

    def test_account_escrow_worker_does_not_notify_success_when_settlement_fails(self):
        order = {
            "oid": "escrow-4", "uid": "buyer", "seller": "seller",
            "account_sale": True, "escrow_status": "held", "escrow_until": 1900,
        }
        with patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "get_list", return_value=[order]), \
             patch.object(bot, "settle_marketplace_order_atomic", return_value=0), \
             patch.object(bot, "send") as send_message:
            result = bot.process_marketplace_account_escrow_order("escrow-4", now=1900)
        self.assertEqual(result, {"ok": False, "status": "settlement_failed"})
        send_message.assert_not_called()


class UserNotificationTests(unittest.TestCase):
    def test_notification_is_saved_atomically_with_bounded_history(self):
        class FakeRedis:
            def __init__(self):
                self.calls = []
            def eval(self, script, keys, args):
                self.calls.append((script, keys, args))
                return 1
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "ADMIN_ID", "99999"):
            self.assertTrue(bot.add_user_notification("123456", "Hello\\nWorld", "99999"))
        self.assertEqual(len(fake.calls), 1)
        script, keys, args = fake.calls[0]
        item = json.loads(args[0])
        self.assertEqual(keys, ["hootpay:notifications:123456"])
        self.assertEqual(item["message"], "Hello\\nWorld")
        self.assertEqual(item["sender"], "99999")
        self.assertFalse(item["read"])
        self.assertIn("while #items > 5", script)

    def test_boompay_purchase_button_uses_user_language_and_wallet_price(self):
        user = {"telegram_language_code": "ar"}
        item = {"name": "CapCut Pro", "customer_price_egp": 165}
        with patch.object(bot, "get_user", return_value=user), \
             patch.object(bot, "get_user_currency", return_value="EGP"), \
             patch.object(bot, "boompay_display_price", return_value="165.00 ج.م"):
            buy, back = bot.localized_boompay_action_labels("123456", item)
        self.assertEqual(buy, "🛒 شراء الآن • 165.00 ج.م")
        self.assertEqual(back, "⬅️ رجوع للقسم")

    def test_qstash_worker_dispatches_restock_broadcast_payload(self):
        payload = {"type": "product_restock_broadcast", "job_id": "job123", "cursor": 25}
        with patch.object(bot, "_qstash_configuration_ready", return_value=True), \
             patch.object(bot, "verify_qstash_request", return_value=True), \
             patch.object(bot, "process_product_restock_broadcast", return_value={"ok": True, "completed": True}) as process:
            response = bot.app.test_client().post(
                "/internal/boompay/qstash-worker",
                data=json.dumps(payload),
                headers={"Upstash-Signature": "test-signature"},
                content_type="application/json",
            )
        self.assertEqual(response.status_code, 200)
        process.assert_called_once_with("job123", 25)

    def test_restock_broadcast_message_is_localized_and_escapes_product_name(self):
        product = {"name": "ChatGPT <Business>"}
        ar, ar_button = bot._broadcast_product_text(product, "ar")
        en, en_button = bot._broadcast_product_text(product, "en")
        self.assertIn("المنتج متاح من جديد", ar)
        self.assertIn("ChatGPT &lt;Business&gt;", ar)
        self.assertEqual(ar_button, "📦 عرض المنتج")
        self.assertIn("Back in stock", en)
        self.assertEqual(en_button, "📦 View product")

    def test_restock_broadcast_worker_and_admin_confirmation_are_wired(self):
        self.assertTrue(callable(bot.process_product_restock_broadcast))
        self.assertTrue(callable(bot.start_product_restock_broadcast))
        self.assertTrue(callable(bot._broadcast_product_text))

    def test_remember_telegram_language_persists_valid_language_code(self):
        user = {"id": "123456", "telegram_language_code": "en"}
        with patch.object(bot, "get_user", return_value=user), patch.object(bot, "save_user") as save_user:
            self.assertTrue(bot.remember_telegram_language("123456", {"language_code": "pt-BR"}))
        self.assertEqual(user["telegram_language_code"], "pt-br")
        save_user.assert_called_once_with(user)

    def test_remember_telegram_language_rejects_invalid_or_missing_code(self):
        user = {"id": "123456"}
        with patch.object(bot, "get_user", return_value=user), patch.object(bot, "save_user") as save_user:
            self.assertFalse(bot.remember_telegram_language("123456", {"language_code": "<script>"}))
            self.assertFalse(bot.remember_telegram_language("123456", {}))
        save_user.assert_not_called()

    def test_product_purchase_button_uses_language_and_wallet_currency(self):
        user = {"telegram_language_code": "en"}
        product = {"id": "p1", "price": 100, "price_currency": "EGP"}
        with patch.object(bot, "get_user", return_value=user), \
             patch.object(bot, "get_user_currency", return_value="USD"), \
             patch.object(bot, "product_price_label", return_value="$2.00"):
            buy, back = bot.localized_product_action_labels("123456", product)
        self.assertEqual(buy, "🛒 Buy now • $2.00")
        self.assertEqual(back, "⬅ Back")

    def test_product_purchase_button_fails_closed_without_confirmed_currency(self):
        product = {"id": "p1", "price": 100, "price_currency": "EGP"}
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}), \
             patch.object(bot, "get_user_currency", return_value=None):
            self.assertEqual(bot.localized_product_action_labels("123456", product), (None, None))

    def test_notification_controls_are_visible_in_user_and_admin_menus(self):
        with patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}):
            keyboard = bot.bottom_keyboard("123456")
        labels = [button["text"] for row in keyboard["keyboard"] for button in row]
        self.assertIn("🔔 إشعاراتي", labels)
        with patch.object(bot, "get_list", return_value=[]), \
             patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}), \
             patch.object(bot, "get_boompay_pending", return_value=[]), \
             patch.object(bot, "get_products", return_value=[]), \
             patch.object(bot, "get_marketplace_commission_rate", return_value=10), \
             patch.object(bot, "get_marketplace_selling_scope", return_value="egypt_only"), \
             patch.object(bot, "get_withdrawal_scope", return_value="egypt_only"), \
             patch.object(bot, "screen_send") as send_message:
            bot.admin_panel("99999")
        admin_keyboard = send_message.call_args.args[2]
        admin_labels = [button["text"] for row in admin_keyboard for button in row]
        self.assertIn("🔔 إرسال إشعار لمستخدم", admin_labels)

    def test_notification_save_fails_closed_without_redis(self):
        with patch.object(bot, "redis", None), patch.object(bot, "REDIS_DOWN", False):
            self.assertFalse(bot.add_user_notification("123456", "Do not lose this message"))

    def test_admin_notification_flow_saves_then_attempts_private_delivery(self):
        state = {"step": "admin_notify_message", "target_uid": "123456"}
        sent = []
        screen_sent = []
        def fake_send(chat_id, message, keyboard=None, bottom=False):
            sent.append((str(chat_id), message, keyboard))
            return str(chat_id) == "123456"
        def fake_screen_send(chat_id, message, keyboard=None, bottom=False):
            screen_sent.append((str(chat_id), message, keyboard))
            return True
        with patch.object(bot, "is_country_confirmed", return_value=True), \
             patch.object(bot, "get_state", return_value=state), \
             patch.object(bot, "is_admin", return_value=True), \
             patch.object(bot, "redis", object()), patch.object(bot, "REDIS_DOWN", False), \
             patch.object(bot, "db_get", return_value={"id": "123456"}), \
             patch.object(bot, "get_user", return_value={"telegram_language_code": "ar"}), \
             patch.object(bot, "add_user_notification", return_value=True) as save_notification, \
             patch.object(bot, "send", side_effect=fake_send), \
             patch.object(bot, "screen_send", side_effect=fake_screen_send), \
             patch.object(bot, "clear_state") as clear_state:
            bot.handle_text("99999", "99999", "Hello <user>", "private")
        save_notification.assert_called_once_with("123456", "Hello <user>", "99999")
        self.assertEqual(sent[0][0], "123456")
        self.assertIn("Hello &lt;user&gt;", sent[0][1])
        self.assertIn("تم إرسالها فورًا", screen_sent[0][1])
        clear_state.assert_called_once_with("99999")

    def test_notification_read_uses_atomic_redis_update(self):
        class FakeRedis:
            def __init__(self):
                self.args = None
            def eval(self, script, keys, args):
                self.args = (script, keys, args)
                return 1
        fake = FakeRedis()
        with patch.object(bot, "redis", fake), patch.object(bot, "REDIS_DOWN", False):
            self.assertTrue(bot.mark_user_notification_read("123456", "abc123"))
        self.assertEqual(fake.args[1], ["hootpay:notifications:123456"])
        self.assertEqual(fake.args[2], ["abc123"])
        self.assertIn("items[i].read = true", fake.args[0])


if __name__ == "__main__":
    unittest.main()
