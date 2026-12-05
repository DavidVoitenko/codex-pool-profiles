"""Choose a local project and open the selected Codex profile in a terminal."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Thread


_MAC_PICKER = """activate
try
    return POSIX path of (choose folder)
on error number -128
    return ""
end try"""

_WINDOWS_PICKER = """$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms
[Windows.Forms.Application]::EnableVisualStyles()
$owner = New-Object Windows.Forms.Form
$owner.TopMost = $true
$owner.ShowInTaskbar = $false
$owner.Opacity = 0
$dialog = New-Object Windows.Forms.FolderBrowserDialog
$dialog.Description = 'Codex'
try {
    $owner.Show()
    if ($dialog.ShowDialog($owner) -eq [Windows.Forms.DialogResult]::OK) {
        $bytes = [Text.Encoding]::UTF8.GetBytes($dialog.SelectedPath)
        [Console]::OpenStandardOutput().Write($bytes, 0, $bytes.Length)
    }
} finally {
    $dialog.Dispose()
    $owner.Dispose()
}"""

# The command file is constant. Bash reads NUL-separated arguments as data.
_MAC_LAUNCHER = """#!/bin/bash
file="${0%/*}/arguments"
args=()
while IFS= read -r -d '' item; do
    args+=("$item")
done < "$file"
/bin/rm -- "$file" || exit 1
exec "${args[@]}"
"""

_LINUX_TERMINALS = (
    ("gnome-terminal", "--"),
    ("konsole", "-e"),
    ("xfce4-terminal", "--execute"),
    ("kitty", "--"),
    ("alacritty", "-e"),
    ("foot", "--"),
    ("xterm", "-e"),
)


def _picker() -> list[str]:
    if sys.platform == "darwin":
        return ["/usr/bin/osascript", "-e", _MAC_PICKER]
    if sys.platform == "win32":
        root = Path(os.environ.get("SystemRoot", ""))
        if root.is_absolute():
            exe = root / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
            return [str(exe), "-NoProfile", "-STA", "-Command", _WINDOWS_PICKER]
    if sys.platform.startswith("linux") and (
        os.getenv("DISPLAY") or os.getenv("WAYLAND_DISPLAY")
    ):
        if exe := shutil.which("zenity"):
            return [exe, "--file-selection", "--directory", "--title=Codex"]
        if exe := shutil.which("kdialog"):
            return [exe, "--getexistingdirectory", str(Path.home()), "--title", "Codex"]
    raise OSError("No desktop folder chooser")


def _manager_run(data: Path, profile: str, executable: str, project: Path) -> list[str]:
    # Run the same manager regardless of the user's terminal PATH or cwd.
    args = [sys.executable]
    if not getattr(sys, "frozen", False):
        args.extend((
            "-I", "-c",
            "import sys; sys.path.insert(0, sys.argv.pop(1)); "
            "from codex_pool_profiles.cli import main; raise SystemExit(main())",
            str(Path(__file__).resolve().parents[1]),
        ))
    return [
        *args, "--data-dir", str(data), "--codex-path", executable,
        "run", profile, "--cwd", str(project),
    ]


def _open_mac(command: list[str]) -> None:
    # Only the manager's argument vector goes to disk, never the environment.
    # Terminal handles .command files without an Automation permission prompt.
    with TemporaryDirectory(prefix="codex-", dir="/tmp") as tmp:
        arguments = Path(tmp) / "arguments"
        arguments.write_bytes(b"".join(os.fsencode(arg) + b"\0" for arg in command))
        launcher = Path(tmp) / "Codex.command"
        launcher.write_text(_MAC_LAUNCHER, encoding="ascii")
        launcher.chmod(0o700)
        subprocess.run(
            ["/usr/bin/open", "-b", "com.apple.Terminal", str(launcher)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=10, check=True,
        )
        deadline = time.monotonic() + 15
        while arguments.exists():
            if time.monotonic() >= deadline:
                raise OSError("Terminal did not read the command")
            time.sleep(0.1)


def _open_linux(command: list[str], env: dict[str, str]) -> None:
    for name, separator in _LINUX_TERMINALS:
        if exe := shutil.which(name):
            if getattr(sys, "frozen", False):
                env = {**env, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
            process = subprocess.Popen(
                [exe, separator, *command], env=env, start_new_session=True,
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                if process.wait(timeout=0.5) != 0:
                    raise OSError("Terminal launch failed")
            except subprocess.TimeoutExpired:
                Thread(target=process.wait, daemon=True).start()
            return
    raise OSError("No supported terminal")


class ProjectTerminal:
    def __init__(self) -> None:
        self._lock = Lock()
        self._closed = False
        self._picker: subprocess.Popen[bytes] | None = None

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._picker is not None and self._picker.poll() is None:
                self._picker.kill()

    def _choose(self, env: dict[str, str]) -> Path | None:
        with self._lock:
            if self._closed or self._picker is not None:
                return None
            self._picker = process = subprocess.Popen(
                _picker(), env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        try:
            try:
                output, _ = process.communicate(timeout=600)
            except subprocess.TimeoutExpired:
                process.kill()
                process.communicate()
                raise
        finally:
            with self._lock:
                self._picker = None
        if self._closed or (sys.platform.startswith("linux") and process.returncode == 1):
            return None
        if process.returncode != 0:
            raise OSError("Folder chooser failed")
        result = (
            output.decode("utf-8") if sys.platform == "win32"
            else os.fsdecode(output.removesuffix(b"\n"))
        )
        if not result:
            return None
        project = Path(result)
        if not project.is_absolute() or not project.is_dir():
            raise OSError("Invalid project folder")
        return project

    def open(
        self, data: Path, profile: str, args: list[str], env: dict[str, str]
    ) -> str:
        try:
            project = self._choose(env)
            if project is None or self._closed:
                return "cancelled"
            if sys.platform == "win32":
                # The CLI bridge resolves npm shims to a native .exe.
                subprocess.Popen(
                    args, cwd=project, env=env,
                    creationflags=subprocess.CREATE_NEW_CONSOLE,
                )
            else:
                command = _manager_run(data, profile, args[0], project)
                if sys.platform == "darwin":
                    _open_mac(command)
                else:
                    _open_linux(command, env)
            return "opened"
        except (OSError, ValueError, subprocess.SubprocessError):
            return "terminal_unavailable"
