"""Local browser panel and explicitly selected OpenAI API gateway."""

import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from socketserver import TCPServer
from threading import Event, Lock, Thread

from .. import provider
from ..codex_cli import CodexCLI
from ..profiles import Profile, ProfileExistsError, Profiles

MAX_PANEL_BODY_BYTES = 64 * 1024
STATIC_FILES = {
    "/": ("panel.html", "text/html; charset=utf-8"),
    "/panel.css": ("panel.css", "text/css; charset=utf-8"),
    "/labels.js": ("labels.js", "text/javascript; charset=utf-8"),
    "/panel.js": ("panel.js", "text/javascript; charset=utf-8"),
    "/favicon.png": ("favicon.png", "image/png"),
    "/hero.jpg": ("hero.jpg", "image/jpeg"),
}
PANEL_ACTIONS = {
    "/api/profiles",
    "/api/preferences",
    "/api/login",
    "/api/open",
    "/api/status",
    "/api/key",
    "/api/shutdown",
}
GATEWAY_ROUTES = {("GET", "/v1/models"), ("POST", "/v1/responses")}
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
    "base-uri 'none'; frame-ancestors 'none'; form-action 'none'"
)
CODEX_STATUSES = {
    "busy",
    "missing_cli",
    "started",
    "pending",
    "signed_in",
    "signed_out",
    "unavailable",
    "opened",
    "cancelled",
    "terminal_unavailable",
}
_ERROR_IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{0,79}")
_OPENAI_KEY = re.compile(r"sk-[A-Za-z0-9_-]{16,509}")
_HEALTH_CHALLENGE = re.compile(r"/health\?challenge=([A-Za-z0-9_-]{43})")


class RequestError(Exception):
    def __init__(self, status: int, code: str):
        self.status = status
        self.code = code


def _expect_fields(
    data: dict[str, object], required: set[str], optional: set[str] = frozenset()
) -> None:
    if data.keys() - (required | optional) or required - data.keys():
        raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
    if any(not isinstance(value, str) for value in data.values()):
        raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")


def _safe_code(value: object, default: str) -> str:
    if isinstance(value, str) and _ERROR_IDENTIFIER.fullmatch(value):
        return value
    return default


def _api_error(code: str, message: str, kind: str = "local_gateway_error") -> dict:
    return {"error": {"message": message, "type": kind, "code": code}}


def _safe_upstream_error(payload: object) -> dict:
    code = "upstream_error"
    kind = "upstream_error"
    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        details = payload["error"]
        code = _safe_code(details.get("code"), code)
        kind = _safe_code(details.get("type"), kind)
    return _api_error(
        code, "The OpenAI API returned an error for the selected profile.", kind
    )


def _contains_credential(payload: object, credentials: tuple[str, ...]) -> bool:
    remaining = [payload]
    while remaining:
        value = remaining.pop()
        if isinstance(value, str) and any(
            credential in value for credential in credentials
        ):
            return True
        if isinstance(value, dict):
            remaining.extend(value)
            remaining.extend(value.values())
        elif isinstance(value, list):
            remaining.extend(value)
    return False


class LoopbackHTTPServer(ThreadingHTTPServer):
    def server_bind(self) -> None:
        # The panel only listens on a numeric loopback address. Reverse DNS is unnecessary.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]


