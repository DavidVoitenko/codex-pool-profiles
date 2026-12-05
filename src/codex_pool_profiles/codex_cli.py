"""Run the official Codex CLI against one local profile at a time."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path
from threading import Lock, Thread

from .profiles import Profiles
from .terminal import ProjectTerminal

_KEYRING_CONFIG = 'cli_auth_credentials_store="keyring"'
_COMMAND_TIMEOUT = 10
_BROWSER_LOGIN_TIMEOUT = 600
_LOGIN_STOP_TIMEOUT = 2
_BUSY = 75
_MISSING_EXECUTABLE = 127
_MACOS_HOMEBREW_CODEX = ("/opt/homebrew/bin/codex", "/usr/local/bin/codex")

_EXCLUDED_PROFILE_VARS = frozenset(
    {
        "CHATGPT_ACCESS_TOKEN",
        "CODEX_ACCESS_TOKEN",
        "CODEX_API_KEY",
        "CODEX_AUTH_TOKEN",
        "CODEX_EXEC_SERVER_NOISE_AUTH_TOKEN",
        "CODEX_HOME",
        "CODEX_PERSONAL_ACCESS_TOKEN",
        # Keep the CLI state databases under the selected CODEX_HOME.
        "CODEX_SQLITE_HOME",
        "OPENAI_ACCESS_TOKEN",
        "OPENAI_API_KEY",
        "OPENAI_FEDERATION_RULE_ID",
        "OPENAI_IDENTITY_TOKEN_FILE",
        "OPENAI_WORKLOAD_IDENTITY_CONTEXT",
    }
)


def _find_executable(path: str | None) -> str | None:
    if path is not None:
        return shutil.which(os.path.expanduser(path))
    if sys.platform == "darwin":
        candidates = _MACOS_HOMEBREW_CODEX
        if platform.machine().lower() not in {"arm64", "aarch64"}:
            candidates = candidates[::-1]
        for candidate in candidates:
            found = shutil.which(candidate)
            if found:
                return found
    found = shutil.which("codex")
    if found is not None:
        return found
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA")
        if local_appdata and Path(local_appdata).is_absolute():
            installed = Path(local_appdata) / "Programs" / "OpenAI" / "Codex" / "bin"
            return shutil.which(str(installed / "codex.exe"))
    if sys.platform in {"darwin", "linux"}:
        return shutil.which(str(Path.home() / ".local" / "bin" / "codex"))
    return None


def _cli_command(path: str | None) -> tuple[str, ...]:
    found = _find_executable(path)
    if not found:
        return ()

    executable = Path(os.path.abspath(found))
    if sys.platform != "win32" or executable.suffix.lower() == ".exe":
        return (str(executable),)

    # Resolve npm's native binary. Running the .cmd shim would put cmd.exe
    # between this process and Codex even with shell=False.
    if executable.suffix.lower() != ".cmd":
        return ()
    node_modules = (
        executable.parent.parent
        if executable.parent.name.lower() == ".bin"
        else executable.parent / "node_modules"
    )
    scope = node_modules / "@openai"
    codex_package = scope / "codex"
    arch = platform.machine().lower()
    x64 = ("codex-win32-x64", "x86_64-pc-windows-msvc")
    if arch in {"amd64", "x86_64"}:
        targets = (x64,)
    elif arch in {"arm64", "aarch64"}:
        # npm run under x64 Node on Windows ARM64 installs the x64 package.
        targets = (("codex-win32-arm64", "aarch64-pc-windows-msvc"), x64)
    else:
        return ()
    for package, target in targets:
        for package_root in (
            codex_package / "node_modules" / "@openai" / package,
            scope / package,
            codex_package,
        ):
            vendor = package_root / "vendor" / target
            for subdir in ("bin", "codex", ""):
                binary = vendor / subdir / "codex.exe"
                if binary.is_file():
                    return (str(binary),)
    return ()


def _profile_environment(home: Path, executable: str) -> dict[str, str]:
    env = {
        key: value
        for key, value in os.environ.items()
        if key.upper() not in _EXCLUDED_PROFILE_VARS
        and not value.lstrip().startswith("sk-")
    }
    env["CODEX_HOME"] = str(home)
    if sys.platform == "darwin" and executable in _MACOS_HOMEBREW_CODEX:
        # The npm launcher uses /usr/bin/env node. Finder's PATH may omit Homebrew.
        bin_dir = str(Path(executable).parent)
        path = env.get("PATH", os.defpath)
        if bin_dir not in path.split(os.pathsep):
            env["PATH"] = os.pathsep.join((bin_dir, path)) if path else bin_dir
    restore_external_library_path(env)
    return env


def restore_external_library_path(env: dict[str, str]) -> None:
    if sys.platform.startswith("linux") and getattr(sys, "frozen", False):
        previous = env.pop("LD_LIBRARY_PATH_ORIG", None)
        if previous is None:
            env.pop("LD_LIBRARY_PATH", None)
        else:
            env["LD_LIBRARY_PATH"] = previous


def _wait_for_browser_login(process: subprocess.Popen[bytes]) -> None:
    try:
        process.wait(timeout=_BROWSER_LOGIN_TIMEOUT)
    except subprocess.TimeoutExpired:
        with CodexCLI._login_lock:
            _stop_login_process(process)


def _stop_login_process(process: subprocess.Popen[bytes]) -> None:
    if process.poll() is not None:
        return
    # The npm launcher on older Node versions forwards SIGTERM to native Codex.
    # Give it time to do so before terminating the launcher itself.
    process.terminate()
    try:
        process.wait(timeout=_LOGIN_STOP_TIMEOUT)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()


class CodexCLI:
    # The official browser login uses a local callback listener. Share the slot
    # across profiles and across bridge instances in the same server process.
    _login_lock = Lock()
    _active_login: tuple[Path, subprocess.Popen[bytes]] | None = None

    def __init__(self, path: str | None = None) -> None:
        self._terminal = ProjectTerminal()
        self._path = path
        self._command = _cli_command(path)
        self._browser_login: subprocess.Popen[bytes] | None = None
        self._browser_login_closed = False

    @property
    def executable_override(self) -> str | None:
        if self._path is None:
            return None
        if self._command:
            return self._command[0]
        path = os.path.expanduser(self._path)
        return os.path.abspath(path) if os.path.dirname(path) else path

    def _ensure_command(self) -> bool:
        if not self._command:
            found = _cli_command(self._path)
            if found:
                self._command = found
        return bool(self._command)

    @classmethod
    def _active_home(cls) -> Path | None:
        """Return the active home with _login_lock held."""
        if cls._active_login is None:
            return None
        home, process = cls._active_login
        if process.poll() is None:
            return home
        cls._active_login = None
        return None

    def _args(self, *args: str) -> list[str]:
        return [*self._command, "-c", _KEYRING_CONFIG, *args]

    def _spawn_login(
        self, home: Path, *, device: bool, background: bool
    ) -> subprocess.Popen[bytes] | int:
        if not self._ensure_command():
            return _MISSING_EXECUTABLE
        home = home.resolve()
        args = self._args("login")
        if device:
            args.append("--device-auth")
        stdio = subprocess.DEVNULL if background else None
        with CodexCLI._login_lock:
            if background and self._browser_login_closed:
                return 1
            if CodexCLI._active_home() is not None:
                return _BUSY
            try:
                process = subprocess.Popen(
                    args,
                    env=_profile_environment(home, self._command[0]),
                    cwd=home,
                    stdin=stdio,
                    stdout=stdio,
                    stderr=stdio,
                )
            except FileNotFoundError:
                return _MISSING_EXECUTABLE
            except OSError:
                return 1
            CodexCLI._active_login = (home, process)
            if background:
                self._browser_login = process
        return process

    def login(self, home: Path, *, device: bool = False) -> int:
        """Run the official browser or device login in the user's terminal."""
        process = self._spawn_login(home, device=device, background=False)
        if isinstance(process, int):
            return process
        return process.wait()

    def start_login(self, home: Path) -> str:
        """Start the official browser login without exposing CLI diagnostics."""
        process = self._spawn_login(home, device=False, background=True)
        if isinstance(process, int):
            return {_BUSY: "busy", _MISSING_EXECUTABLE: "missing_cli"}.get(
                process, "unavailable"
            )
        Thread(target=_wait_for_browser_login, args=(process,), daemon=True).start()
        return "started"

    def close(self) -> None:
        """Stop pending dialogs and browser login initiated by this bridge instance."""
        self._terminal.close()
        with CodexCLI._login_lock:
            self._browser_login_closed = True
            if self._browser_login is not None:
                _stop_login_process(self._browser_login)
                self._browser_login = None

    def status(self, home: Path) -> str:
        if not self._ensure_command():
            return "missing_cli"
        home = home.resolve()
        with CodexCLI._login_lock:
            if CodexCLI._active_home() == home:
                return "pending"
        try:
            result = subprocess.run(
                self._args("login", "status"),
                env=_profile_environment(home, self._command[0]),
                cwd=home,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=_COMMAND_TIMEOUT,
                check=False,
            )
        except FileNotFoundError:
            return "missing_cli"
        except (OSError, subprocess.TimeoutExpired):
            return "unavailable"

        if result.returncode == 0:
            return "signed_in"
        if result.returncode == 1 and any(
            line.strip().lower() == b"not logged in"
            for line in result.stdout.splitlines()
        ):
            return "signed_out"
        return "unavailable"

    def logout(self, home: Path) -> int:
        if not self._ensure_command():
            return _MISSING_EXECUTABLE
        home = home.resolve()
        with CodexCLI._login_lock:
            if CodexCLI._active_home() == home:
                return _BUSY
            try:
                return subprocess.run(
                    self._args("logout"),
                    env=_profile_environment(home, self._command[0]),
                    cwd=home,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=_COMMAND_TIMEOUT,
                    check=False,
                ).returncode
            except FileNotFoundError:
                return _MISSING_EXECUTABLE
            except (OSError, subprocess.TimeoutExpired):
                return 1

    def open_terminal(self, profiles: Profiles, identifier: str) -> str:
        """Ask the user for a local project before opening the profile."""
        if not self._ensure_command():
            return "missing_cli"
        home = profiles.codex_home(identifier)
        return self._terminal.open(
            profiles.data_dir, identifier, self._args(),
            _profile_environment(home.resolve(), self._command[0]),
        )

    def run(self, home: Path, directory: Path | None = None) -> int:
        """Open interactive Codex from a directory chosen in the terminal."""
        if not self._ensure_command():
            return _MISSING_EXECUTABLE
        try:
            return subprocess.run(
                self._args(),
                env=_profile_environment(home.resolve(), self._command[0]),
                cwd=directory,
                check=False,
            ).returncode
        except FileNotFoundError:
            return _MISSING_EXECUTABLE
        except OSError:
            return 1
