"""Persistent external runner for the protected BoomPay worker endpoint.

Run this as a background process on a host that supports always-on services.
It deliberately does not use Vercel Cron because provider polling may need a
five-second cadence.
"""
import logging
import os
import signal
import threading
import time
from urllib.parse import urlsplit

import requests


LOG = logging.getLogger("hootpay.boompay_worker")
DEFAULT_INTERVAL_SECONDS = 5


def validate_config(worker_url, cron_secret):
    if not isinstance(worker_url, str) or not isinstance(cron_secret, str):
        raise ValueError("worker_configuration_missing")
    parsed = urlsplit(worker_url.strip())
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.path.rstrip("/") != "/internal/boompay/worker"
    ):
        raise ValueError("worker_url_must_be_https_worker_endpoint")
    if len(cron_secret) < 32:
        raise ValueError("cron_secret_must_be_at_least_32_characters")
    return worker_url.strip(), cron_secret


def run_once(worker_url, cron_secret, session=requests, timeout=12):
    response = session.post(
        worker_url,
        json={},
        headers={
            "Authorization": "Bearer " + cron_secret,
            "Accept": "application/json",
        },
        timeout=timeout,
        allow_redirects=False,
    )
    if 300 <= response.status_code < 400:
        raise RuntimeError("worker_redirect_rejected")
    if response.status_code in (401, 403):
        raise RuntimeError("worker_authentication_failed")
    response.raise_for_status()
    try:
        payload = response.json()
    except (TypeError, ValueError):
        raise RuntimeError("worker_invalid_response")
    if not isinstance(payload, dict):
        raise RuntimeError("worker_invalid_response")
    if payload.get("ok") is not True:
        raise RuntimeError("worker_reported_failure")
    return payload


def run_forever(worker_url, cron_secret, interval=DEFAULT_INTERVAL_SECONDS,
                stop_event=None, session=requests):
    worker_url, cron_secret = validate_config(worker_url, cron_secret)
    if interval < 5:
        raise ValueError("worker_interval_must_be_at_least_five_seconds")
    stop_event = stop_event or threading.Event()
    while not stop_event.is_set():
        started = time.monotonic()
        try:
            result = run_once(worker_url, cron_secret, session=session)
            poll = result.get("poll") if isinstance(result.get("poll"), dict) else {}
            LOG.info(
                "worker ok mode=%s submitted=%s uncertain=%s blocked=%s "
                "poll_checked=%s poll_errors=%s",
                result.get("mode", "unknown"),
                result.get("submitted", 0),
                result.get("uncertain", 0),
                result.get("blocked", 0),
                poll.get("checked", 0),
                poll.get("errors", 0),
            )
        except RuntimeError as exc:
            # Authentication/configuration errors are not transient. Stop so
            # an operator fixes the secret or endpoint instead of blind retry.
            LOG.error("worker stopped: %s", str(exc))
            raise
        except requests.RequestException as exc:
            LOG.warning("worker request failed: %s", type(exc).__name__)
        elapsed = time.monotonic() - started
        stop_event.wait(max(0, interval - elapsed))


def main():
    logging.basicConfig(
        level=os.getenv("WORKER_LOG_LEVEL", "INFO").upper(),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    url = os.getenv("HOOTPAY_WORKER_URL", "")
    secret = os.getenv("CRON_SECRET", "")
    interval = int(os.getenv("BOOMPAY_WORKER_INTERVAL_SECONDS", str(DEFAULT_INTERVAL_SECONDS)))
    stop_event = threading.Event()

    def stop(_signum, _frame):
        stop_event.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    run_forever(url, secret, interval=interval, stop_event=stop_event)


if __name__ == "__main__":
    main()
