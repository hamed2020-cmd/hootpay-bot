import base64
import hashlib
import hmac
import json
import unittest
import time
from unittest.mock import patch

from api import index as app


def b64url(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def signed_request(key, body, url, now):
    header = b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = {
        "iss": "Upstash",
        "sub": url,
        "exp": now + 300,
        "nbf": now - 1,
        "iat": now,
        "jti": "test-message-id",
        "body": base64.urlsafe_b64encode(hashlib.sha256(body).digest()).decode("ascii"),
    }
    payload = b64url(json.dumps(claims, separators=(",", ":")).encode())
    signing_input = (header + "." + payload).encode("ascii")
    signature = b64url(hmac.new(key.encode(), signing_input, hashlib.sha256).digest())
    return header + "." + payload + "." + signature


class QStashVerificationTests(unittest.TestCase):
    def setUp(self):
        self.old_values = (
            app.QSTASH_CURRENT_SIGNING_KEY,
            app.QSTASH_NEXT_SIGNING_KEY,
            app.QSTASH_WORKER_URL,
        )
        app.QSTASH_CURRENT_SIGNING_KEY = "current-test-signing-key"
        app.QSTASH_NEXT_SIGNING_KEY = "next-test-signing-key"
        app.QSTASH_WORKER_URL = "https://example.com/internal/boompay/qstash-worker"
        self.now = 1_800_000_000
        self.body = b'{"task":"boompay"}'

    def tearDown(self):
        (app.QSTASH_CURRENT_SIGNING_KEY,
         app.QSTASH_NEXT_SIGNING_KEY,
         app.QSTASH_WORKER_URL) = self.old_values

    def test_accepts_current_and_next_signing_keys(self):
        for key in (app.QSTASH_CURRENT_SIGNING_KEY, app.QSTASH_NEXT_SIGNING_KEY):
            token = signed_request(key, self.body, app.QSTASH_WORKER_URL, self.now)
            self.assertTrue(app.verify_qstash_request(
                self.body, token, now=self.now
            ))

    def test_rejects_tampered_body_wrong_destination_and_invalid_signature(self):
        token = signed_request(
            app.QSTASH_CURRENT_SIGNING_KEY, self.body,
            app.QSTASH_WORKER_URL, self.now
        )
        self.assertFalse(app.verify_qstash_request(b'{"task":"other"}', token, now=self.now))
        self.assertFalse(app.verify_qstash_request(
            self.body, token, expected_url="https://evil.example/worker", now=self.now
        ))
        self.assertFalse(app.verify_qstash_request(self.body, token[:-1] + "x", now=self.now))

    def test_rejects_expired_not_yet_valid_and_non_upstash_tokens(self):
        expired = signed_request(
            app.QSTASH_CURRENT_SIGNING_KEY, self.body,
            app.QSTASH_WORKER_URL, self.now - 600
        )
        self.assertFalse(app.verify_qstash_request(self.body, expired, now=self.now))
        future = signed_request(
            app.QSTASH_CURRENT_SIGNING_KEY, self.body,
            app.QSTASH_WORKER_URL, self.now + 600
        )
        self.assertFalse(app.verify_qstash_request(self.body, future, now=self.now))
        token = signed_request(
            app.QSTASH_CURRENT_SIGNING_KEY, self.body,
            app.QSTASH_WORKER_URL, self.now
        )
        parts = token.split(".")
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
        claims["iss"] = "NotUpstash"
        payload = b64url(json.dumps(claims, separators=(",", ":")).encode())
        signing_input = (parts[0] + "." + payload).encode("ascii")
        signature = b64url(hmac.new(
            app.QSTASH_CURRENT_SIGNING_KEY.encode(), signing_input, hashlib.sha256
        ).digest())
        self.assertFalse(app.verify_qstash_request(
            self.body, parts[0] + "." + payload + "." + signature, now=self.now
        ))

    def test_signed_qstash_tick_is_noop_in_manual_mode(self):
        client = app.app.test_client()
        old_token = app.QSTASH_TOKEN
        app.QSTASH_TOKEN = "qstash-test-token"
        try:
            now = int(time.time())
            token = signed_request(
                app.QSTASH_CURRENT_SIGNING_KEY, self.body,
                app.QSTASH_WORKER_URL, now
            )
            with patch.object(
                app, "run_boompay_worker",
                return_value={"ok": True, "mode": "manual", "submitted": 0},
            ) as worker, unittest.mock.patch.object(
                app, "_boompay_has_automatic_work", return_value=False
            ), unittest.mock.patch.object(app, "publish_boompay_qstash_tick") as publish:
                response = client.post(
                    "/internal/boompay/qstash-worker",
                    data=self.body,
                    headers={"Upstash-Signature": token, "Upstash-Message-Id": "msg-1"},
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["mode"], "manual")
            worker.assert_called_once_with(limit=5)
            publish.assert_not_called()
        finally:
            app.QSTASH_TOKEN = old_token

    def test_rejects_missing_or_invalid_issued_at_and_message_id_claims(self):
        original = signed_request(
            app.QSTASH_CURRENT_SIGNING_KEY, self.body,
            app.QSTASH_WORKER_URL, self.now
        )
        header, payload, _ = original.split(".")
        for field, value in (
            ("iat", None),
            ("iat", self.now + 120),
            ("jti", ""),
            ("jti", None),
        ):
            with self.subTest(field=field, value=value):
                claims = json.loads(base64.urlsafe_b64decode(
                    payload + "=" * (-len(payload) % 4)
                ))
                if value is None:
                    claims.pop(field, None)
                else:
                    claims[field] = value
                encoded = b64url(json.dumps(claims, separators=(",", ":")).encode())
                signing_input = (header + "." + encoded).encode("ascii")
                signature = b64url(hmac.new(
                    app.QSTASH_CURRENT_SIGNING_KEY.encode(),
                    signing_input, hashlib.sha256
                ).digest())
                self.assertFalse(app.verify_qstash_request(
                    self.body, header + "." + encoded + "." + signature,
                    now=self.now
                ))

    def test_configuration_requires_exact_https_endpoint_and_both_keys(self):
        old_token = app.QSTASH_TOKEN
        app.QSTASH_TOKEN = "qstash-test-token"
        try:
            self.assertTrue(app._qstash_configuration_ready())
            app.QSTASH_WORKER_URL = "http://example.com/internal/boompay/qstash-worker"
            self.assertFalse(app._qstash_configuration_ready())
            app.QSTASH_WORKER_URL = "https://example.com/other"
            self.assertFalse(app._qstash_configuration_ready())
        finally:
            app.QSTASH_TOKEN = old_token


    def test_signed_recovery_tick_runs_once_without_spawning_another_chain(self):
        client = app.app.test_client()
        old_token = app.QSTASH_TOKEN
        app.QSTASH_TOKEN = "qstash-test-token"
        body = b'{"task":"recovery"}'
        try:
            now = int(time.time())
            token = signed_request(
                app.QSTASH_CURRENT_SIGNING_KEY, body,
                app.QSTASH_WORKER_URL, now
            )
            with patch.object(
                app, "run_boompay_worker",
                return_value={"ok": True, "mode": "automatic", "submitted": 1},
            ) as worker, patch.object(
                app, "_boompay_has_automatic_work", return_value=True
            ) as has_work, patch.object(app, "publish_boompay_qstash_tick") as publish:
                response = client.post(
                    "/internal/boompay/qstash-worker",
                    data=body,
                    headers={"Upstash-Signature": token, "Upstash-Message-Id": "recovery-1"},
                )
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.get_json()["submitted"], 1)
            worker.assert_called_once_with(limit=5)
            has_work.assert_not_called()
            publish.assert_not_called()
        finally:
            app.QSTASH_TOKEN = old_token

    def test_initial_order_tick_is_skipped_while_fulfillment_is_manual(self):
        order = {"oid": "order-123"}
        with patch.object(app, "get_boompay_fulfillment_mode", return_value="manual"), \
             patch.object(app, "publish_boompay_qstash_tick") as publish:
            self.assertTrue(app.start_boompay_qstash_for_order(order))
        publish.assert_not_called()

    def test_initial_order_tick_uses_stable_order_deduplication_id_in_automatic_mode(self):
        order = {"oid": "order-123"}
        with patch.object(app, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(app, "publish_boompay_qstash_tick", return_value=True) as publish:
            self.assertTrue(app.start_boompay_qstash_for_order(order))
        publish.assert_called_once_with("boompay-order-order-123-initial", delay="1s")


class BoomPayDiagnosticsEndpointTests(unittest.TestCase):
    def setUp(self):
        self.client = app.app.test_client()
        self.old_secret = app.CRON_SECRET
        app.CRON_SECRET = "diagnostics-test-secret-value-123456789"

    def tearDown(self):
        app.CRON_SECRET = self.old_secret

    def test_requires_bearer_secret(self):
        response = self.client.post("/internal/boompay/diagnostics")
        self.assertEqual(response.status_code, 403)

    def test_requires_dedicated_preview_provider_key_without_using_redis(self):
        with patch.dict("os.environ", {"BOOMPAY_DIAGNOSTICS_API_KEY": ""}):
            with patch.object(app, "build_boompay_client") as redis_backed_builder:
                response = self.client.post(
                    "/internal/boompay/diagnostics",
                    headers={"Authorization": "Bearer " + app.CRON_SECRET},
                )
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.get_json()["error"], "diagnostics_provider_key_not_configured")
        redis_backed_builder.assert_not_called()

    def test_returns_only_sanitized_read_only_provider_results(self):
        class FakeClient:
            def get_balance(self):
                raise app.BoomPayError("BoomPay connection failed (DNS_OR_CONNECTION_FAILED).")
            def get_products(self):
                return {"products": [{"id": 1}]}

        with patch.dict("os.environ", {"BOOMPAY_DIAGNOSTICS_API_KEY": "preview-test-key"}):
            with patch.object(app, "BoomPayClient", return_value=FakeClient()) as build:
                response = self.client.post(
                    "/internal/boompay/diagnostics",
                    headers={"Authorization": "Bearer " + app.CRON_SECRET},
                )
        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertFalse(payload["ok"])
        self.assertTrue(payload["read_only"])
        self.assertEqual(payload["checks"]["balance"]["error"],
                         "BoomPay connection failed (DNS_OR_CONNECTION_FAILED).")
        self.assertTrue(payload["checks"]["products"]["ok"])
        self.assertNotIn("products", payload["checks"]["products"])
        build.assert_called_once()

    def test_does_not_expose_unexpected_exception_details(self):
        class FakeClient:
            def get_balance(self):
                raise RuntimeError("private credential and host")
            def get_products(self):
                return None

        with patch.dict("os.environ", {"BOOMPAY_DIAGNOSTICS_API_KEY": "preview-test-key"}):
            with patch.object(app, "BoomPayClient", return_value=FakeClient()):
                response = self.client.post(
                    "/internal/boompay/diagnostics",
                    headers={"Authorization": "Bearer " + app.CRON_SECRET},
                )
        payload = response.get_json()
        self.assertEqual(payload["checks"]["balance"]["error"], "INTERNAL_ERROR")
        self.assertNotIn("private", response.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
