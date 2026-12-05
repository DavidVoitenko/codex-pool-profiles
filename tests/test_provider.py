import http.client
import os
import ssl
import unittest
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from unittest.mock import patch

from codex_pool_profiles import provider

TEST_KEY = "sk-proj-fake-credential-for-tests"


class ProviderTests(unittest.TestCase):
    def setUp(self):
        transport = patch.object(provider.http.client, "HTTPSConnection")
        self.addCleanup(transport.stop)
        self.connect = transport.start()
        self.connection = self.connect.return_value
        self.response = self.connection.getresponse.return_value.__enter__.return_value
        self.response.status = 200
        self.response.length = 0
        self.response.read.return_value = b'{"data":[]}'
        self.response.getheader.return_value = None

    def test_models_use_direct_verified_https_with_only_selected_key(self):
        with patch.dict(os.environ, {"HTTPS_PROXY": "http://proxy.invalid:8080"}):
            reply = provider.request_api(TEST_KEY, "GET", "/v1/models")

        self.assertEqual(reply, provider.Reply(200, b'{"data":[]}'))
        self.connect.assert_called_once()
        args, kwargs = self.connect.call_args
        self.assertEqual(args, ("api.openai.com",))
        self.assertEqual(set(kwargs), {"timeout", "context"})
        self.assertGreater(kwargs["timeout"], 0)
        self.assertEqual(kwargs["context"].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(kwargs["context"].check_hostname)
        self.connection.connect.assert_called_once_with()
        self.connection.request.assert_called_once_with(
            "GET", "/v1/models", body=None,
            headers={"Authorization": f"Bearer {TEST_KEY}", "Accept": "application/json"},
        )
        self.connection.close.assert_called_once_with()

    @unittest.skipUnless(os.name == "posix", "POSIX certificate bundles")
    def test_missing_openssl_paths_use_system_bundle_unless_trust_is_configured(self):
        missing = ssl.get_default_verify_paths()._replace(cafile=None, capath=None)
        bundle = "/etc/ssl/cert.pem"
        with (
            patch.dict(os.environ, clear=True),
            patch.object(ssl, "get_default_verify_paths", return_value=missing) as defaults,
            patch.object(os.path, "isfile", side_effect=lambda path: path == bundle),
            patch.object(ssl.SSLContext, "load_verify_locations") as load_bundle,
        ):
            provider.request_api(TEST_KEY, "GET", "/v1/models")
            load_bundle.assert_called_once_with(cafile=bundle)
            load_bundle.reset_mock()

            for name in ("SSL_CERT_FILE", "SSL_CERT_DIR"):
                with patch.dict(os.environ, {name: "/custom"}):
                    provider.request_api(TEST_KEY, "GET", "/v1/models")
            defaults.return_value = missing._replace(capath="/trusted")
            provider.request_api(TEST_KEY, "GET", "/v1/models")
            load_bundle.assert_not_called()

    def test_post_preserves_input_bytes_and_relay_redacts_reflected_key(self):
        payload = b' {"model": "gpt-example", "input": "Sample", "max_output_tokens": 24000}\n'
        self.response.read.return_value = b'{"example":"' + TEST_KEY.encode("ascii") + b'"}'
        reply = provider.request_api(TEST_KEY, "POST", "/v1/responses", payload)

        self.assertEqual(reply.body, b'{"example":"[REDACTED]"}')
        self.connection.request.assert_called_once_with(
            "POST", "/v1/responses", body=payload,
            headers={
                "Authorization": f"Bearer {TEST_KEY}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )

    def test_success_requires_a_complete_json_object(self):
        invalid_bodies = (
            b"", b"<!doctype html><title>Error</title>", b'{"data":[', b"[]",
            b'{"data":NaN}', b'{"data":"\xff"}', b'{"data":[]}{"data":[]}',
        )
        for body in invalid_bodies:
            with self.subTest(body=body), self.assertRaises(provider.ProviderError) as caught:
                self.response.read.return_value = body
                provider.request_api(TEST_KEY, "GET", "/v1/models")
            self.assertEqual(caught.exception.status, 502)
            self.assertEqual(caught.exception.code, "invalid_upstream_response")

        self.response.read.return_value = b'{"data":[]}'
        self.response.length = 10
        with self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "GET", "/v1/models")
        self.assertEqual(caught.exception.code, "invalid_upstream_response")

    def test_escaped_key_in_json_values_and_members_never_reaches_client(self):
        escaped = rb"\u0073" + TEST_KEY[1:].encode("ascii")
        for body in (b'{"data":[{"text":"prefix ' + escaped + b' suffix"}]}', b'{"' + escaped + b'":0}'):
            with self.subTest(body=body), self.assertRaises(provider.ProviderError) as caught:
                self.response.read.return_value = body
                provider.request_api(TEST_KEY, "GET", "/v1/models")
            self.assertEqual(caught.exception.status, 502)
            self.assertEqual(caught.exception.code, "invalid_upstream_response")
            self.assertNotIn(TEST_KEY, str(caught.exception))

    def test_unsupported_routes_and_credentials_do_not_connect(self):
        for method, path in (
            ("GET", "https://example.invalid/v1/models"),
            ("GET", "/v1/models?extra=1"),
            ("GET", "/v1/responses"),
            ("POST", "/v1/models"),
        ):
            with self.subTest(method=method, path=path), self.assertRaises(provider.ProviderError) as caught:
                provider.request_api(TEST_KEY, method, path)
            self.assertEqual(caught.exception.status, 404)

        for value in ("", "sk-123", "sess-abcdef0123456789", TEST_KEY + "\r\nX-Injected: true"):
            with self.subTest(value=value), self.assertRaises(provider.ProviderError) as caught:
                provider.request_api(value, "GET", "/v1/models")
            self.assertEqual(caught.exception.status, 401)
            self.assertNotIn(TEST_KEY, str(caught.exception))
        self.connect.assert_not_called()

    def test_invalid_requests_do_not_connect(self):
        for body in (
            None,
            b"[]",
            b'{"model":"m","input":"test","stream":true}',
            b'{"model":"m","input":"test","stream":true,"stream":false}',
            b'{"model":"m","input":"test","max_output_tokens":true}',
            b'{"model":"m","input":"test","max_output_tokens":0}',
            b'{"model":"m","input":"test","max_output_tokens":null}',
            b'{"model":"m","input":NaN}',
            b'{"model":"m","input":"\xff"}',
            b'{"model":"m"}',
            b'{"input":"test"}',
        ):
            with self.subTest(body=body), self.assertRaises(provider.ProviderError) as caught:
                provider.request_api(TEST_KEY, "POST", "/v1/responses", body)
            self.assertEqual(caught.exception.status, 400)

        with self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "POST", "/v1/responses", b" " * (provider.MAX_REQUEST_BYTES + 1))
        self.assertEqual(caught.exception.status, 413)
        with self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "GET", "/v1/models", b"{}")
        self.assertEqual(caught.exception.status, 400)
        self.connect.assert_not_called()

    def test_429_passthrough_without_retry(self):
        self.response.status = 429
        self.response.read.return_value = b'{"error":{"code":"rate_limit_exceeded"}}'
        self.response.getheader.return_value = "42"
        reply = provider.request_api(TEST_KEY, "GET", "/v1/models")

        self.assertEqual(reply, provider.Reply(429, self.response.read.return_value, "42"))
        self.connection.request.assert_called_once()
        self.response.getheader.assert_called_once_with("Retry-After")

    def test_429_with_unusable_body_keeps_status_and_retry_after(self):
        self.response.status = 429
        self.response.getheader.return_value = "25"
        self.response.read.return_value = b'{"error":"\\u0073' + TEST_KEY[1:].encode("ascii") + b'"}'
        reply = provider.request_api(TEST_KEY, "GET", "/v1/models")

        self.assertEqual(reply.status, 429)
        self.assertEqual(reply.retry_after, "25")
        self.assertIn(b'"code":"invalid_upstream_response"', reply.body)
        self.assertNotIn(TEST_KEY[1:].encode("ascii"), reply.body)
        self.connection.request.assert_called_once()

    def test_429_survives_incomplete_and_oversized_response_bodies(self):
        self.response.status = 429
        self.response.getheader.return_value = "25"
        self.response.read.side_effect = [http.client.IncompleteRead(b"{"), b"x" * 17]
        with patch.object(provider, "MAX_RESPONSE_BYTES", 16):
            for attempt in range(2):
                with self.subTest(attempt=attempt):
                    reply = provider.request_api(TEST_KEY, "GET", "/v1/models")
                    self.assertEqual((reply.status, reply.retry_after), (429, "25"))
                    self.assertIn(b'"code":"invalid_upstream_response"', reply.body)
        self.assertEqual(self.connection.request.call_count, 2)

    def test_confirmed_429_survives_transport_failure_while_reading_body(self):
        self.response.status = 429
        self.response.getheader.return_value = "25"
        for error in (TimeoutError(), ConnectionResetError()):
            with self.subTest(error=type(error).__name__):
                self.response.read.side_effect = error
                reply = provider.request_api(TEST_KEY, "GET", "/v1/models")
                self.assertEqual((reply.status, reply.retry_after), (429, "25"))
                self.assertIn(b'"code":"invalid_upstream_response"', reply.body)
        self.assertEqual(self.connection.request.call_count, 2)

    def test_informational_response_is_never_relayed_as_final_status(self):
        self.response.status = 103
        self.response.read.return_value = b""
        with self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "GET", "/v1/models")
        self.assertEqual((caught.exception.status, caught.exception.code), (502, "invalid_upstream_response"))

    def test_retry_after_accepts_only_bounded_dates_and_seconds(self):
        now = datetime.now(timezone.utc)
        soon = format_datetime(now + timedelta(minutes=2), usegmt=True)
        later = format_datetime(now + timedelta(days=1), usegmt=True)
        self.response.status = 429
        for value, expected in ((soon, soon), (later, None), ("99999", None), ("1\r\nX: bad", None)):
            with self.subTest(value=value):
                self.response.getheader.return_value = value
                self.assertEqual(provider.request_api(TEST_KEY, "GET", "/v1/models").retry_after, expected)

    def test_redirect_is_never_followed_or_read(self):
        self.response.status = 307
        self.response.getheader.return_value = "https://example.invalid/collect"
        with self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "GET", "/v1/models")

        self.assertEqual(caught.exception.code, "upstream_redirect")
        self.connection.request.assert_called_once()
        self.response.read.assert_not_called()
        self.response.getheader.assert_not_called()
        self.connection.close.assert_called_once_with()

    def test_response_body_is_size_limited(self):
        self.response.read.return_value = b"x" * 17
        with patch.object(provider, "MAX_RESPONSE_BYTES", 16), self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "GET", "/v1/models")

        self.assertEqual(caught.exception.code, "response_too_large")
        self.response.read.assert_called_once_with(17)
        self.connection.close.assert_called_once_with()

    def test_transport_timeout_is_safe_and_does_not_retry(self):
        self.connection.getresponse.side_effect = TimeoutError(TEST_KEY)
        with self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "GET", "/v1/models")

        self.assertEqual(caught.exception.status, 504)
        self.assertNotIn(TEST_KEY, str(caught.exception))
        self.connection.request.assert_called_once()
        self.connection.close.assert_called_once_with()

    def test_unavailable_upstream_does_not_expose_transport_error(self):
        self.connection.getresponse.side_effect = http.client.RemoteDisconnected(TEST_KEY)
        with self.assertRaises(provider.ProviderError) as caught:
            provider.request_api(TEST_KEY, "GET", "/v1/models")

        self.assertEqual(caught.exception.status, 502)
        self.assertNotIn(TEST_KEY, str(caught.exception))
        self.connection.request.assert_called_once()
