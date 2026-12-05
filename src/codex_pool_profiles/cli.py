"""Start the local panel, select a profile and use the official Codex CLI."""

from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
import webbrowser
from contextlib import ExitStack
from dataclasses import asdict
from importlib.resources import files
from pathlib import Path
from threading import Thread, current_thread, main_thread

from . import __version__
from .codex_cli import CodexCLI, restore_external_library_path
from .profiles import Profiles, default_data_dir
from .runtime import (
    AlreadyRunning,
    Connection,
    healthy,
    read_state,
    server_lease,
    state_path,
    write_state,
)

_LANGS = (
    "en",
    "ru",
    "uk",
    "es",
    "pt",
    "de",
    "fr",
    "it",
    "pl",
    "nl",
    "sv",
    "tr",
    "hi",
    "fil",
    "id",
)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-pool", description="Local Codex and OpenAI API project profiles"
    )
    parser.add_argument(
        "--data-dir", type=Path, help="directory for this app's profile data"
    )
    parser.add_argument(
        "--codex-path",
        default=os.environ.get("CODEX_POOL_CLI"),
        help="path to the official Codex executable",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=0,
        help="loopback port, or 0 to choose automatically",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="start the local panel and API")
    serve.add_argument(
        "--open", action="store_true", help="open the browser on this device"
    )
    add = commands.add_parser("add", help="create or update profile metadata")
    add.add_argument("identifier")
    add.add_argument("--label", required=True)
    add.add_argument(
        "--api-key-env",
        default="",
        help="name of the environment variable holding the API key",
    )
    commands.add_parser("list", help="list profile metadata as JSON")
    commands.add_parser(
        "connection", help="print the live local API address and its bearer token"
    )
    commands.add_parser(
        "panel-link", help="print a private browser link to the current panel"
    )
    guide = commands.add_parser("guide", help="show a localized quick start")
    guide.add_argument("language", choices=_LANGS)
    for name in ("login", "status", "logout", "run"):
        command = commands.add_parser(
            name, help=f"run Codex {name} with the selected local profile"
        )
        command.add_argument("identifier")
        if name == "login":
            command.add_argument("--device-auth", action="store_true")
        elif name == "run":
            command.add_argument(
                "--cwd",
                type=Path,
                help="working directory for the interactive Codex process",
            )
    return parser


def _json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=True, indent=2), flush=True)


def _guide(language: str) -> None:
    text = (
        files("codex_pool_profiles.guides")
        .joinpath(f"{language}.txt")
        .read_text(encoding="utf-8")
    )
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is not None and not sys.stdout.isatty():
        buffer.write(text.encode("utf-8"))
        buffer.flush()
    else:
        print(text, end="")


def _current_state(data: Path) -> Connection | None:
    state = read_state(data)
    return state if state is not None and healthy(state) else None


def _panel_link(state: Connection) -> str:
    return state.url + "#token=" + state.panel_token


def _open_browser(link: str) -> None:
    launcher = (
        shutil.which("xdg-open")
        if sys.platform.startswith("linux") and getattr(sys, "frozen", False)
        else None
    )
    try:
        if launcher:
            env = os.environ.copy()
            restore_external_library_path(env)
            process = subprocess.Popen(
                [launcher, link],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            opened = process.wait() == 0
        else:
            opened = webbrowser.open(link)
    except (OSError, webbrowser.Error):
        opened = False
    if not opened:
        print(
            "The panel is running. Use codex-pool panel-link to get its private browser link.",
            file=sys.stderr,
            flush=True,
        )


def _show_panel(
    state: Connection, open_browser: bool, *, background: bool = False
) -> None:
    print(state.url, flush=True)
    if open_browser:
        link = _panel_link(state)
        if background:
            Thread(target=_open_browser, args=(link,), daemon=True).start()
        else:
            _open_browser(link)


def _serve(data: Path, codex: CodexCLI, port: int, open_browser: bool) -> int:
    if not 0 <= port <= 65535:
        raise ValueError("port must be from 0 to 65535")
    deadline = time.monotonic() + 3
    while True:
        try:
            with server_lease(data):
                return _serve_with_lease(data, codex, port, open_browser)
        except AlreadyRunning:
            state = _current_state(data)
            if state is not None:
                _show_panel(state, open_browser)
                return 0
            if time.monotonic() >= deadline:
                raise ValueError(
                    "this profile directory is in use, but its local panel is not ready. "
                    "Close the previous instance if it is still running"
                ) from None
            time.sleep(0.1)


def _serve_with_lease(
    data: Path, codex: CodexCLI, port: int, open_browser: bool
) -> int:
    from .web import make_server

    def terminate(signum, frame):
        raise SystemExit(128 + signum)

    token = secrets.token_urlsafe(32)
    panel_token = secrets.token_urlsafe(32)
    profiles = Profiles(data)
    profiles.list()
    with make_server(
        profiles, codex, token, port=port, panel_token=panel_token
    ) as server, ExitStack() as handlers:
        # Let termination unwind the same cleanup that stops pending browser logins.
        if os.name == "posix" and current_thread() is main_thread():
            for signum in (signal.SIGTERM, signal.SIGHUP):
                if signal.getsignal(signum) == signal.SIG_DFL:
                    handlers.callback(signal.signal, signum, signal.SIG_DFL)
                    signal.signal(signum, terminate)
        state = Connection(
            f"http://127.0.0.1:{server.server_port}/", token, panel_token
        )
        try:
            write_state(data, state)
            _show_panel(state, open_browser, background=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            try:
                codex.close()
            finally:
                state_path(data).unlink(missing_ok=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    args = _parser().parse_args(argv or ["serve", "--open"])
    try:
        if args.command == "guide":
            _guide(args.language)
            return 0
        data = (args.data_dir or default_data_dir()).expanduser().absolute()
        if args.command in {"connection", "panel-link"}:
            state = _current_state(data)
            if not state:
                raise ValueError("start the local panel first")
            if args.command == "connection":
                _json(
                    {
                        "base_url": state.url + "v1",
                        "api_key": state.api_key,
                        "profile_header": "X-Codex-Pool-Profile",
                    }
                )
            else:
                print(_panel_link(state), flush=True)
            return 0
        if args.command == "serve":
            return _serve(data, CodexCLI(args.codex_path), args.port, args.open)
        profiles = Profiles(data)
        if args.command == "add":
            _json(asdict(profiles.put(args.identifier, args.label, args.api_key_env)))
        elif args.command == "list":
            _json([asdict(item) for item in profiles.list()])
        else:
            home = profiles.codex_home(args.identifier)
            codex = CodexCLI(args.codex_path)
            if args.command == "login":
                return codex.login(home, device=args.device_auth)
            if args.command == "logout":
                return codex.logout(home)
            if args.command == "run":
                return codex.run(home, args.cwd)
            _json({"profile": args.identifier, "status": codex.status(home)})
        return 0
    except (ValueError, OSError, sqlite3.Error) as exc:
        message = str(exc).encode("ascii", errors="backslashreplace").decode("ascii")
        print(f"codex-pool: {message}", file=sys.stderr)
        return 1
