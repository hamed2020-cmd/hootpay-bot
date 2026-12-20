import unittest
from datetime import date
from decimal import Decimal

from boompay_client import (
    BoomPayClient, BoomPayNotConfigured, BoomPayError, BoomPayUncertainResult,
    calculate_customer_price, extract_product_list, normalize_product,
    fetch_usd_egp_rate, margin_for_channel, extract_order,
    classify_order_status, BoomPayConflict, extract_balance_usd, build_order_payload, provider_idempotency_key, customer_input_fields,
)


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.ok = status_code < 400
        self.content = b"{}"
        self.headers = {"Content-Type": "application/json"}
        self._payload = payload or {}
    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.kwargs = None
    def request(self, *args, **kwargs):
        self.kwargs = (args, kwargs)
        return self.response
    def get(self, *args, **kwargs):
        self.kwargs = (args, kwargs)
        return self.response


class BoomPayClientTests(unittest.TestCase):
    def test_missing_credentials_fail_closed(self):
        client = BoomPayClient(api_key="")
        with self.assertRaises(BoomPayNotConfigured):
            client.get_products()

    def test_provider_401_is_sanitized(self):
        client = BoomPayClient(api_key="secret", session=FakeSession(FakeResponse(401)))
        with self.assertRaises(BoomPayError) as ctx:
            client.get_balance()
        self.assertNotIn("secret", str(ctx.exception))

    def test_provider_403_redacts_literal_api_key_echoed_by_gateway(self):
        secret = "provider-secret-echo-987654"
        client = BoomPayClient(
            api_key=secret,
            session=FakeSession(FakeResponse(403, {"message": "gateway echoed " + secret})),
        )
        with self.assertRaises(BoomPayError) as ctx:
            client.get_balance()
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("[redacted]", str(ctx.exception))

    def test_documented_boompay_routes_and_base_url(self):
        cases = [
            ("get_products", "GET", "https://api.boompay.shop/v1/products"),
            ("get_balance", "GET", "https://api.boompay.shop/v1/balance"),
            ("get_orders", "GET", "https://api.boompay.shop/v1/orders"),
        ]
        for method_name, http_method, expected_url in cases:
            session = FakeSession(FakeResponse(200, {}))
            client = BoomPayClient(api_key="secret", session=session)
            getattr(client, method_name)()
            args, kwargs = session.kwargs
            self.assertEqual(args[0], http_method)
            self.assertEqual(args[1], expected_url)

        session = FakeSession(FakeResponse(200, {}))
        client = BoomPayClient(api_key="secret", session=session)
        client.get_orders(limit=25)
        self.assertEqual(session.kwargs[0][1],
                         "https://api.boompay.shop/v1/orders?limit=25")
        for invalid_limit in (0, 101, True, "10"):
            with self.subTest(limit=invalid_limit):
                with self.assertRaises(ValueError):
                    client.get_orders(limit=invalid_limit)

        session = FakeSession(FakeResponse(200, {"code": "BP/123"}))
        client = BoomPayClient(api_key="secret", session=session)
        client.get_order("BP/123")
        self.assertEqual(session.kwargs[0][0], "GET")
        self.assertEqual(session.kwargs[0][1],
                         "https://api.boompay.shop/v1/orders/BP%2F123")

        session = FakeSession(FakeResponse(200, {"code": "BP-1"}))
        client = BoomPayClient(api_key="secret", session=session)
        client.create_order({"product_id": "p1", "quantity": 1}, "stable-1")
        self.assertEqual(session.kwargs[0][0], "POST")
        self.assertEqual(session.kwargs[0][1],
                         "https://api.boompay.shop/v1/orders")

    def test_provider_idempotency_key_is_stable_per_hootpay_order(self):
        first = provider_idempotency_key("order-123")
        self.assertEqual(first, provider_idempotency_key("order-123"))
        self.assertNotEqual(first, provider_idempotency_key("order-124"))
        self.assertTrue(first.startswith("hootpay-"))
        with self.assertRaises(ValueError):
            provider_idempotency_key("")
        with self.assertRaises(ValueError):
            provider_idempotency_key(None)

    def test_order_uses_idempotency_header(self):
        session = FakeSession(FakeResponse(200, {"code": "BP-1"}))
        client = BoomPayClient(api_key="secret", session=session)
        client.create_order({"product_id": "p1", "quantity": 1}, "stable-order-1")
        self.assertEqual(session.kwargs[1]["headers"]["Idempotency-Key"], "stable-order-1")
        for invalid_key in ("short", "x" * 129, " " * 8):
            with self.subTest(idempotency_key=invalid_key):
                with self.assertRaises(ValueError):
                    client.create_order({"product_id": "p1", "quantity": 1}, invalid_key)
        client.create_order({"product_id": "p1", "quantity": 1}, "x" * 128)

    def test_create_order_validates_documented_payload(self):
        client = BoomPayClient(api_key="secret", session=FakeSession(FakeResponse(201, {"code": "BP-1"})))
        for payload in ({}, {"quantity": 1}, {"product_id": 5}, {"product_id": 5, "quantity": 0},
                        {"product_id": 5, "quantity": True},
                        {"product_id": 5, "quantity": 1, "input": 123},
                        {"product_id": 5, "quantity": 1, "customer_data": "email@example.com"},
                        {"product_id": 5, "quantity": 1, "input": "x", "customer_data": {"email": "x"}}):
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    client.create_order(payload, "stable-key")
        client.create_order({"product_id": 12, "quantity": 1, "input": "customer@example.com"}, "stable-key")
        self.assertEqual(client.session.kwargs[1]["json"], {
            "product_id": 12, "quantity": 1, "input": "customer@example.com"
        })

    def test_extract_order_and_classify_documented_lifecycle(self):
        order = extract_order({"ok": True, "order": {
            "code": "BP-117144", "status": "paid_pending_delivery"
        }})
        self.assertEqual(order["code"], "BP-117144")
        self.assertEqual(order["status"], "PAID_PENDING_DELIVERY")
        self.assertEqual(classify_order_status(order["status"]), "pending")
        self.assertEqual(classify_order_status("AWAITING_ACTIVATION_INFO"), "pending")
        self.assertEqual(classify_order_status("COMPLETED"), "completed")
        self.assertEqual(classify_order_status("FAILED"), "failed")
        self.assertEqual(classify_order_status("CANCELLED"), "failed")
        self.assertEqual(classify_order_status("SUPPORT_REQUIRED"), "unknown")
        self.assertEqual(classify_order_status("NEW_PROVIDER_STATE"), "unknown")
        with self.assertRaises(BoomPayError):
            extract_order({"ok": True, "order": {"status": "COMPLETED"}})

    def test_read_only_transport_failures_have_safe_diagnostics(self):
        import requests
        cases = [
            (requests.exceptions.ConnectTimeout("private host"), "CONNECTION_TIMEOUT"),
            (requests.exceptions.ReadTimeout("private host"), "RESPONSE_TIMEOUT"),
            (requests.exceptions.SSLError("private cert"), "TLS_HANDSHAKE_FAILED"),
            (requests.exceptions.ProxyError("private proxy"), "PROXY_CONNECTION_FAILED"),
            (requests.exceptions.ConnectionError("private dns"), "DNS_OR_CONNECTION_FAILED"),
            (requests.exceptions.InvalidURL("private url"), "INVALID_API_BASE_URL"),
        ]
        class RaisingSession:
            def __init__(self, error):
                self.error = error
            def request(self, *args, **kwargs):
                raise self.error
        for error, diagnostic in cases:
            with self.subTest(diagnostic=diagnostic):
                client = BoomPayClient(api_key="secret", session=RaisingSession(error))
                with self.assertRaises(BoomPayError) as ctx:
                    client.get_products()
                self.assertIn(diagnostic, str(ctx.exception))
                self.assertNotIn("private", str(ctx.exception))
                self.assertNotIn("secret", str(ctx.exception))

    def test_read_only_server_error_reports_http_status(self):
        client = BoomPayClient(api_key="secret", session=FakeSession(FakeResponse(503)))
        with self.assertRaisesRegex(BoomPayError, "HTTP 503"):
            client.get_products()

    def test_create_order_transport_failure_is_marked_uncertain(self):
        class TimeoutSession:
            def request(self, *args, **kwargs):
                import requests
                raise requests.Timeout("private transport details")
        client = BoomPayClient(api_key="secret", session=TimeoutSession())
        with self.assertRaises(BoomPayUncertainResult) as ctx:
            client.create_order({"product_id": 5, "quantity": 1}, "stable-same-key")
        self.assertIn("same Idempotency-Key", str(ctx.exception))
        self.assertNotIn("private", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))

    def test_create_order_server_error_is_marked_uncertain(self):
        client = BoomPayClient(api_key="secret", session=FakeSession(FakeResponse(500, {"message": "private"})))
        with self.assertRaises(BoomPayUncertainResult):
            client.create_order({"product_id": 5, "quantity": 1}, "stable-same-key")

    def test_provider_conflicts_are_classified_without_exposing_response(self):
        session = FakeSession(FakeResponse(409, {"code": "IDEMPOTENCY_IN_PROGRESS", "message": "private"}))
        client = BoomPayClient(api_key="secret", session=session)
        with self.assertRaises(BoomPayConflict) as ctx:
            client.create_order({"product_id": 5, "quantity": 1}, "same-key")
        self.assertEqual(ctx.exception.code, "IDEMPOTENCY_IN_PROGRESS")
        self.assertNotIn("private", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))

    def test_redirects_are_not_followed_when_sending_credentials(self):
        session = FakeSession(FakeResponse(302, {"location": "https://attacker.example"}))
        client = BoomPayClient(api_key="secret", session=session)
        with self.assertRaises(BoomPayError):
            client.get_balance()
        self.assertFalse(session.kwargs[1]["allow_redirects"])

    def test_x_api_key_auth_is_supported(self):
        session = FakeSession(FakeResponse(200, {"balance": "10"}))
        client = BoomPayClient(api_key="secret", auth_scheme="X-API-Key", session=session)
        client.get_balance()
        headers = session.kwargs[1]["headers"]
        self.assertEqual(headers["X-API-Key"], "secret")
        self.assertNotIn("Authorization", headers)

    def test_rounding_uses_increment_not_decimal_places(self):
        self.assertEqual(
            calculate_customer_price("1", "1", "0", rounding_quantum="0.05"),
            Decimal("1.00"),
        )
        self.assertEqual(
            calculate_customer_price("1.03", "1", "0", rounding_quantum="0.05"),
            Decimal("1.05"),
        )

    def test_default_customer_price_rounds_half_up_to_nearest_piastre(self):
        self.assertEqual(
            calculate_customer_price("1", "50.123", "0"),
            Decimal("50.12"),
        )
        self.assertEqual(
            calculate_customer_price("1", "50.125", "0"),
            Decimal("50.13"),
        )

    def test_channel_margins_are_separate(self):
        self.assertEqual(margin_for_channel("telegram"), Decimal("5"))
        self.assertEqual(margin_for_channel("api"), Decimal("3"))
        with self.assertRaises(ValueError):
            margin_for_channel("unknown")

    def test_margin_math_and_explicit_rounding(self):
        self.assertEqual(
            calculate_customer_price("2.50", "50", "5", rounding_quantum="0.01"),
            Decimal("131.25"),
        )
        self.assertEqual(
            calculate_customer_price("2.50", "50", "3", rounding_quantum="0.01"),
            Decimal("128.75"),
        )

    def test_catalog_envelope(self):
        products = extract_product_list({"data": {"products": [{"id": "p1", "price": "2"}]}})
        normalized = normalize_product(products[0])
        self.assertEqual(normalized["provider_id"], "p1")
        self.assertFalse(normalized["available"])

        cents_product = normalize_product({"id": "p-cents", "price_cents": 275})
        self.assertEqual(cents_product["price_usd"], "2.75")

    def test_catalog_preserves_documented_supplier_input_metadata(self):
        normalized = normalize_product({
            "product_id": 12, "name": "Email service", "price": "1.25",
            "delivery_type": "supplier", "input_key": "email",
            "required_fields": ["email"], "stock": None,
        })
        self.assertEqual(normalized["provider_id"], "12")
        self.assertEqual(normalized["input_key"], "email")
        self.assertEqual(normalized["required_fields"], ["email"])
        self.assertIsNone(normalized["stock"])

    def test_catalog_preserves_provider_product_description_and_detail_fields(self):
        normalized = normalize_product({
            "id": "p-2", "name": "Premium service", "price": "3.00",
            "available": True, "duration": "1 month", "warranty": "7 days",
            "description": "Full product description",
            "instructions": "Send your account email after ordering",
            "delivery_instructions": "Delivery details",
            "category": "AI Tools",
        })
        self.assertEqual(normalized["description"], "Full product description")
        self.assertEqual(normalized["duration"], "1 month")
        self.assertEqual(normalized["warranty"], "7 days")
        self.assertEqual(normalized["instructions"], "Send your account email after ordering")
        self.assertEqual(normalized["delivery_instructions"], "Delivery details")
        self.assertEqual(normalized["category"], "AI Tools")

    def test_unknown_catalog_shape_rejected(self):
        with self.assertRaises(BoomPayError):
            extract_product_list({"items": []})

    def test_fx_rate_is_returned_with_observation_date(self):
        session = FakeSession(FakeResponse(200, {"date": "2026-12-19", "rate": "50.25"}))
        rate, observed = fetch_usd_egp_rate(
            session=session, max_age_days=1, today=date(2026, 12, 19)
        )
        self.assertEqual(rate, Decimal("50.25"))
        self.assertEqual(observed, "2026-12-19")

    def test_fx_rate_accepts_business_day_gap_within_seven_calendar_days(self):
        session = FakeSession(FakeResponse(200, {"date": "2026-12-12", "rate": "50.25"}))
        rate, observed = fetch_usd_egp_rate(
            session=session, today=date(2026, 12, 19)
        )
        self.assertEqual(rate, Decimal("50.25"))
        self.assertEqual(observed, "2026-12-12")

    def test_stale_fx_rate_is_rejected_with_safe_diagnostic(self):
        session = FakeSession(FakeResponse(200, {"date": "2026-12-01", "rate": "50.25"}))
        with self.assertRaisesRegex(BoomPayError, "FX_RATE_TOO_OLD.*18 days old"):
            fetch_usd_egp_rate(
                session=session, today=date(2026, 12, 19)
            )

    def test_one_day_future_fx_date_is_accepted_for_clock_skew(self):
        session = FakeSession(FakeResponse(200, {"date": "2026-12-20", "rate": "50.25"}))
        rate, observed = fetch_usd_egp_rate(
            session=session, today=date(2026, 12, 19)
        )
        self.assertEqual(rate, Decimal("50.25"))
        self.assertEqual(observed, "2026-12-20")

    def test_fx_date_more_than_one_day_in_future_is_rejected(self):
        session = FakeSession(FakeResponse(200, {"date": "2026-12-21", "rate": "50.25"}))
        with self.assertRaisesRegex(BoomPayError, "FX_DATE_IN_FUTURE"):
            fetch_usd_egp_rate(session=session, today=date(2026, 12, 19))

    def test_zero_fx_rate_is_rejected_with_safe_diagnostic(self):
        session = FakeSession(FakeResponse(200, {"date": "2026-12-19", "rate": "0"}))
        with self.assertRaisesRegex(BoomPayError, "FX_RATE_NON_POSITIVE"):
            fetch_usd_egp_rate(session=session, today=date(2026, 12, 19))

    def test_invalid_fx_rate_is_rejected_with_safe_diagnostic(self):
        session = FakeSession(FakeResponse(200, {"date": "2026-12-19", "rate": "not-a-rate"}))
        with self.assertRaisesRegex(BoomPayError, "FX_RATE_INVALID"):
            fetch_usd_egp_rate(session=session, today=date(2026, 12, 19))

    def test_invalid_fx_date_is_rejected_with_safe_diagnostic(self):
        session = FakeSession(FakeResponse(200, {"date": "not-a-date", "rate": "50.25"}))
        with self.assertRaisesRegex(BoomPayError, "FX_DATE_INVALID"):
            fetch_usd_egp_rate(session=session, today=date(2026, 12, 19))


    def test_extract_documented_usd_balance(self):
        self.assertEqual(extract_balance_usd({
            "ok": True, "balance": "4.00", "balance_cents": 400, "currency": "USD"
        }), Decimal("4.00"))
        self.assertEqual(extract_balance_usd({
            "data": {"balance": "2.75", "currency": "USD"}
        }), Decimal("2.75"))
        for payload in (
            {"balance": "-1", "currency": "USD"},
            {"balance": "4", "currency": "EUR"},
            {"currency": "USD"},
            [],
        ):
            with self.subTest(payload=payload):
                with self.assertRaises(BoomPayError):
                    extract_balance_usd(payload)

    def test_supplier_customer_input_metadata_fails_closed_without_exact_single_key(self):
        self.assertEqual(
            customer_input_fields({
                "delivery_type": "supplier", "input_key": " email ",
                "required_fields": ["email"],
            }),
            ["email"],
        )
        with self.assertRaises(ValueError):
            customer_input_fields({"delivery_type": "supplier", "required_fields": ["email"]})
        with self.assertRaises(ValueError):
            customer_input_fields({
                "delivery_type": "supplier", "input_key": "email",
                "required_fields": ["email", "region"],
            })
        with self.assertRaises(ValueError):
            customer_input_fields({"delivery_type": "manual", "required_fields": ["email", "email"]})

    def test_build_supplier_order_payload_requires_documented_single_input(self):
        product = {
            "provider_id": "12", "delivery_type": "supplier",
            "input_key": "email", "required_fields": ["email"],
        }
        with self.assertRaises(ValueError):
            build_order_payload(product)
        with self.assertRaises(ValueError):
            build_order_payload(product, customer_data={"email": "a@example.com"})
        self.assertEqual(
            build_order_payload(product, customer_input=" a@example.com "),
            {"product_id": "12", "quantity": 1, "input": "a@example.com"},
        )

    def test_build_local_order_payload_validates_all_required_fields(self):
        product = {
            "provider_id": "5", "delivery_type": "manual",
            "required_fields": ["email", "region"],
        }
        with self.assertRaises(ValueError):
            build_order_payload(product, customer_data={"email": "a@example.com"})
        self.assertEqual(
            build_order_payload(product, customer_data={
                "email": "a@example.com", "region": "EU"
            }),
            {"product_id": "5", "quantity": 1, "customer_data": {
                "email": "a@example.com", "region": "EU"
            }},
        )
        with self.assertRaises(ValueError):
            build_order_payload(product, quantity=True, customer_data={
                "email": "a@example.com", "region": "EU"
            })


if __name__ == "__main__":
    unittest.main()
