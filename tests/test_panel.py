import hashlib
import hmac
import http.client
import json
import os
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import Mock, patch

from codex_pool_profiles import provider
from codex_pool_profiles.codex_cli import CodexCLI
from codex_pool_profiles.profiles import Profiles
from codex_pool_profiles.web import MAX_PANEL_BODY_BYTES, make_server

LOCAL_TOKEN = "this-test-local-bearer-token"
PANEL_TOKEN = "this-test-panel-access-token"
PROJECT_KEY = "sk-project-key-only-used-in-tests"
SESSION_KEY = "sk-session-key-only-used-in-tests"


class PanelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.profiles = Profiles(self.directory)
        self.codex = Mock(spec=CodexCLI)
        self.codex.executable_override = None
        self.codex.start_login.return_value = "started"
        self.codex.status.return_value = "signed_in"
        self.server = make_server(
            self.profiles, self.codex, LOCAL_TOKEN, panel_token=PANEL_TOKEN
        )
        self.port = self.server.server_port
        self.origin = f"http://127.0.0.1:{self.port}"
        self.worker = threading.Thread(target=self.server.serve_forever)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self._stop_server)
        self.worker.start()

    def _stop_server(self):
        self.server.shutdown()
        self.worker.join(timeout=3)
        self.assertFalse(self.worker.is_alive())

    def request(self, method, path, *, headers=None, raw=None):
        with closing(
            http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        ) as connection:
            connection.request(method, path, body=raw, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()

    def panel_json(self, path, data, *, origin=None, proof=None):
        headers = {
            "Content-Type": "application/json",
            "Origin": self.origin if origin is None else origin,
            "X-Panel-Token": PANEL_TOKEN,
        }
        if proof is not None:
            headers["X-CSRF-Token"] = proof
        status, _, body = self.request(
            "POST", path, headers=headers, raw=json.dumps(data)
        )
        return status, json.loads(body)

    def bootstrap(self):
        status, _, body = self.request(
            "GET", "/api/profiles", headers={"X-Panel-Token": PANEL_TOKEN}
        )
        self.assertEqual(status, 200)
        return json.loads(body)

    def gateway_headers(self, profile=None, token=LOCAL_TOKEN):
        headers = {"Authorization": f"Bearer {token}"}
        if profile is not None:
            headers["X-Codex-Pool-Profile"] = profile
        return headers

    def test_panel_binding_does_not_need_reverse_dns(self):
        with (
            patch(
                "socket.getfqdn", side_effect=AssertionError("unexpected reverse DNS")
            ),
            make_server(self.profiles, self.codex, LOCAL_TOKEN) as fresh,
        ):
            self.assertEqual(fresh.server_name, "127.0.0.1")
            self.assertGreater(fresh.server_port, 0)

    def test_assets_and_health_use_exact_loopback_host(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        for path, content in (
            ("/", b"Codex Pool Profiles"),
            ("/panel.css", b"overflow-wrap"),
            ("/panel.js", b"X-CSRF-Token"),
            ("/labels.js", b"window.POOL_LABELS"),
            ("/favicon.png", b"\x89PNG"),
            ("/hero.jpg", b"\xff\xd8"),
        ):
            status, headers, body = self.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn(content, body)
            self.assertNotIn(LOCAL_TOKEN.encode(), body)
            self.assertNotIn(PANEL_TOKEN.encode(), body)
            self.assertIn("frame-ancestors 'none'", headers["Content-Security-Policy"])
            self.assertEqual(headers["Cache-Control"], "no-store")
        status, _, body = self.request("GET", "/health")
        self.assertEqual(
            (status, json.loads(body)),
            (200, {"ok": True, "service": "codex-pool-profiles"}),
        )
        challenge = "x" * 43
        status, _, body = self.request("GET", f"/health?challenge={challenge}")
        proof = hmac.new(
            LOCAL_TOKEN.encode(), challenge.encode(), hashlib.sha256
        ).hexdigest()
        self.assertEqual((status, json.loads(body)["proof"]), (200, proof))
        self.assertEqual(self.request("GET", "/health?challenge=short")[0], 400)
        for path in ("/", "/health", "/api/profiles", "/v1/models"):
            with self.subTest(path=path):
                self.assertEqual(
                    self.request("GET", path, headers={"Host": "rebind.example"})[0],
                    403,
                )

    def test_duplicate_host_is_rejected(self):
        with closing(
            http.client.HTTPConnection("127.0.0.1", self.port, timeout=3)
        ) as connection:
            host = f"127.0.0.1:{self.port}"
            connection.putrequest("GET", "/api/profiles", skip_host=True)
            connection.putheader("Host", host)
            connection.putheader("X-Panel-Token", PANEL_TOKEN)
            connection.putheader("Host", host)
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 403)

    def test_panel_requires_same_origin_for_browser_and_proof_for_mutations(self):
        profile = {"id": "one", "label": "Personal"}
        self.assertEqual(self.request("GET", "/api/profiles")[0], 403)
        self.assertEqual(
            self.request(
                "GET", "/api/profiles", headers={"X-Panel-Token": LOCAL_TOKEN}
            )[0],
            403,
        )
        self.assertEqual(
            self.request(
                "GET",
                "/api/profiles",
                headers={
                    "Origin": "https://foreign.example",
                    "X-Panel-Token": PANEL_TOKEN,
                },
            )[0],
            403,
        )
        proof = self.bootstrap()["csrf_token"]
        self.assertNotEqual(proof, LOCAL_TOKEN)
        self.assertEqual(self.panel_json("/api/profiles", profile)[0], 403)
        self.assertEqual(
            self.panel_json("/api/profiles", profile, proof=LOCAL_TOKEN)[0], 403
        )
        self.assertEqual(
            self.request(
                "POST",
                "/api/profiles",
                headers={
                    "Origin": self.origin,
                    "X-CSRF-Token": proof,
                    "Content-Type": "application/json",
                },
                raw=json.dumps(profile),
            )[0],
            403,
        )
        self.assertEqual(
            self.panel_json("/api/profiles", profile, origin="null", proof=proof)[0],
            403,
        )
        self.assertEqual(self.profiles.list(), [])

        status, result = self.panel_json("/api/profiles", profile, proof=proof)
        self.assertEqual(status, 201)
        expected = {
            "id": "one",
            "label": "Personal",
            "api_key_env": "",
            "hasSessionKey": False,
        }
        self.assertEqual(result["profile"], expected)
        self.assertEqual(self.bootstrap()["profiles"], [expected])

    def test_create_conflict_keeps_existing_profile(self):
        self.profiles.put("work", "Existing", "WORK_API_KEY")
        proof = self.bootstrap()["csrf_token"]
        create = {"id": "Work", "label": "New", "mode": "create"}
        self.assertEqual(
            self.panel_json("/api/profiles", create, proof=proof),
            (409, {"error": "idTaken"}),
        )
        self.assertEqual(self.profiles.get("work").label, "Existing")
        self.assertEqual(self.profiles.get("work").api_key_env, "WORK_API_KEY")
        create["id"] = "work-2"
        self.assertEqual(self.panel_json("/api/profiles", create, proof=proof)[0], 201)
        self.assertEqual(self.profiles.get("work-2").label, "New")

    def test_language_preference_is_persisted_through_profiles(self):
        bootstrap = self.bootstrap()
        self.assertIsNone(bootstrap["language"])
        proof = bootstrap["csrf_token"]
        self.assertEqual(
            self.panel_json("/api/preferences", {"language": "uk"})[0], 403
        )
        self.assertEqual(
            self.panel_json("/api/preferences", {"language": "zz"}, proof=proof)[0],
            400,
        )
        self.assertEqual(
            self.panel_json("/api/preferences", {"language": "uk"}, proof=proof),
            (200, {"language": "uk"}),
        )
        self.assertEqual(self.bootstrap()["language"], "uk")
        self.assertEqual(Profiles(self.directory).panel_language(), "uk")

    def test_terminal_command_receives_launch_overrides_from_authenticated_api(self):
        executable = str(self.directory / "Codex's CLI")
        self.codex.executable_override = executable
        self.assertEqual(self.request("GET", "/api/profiles")[0], 403)
        self.assertEqual(
            self.bootstrap()["run_options"],
            {"data_dir": str(self.directory.absolute()), "codex_path": executable},
        )

    def test_open_codex_requires_existing_profile_and_panel_proof(self):
        self.profiles.put("work", "Work")
        self.codex.open_terminal.return_value = "opened"
        proof = self.bootstrap()["csrf_token"]
        self.assertEqual(self.panel_json("/api/open", {"id": "work"})[0], 403)
        self.assertEqual(
            self.panel_json("/api/open", {"id": "missing"}, proof=proof)[0], 404
        )
        self.codex.open_terminal.assert_not_called()
        self.assertEqual(
            self.panel_json("/api/open", {"id": "work"}, proof=proof),
            (200, {"status": "opened"}),
        )
        self.codex.open_terminal.assert_called_once_with(self.profiles, "work")

    def test_codex_actions_receive_only_the_selected_existing_home(self):
        self.profiles.put("one", "Personal")
        self.profiles.put("two", "Work")
        proof = self.bootstrap()["csrf_token"]
        self.assertEqual(
            self.panel_json("/api/login", {"id": "missing"}, proof=proof)[0], 404
        )
        self.codex.start_login.assert_not_called()
        self.assertEqual(
            self.panel_json("/api/login", {"id": "one"}, proof=proof),
            (200, {"status": "started"}),
        )
        self.assertEqual(
            self.panel_json("/api/status", {"id": "two"}, proof=proof),
            (200, {"status": "signed_in"}),
        )
        self.codex.start_login.assert_called_once_with(self.profiles.codex_home("one"))
        self.codex.status.assert_called_once_with(self.profiles.codex_home("two"))
        self.codex.status.return_value = SESSION_KEY
        self.assertEqual(
            self.panel_json("/api/status", {"id": "two"}, proof=proof),
            (503, {"error": "codex_error"}),
        )

    def test_browser_body_limit_and_security_headers(self):
        proof = self.bootstrap()["csrf_token"]
        common = {
            "Origin": self.origin,
            "X-CSRF-Token": proof,
            "X-Panel-Token": PANEL_TOKEN,
        }
        status, _, _ = self.request(
            "POST",
            "/api/profiles",
            headers={**common, "Content-Type": "text/plain"},
            raw=b"{}",
        )
        self.assertEqual(status, 415)
        status, _, _ = self.request(
            "POST",
            "/api/profiles",
            headers={**common, "Content-Type": "application/json"},
            raw=b" " * (MAX_PANEL_BODY_BYTES + 1),
        )
        self.assertEqual(status, 413)
        self.assertEqual(self.profiles.list(), [])

    @patch.object(provider, "request_api")
    def test_gateway_requires_independent_credential_and_selection(self, request_api):
        self.profiles.put("one", "Personal", "POOL_TEST_PROJECT_KEY")
        proof = self.bootstrap()["csrf_token"]
        for headers, status in (
            ({}, 401),
            (self.gateway_headers("one", proof), 401),
            (self.gateway_headers("one", PANEL_TOKEN), 401),
            (self.gateway_headers(), 400),
            (self.gateway_headers("missing"), 404),
            ({**self.gateway_headers("one"), "Origin": self.origin}, 403),
            ({**self.gateway_headers("one"), "Origin": "null"}, 403),
        ):
            with self.subTest(headers=headers):
                result, response_headers, _ = self.request(
                    "GET", "/v1/models", headers=headers
                )
                self.assertEqual(result, status)
                self.assertNotIn("Access-Control-Allow-Origin", response_headers)
        request_api.assert_not_called()

    @patch.object(provider, "request_api")
    def test_gateway_uses_only_selected_key_and_forwards_response(self, request_api):
        self.profiles.put("one", "Personal", "POOL_TEST_OTHER_KEY")
        self.profiles.put("two", "Work", "POOL_TEST_PROJECT_KEY")
        request_api.return_value = provider.Reply(200, b'{"ok":true}')
        with patch.dict(
            os.environ,
            {"POOL_TEST_PROJECT_KEY": PROJECT_KEY, "OPENAI_API_KEY": SESSION_KEY},
        ):
            status, _, _ = self.request(
                "GET", "/v1/models", headers=self.gateway_headers("one")
            )
            self.assertEqual(status, 401)
            request_api.assert_not_called()
            headers = {
                **self.gateway_headers("two"),
                "Content-Type": "application/json",
            }
            payload = b'{"model":"example","input":"test"}'
            status, _, body = self.request(
                "POST", "/v1/responses", headers=headers, raw=payload
            )
        self.assertEqual((status, body), (200, b'{"ok":true}'))
        request_api.assert_called_once_with(
            PROJECT_KEY, "POST", "/v1/responses", payload
        )

    @patch.object(provider, "request_api")
    def test_session_key_overrides_configured_env_only_until_cleared(self, request_api):
        self.profiles.put("one", "Personal", "POOL_TEST_PROJECT_KEY")
        self.profiles.put("two", "Work")
        proof = self.bootstrap()["csrf_token"]
        self.assertEqual(
            self.panel_json("/api/key", {"id": "one", "key": "xyz"}, proof=proof)[0],
            400,
        )
        self.assertEqual(
            self.panel_json("/api/key", {"id": "one", "key": SESSION_KEY}, proof=proof),
            (200, {"hasSessionKey": True}),
        )
        listing = self.bootstrap()
        self.assertTrue(listing["profiles"][0]["hasSessionKey"])
        self.assertFalse(listing["profiles"][1]["hasSessionKey"])
        self.assertNotIn(SESSION_KEY, json.dumps(listing))
        request_api.return_value = provider.Reply(200, b'{"object":"list","data":[]}')
        with patch.dict(os.environ, {"POOL_TEST_PROJECT_KEY": PROJECT_KEY}):
            self.assertEqual(
                self.request("GET", "/v1/models", headers=self.gateway_headers("two"))[
                    0
                ],
                401,
            )
            self.assertEqual(
                self.request("GET", "/v1/models", headers=self.gateway_headers("one"))[
                    0
                ],
                200,
            )
            request_api.assert_called_once_with(SESSION_KEY, "GET", "/v1/models", None)
            self.assertEqual(
                self.panel_json("/api/key", {"id": "one", "key": ""}, proof=proof),
                (200, {"hasSessionKey": False}),
            )
            self.assertEqual(
                self.request("GET", "/v1/models", headers=self.gateway_headers("one"))[
                    0
                ],
                200,
            )
            request_api.assert_called_with(PROJECT_KEY, "GET", "/v1/models", None)
        for file in self.directory.iterdir():
            if file.is_file():
                self.assertNotIn(SESSION_KEY.encode(), file.read_bytes())

    @patch.object(provider, "request_api")
    def test_gateway_does_not_retry_or_expose_error_text(self, request_api):
        self.profiles.put("one", "Personal", "POOL_TEST_PROJECT_KEY")
        upstream = {
            "error": {
                "code": "rate_limit_exceeded",
                "type": "rate_limit_error",
                "message": f"Upstream diagnostics {PROJECT_KEY[:10]}*** {LOCAL_TOKEN}",
            }
        }
        request_api.return_value = provider.Reply(
            429, json.dumps(upstream).encode(), "7"
        )
        with patch.dict(os.environ, {"POOL_TEST_PROJECT_KEY": PROJECT_KEY}):
            status, headers, body = self.request(
                "GET", "/v1/models", headers=self.gateway_headers("one")
            )
        self.assertEqual(status, 429)
        self.assertEqual(headers["Retry-After"], "7")
        self.assertEqual(json.loads(body)["error"]["code"], "rate_limit_exceeded")
        self.assertNotIn(PROJECT_KEY[:10].encode(), body)
        self.assertNotIn(LOCAL_TOKEN.encode(), body)
        request_api.assert_called_once()

    @patch.object(provider, "request_api")
    def test_provider_exceptions_do_not_expose_details(self, request_api):
        self.profiles.put("one", "Personal", "POOL_TEST_PROJECT_KEY")
        request_api.side_effect = provider.ProviderError(
            502, "upstream_unavailable", PROJECT_KEY
        )
        with patch.dict(os.environ, {"POOL_TEST_PROJECT_KEY": PROJECT_KEY}):
            status, _, body = self.request(
                "GET", "/v1/models", headers=self.gateway_headers("one")
            )
        self.assertEqual(status, 502)
        self.assertEqual(json.loads(body)["error"]["code"], "upstream_unavailable")
        self.assertNotIn(PROJECT_KEY.encode(), body)

    @patch.object(provider, "request_api")
    def test_gateway_rejects_credentials_hidden_in_json_escapes(self, request_api):
        self.profiles.put("one", "Personal", "POOL_TEST_PROJECT_KEY")
        for secret in (LOCAL_TOKEN, PANEL_TOKEN, PROJECT_KEY):
            escaped = "".join(f"\\u{ord(character):04x}" for character in secret)
            for raw in (f'{{"{escaped}": null}}', f'{{"nested":[["{escaped}"]]}}'):
                with self.subTest(secret=secret, raw=raw):
                    request_api.return_value = provider.Reply(200, raw.encode("ascii"))
                    with patch.dict(os.environ, {"POOL_TEST_PROJECT_KEY": PROJECT_KEY}):
                        status, _, body = self.request(
                            "GET",
                            "/v1/models",
                            headers=self.gateway_headers("one"),
                        )
                    self.assertEqual(status, 502)
                    self.assertNotIn(secret, body.decode("utf-8"))

    def test_shutdown_stops_server(self):
        proof = self.bootstrap()["csrf_token"]
        self.assertEqual(
            self.panel_json("/api/shutdown", {}, proof=proof), (200, {"ok": True})
        )
        self.worker.join(timeout=3)
        self.assertFalse(self.worker.is_alive())

    @patch.object(provider, "request_api")
    def test_shutdown_rejects_new_requests_before_listener_exits(self, request_api):
        self.profiles.put("one", "Personal", "POOL_TEST_PROJECT_KEY")
        proof = self.bootstrap()["csrf_token"]
        shutdown_started = threading.Event()
        with (
            patch.object(self.server, "shutdown", side_effect=shutdown_started.set),
            patch.dict(os.environ, {"POOL_TEST_PROJECT_KEY": PROJECT_KEY}),
        ):
            self.assertEqual(
                self.panel_json("/api/shutdown", {}, proof=proof), (200, {"ok": True})
            )
            self.assertTrue(shutdown_started.wait(timeout=3))
            for path in ("/health", "/health?challenge=" + "x" * 43):
                with self.subTest(path=path):
                    status, _, body = self.request("GET", path)
                    self.assertEqual(status, 503)
                    self.assertNotIn("proof", json.loads(body))
            self.assertEqual(
                self.panel_json("/api/login", {"id": "one"}, proof=proof)[0], 503
            )
            self.assertEqual(
                self.request("GET", "/v1/models", headers=self.gateway_headers("one"))[0],
                503,
            )
        self.codex.start_login.assert_not_called()
        request_api.assert_not_called()


if __name__ == "__main__":
    unittest.main()
