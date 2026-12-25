import json
import os
import unittest
from unittest.mock import patch

from api import index as app


class FakeRedis:
    def __init__(self):
        self.values = {}

    def set(self, key, value, nx=False, ex=None):
        if nx and key in self.values:
            return False
        self.values[key] = value
        return "OK"

    def get(self, key):
        return self.values.get(key)

    def delete(self, key):
        self.values.pop(key, None)
        return 1


class BoomPayCatalogScheduleTests(unittest.TestCase):
    def test_qstash_api_uses_existing_regional_qstash_url(self):
        with patch.dict(os.environ, {"QSTASH_URL": "https://qstash-eu-central-1.upstash.io"}, clear=False):
            self.assertEqual(app._qstash_api_base_url(), "https://qstash-eu-central-1.upstash.io")

    def test_schedule_is_created_with_stable_id_and_six_hour_cron(self):
        response = type("Response", (), {
            "status_code": 200,
            "json": lambda self: {"scheduleId": app.BOOMPAY_CATALOG_SCHEDULE_ID},
        })()
        with patch.object(app, "_qstash_configuration_ready", return_value=True), \
             patch.object(app, "QSTASH_TOKEN", "qstash-test-token"), \
             patch.object(app, "QSTASH_WORKER_URL", "https://example.com/internal/boompay/qstash-worker"), \
             patch.dict(os.environ, {"QSTASH_URL": "https://qstash-eu-central-1.upstash.io"}, clear=False), \
             patch.object(app.requests, "post", return_value=response) as post, \
             patch.object(app, "db_get", return_value={}), \
             patch.object(app, "db_set") as db_set:
            result = app.ensure_boompay_catalog_schedule()

        self.assertTrue(result["ok"])
        args, kwargs = post.call_args
        self.assertEqual(args[0], "https://qstash-eu-central-1.upstash.io/v2/schedules/https://example.com/internal/boompay/qstash-worker")
        self.assertEqual(kwargs["headers"]["Upstash-Cron"], "0 */6 * * *")
        self.assertEqual(kwargs["headers"]["Upstash-Schedule-Id"], app.BOOMPAY_CATALOG_SCHEDULE_ID)
        self.assertRegex(kwargs["headers"]["Upstash-Label"], r"^[A-Za-z0-9_-]+$")
        db_set.assert_called_once()

    def test_schedule_http_error_exposes_only_a_safe_normalized_diagnostic(self):
        response = type("Response", (), {
            "status_code": 400,
            "json": lambda self: {"error": "Invalid cron expression!"},
        })()
        with patch.object(app, "_qstash_configuration_ready", return_value=True), \
             patch.object(app, "QSTASH_TOKEN", "qstash-test-token"), \
             patch.object(app, "QSTASH_WORKER_URL", "https://example.com/internal/boompay/qstash-worker"), \
             patch.object(app.requests, "post", return_value=response):
            result = app.ensure_boompay_catalog_schedule()
        self.assertEqual(result["reason"], "qstash_http_400_invalid_cron_expression")
        self.assertNotIn("token", result["reason"])

    def test_scheduled_refresh_runs_catalog_refresh_and_records_success(self):
        fake_redis = FakeRedis()
        snapshot = {"updated_at": 1800000000, "fx_rate": "54.25", "fx_date": "2026-12-25", "products": [{"id": "p1"}]}
        with patch.object(app, "redis", fake_redis), \
             patch.object(app, "REDIS_DOWN", False), \
             patch.object(app, "refresh_boompay_catalog", return_value=snapshot) as refresh, \
             patch.object(app, "record_boompay_catalog_refresh", return_value=True) as record, \
             patch.object(app, "notify_admin") as notify:
            result = app.run_scheduled_boompay_catalog_refresh()

        self.assertTrue(result["ok"])
        self.assertEqual(result["products"], 1)
        self.assertEqual(result["fx_rate"], "54.25")
        refresh.assert_called_once_with()
        record.assert_called_once_with(snapshot, source="scheduled")
        notify.assert_called_once()
        self.assertIn("boompay_catalog_refresh_success:", notify.call_args.kwargs["event_key"])
        self.assertIsNone(fake_redis.get(app.BOOMPAY_CATALOG_REFRESH_LOCK_KEY))


    def test_refresh_history_keeps_only_ten_entries_and_tracks_next_run(self):
        saved = {}
        with patch.object(app, "redis", FakeRedis()), \
             patch.object(app, "REDIS_DOWN", False), \
             patch.object(app, "db_get", return_value={"history": [{"at": i} for i in range(12)]}), \
             patch.object(app, "db_set", side_effect=lambda key, value: saved.update(value)), \
             patch.object(app.time, "time", return_value=1800000000):
            result = app.record_boompay_catalog_refresh({
                "updated_at": 1800000000, "fx_rate": "54.25",
                "fx_date": "2026-12-25", "products": [{"id": "p1"}],
            }, source="scheduled")
        self.assertTrue(result)
        self.assertEqual(len(saved["history"]), 10)
        self.assertTrue(saved["history"][0]["ok"])
        self.assertEqual(saved["history"][0]["products"], 1)
        self.assertGreater(saved["next_run_at"], 1800000000)

    def test_scheduled_refresh_failure_is_recorded_and_notifies_admin(self):
        fake_redis = FakeRedis()
        with patch.object(app, "redis", fake_redis), \
             patch.object(app, "REDIS_DOWN", False), \
             patch.object(app, "refresh_boompay_catalog", side_effect=app.BoomPayError("provider unavailable")), \
             patch.object(app, "db_get", return_value={}), \
             patch.object(app, "db_set") as db_set, \
             patch.object(app, "notify_admin") as notify:
            result = app.run_scheduled_boompay_catalog_refresh()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "catalog_refresh_failed")
        db_set.assert_called_once()
        notify.assert_called_once()
        self.assertIn("boompay_catalog_refresh_failure:", notify.call_args.kwargs["event_key"])
        self.assertIsNone(fake_redis.get(app.BOOMPAY_CATALOG_REFRESH_LOCK_KEY))

    def test_scheduled_refresh_fails_closed_when_another_refresh_holds_lock(self):
        fake_redis = FakeRedis()
        fake_redis.values[app.BOOMPAY_CATALOG_REFRESH_LOCK_KEY] = "existing-lock"
        with patch.object(app, "redis", fake_redis), \
             patch.object(app, "REDIS_DOWN", False), \
             patch.object(app, "refresh_boompay_catalog") as refresh:
            result = app.run_scheduled_boompay_catalog_refresh()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "refresh_already_running")
        refresh.assert_not_called()
        self.assertEqual(fake_redis.get(app.BOOMPAY_CATALOG_REFRESH_LOCK_KEY), "existing-lock")

    def test_qstash_worker_routes_catalog_refresh_payload(self):
        client = app.app.test_client()
        with patch.object(app, "_qstash_configuration_ready", return_value=True), \
             patch.object(app, "verify_qstash_request", return_value=True), \
             patch.object(app, "run_scheduled_boompay_catalog_refresh", return_value={
                 "ok": True, "source": "scheduled", "products": 12,
             }) as refresh:
            response = client.post(
                "/internal/boompay/qstash-worker",
                data=json.dumps({"type": "boompay_fx_catalog_refresh"}),
                headers={"Upstash-Signature": "verified-test-signature"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["products"], 12)
        refresh.assert_called_once_with()


    def test_store_categories_come_from_english_service_name_first(self):
        self.assertEqual(
            app.classify_boompay_product({"name": "ElevenLabs API 131K Credits"}),
            "provider_elevenlabs",
        )
        self.assertEqual(
            app.classify_boompay_product({"name": "Envato Elements Subscription - 1 Month"}),
            "provider_envato_elements",
        )
        self.assertEqual(
            app.classify_boompay_product({"name": "اشتراك Canva Pro لمدة شهر"}),
            "provider_canva",
        )

    def test_unknown_brand_is_taken_verbatim_from_product_title_without_brand_aliases(self):
        self.assertEqual(
            app.boompay_service_details({"name": "Canva Pro 1 Month FW"}),
            ("Canva", ""),
        )
        self.assertEqual(
            app.boompay_service_details({"name": "Apple Music Family 12 Months"}),
            ("Apple Music", ""),
        )

    def test_arabic_service_name_is_used_when_no_english_name_exists(self):
        self.assertEqual(
            app.boompay_service_details({"name": "اشتراك منصة تعليمية شهر"}),
            ("منصة تعليمية", ""),
        )

    def test_category_labels_use_provider_title_and_manual_category_assignment(self):
        snapshot = {"products": [
            {"provider_id": "1", "name": "ElevenLabs API 131K Credits"},
            {"provider_id": "2", "name": "ElevenLabs Creator 12 Months"},
        ]}
        self.assertEqual(
            app.boompay_product_category(snapshot["products"][0], {"1": "provider_wrong"}),
            "provider_wrong",
        )
        self.assertEqual(
            app.boompay_category_labels(snapshot)["provider_elevenlabs"],
            "ElevenLabs",
        )

    def test_provider_description_html_renders_tags_not_literal_markup(self):
        rendered = app.boompay_provider_description_html(
            "<b>Benefits</b><blockquote>Great value<br>Over 100 items</blockquote>"
        )
        self.assertIn("<b>Benefits</b>", rendered)
        self.assertIn("<blockquote>", rendered)
        self.assertIn("Great value", rendered)
        self.assertIn("Over 100 items", rendered)

    def test_product_display_ignores_legacy_override_and_preserves_provider_name(self):
        with patch.object(app, "get_boompay_product_display_overrides", return_value={
            "p-1": {"name": "My Apple Plan", "emoji": "🎵"}
        }):
            self.assertEqual(
                app.boompay_product_display({"provider_id": "p-1", "name": "Apple Music 5 Months"}),
                ("Apple Music 5 Months", ""),
            )
            snapshot = {"products": [{"provider_id": "p-1", "name": "Apple Music 5 Months"}]}
            self.assertEqual(app.boompay_category_labels(snapshot)["provider_apple_music"], "Apple Music")

    def test_boompay_product_and_category_buttons_use_primary_style(self):
        snapshot = {
            "version": "v1",
            "products": [{
                "provider_id": "1", "name": "ElevenLabs API 131K Credits",
                "available": True, "customer_price_egp": "275",
            }],
        }
        with patch.object(app, "boompay_display_price", return_value="275.00 ج.م"):
            keyboard = app.boompay_store_keyboard(snapshot, category="provider_elevenlabs")
        self.assertEqual(keyboard[0][0]["style"], "primary")
        self.assertEqual(keyboard[-1][0]["style"], "primary")

    def test_category_keyboard_buttons_use_primary_style(self):
        snapshot = {"updated_at": int(app.time.time()), "products": [
            {"provider_id": "1", "name": "Envato Elements Subscription"},
        ]}
        with patch.object(app, "get_products", return_value=[]), \
             patch.object(app, "get_hidden_cats", return_value=[]), \
             patch.object(app, "get_custom_cats", return_value={}), \
             patch.object(app, "get_boompay_catalog", return_value=snapshot), \
             patch.object(app, "get_boompay_category_overrides", return_value={}):
            keyboard = app.cats_kb()
        self.assertNotIn("style", keyboard[0][0])
        self.assertIn("Envato Elements", keyboard[0][0]["text"] )

    def test_admin_refresh_status_tolerates_malformed_saved_counts_and_history(self):
        corrupt_status = {
            "last_success_at": "not-a-timestamp",
            "last_product_count": "broken",
            "schedule_id": "schedule-1",
            "next_run_at": "invalid",
            "history": [
                {"at": "bad-time", "ok": True, "products": "not-a-number", "fx_rate": "54.2"},
                None,
                {"at": 1800000000, "ok": False, "error": "provider_unavailable"},
            ],
        }
        with patch.object(app, "db_get", return_value=corrupt_status), \\
             patch.object(app, "get_boompay_catalog", return_value={}):
            rendered = app.format_boompay_catalog_refresh_status()

        self.assertIn("تحديث الدولار والكتالوج", rendered)
        self.assertIn("المنتجات المتاحة: <b>0</b>", rendered)
        self.assertIn("54.2", rendered)
        self.assertIn("provider_unavailable", rendered)

if __name__ == "__main__":
    unittest.main()
