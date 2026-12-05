"""Open the local panel from a windowed macOS or Windows application."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import time
import webbrowser
from pathlib import Path
from tempfile import TemporaryDirectory

from . import cli
from .codex_cli import CodexCLI
from .profiles import default_data_dir
from .runtime import Connection

_TITLE = "Codex Pool Profiles"
_SERVER_ARGUMENT = "--desktop-server"
_STARTUP_TIMEOUT = 20
_APPLICATION_ERRORS = (OSError, ValueError, sqlite3.Error)


def _run_server(data: Path, startup_error: Path) -> int:
    try:
        return cli._serve(data, CodexCLI(os.environ.get("CODEX_POOL_CLI")), 0, False)
    except _APPLICATION_ERRORS as error:
        # The launcher has its own temporary directory and may already have exited.
        try:
            startup_error.write_text(str(error), encoding="utf-8", errors="replace")
        except FileNotFoundError:
            pass
        return 1


def _start_server(data: Path, startup_error: Path) -> Connection:
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command.extend(("-m", "codex_pool_profiles.desktop"))
    # A one-file PyInstaller worker must have its own extraction directory.
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    process = subprocess.Popen(
        [*command, _SERVER_ARGUMENT, str(data), str(startup_error)],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=os.name == "posix",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    deadline = time.monotonic() + _STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        state = cli._current_state(data)
        if state is not None:
            return state
        if process.poll() is not None:
            if startup_error.is_file():
                raise ValueError(startup_error.read_text(encoding="utf-8"))
            raise ValueError("The local server exited before the panel was ready.")
        time.sleep(0.1)
    raise ValueError(
        "The local server is taking too long to start. Open the app again in a few seconds."
    )


def _open_browser(link: str) -> bool:
    try:
        if browser := os.environ.get("BROWSER"):
            for choice in browser.split(os.pathsep):
                try:
                    controller = webbrowser.get(choice)
                except webbrowser.Error:
                    continue
                if controller.open(link):
                    return True
            return False
        if sys.platform == "darwin":
            return subprocess.run(
                ["/usr/bin/open", link],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=10,
            ).returncode == 0
        return webbrowser.open(link)
    except (OSError, ValueError, webbrowser.Error, subprocess.TimeoutExpired):
        return False


def _show_error(message: str) -> None:
    if sys.stderr is not None:
        print(f"{_TITLE}: {message}", file=sys.stderr, flush=True)
    if sys.platform == "win32":
        import ctypes

        # MB_ICONERROR | MB_SETFOREGROUND
        ctypes.windll.user32.MessageBoxW(None, message, _TITLE, 0x10010)
    elif sys.platform == "darwin":
        script = """on run argv
            display alert "Codex Pool Profiles" message (item 1 of argv) as critical
        end run"""
        subprocess.run(
            ["/usr/bin/osascript", "-e", script, "--", message],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 3 and argv[0] == _SERVER_ARGUMENT:
        return _run_server(Path(argv[1]), Path(argv[2]))
    if argv:
        if sys.platform == "darwin":
            return cli.main(argv)
        _show_error("Use the separate codex-pool executable for terminal commands.")
        return 2

    try:
        data = default_data_dir().absolute()
        state = cli._current_state(data)
        if state is None:
            with TemporaryDirectory(prefix="codex-pool-start-") as temporary:
                state = _start_server(data, Path(temporary) / "error.txt")
    except _APPLICATION_ERRORS as error:
        _show_error(f"Could not start the local panel.\n\n{error}")
        return 1

    if not _open_browser(cli._panel_link(state)):
        _show_error(
            "The local panel is running. Check your default web browser, then reopen the app."
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
