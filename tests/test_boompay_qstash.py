import base64
import hashlib
import hmac
import json
import unittest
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


class QStashPublishOutcomeTests(unittest.TestCase):
    def test_publish_distinguishes_definite_rejection_from_uncertain_outcomes(self):
        from unittest.mock import patch
        with patch.object(app, "_qstash_configuration_ready", return_value=True), \
             patch.object(app, "QSTASH_WORKER_URL", "https://example.com/internal/boompay/qstash-worker"), \
             patch.object(app, "QSTASH_TOKEN", "test-token"):
            with patch.object(app.requests, "post", side_effect=app.requests.Timeout()):
                self.assertEqual(app.publish_boompay_qstash_tick("initial-order"), "uncertain")
            with patch.object(app.requests, "post", return_value=type("Response", (), {
                "status_code": 503, "json": lambda self: {}
            })()):
                self.assertEqual(app.publish_boompay_qstash_tick("initial-order"), "uncertain")
            for status in (408, 409):
                with patch.object(app.requests, "post", return_value=type("Response", (), {
                    "status_code": status, "json": lambda self: {}
                })()):
                    self.assertEqual(app.publish_boompay_qstash_tick("initial-order"), "uncertain")
            with patch.object(app.requests, "post", return_value=type("Response", (), {
                "status_code": 401, "json": lambda self: {}
            })()):
                self.assertEqual(app.publish_boompay_qstash_tick("initial-order"), "rejected")
            with patch.object(app.requests, "post", return_value=type("Response", (), {
                "status_code": 200, "json": lambda self: {"messageId": "msg-123"}
            })()):
                self.assertEqual(app.publish_boompay_qstash_tick("initial-order"), "accepted")
            with patch.object(app.requests, "post", return_value=type("Response", (), {
                "status_code": 200, "json": lambda self: {}
            })()):
                self.assertEqual(app.publish_boompay_qstash_tick("initial-order"), "uncertain")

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


class QStashWorkerLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.old_values = (
            app.QSTASH_TOKEN, app.QSTASH_CURRENT_SIGNING_KEY,
            app.QSTASH_NEXT_SIGNING_KEY, app.QSTASH_WORKER_URL,
            app.BOOMPAY_QSTASH_DELAY_SECONDS,
        )
        app.QSTASH_TOKEN = "qstash-test-token"
        app.QSTASH_CURRENT_SIGNING_KEY = "current-test-signing-key"
        app.QSTASH_NEXT_SIGNING_KEY = "next-test-signing-key"
        app.QSTASH_WORKER_URL = "https://example.com/internal/boompay/qstash-worker"
        app.BOOMPAY_QSTASH_DELAY_SECONDS = 17
        self.body = b'{"task":"boompay"}'
        self.now = 1_800_000_000
        self.client = app.app.test_client()

    def tearDown(self):
        (app.QSTASH_TOKEN, app.QSTASH_CURRENT_SIGNING_KEY,
         app.QSTASH_NEXT_SIGNING_KEY, app.QSTASH_WORKER_URL,
         app.BOOMPAY_QSTASH_DELAY_SECONDS) = self.old_values

    def test_worker_rejects_invalid_signature_without_running(self):
        from unittest.mock import patch
        with patch.object(app, "run_boompay_worker") as worker:
            response = self.client.post(
                "/internal/boompay/qstash-worker", data=self.body,
                headers={"Upstash-Signature": "invalid"},
            )
        self.assertEqual(response.status_code, 403)
        worker.assert_not_called()

    def test_valid_worker_message_reschedules_only_when_automatic_work_remains(self):
        from unittest.mock import patch
        token = signed_request(
            app.QSTASH_CURRENT_SIGNING_KEY, self.body,
            app.QSTASH_WORKER_URL, self.now
        )
        with patch.object(app, "verify_qstash_request", return_value=True), \
             patch.object(app, "run_boompay_worker", return_value={"ok": True, "mode": "automatic"}), \
             patch.object(app, "_boompay_has_automatic_work", return_value=True), \
             patch.object(app, "publish_boompay_qstash_tick", return_value="accepted") as publish:
            response = self.client.post(
                "/internal/boompay/qstash-worker", data=self.body,
                headers={"Upstash-Signature": token},
            )
        self.assertEqual(response.status_code, 200)
        publish.assert_called_once()
        (dedupe,) = publish.call_args.args
        self.assertTrue(dedupe.startswith("hootpay-boomp-"))
        self.assertEqual(publish.call_args.kwargs.get("delay"), "17s")

    def test_account_escrow_message_routes_to_account_worker_not_boompay(self):
        body = b'{"type":"marketplace_account_escrow","oid":"escrow-123"}'
        with patch.object(app, "verify_qstash_request", return_value=True), \
             patch.object(app, "process_marketplace_account_escrow_order", return_value={"ok": True, "status": "released"}) as account_worker, \
             patch.object(app, "run_boompay_worker") as boompay_worker:
            response = self.client.post(
                "/internal/boompay/qstash-worker", data=body,
                headers={"Upstash-Signature": "valid-test-signature"},
            )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "released")
        account_worker.assert_called_once_with("escrow-123")
        boompay_worker.assert_not_called()

    def test_human_action_orders_do_not_keep_qstash_chain_alive(self):
        with patch.object(app, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(app, "redis", object()), \
             patch.object(app, "REDIS_DOWN", False), \
             patch.object(app, "get_boompay_pending", return_value=[
                 {"provider_submission_state": "accepted", "provider_order_code": "BP-1",
                  "provider_order_status": "AWAITING_ACTIVATION_INFO"},
                 {"provider_submission_state": "accepted", "provider_order_code": "BP-2",
                  "provider_order_status": "SUPPORT_REQUIRED"},
                 {"provider_submission_state": "accepted", "provider_order_code": "BP-3",
                  "provider_order_status": "FAILED"},
                 {"provider_submission_state": "accepted", "provider_order_code": "BP-4",
                  "provider_order_status": "CANCELLED"},
             ]):
            self.assertFalse(app._boompay_has_automatic_work())

    def test_ordinary_pending_provider_order_keeps_qstash_chain_alive(self):
        with patch.object(app, "get_boompay_fulfillment_mode", return_value="automatic"), \
             patch.object(app, "redis", object()), \
             patch.object(app, "REDIS_DOWN", False), \
             patch.object(app, "get_boompay_pending", return_value=[
                 {"provider_submission_state": "accepted", "provider_order_code": "BP-1",
                  "provider_order_status": "QUEUED"},
             ]):
            self.assertTrue(app._boompay_has_automatic_work())

    def test_manual_mode_does_not_reschedule_worker_chain(self):
        from unittest.mock import patch
        token = signed_request(
            app.QSTASH_CURRENT_SIGNING_KEY, self.body,
            app.QSTASH_WORKER_URL, self.now
        )
        with patch.object(app, "verify_qstash_request", return_value=True), \
             patch.object(app, "run_boompay_worker", return_value={
                 "ok": True, "mode": "manual", "submitted": 0
             }), \
             patch.object(app, "_boompay_has_automatic_work", return_value=False), \
             patch.object(app, "publish_boompay_qstash_tick") as publish:
            response = self.client.post(
                "/internal/boompay/qstash-worker", data=self.body,
                headers={"Upstash-Signature": token},
            )
        self.assertEqual(response.status_code, 200)
        publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
