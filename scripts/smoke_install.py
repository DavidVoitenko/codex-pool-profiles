import argparse
import json
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

URL_PATTERN = re.compile(r"http://127\.0\.0\.1:[1-9][0-9]{0,4}/")
TEST_LABEL = "Portable check Ж"
TEST_KEY = "packaging-smoke-test-provider-key"


@contextmanager
def temporary_workspace(prefix: str):
    directory = tempfile.TemporaryDirectory(prefix=prefix)
    try:
        yield Path(directory.name)
    finally:
        deadline = time.monotonic() + 10
        while True:
            try:
                directory.cleanup()
                break
            except PermissionError:
                # The Windows one-file bootloader can outlive the stopped HTTP server.
                if os.name != "nt" or time.monotonic() >= deadline:
                    raise
                time.sleep(0.1)


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def check(command: list[str], workspace: Path, default_launch: bool, desktop_launch: bool) -> None:
    if Path(command[0]).name.lower() in {"start.sh", "start.command", "start.cmd"}:
        (workspace / "codex_pool_profiles.py").write_text(
            'raise SystemExit("The working directory shadowed the application")\n', encoding="utf-8"
        )
    system_variables = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR")
    env = {name: os.environ[name] for name in system_variables if name in os.environ}
    env.update(PYTHONUTF8="1", PYTHONIOENCODING="utf-8", POOL_SMOKE_KEY=TEST_KEY,
               CODEX_POOL_CLI=str(workspace / "unused test executable"))
    cli = [sys.executable, "-I", "-m", "codex_pool_profiles"] if desktop_launch and os.name == "nt" else command
    data = [*cli, "--data-dir", str(workspace / "profile data Ж")]
    serve = [*command, "--data-dir", str(workspace / "profile data Ж"), "--port", "0", "serve"]
    browser_log = workspace / "browser-url.txt"
    if default_launch or desktop_launch:
        # A no-argument launch uses the platform's default data directory.
        home = workspace / "test home"
        home.mkdir()
        env.update(HOME=str(home), USERPROFILE=str(home), LOCALAPPDATA=str(home / "AppData" / "Local"),
                   XDG_DATA_HOME=str(home / "data"), POOL_SMOKE_BROWSER_LOG=str(browser_log))
        helper = workspace / "browser helper.py"
        helper.write_text(
            'import os, sys\nfrom pathlib import Path\n'
            'log = Path(os.environ["POOL_SMOKE_BROWSER_LOG"])\n'
            'temporary = log.with_suffix(".tmp")\n'
            'temporary.write_text(sys.argv[1], encoding="utf-8")\n'
            'temporary.replace(log)\n',
            encoding="utf-8",
        )
        env["BROWSER"] = shlex.join([sys.executable, "-I", str(helper), "%s"])
        if sys.platform.startswith("linux"):
            # Frozen Linux uses xdg-open directly. Put the fixture first on PATH.
            launcher = workspace / "xdg-open"
            launcher.write_text('#!/bin/sh\nprintf "%s" "$1" > "$POOL_SMOKE_BROWSER_LOG"\n', encoding="utf-8")
            launcher.chmod(0o700)
            env["PATH"] = str(workspace) + os.pathsep + env.get("PATH", os.defpath)
        data, serve = cli, command
        bundle = Path(command[0]).parents[2] if len(Path(command[0]).parents) >= 3 else None
        if desktop_launch and sys.platform == "darwin" and bundle and bundle.suffix == ".app":
            # Launch through the same Launch Services path that Finder uses.
            serve = ["/usr/bin/open", "-W", "-j", str(bundle)]
            for name in ("HOME", "BROWSER", "POOL_SMOKE_BROWSER_LOG", "CODEX_POOL_CLI"):
                serve.extend(["--env", f"{name}={env[name]}"])
    options = dict(cwd=workspace, env=env, encoding="utf-8", errors="replace",
                   stdin=subprocess.DEVNULL, stderr=subprocess.PIPE)
    guide = subprocess.run([*cli, "guide", "ru"], check=True, stdout=subprocess.PIPE,
                           timeout=40, **options).stdout
    require(re.search(r"[А-Яа-я]", guide) is not None, "The packaged Russian guide is missing or unreadable")
    added = subprocess.run([*data, "add", "portable-check", "--label", TEST_LABEL,
                            "--api-key-env", "POOL_SMOKE_KEY"], check=True,
                           stdout=subprocess.PIPE, timeout=40, **options).stdout
    profiles = subprocess.run([*data, "list"], check=True, stdout=subprocess.PIPE,
                              timeout=40, **options).stdout
    require(TEST_LABEL in json.dumps(json.loads(profiles), ensure_ascii=False), "The profile did not persist")

    options["stderr"] = subprocess.STDOUT
    server = None
    reader = None
    lines: queue.SimpleQueue[str] = queue.SimpleQueue()
    output: list[str] = []

    def read_output() -> None:
        with server.stdout:
            for line in server.stdout:
                output.append(line)
                lines.put(line.strip())
        lines.put("")

    def browser_link() -> str:
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            if browser_log.is_file():
                link = browser_log.read_text(encoding="utf-8")
                if link:
                    return link
            time.sleep(0.05)
        raise RuntimeError("The launch did not open the browser")

    try:
        if desktop_launch:
            subprocess.run(serve, check=True, stdout=subprocess.PIPE, timeout=40, **options)
            url = browser_link().partition("#")[0]
        else:
            server = subprocess.Popen(serve, stdout=subprocess.PIPE,
                                      start_new_session=os.name != "nt", **options)
            reader = threading.Thread(target=read_output, daemon=True)
            reader.start()
            try:
                url = lines.get(timeout=40)
            except queue.Empty:
                raise RuntimeError("The local server did not announce its URL") from None
        require(URL_PATTERN.fullmatch(url) is not None, "Unexpected local server startup output")
        opener = build_opener(ProxyHandler({}))
        with opener.open(url + "health", timeout=8) as response:
            require(json.load(response) == {"ok": True, "service": "codex-pool-profiles"},
                    "Unexpected local service health response")
        with opener.open(url, timeout=8) as response:
            require(response.headers.get_content_type() == "text/html", "Local panel did not return HTML")
            html = response.read().decode("utf-8")
        require("Codex Pool Profiles" in html, "The packaged local panel is missing")
        assets = [("href", "panel.css", "text/css"), ("src", "labels.js", "javascript"),
                  ("src", "panel.js", "javascript")]
        asset_bodies = []
        for attribute, name, content_type in assets:
            require(f'{attribute}="/{name}"' in html, f"The local panel does not load {name}")
            with opener.open(url + name, timeout=8) as response:
                require(content_type in response.headers.get_content_type(), f"Incorrect type for {name}")
                body = response.read().decode("utf-8")
                require(bool(body.strip()), f"The local panel asset {name} is empty")
                asset_bodies.append(body)
        images = [("favicon.png", "image/png", b"\x89PNG\r\n\x1a\n"),
                  ("hero.jpg", "image/jpeg", b"\xff\xd8\xff")]
        for name, content_type, signature in images:
            require(any(f"/{name}" in text for text in [html, *asset_bodies]),
                    f"The local panel does not load {name}")
            with opener.open(url + name, timeout=8) as response:
                require(response.headers.get_content_type() == content_type, f"Incorrect type for {name}")
                require(response.read(len(signature)) == signature, f"The local panel asset {name} is unreadable")
        link = subprocess.run([*data, "panel-link"], check=True, stdout=subprocess.PIPE,
                              timeout=40, **options).stdout.strip()
        if default_launch or desktop_launch:
            require(browser_link() == link,
                    "The default launch sent the browser the wrong panel URL")
            browser_log.unlink()
            reopened = subprocess.run(serve, check=True, stdout=subprocess.PIPE, timeout=40, **options)
            require(browser_link() == link, "Reopening created a new local panel or used an old link")
            output.append(reopened.stdout)
        require(link.startswith(url + "#token="), "The panel link is not bound to the local server")
        panel_token = link.removeprefix(url + "#token=")
        require(re.fullmatch(r"[A-Za-z0-9_-]{24,128}", panel_token) is not None,
                "The local panel has no access token")
        profiles_request = Request(url + "api/profiles", headers={"X-Panel-Token": panel_token})
        with opener.open(profiles_request, timeout=8) as response:
            panel = json.load(response)
        require(any(profile["label"] == TEST_LABEL for profile in panel["profiles"]),
                "The local panel cannot read the persisted profile")
        csrf_token = panel["csrf_token"]
        require(isinstance(csrf_token, str) and len(csrf_token) >= 24, "The local panel has no CSRF token")
        connection = subprocess.run([*data, "connection"], check=True, stdout=subprocess.PIPE,
                                     timeout=40, **options)
        gateway_token = json.loads(connection.stdout)["api_key"]
        require(isinstance(gateway_token, str) and len(gateway_token) >= 24, "The local gateway has no bearer token")
        shutdown = Request(url + "api/shutdown", data=b"{}", headers={
            "Content-Type": "application/json", "Origin": url.rstrip("/"), "X-CSRF-Token": csrf_token,
            "X-Panel-Token": panel_token,
        })
        with opener.open(shutdown, timeout=8) as response:
            require(response.status == 200, "The local panel's Stop action failed")
        if server is not None:
            require(server.wait(timeout=12) == 0, "Local server stopped with an error")
            reader.join(timeout=3)
            require(not reader.is_alive(), "The local server still has an open output stream")
        else:
            stopped = False
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                result = subprocess.run([*data, "panel-link"], stdout=subprocess.PIPE, timeout=10, **options)
                if result.returncode:
                    stopped = True
                    break
                time.sleep(0.05)
            require(stopped, "The desktop server still has an active connection")
        static_and_public = [html, *asset_bodies, *output, added, profiles]
        require(all(token not in value for token in [csrf_token, panel_token, gateway_token, TEST_KEY]
                    for value in static_and_public), "A token or key appeared in static files or public output")
        require(all(token not in json.dumps(panel) for token in [panel_token, gateway_token, TEST_KEY]),
                "The local profiles endpoint exposed a credential")
    finally:
        if server is not None and server.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(server.pid)], check=False,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                os.killpg(server.pid, signal.SIGKILL)
            server.wait(timeout=12)
        if reader is not None:
            reader.join(timeout=3)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Check an installed Codex Pool Profiles entry point.")
    launch = parser.add_mutually_exclusive_group()
    launch.add_argument("--default-launch", action="store_true", help="check the default launch with a fake browser")
    launch.add_argument("--desktop-launch", action="store_true", help="check a desktop launcher with a fake browser")
    parser.add_argument("command", nargs=argparse.REMAINDER)
    args = parser.parse_args()
    if not args.command:
        parser.error("specify an application executable")
    executable = shutil.which(args.command[0])
    if not executable:
        raise SystemExit("The application executable was not found.")
    with temporary_workspace("codex pool smoke Ж ") as workspace:
        command = [str(Path(executable).absolute()), *args.command[1:]]
        check(command, workspace, args.default_launch, args.desktop_launch)
    print("Guide, profile persistence, local panel assets, startup, and shutdown passed.")
