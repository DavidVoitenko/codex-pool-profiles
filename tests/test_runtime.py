import http.client
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import patch

from codex_pool_profiles import desktop
from codex_pool_profiles.cli import _open_browser, _serve
from codex_pool_profiles.codex_cli import CodexCLI
from codex_pool_profiles.runtime import (
    AlreadyRunning,
    Connection,
    healthy,
    read_state,
    server_lease,
    write_state,
)
from codex_pool_profiles.web import LoopbackHTTPServer


class RuntimeTests(unittest.TestCase):
    def test_connection_state_requires_a_loopback_url_and_bounded_token(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            token = "a" * 43
            for invalid in (
                "http://example.org:6123/",
                "http://127.0.0.1:65536/",
                "http://127.0.0.1:6123/?q=1",
            ):
                write_state(data, Connection(invalid, token, token))
                self.assertIsNone(read_state(data))
            write_state(data, Connection("http://127.0.0.1:6123/", "incorrect", token))
            self.assertIsNone(read_state(data))
            write_state(data, Connection("http://127.0.0.1:6123/", token, token))
            self.assertEqual(read_state(data), ("http://127.0.0.1:6123/", token, token))
            if os.name == "nt":
                self.assertNotIn(
                    token.encode(), (data / "connection.json").read_bytes()
                )
            if os.name == "posix":
                self.assertEqual(
                    (data / "connection.json").stat().st_mode & 0o777, 0o600
                )

    def test_server_lease_is_exclusive_in_one_directory(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            with (
                server_lease(data),
                self.assertRaises(AlreadyRunning),
                server_lease(data),
            ):
                self.fail("second launch acquired the same state directory")
            with server_lease(data):
                self.assertTrue((data / "server.lock").is_file())

    def test_static_health_without_proof_cannot_authorize_a_stale_endpoint(self):
        seen = []

        class OtherService(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append(self.headers.get("Authorization"))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"ok":true,"service":"codex-pool-profiles"}')

            def log_message(self, *_):
                pass

        with LoopbackHTTPServer(("127.0.0.1", 0), OtherService) as server:
            thread = threading.Thread(target=server.serve_forever)
            thread.start()
            try:
                connection = Connection(
                    f"http://127.0.0.1:{server.server_port}/", "a" * 43, "b" * 43
                )
                self.assertFalse(healthy(connection))
                self.assertEqual(seen, [None])
            finally:
                server.shutdown()
                thread.join()

    def _shutdown(self, state: Connection) -> int:
        origin = state.url.removesuffix("/")
        port = int(origin.rsplit(":", 1)[1])
        connection = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
        try:
            connection.request(
                "GET", "/api/profiles", headers={"X-Panel-Token": state.panel_token}
            )
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            proof = json.loads(response.read())["csrf_token"]
            connection.request(
                "POST",
                "/api/shutdown",
                b"{}",
                {
                    "Origin": origin,
                    "X-Panel-Token": state.panel_token,
                    "X-CSRF-Token": proof,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            response.read()
            return response.status
        finally:
            connection.close()

    def _wait_healthy(
        self, data: Path, previous: Connection | None = None
    ) -> Connection:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            state = read_state(data)
            if state is not None and state != previous and healthy(state):
                return state
            time.sleep(0.05)
        self.fail("local panel did not become ready")

    def test_browser_failure_prints_the_fallback_without_disclosing_the_link(self):
        errors = io.StringIO()
        link = "http://127.0.0.1:7777/#token=private-test-link"
        with (
            patch(
                "codex_pool_profiles.cli.webbrowser.open", side_effect=OSError("failed")
            ),
            redirect_stderr(errors),
        ):
            _open_browser(link)
        self.assertIn("codex-pool panel-link", errors.getvalue())
        self.assertNotIn(link, errors.getvalue())

    def test_desktop_reopen_reuses_live_service_and_reports_browser_failure(self):
        state = Connection("http://127.0.0.1:7777/", "a" * 43, "b" * 43)
        with (
            patch.object(desktop.cli, "_current_state", return_value=state),
            patch.object(desktop, "_start_server") as start,
            patch.object(desktop, "_open_browser", return_value=False) as browser,
            patch.object(desktop, "_show_error") as error,
        ):
            self.assertEqual(desktop.main([]), 1)
        browser.assert_called_once_with(state.url + "#token=" + state.panel_token)
        start.assert_not_called()
        self.assertIn("The local panel is running", error.call_args.args[0])
        self.assertNotIn(state.panel_token, error.call_args.args[0])

    def test_desktop_server_reports_unreadable_profile_database_before_readiness(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            (data / "profiles.sqlite3").write_bytes(b"not a SQLite database")
            error = data / "error.txt"
            self.assertEqual(desktop._run_server(data, error), 1)
            self.assertIn("not a database", error.read_text(encoding="utf-8"))
            self.assertIsNone(read_state(data))

    def test_first_start_serves_requests_while_a_terminal_browser_waits(self):
        waiting = threading.Event()
        release = threading.Event()
        observed = []

        def terminal_browser(_):
            waiting.set()
            return release.wait(timeout=10)

        with tempfile.TemporaryDirectory() as temporary, redirect_stdout(io.StringIO()):
            data = Path(temporary)
            with patch(
                "codex_pool_profiles.cli.webbrowser.open", side_effect=terminal_browser
            ):
                service = threading.Thread(
                    target=lambda: observed.append(_serve(data, CodexCLI(), 0, True)),
                    daemon=True,
                )
                service.start()
                try:
                    self.assertTrue(waiting.wait(timeout=8))
                    state = self._wait_healthy(data)
                    self.assertEqual(self._shutdown(state), 200)
                finally:
                    release.set()
                    service.join(timeout=8)
            self.assertFalse(service.is_alive())
            self.assertEqual(observed, [0])

    def test_stop_then_immediate_start_rotates_tokens_and_serves_the_same_port(self):
        with tempfile.TemporaryDirectory() as temporary:
            data = Path(temporary)
            command = [
                sys.executable,
                "-m",
                "codex_pool_profiles",
                "--data-dir",
                temporary,
            ]
            processes = []

            def start(port):
                child = subprocess.Popen(
                    command + ["--port", str(port), "serve"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                processes.append(child)
                return child

            try:
                first_process = start(0)
                first = self._wait_healthy(data)
                self.assertEqual(self._shutdown(first), 200)
                second_process = start(
                    int(first.url.removesuffix("/").rsplit(":", 1)[1])
                )
                second = self._wait_healthy(data, first)
                self.assertEqual(first_process.wait(timeout=6), 0)
                self.assertEqual(second.url, first.url)
                self.assertNotEqual(second.api_key, first.api_key)
                self.assertNotEqual(second.panel_token, first.panel_token)
                self.assertFalse(healthy(first))
                self.assertIsNone(second_process.poll())
                self.assertEqual(self._shutdown(second), 200)
                self.assertEqual(second_process.wait(timeout=6), 0)
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.terminate()
                    process.communicate(timeout=10)

    def test_public_cli_persists_profiles_and_reopens_the_same_local_server(self):
        with tempfile.TemporaryDirectory(prefix="pool-Юникод ") as temporary:
            command = [
                sys.executable,
                "-m",
                "codex_pool_profiles",
                "--data-dir",
                temporary,
            ]
            subprocess.run(
                command + ["add", "work", "--label", "Рабочий"],
                check=True,
                capture_output=True,
                timeout=10,
            )
            entries = json.loads(
                subprocess.check_output(command + ["list"], timeout=10)
            )
            self.assertEqual(entries[0]["label"], "Рабочий")
            child = subprocess.Popen(
                command + ["--port", "0", "serve"],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            with child:
                try:
                    deadline = time.monotonic() + 20
                    while (
                        read_state(Path(temporary)) is None
                        and child.poll() is None
                        and time.monotonic() < deadline
                    ):
                        time.sleep(0.05)
                    if read_state(Path(temporary)) is None:
                        exit_code = child.poll()
                        if exit_code is None:
                            child.terminate()
                        _, stderr = child.communicate(timeout=10)
                        detail = re.sub(
                            r"[A-Za-z0-9_-]{43,}", "[REDACTED]", stderr.strip()
                        )[:500]
                        status = (
                            "readiness timed out"
                            if exit_code is None
                            else f"exit code {exit_code}"
                        )
                        self.fail(
                            f"first launcher never became ready ({status}); "
                            f"stderr: {detail or '(empty)'}"
                        )
                    second = subprocess.check_output(
                        command + ["--port", "0", "serve"], text=True, timeout=15
                    ).strip()
                    url = child.stdout.readline().strip()
                    self.assertRegex(url, r"^http://127\.0\.0\.1:[0-9]+/$")
                    self.assertEqual(second, url)
                    credentials = json.loads(
                        subprocess.check_output(command + ["connection"], timeout=10)
                    )
                    self.assertEqual(credentials["base_url"], url + "v1")
                    self.assertEqual(len(credentials["api_key"]), 43)
                    self.assertNotIn(credentials["api_key"], url)
                    if os.name == "posix":
                        child.terminate()
                        child.wait(timeout=10)
                        self.assertFalse((Path(temporary) / "connection.json").exists())
                finally:
                    if child.poll() is None:
                        child.terminate()
                        child.communicate(timeout=10)
