import unittest

from scripts.boompay_worker import run_once, validate_config, run_forever


URL = "https://example.com/internal/boompay/worker"
SECRET = "worker-secret-" + ("x" * 40)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {"ok": True, "mode": "manual"}
    def json(self):
        return self._payload
    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError("http_error")


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.kwargs = None
    def post(self, url, **kwargs):
        self.kwargs = (url, kwargs)
        return self.response


class StopAfterOneWait:
    def __init__(self):
        self.stopped = False
    def is_set(self):
        return self.stopped
    def wait(self, _seconds):
        self.stopped = True


class BoomPayWorkerRunnerTests(unittest.TestCase):
    def test_config_requires_https_exact_worker_path_and_long_secret(self):
        self.assertEqual(validate_config(URL, SECRET), (URL, SECRET))
        for url in (
            "http://example.com/internal/boompay/worker",
            "https://example.com/other",
            "https://user:pass@example.com/internal/boompay/worker",
            "https://example.com/internal/boompay/worker?token=x",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                validate_config(url, SECRET)
        with self.assertRaises(ValueError):
            validate_config(URL, "short")

    def test_run_once_uses_bearer_auth_and_disables_redirects(self):
        session = FakeSession(FakeResponse())
        result = run_once(URL, SECRET, session=session)
        self.assertEqual(result["mode"], "manual")
        sent_url, kwargs = session.kwargs
        self.assertEqual(sent_url, URL)
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer " + SECRET)
        self.assertFalse(kwargs["allow_redirects"])

    def test_run_once_rejects_redirect_and_bad_auth(self):
        for status, expected in ((302, "worker_redirect_rejected"), (403, "worker_authentication_failed")):
            with self.subTest(status=status):
                with self.assertRaisesRegex(RuntimeError, expected):
                    run_once(URL, SECRET, session=FakeSession(FakeResponse(status)))

    def test_run_forever_runs_once_then_stops_cleanly(self):
        session = FakeSession(FakeResponse())
        stop = StopAfterOneWait()
        run_forever(URL, SECRET, stop_event=stop, session=session)
        self.assertTrue(stop.stopped)
        self.assertIsNotNone(session.kwargs)


    def test_run_once_rejects_invalid_json_shape_and_failed_worker_result(self):
        with self.assertRaisesRegex(RuntimeError, "worker_invalid_response"):
            run_once(URL, SECRET, session=FakeSession(FakeResponse(payload=["not", "an", "object"])))
        with self.assertRaisesRegex(RuntimeError, "worker_reported_failure"):
            run_once(URL, SECRET, session=FakeSession(FakeResponse(payload={"ok": False})))

    def test_run_forever_retries_transient_network_errors(self):
        import requests

        class FlakySession:
            def __init__(self):
                self.calls = 0
            def post(self, url, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    raise requests.ConnectionError("temporary network failure")
                return FakeResponse()

        class StopAfterTwoWaits:
            def __init__(self):
                self.waits = 0
            def is_set(self):
                return self.waits >= 2
            def wait(self, _seconds):
                self.waits += 1

        session = FlakySession()
        stop = StopAfterTwoWaits()
        run_forever(URL, SECRET, stop_event=stop, session=session)
        self.assertEqual(session.calls, 2)
        self.assertEqual(stop.waits, 2)

    def test_run_forever_refuses_sub_five_second_interval(self):
        with self.assertRaisesRegex(ValueError, "at_least_five"):
            run_forever(URL, SECRET, interval=1, stop_event=StopAfterOneWait())


if __name__ == "__main__":
    unittest.main()
