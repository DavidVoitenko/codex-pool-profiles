"""One direct request to a supported OpenAI API endpoint."""

import http.client
import json
import os
import re
import socket
import ssl
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import format_datetime, parsedate_to_datetime
from threading import Timer
from time import monotonic

MAX_REQUEST_BYTES = 1024 * 1024
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_TIMEOUT_SECONDS = 30
_MAX_RETRY_AFTER_SECONDS = 3_600
_HOST = "api.openai.com"
_SYSTEM_CA_FILES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
)
_ROUTES = {("GET", "/v1/models"), ("POST", "/v1/responses")}
_API_KEY = re.compile(r"sk-[A-Za-z0-9_-]{16,509}")
_INVALID_RESPONSE_BODY = (
    b'{"error":{"code":"invalid_upstream_response","message":"OpenAI API returned an invalid response."}}'
)


class ProviderError(ValueError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class Reply:
    status: int
    body: bytes
    retry_after: str | None = None


def _object_from_pairs(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for member, value in pairs:
        if member in result:
            raise ValueError("Duplicate JSON object member.")
        result[member] = value
    return result


def _reject_json_constant(_: str) -> None:
    raise ValueError("Invalid JSON constant.")


def _validate_payload(method: str, payload: bytes | None) -> None:
    if method == "GET":
        if payload is not None:
            raise ProviderError(400, "unexpected_body", "GET /v1/models takes no request body.")
        return

    if not isinstance(payload, bytes) or not payload:
        raise ProviderError(400, "invalid_json", "POST /v1/responses requires a JSON object.")
    if len(payload) > MAX_REQUEST_BYTES:
        raise ProviderError(413, "request_too_large", "The request body exceeds the local size limit.")
    try:
        data = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_object_from_pairs,
            parse_constant=_reject_json_constant,
        )
    except (ValueError, RecursionError):
        raise ProviderError(400, "invalid_json", "POST /v1/responses requires valid UTF-8 JSON.") from None

    if not isinstance(data, dict):
        raise ProviderError(400, "invalid_json", "POST /v1/responses requires a JSON object.")
    model = data.get("model")
    if not isinstance(model, str) or not model.strip():
        raise ProviderError(400, "invalid_model", "A model name is required.")
    if not isinstance(data.get("input"), (str, list)):
        raise ProviderError(400, "invalid_input", "Response input must be a string or an array.")
    stream = data.get("stream")
    if stream is not None and stream is not False:
        raise ProviderError(400, "unsupported_stream", "Streaming is unavailable.")
    maximum = data.get("max_output_tokens")
    if "max_output_tokens" in data and (type(maximum) is not int or maximum <= 0):
        raise ProviderError(400, "invalid_output_limit", "Output token limit must be a positive integer.")


def _retry_after(value: str | None) -> str | None:
    if value is None:
        return None
    if re.fullmatch(r"[0-9]{1,4}", value) and int(value) <= _MAX_RETRY_AFTER_SECONDS:
        return value
    if len(value) != 29:
        return None
    try:
        retry_at = parsedate_to_datetime(value)
        if format_datetime(retry_at, usegmt=True) != value:
            return None
    except (TypeError, ValueError, OverflowError):
        return None
    if 0 <= (retry_at - datetime.now(timezone.utc)).total_seconds() <= _MAX_RETRY_AFTER_SECONDS:
        return value
    return None


def _interrupt_io(connection_socket: socket.socket) -> None:
    try:
        connection_socket.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _contains_key(value: object, api_key: str) -> bool:
    if isinstance(value, str):
        return api_key in value
    if isinstance(value, dict):
        return any(api_key in member or _contains_key(item, api_key) for member, item in value.items())
    if isinstance(value, list):
        return any(_contains_key(item, api_key) for item in value)
    return False


def _validated_body(body: bytes, api_key: str) -> bytes | None:
    redacted = body.replace(api_key.encode("ascii"), b"[REDACTED]")
    try:
        data = json.loads(
            redacted.decode("utf-8"),
            object_pairs_hook=_object_from_pairs,
            parse_constant=_reject_json_constant,
        )
        if isinstance(data, dict) and not _contains_key(data, api_key):
            return redacted
    except (ValueError, RecursionError):
        pass
    return None


def _tls_context() -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_default_certs()
    if os.name != "posix" or "SSL_CERT_FILE" in os.environ or "SSL_CERT_DIR" in os.environ:
        return context
    # Bundled OpenSSL can point into a Python installation on the build machine.
    paths = ssl.get_default_verify_paths()
    if paths.cafile is None and paths.capath is None:
        for cafile in _SYSTEM_CA_FILES:
            if os.path.isfile(cafile):
                context.load_verify_locations(cafile=cafile)
                break
    return context


def request_api(api_key: str, method: str, path: str, payload: bytes | None = None) -> Reply:
    if (method, path) not in _ROUTES:
        raise ProviderError(404, "unsupported_route", "This OpenAI API route is unavailable.")
    if not isinstance(api_key, str) or not _API_KEY.fullmatch(api_key):
        raise ProviderError(401, "invalid_api_key", "The selected profile requires an OpenAI API key.")
    _validate_payload(method, payload)

    headers = {"Authorization": f"Bearer {api_key}", "Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"

    connection = None
    deadline_timer = None
    deadline = monotonic() + _TIMEOUT_SECONDS
    try:
        context = _tls_context()
        connection = http.client.HTTPSConnection(_HOST, timeout=_TIMEOUT_SECONDS, context=context)
        connection.connect()
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise TimeoutError
        deadline_timer = Timer(remaining, _interrupt_io, args=(connection.sock,))
        deadline_timer.daemon = True
        deadline_timer.start()

        connection.request(method, path, body=payload, headers=headers)
        with connection.getresponse() as response:
            status = response.status
            if not 200 <= status <= 599:
                raise ProviderError(502, "invalid_upstream_response", "OpenAI API returned an invalid status.")
            if 300 <= status < 400:
                raise ProviderError(502, "upstream_redirect", "OpenAI API returned a redirect.")
            successful = status < 300
            try:
                response_body = response.read(MAX_RESPONSE_BYTES + 1)
            except http.client.IncompleteRead:
                response_body = b""
            except OSError:
                if status != 429:
                    raise
                response_body = b""
            if monotonic() >= deadline:
                if status != 429:
                    raise TimeoutError
                response_body = b""
            oversized = len(response_body) > MAX_RESPONSE_BYTES
            if oversized and successful:
                raise ProviderError(502, "response_too_large", "OpenAI API response exceeds the local size limit.")
            # A bounded HTTPResponse.read can return early on an incomplete Content-Length body.
            length = response.length
            incomplete = type(length) is int and length > 0
            body = None if oversized or incomplete else _validated_body(response_body, api_key)
            if body is None:
                if successful:
                    raise ProviderError(502, "invalid_upstream_response", "OpenAI API returned an invalid response.")
                body = _INVALID_RESPONSE_BODY
            retry_after = _retry_after(response.getheader("Retry-After")) if status == 429 else None
            return Reply(status, body, retry_after)
    except (OSError, http.client.HTTPException) as error:
        if isinstance(error, TimeoutError) or monotonic() >= deadline:
            raise ProviderError(504, "upstream_timeout", "OpenAI API request timed out.") from None
        raise ProviderError(502, "upstream_unavailable", "OpenAI API connection failed.") from None
    finally:
        if deadline_timer is not None:
            deadline_timer.cancel()
        if connection is not None:
            connection.close()