def make_server(
    profiles: Profiles,
    codex: CodexCLI,
    api_token: str,
    port: int = 0,
    *,
    panel_token: str | None = None,
) -> ThreadingHTTPServer:
    """Bind the panel to loopback. The caller runs and closes the server."""
    if (
        not api_token
        or not api_token.isascii()
        or not api_token.isprintable()
        or " " in api_token
    ):
        raise ValueError("A local API token is required.")
    token_bytes = api_token.encode("ascii")
    authorization = b"Bearer " + token_bytes
    if panel_token is None:
        panel_token = secrets.token_urlsafe(32)
    if panel_token == api_token or not re.fullmatch(
        r"[A-Za-z0-9_-]{1,128}", panel_token
    ):
        raise ValueError("A separate URL-safe panel token is required.")
    panel_bytes = panel_token.encode("ascii")
    csrf_token = secrets.token_urlsafe(32)
    csrf_bytes = csrf_token.encode("ascii")
    stopping = Event()
    key_lock = Lock()
    session_keys: dict[str, str] = {}

    def profile_data(profile: Profile) -> dict:
        with key_lock:
            has_session_key = profile.identifier in session_keys
        return {
            "id": profile.identifier,
            "label": profile.label,
            "api_key_env": profile.api_key_env,
            "hasSessionKey": has_session_key,
        }

    class Handler(BaseHTTPRequestHandler):
        timeout = 5
        server_version = "CodexPoolProfiles"
        sys_version = ""

        def log_message(self, format, *args):
            pass

        def _send(
            self,
            status: int,
            data: bytes,
            content_type: str,
            retry_after: str | None = None,
        ):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if retry_after is not None:
                self.send_header("Retry-After", retry_after)
            self.end_headers()
            if self.command != "HEAD":
                try:
                    self.wfile.write(data)
                except (BrokenPipeError, ConnectionResetError, TimeoutError):
                    self.close_connection = True

        def _json(self, status: int, data: dict):
            self._send(status, json.dumps(data).encode("utf-8"), "application/json")

        def send_error(self, code, message=None, explain=None):
            self.close_connection = True
            self._json(code, {"error": "http_error"})

        def _check_host(self) -> str:
            port = self.server.server_port
            expected = "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"
            if self.headers.get_all("Host") != [expected]:
                raise RequestError(HTTPStatus.FORBIDDEN, "forbidden")
            return f"http://{expected}"

        def _check_running(self):
            if stopping.is_set():
                raise RequestError(HTTPStatus.SERVICE_UNAVAILABLE, "server_stopping")

        def _check_panel_access(self, origin: str):
            origins = self.headers.get_all("Origin")
            if self.path.startswith("/api/") and not self._matches_header(
                "X-Panel-Token", panel_bytes
            ):
                raise RequestError(HTTPStatus.FORBIDDEN, "forbidden")
            if self.command == "POST":
                if origins != [origin] or not self._matches_header(
                    "X-CSRF-Token", csrf_bytes
                ):
                    raise RequestError(HTTPStatus.FORBIDDEN, "forbidden")
            elif origins not in (None, [origin]):
                raise RequestError(HTTPStatus.FORBIDDEN, "forbidden")

        def _matches_header(self, name: str, expected: bytes) -> bool:
            values = self.headers.get_all(name) or []
            return len(values) == 1 and hmac.compare_digest(
                values[0].encode("latin-1"), expected
            )

        def _read_body(self, limit: int) -> bytes:
            if self.headers.get_all("Transfer-Encoding"):
                raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
            types = self.headers.get_all("Content-Type") or []
            if len(types) != 1 or self.headers.get_content_type() != "application/json":
                raise RequestError(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "invalid_request")
            lengths = self.headers.get_all("Content-Length") or []
            if len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,10}", lengths[0]):
                raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
            length = int(lengths[0])
            if length > limit:
                raise RequestError(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "too_large")
            try:
                raw = self.rfile.read(length)
            except TimeoutError:
                raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request") from None
            if len(raw) != length:
                raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
            return raw

        def _read_json(self) -> dict[str, object]:
            try:
                data = json.loads(self._read_body(MAX_PANEL_BODY_BYTES).decode("utf-8"))
            except (ValueError, RecursionError):
                raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request") from None
            if not isinstance(data, dict):
                raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
            return data

        def _get_profile(self, identifier: str) -> Profile:
            try:
                return profiles.get(identifier)
            except ValueError:
                raise RequestError(HTTPStatus.NOT_FOUND, "not_found") from None

        def _get_panel(self):
            if self.path in STATIC_FILES:
                name, content_type = STATIC_FILES[self.path]
                data = files(__package__).joinpath(name).read_bytes()
                self._send(HTTPStatus.OK, data, content_type)
            elif self.path.partition("?")[0] == "/health":
                health = {"ok": True, "service": "codex-pool-profiles"}
                if self.path != "/health":
                    challenge = _HEALTH_CHALLENGE.fullmatch(self.path)
                    if challenge is None:
                        raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
                    health["proof"] = hmac.new(
                        token_bytes,
                        challenge[1].encode("ascii"),
                        hashlib.sha256,
                    ).hexdigest()
                self._json(HTTPStatus.OK, health)
            elif self.path == "/api/profiles":
                items = [profile_data(profile) for profile in profiles.list()]
                self._json(
                    HTTPStatus.OK,
                    {
                        "profiles": items,
                        "csrf_token": csrf_token,
                        "language": profiles.panel_language(),
                        "run_options": {
                            "data_dir": str(profiles.data_dir),
                            "codex_path": codex.executable_override,
                        },
                    },
                )
            else:
                raise RequestError(HTTPStatus.NOT_FOUND, "not_found")

        def _post_panel(self):
            if self.path not in PANEL_ACTIONS:
                raise RequestError(HTTPStatus.NOT_FOUND, "not_found")
            data = self._read_json()
            self._check_running()
            if self.path == "/api/shutdown":
                _expect_fields(data, set())
                with key_lock:
                    self._check_running()
                    stopping.set()
                    session_keys.clear()
                try:
                    self._json(HTTPStatus.OK, {"ok": True})
                finally:
                    Thread(target=self.server.shutdown, daemon=True).start()
                return
            if self.path == "/api/profiles":
                _expect_fields(data, {"id", "label"}, {"api_key_env", "mode"})
                mode = data.get("mode")
                if mode not in (None, "create"):
                    raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
                try:
                    profile = profiles.put(
                        data["id"],
                        data["label"],
                        data.get("api_key_env", ""),
                        create_only=mode == "create",
                    )
                except ProfileExistsError:
                    raise RequestError(HTTPStatus.CONFLICT, "idTaken") from None
                except ValueError:
                    raise RequestError(
                        HTTPStatus.BAD_REQUEST, "invalid_profile"
                    ) from None
                self._json(HTTPStatus.CREATED, {"profile": profile_data(profile)})
                return
            if self.path == "/api/preferences":
                _expect_fields(data, {"language"})
                language = data["language"]
                if not re.fullmatch(r"[a-z]{2,3}", language) or not files(
                    "codex_pool_profiles.guides"
                ).joinpath(f"{language}.txt").is_file():
                    raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_request")
                profiles.panel_language(language)
                self._json(HTTPStatus.OK, {"language": language})
                return
            if self.path == "/api/key":
                _expect_fields(data, {"id", "key"})
                profile = self._get_profile(data["id"])
                key = data["key"]
                if key and (len(key) > 512 or not _OPENAI_KEY.fullmatch(key)):
                    raise RequestError(HTTPStatus.BAD_REQUEST, "invalid_key")
                with key_lock:
                    self._check_running()
                    if key:
                        session_keys[profile.identifier] = key
                    else:
                        session_keys.pop(profile.identifier, None)
                self._json(HTTPStatus.OK, {"hasSessionKey": bool(key)})
                return
            _expect_fields(data, {"id"})
            profile = self._get_profile(data["id"])
            self._check_running()
            try:
                if self.path == "/api/open":
                    result = codex.open_terminal(profiles, profile.identifier)
                else:
                    home = profiles.codex_home(profile.identifier)
                    result = (
                        codex.start_login(home)
                        if self.path == "/api/login"
                        else codex.status(home)
                    )
            except OSError:
                raise RequestError(
                    HTTPStatus.SERVICE_UNAVAILABLE, "codex_error"
                ) from None
            if result not in CODEX_STATUSES:
                raise RequestError(HTTPStatus.SERVICE_UNAVAILABLE, "codex_error")
            self._json(HTTPStatus.OK, {"status": result})

        def _gateway(self):
            if self.headers.get_all("Origin"):
                raise RequestError(HTTPStatus.FORBIDDEN, "forbidden")
            if not self._matches_header("Authorization", authorization):
                raise RequestError(HTTPStatus.UNAUTHORIZED, "invalid_local_token")
            if (self.command, self.path) not in GATEWAY_ROUTES:
                raise RequestError(HTTPStatus.NOT_FOUND, "unsupported_route")
            selected = self.headers.get_all("X-Codex-Pool-Profile") or []
            if len(selected) != 1 or not selected[0].strip():
                raise RequestError(HTTPStatus.BAD_REQUEST, "profile_required")
            profile = self._get_profile(selected[0])
            with key_lock:
                api_key = session_keys.get(profile.identifier)
            if api_key is None:
                api_key = (
                    os.environ.get(profile.api_key_env) if profile.api_key_env else None
                )
            if not api_key:
                raise RequestError(HTTPStatus.UNAUTHORIZED, "api_key_required")

            payload = None
            if self.command == "POST":
                payload = self._read_body(provider.MAX_REQUEST_BYTES)
            elif self.headers.get_all("Transfer-Encoding") or self.headers.get_all(
                "Content-Length"
            ) not in (None, ["0"]):
                raise RequestError(HTTPStatus.BAD_REQUEST, "unexpected_body")

            self._check_running()
            reply = provider.request_api(api_key, self.command, self.path, payload)
            try:
                decoded = json.loads(reply.body)
            except (ValueError, RecursionError):
                raise RequestError(
                    HTTPStatus.BAD_GATEWAY, "invalid_upstream_response"
                ) from None
            if reply.status >= 400:
                decoded = _safe_upstream_error(decoded)
                body = json.dumps(decoded).encode("utf-8")
            else:
                body = reply.body
            if _contains_credential(decoded, (api_token, panel_token, api_key)):
                raise RequestError(HTTPStatus.BAD_GATEWAY, "invalid_upstream_response")
            self._send(reply.status, body, "application/json", reply.retry_after)

        def _dispatch(self):
            gateway = self.path == "/v1" or self.path.startswith("/v1/")
            try:
                origin = self._check_host()
                self._check_running()
                if gateway:
                    self._gateway()
                else:
                    self._check_panel_access(origin)
                    if self.command == "GET":
                        self._get_panel()
                    elif self.command == "POST":
                        self._post_panel()
                    else:
                        raise RequestError(
                            HTTPStatus.METHOD_NOT_ALLOWED, "unsupported_method"
                        )
            except provider.ProviderError as error:
                code = _safe_code(error.code, "upstream_error")
                self._json(
                    error.status,
                    _api_error(code, "The gateway could not complete the request."),
                )
            except RequestError as error:
                response = (
                    _api_error(
                        error.code, "The gateway could not complete the request."
                    )
                    if gateway
                    else {"error": error.code}
                )
                self._json(error.status, response)
            except (OSError, sqlite3.Error, ValueError):
                body = (
                    _api_error("storage_error", "Could not access the profile data.")
                    if gateway
                    else {"error": "storage_error"}
                )
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, body)

        do_GET = _dispatch
        do_POST = _dispatch
        do_HEAD = _dispatch
        do_OPTIONS = _dispatch

    server = LoopbackHTTPServer(("127.0.0.1", port), Handler)
    server.panel_token = panel_token
    return server
