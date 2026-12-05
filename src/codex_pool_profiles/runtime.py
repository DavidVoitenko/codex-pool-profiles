"""Coordinate one local panel per data directory."""

from __future__ import annotations

import base64
import errno
import hashlib
import hmac
import http.client
import json
import os
import re
import secrets
import stat
from contextlib import contextmanager
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Iterator, NamedTuple

from .profiles import (
    ensure_private_directory,
    is_indirect_path,
    verify_private_directory,
)

_URL = re.compile(r"http://127\.0\.0\.1:(\d{1,5})/")
_TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
_SERVICE = "codex-pool-profiles"


class AlreadyRunning(Exception):
    pass


class Connection(NamedTuple):
    url: str
    api_key: str
    panel_token: str


def _take_lock(stream) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0, os.SEEK_END)
        if stream.tell() == 0:
            stream.write(b"\0")
            stream.flush()
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def server_lease(directory: Path) -> Iterator[None]:
    ensure_private_directory(directory, parents=True)
    path = directory / "server.lock"
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if is_indirect_path(info) or not stat.S_ISREG(info.st_mode):
            raise ValueError("unsafe server lock path")
        if os.name == "posix" and (
            info.st_uid != os.getuid() or info.st_mode & 0o077 or info.st_nlink != 1
        ):
            raise ValueError("server lock must be private and owned by this user")
    flags = (
        os.O_CREAT
        | os.O_RDWR
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
    )
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, "r+b") as stream:
        try:
            _take_lock(stream)
        except OSError as exc:
            if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                raise
            raise AlreadyRunning from None
        yield


def state_path(directory: Path) -> Path:
    return directory / "connection.json"


def write_state(directory: Path, state: Connection) -> None:
    temporary = None
    try:
        payload = json.dumps(state._asdict()).encode("utf-8")
        if os.name == "nt":
            from .windows_security import protect

            encrypted = base64.b64encode(protect(payload)).decode("ascii")
            payload = json.dumps({"dpapi_v1": encrypted}).encode("ascii")
        with NamedTemporaryFile(mode="wb", dir=directory, delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(payload)
        temporary.replace(state_path(directory))
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def read_state(directory: Path) -> Connection | None:
    path = state_path(directory)
    try:
        verify_private_directory(directory)
        info = path.lstat()
        if (
            is_indirect_path(info)
            or not stat.S_ISREG(info.st_mode)
            or info.st_size > 4096
        ):
            return None
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
            return None
        with path.open("rb") as handle:
            value = json.loads(handle.read(4096))
        if os.name == "nt":
            from .windows_security import unprotect

            if not isinstance(value, dict) or set(value) != {"dpapi_v1"}:
                return None
            encrypted = value["dpapi_v1"]
            if not isinstance(encrypted, str):
                return None
            value = json.loads(unprotect(base64.b64decode(encrypted, validate=True)))
        if not isinstance(value, dict):
            return None
        url, token, panel_token = (
            value.get("url"),
            value.get("api_key"),
            value.get("panel_token"),
        )
        if not all(isinstance(item, str) for item in (url, token, panel_token)):
            return None
        match = _URL.fullmatch(url)
        if (
            match is None
            or not 1 <= int(match.group(1)) <= 65535
            or not _TOKEN.fullmatch(token)
            or not _TOKEN.fullmatch(panel_token)
        ):
            return None
        return Connection(url, token, panel_token)
    except (OSError, ValueError, RecursionError):
        return None


def healthy(state: Connection) -> bool:
    match = _URL.fullmatch(state.url)
    if match is None:
        return False
    conn = http.client.HTTPConnection("127.0.0.1", int(match.group(1)), timeout=0.35)
    try:
        challenge = secrets.token_urlsafe(32)
        conn.request("GET", f"/health?challenge={challenge}")
        reply = conn.getresponse()
        if reply.status != 200:
            return False
        payload = json.loads(reply.read(2048))
        if (
            not isinstance(payload, dict)
            or payload.get("ok") is not True
            or payload.get("service") != _SERVICE
        ):
            return False
        proof = payload.get("proof")
        expected = hmac.new(
            state.api_key.encode("ascii"), challenge.encode("ascii"), hashlib.sha256
        ).hexdigest()
        return (
            isinstance(proof, str)
            and proof.isascii()
            and hmac.compare_digest(proof, expected)
        )
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        return False
    finally:
        conn.close()
