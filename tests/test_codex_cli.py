import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, call, patch

from codex_pool_profiles import codex_cli
from codex_pool_profiles.codex_cli import CodexCLI


class CLIPathTests(unittest.TestCase):
    def test_macos_checks_homebrew_in_architecture_order_before_path(self):
        silicon = "/opt/homebrew/bin/codex"
        intel = "/usr/local/bin/codex"
        path_fallback = "/project/tools/codex"
        cases = (
            ("arm64", {silicon: silicon, intel: intel}, silicon, [call(silicon)]),
            ("x86_64", {silicon: silicon, intel: intel}, intel, [call(intel)]),
            ("arm64", {intel: intel}, intel, [call(silicon), call(intel)]),
            ("x86_64", {silicon: silicon}, silicon, [call(intel), call(silicon)]),
            ("arm64", {}, path_fallback, [call(silicon), call(intel), call("codex")]),
        )
        for arch, installations, expected, calls in cases:
            with (
                self.subTest(arch=arch, installations=installations),
                patch.object(codex_cli.sys, "platform", "darwin"),
                patch.object(codex_cli.platform, "machine", return_value=arch),
                patch.object(codex_cli.shutil, "which", side_effect={
                    **installations, "codex": path_fallback
                }.get) as which,
            ):
                self.assertEqual(codex_cli._find_executable(None), expected)
                self.assertEqual(which.call_args_list, calls)

    def test_explicit_macos_path_never_falls_back(self):
        explicit = "my-codex"
        for found in ("/other/bin/codex", None):
            with (
                self.subTest(found=found),
                patch.object(codex_cli.sys, "platform", "darwin"),
                patch.object(codex_cli.shutil, "which", return_value=found) as which,
            ):
                self.assertEqual(codex_cli._find_executable(explicit), found)
                which.assert_called_once_with(explicit)

    def test_linux_default_keeps_path_lookup(self):
        with (
            patch.object(codex_cli.sys, "platform", "linux"),
            patch.object(codex_cli.shutil, "which", return_value="/bin/codex") as which,
        ):
            self.assertEqual(codex_cli._find_executable(None), "/bin/codex")
            which.assert_called_once_with("codex")

    def test_unix_standalone_install_is_found_without_a_path_entry(self):
        root = Path(__file__).absolute().parent
        installed = root / ".local" / "bin" / "codex"
        for system, missed in (
            ("linux", [call("codex")]),
            ("darwin", [call(path) for path in codex_cli._MACOS_HOMEBREW_CODEX] + [call("codex")]),
        ):
            with (
                self.subTest(system=system),
                patch.object(codex_cli.sys, "platform", system),
                patch.object(codex_cli.platform, "machine", return_value="arm64"),
                patch.object(Path, "home", return_value=root),
                patch.object(codex_cli.shutil, "which", side_effect=[None] * len(missed) + [str(installed)]) as which,
            ):
                self.assertEqual(codex_cli._find_executable(None), str(installed))
                self.assertEqual(which.call_args_list, [*missed, call(str(installed))])

    def test_windows_finds_official_standalone_install_when_path_is_stale(self):
        root = Path(__file__).absolute().parent
        installed = root / "Programs" / "OpenAI" / "Codex" / "bin" / "codex.exe"
        with (
            patch.object(codex_cli.sys, "platform", "win32"),
            patch.dict(os.environ, {"LOCALAPPDATA": str(root)}, clear=True),
            patch.object(codex_cli.shutil, "which", side_effect=[None, str(installed)]) as which,
        ):
            self.assertEqual(codex_cli._cli_command(None), (str(installed),))
            self.assertEqual(which.call_args_list, [call("codex"), call(str(installed))])

    def test_homebrew_launcher_gets_homebrew_bin_with_finder_path(self):
        homebrew = "/opt/homebrew/bin/codex"
        bin_dir = str(Path(homebrew).parent)
        finder_path = os.pathsep.join(("/usr/bin", "/bin", "/usr/sbin", "/sbin"))
        with (
            patch.object(codex_cli.sys, "platform", "darwin"),
            patch.dict(os.environ, {"PATH": finder_path}, clear=True),
        ):
            env = codex_cli._profile_environment(Path("fixture-home"), homebrew)
            self.assertEqual(env["PATH"], os.pathsep.join((bin_dir, finder_path)))
            self.assertEqual(os.environ["PATH"], finder_path)


class CodexCLITests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.home = self.root / "profile home & name"
        self.home.mkdir()
        self.executable = self.root / "trusted binary" / "codex.exe"
        with patch("codex_pool_profiles.codex_cli.shutil.which", return_value=str(self.executable)):
            self.cli = CodexCLI()
        pending = patch.object(CodexCLI, "_active_login", None)
        pending.start()
        self.addCleanup(pending.stop)
        self.command = [str(self.executable), "-c", 'cli_auth_credentials_store="keyring"']

    def test_interactive_run_isolates_profile_storage_and_credentials(self):
        project = self.root / "project & another name"
        project.mkdir()
        parent_environment = {
            "CODEX_HOME": str(self.root / "other home"),
            "CODEX_SQLITE_HOME": str(self.root / "shared databases"),
            "OPENAI_API_KEY": "synthetic",
            "CODEX_API_KEY": "synthetic",
            "CODEX_ACCESS_TOKEN": "synthetic",
            "OPENAI_IDENTITY_TOKEN_FILE": "synthetic",
            "WORK_PROJECT_SECRET": "sk-proj-synthetic",
            "PERSONAL_PROJECT_SECRET": "  sk-proj-other-synthetic",
            "PATH": "trusted path",
        }
        with patch.dict(os.environ, parent_environment, clear=True):
            with patch("codex_pool_profiles.codex_cli.subprocess.run") as run:
                run.return_value.returncode = 23
                self.assertEqual(self.cli.run(self.home, project), 23)
            self.assertEqual(dict(os.environ), parent_environment)
        run.assert_called_once_with(
            self.command,
            env={"CODEX_HOME": str(self.home), "PATH": "trusted path"},
            cwd=project,
            check=False,
        )

    def test_device_login_inherits_terminal(self):
        with patch("codex_pool_profiles.codex_cli.subprocess.Popen") as popen:
            popen.return_value.wait.return_value = 7
            self.assertEqual(self.cli.login(self.home, device=True), 7)
        self.assertEqual(popen.call_args.args[0], [*self.command, "login", "--device-auth"])
        self.assertEqual(popen.call_args.kwargs["env"]["CODEX_HOME"], str(self.home))
        self.assertEqual(popen.call_args.kwargs["cwd"], self.home)
        for stream in ("stdin", "stdout", "stderr"):
            self.assertIsNone(popen.call_args.kwargs[stream])

    def test_background_login_is_quiet_and_serialized_across_profiles(self):
        other_home = self.root / "second profile"
        other_home.mkdir()
        with patch("codex_pool_profiles.codex_cli.shutil.which", return_value=str(self.executable)):
            second_cli = CodexCLI()
        process = Mock()
        process.poll.return_value = None
        with (
            patch("codex_pool_profiles.codex_cli.subprocess.Popen", return_value=process) as popen,
            patch("codex_pool_profiles.codex_cli.Thread") as thread,
            patch("codex_pool_profiles.codex_cli.subprocess.run") as run,
        ):
            self.assertEqual(self.cli.start_login(self.home), "started")
            self.assertEqual(second_cli.status(self.home), "pending")
            self.assertEqual(second_cli.start_login(other_home), "busy")
            self.assertNotEqual(second_cli.logout(self.home), 0)
            popen.assert_called_once()
            run.assert_not_called()
            self.assertEqual(popen.call_args.args[0], [*self.command, "login"])
            for stream in ("stdin", "stdout", "stderr"):
                self.assertEqual(popen.call_args.kwargs[stream], subprocess.DEVNULL)
            thread.return_value.start.assert_called_once()

            process.poll.return_value = 0
            run.return_value.returncode = 0
            self.assertEqual(second_cli.status(self.home), "signed_in")
            self.assertEqual(second_cli.start_login(other_home), "started")

    def test_browser_launch_failure_reports_missing_or_unavailable(self):
        cases = (
            (FileNotFoundError("fixture"), "missing_cli", 127),
            (PermissionError("private path"), "unavailable", 1),
            (OSError("invalid executable"), "unavailable", 1),
        )
        for error, status, exit_code in cases:
            with (
                self.subTest(error=type(error)),
                patch.object(codex_cli.subprocess, "Popen", side_effect=error),
                patch.object(codex_cli, "Thread") as thread,
            ):
                self.assertEqual(self.cli.start_login(self.home), status)
                self.assertEqual(self.cli.login(self.home), exit_code)
                self.assertIsNone(CodexCLI._active_login)
                thread.assert_not_called()

    def test_login_timeout_lets_npm_forward_termination_before_escalating(self):
        process = Mock()
        process.poll.return_value = None
        timeout = subprocess.TimeoutExpired("codex", 1)
        process.wait.side_effect = [timeout, 0]
        codex_cli._wait_for_browser_login(process)
        self.assertEqual(process.mock_calls, [
            call.wait(timeout=codex_cli._BROWSER_LOGIN_TIMEOUT),
            call.poll(),
            call.terminate(),
            call.wait(timeout=codex_cli._LOGIN_STOP_TIMEOUT),
        ])

        process.reset_mock()
        process.wait.side_effect = [timeout, timeout, 0]
        codex_cli._wait_for_browser_login(process)
        self.assertEqual(process.mock_calls[-2:], [call.kill(), call.wait()])

    def test_close_only_stops_its_own_background_login(self):
        with patch.object(codex_cli.shutil, "which", return_value=str(self.executable)):
            other_cli = CodexCLI()
        process = Mock()
        process.poll.return_value = None
        with (
            patch.object(codex_cli.subprocess, "Popen", return_value=process) as popen,
            patch.object(codex_cli, "Thread"),
        ):
            self.assertEqual(self.cli.start_login(self.home), "started")
            other_cli.close()
            self.assertEqual(self.cli.status(self.home), "pending")
            process.terminate.assert_not_called()

            self.cli.close()
            self.cli.close()
            process.terminate.assert_called_once_with()
            process.wait.assert_called_once_with(timeout=codex_cli._LOGIN_STOP_TIMEOUT)
            self.assertEqual(self.cli.start_login(self.home), "unavailable")
            popen.assert_called_once()

    def test_close_leaves_interactive_login_alone(self):
        process = Mock()
        process.wait.return_value = 0
        with patch.object(codex_cli.subprocess, "Popen", return_value=process):
            self.assertEqual(self.cli.login(self.home), 0)
        self.cli.close()
        process.terminate.assert_not_called()

    def test_status_returns_only_public_states(self):
        cases = (
            (0, b"Logged in using ChatGPT\nAccount email: fixture@example.test\n", "signed_in"),
            (1, b"Not logged in\n", "signed_out"),
            (1, b"Error checking login status: keyring unavailable\n", "unavailable"),
            (3, b"Not logged in\n", "unavailable"),
        )
        with patch("codex_pool_profiles.codex_cli.subprocess.run") as run:
            for returncode, output, status in cases:
                with self.subTest(status=status, returncode=returncode):
                    run.return_value = subprocess.CompletedProcess([], returncode, stdout=output)
                    self.assertEqual(self.cli.status(self.home), status)
            self.assertEqual(run.call_args.args[0], [*self.command, "login", "status"])
            self.assertEqual(run.call_args.kwargs["stdout"], subprocess.PIPE)
            self.assertEqual(run.call_args.kwargs["stderr"], subprocess.STDOUT)
            run.side_effect = subprocess.TimeoutExpired("codex", 10)
            self.assertEqual(self.cli.status(self.home), "unavailable")
            run.side_effect = FileNotFoundError
            self.assertEqual(self.cli.status(self.home), "missing_cli")

    def test_logout_uses_quiet_keyring_command(self):
        with patch("codex_pool_profiles.codex_cli.subprocess.run") as run:
            run.return_value.returncode = 0
            self.assertEqual(self.cli.logout(self.home), 0)
        self.assertEqual(run.call_args.args[0], [*self.command, "logout"])
        self.assertEqual(run.call_args.kwargs["env"]["CODEX_HOME"], str(self.home))
        self.assertEqual(run.call_args.kwargs["cwd"], self.home)
        for stream in ("stdin", "stdout", "stderr"):
            self.assertEqual(run.call_args.kwargs[stream], subprocess.DEVNULL)

    def test_missing_cli_never_runs_a_process(self):
        with (
            patch("codex_pool_profiles.codex_cli.shutil.which", return_value=None),
            patch("codex_pool_profiles.codex_cli.subprocess.Popen") as popen,
            patch("codex_pool_profiles.codex_cli.subprocess.run") as run,
        ):
            missing = CodexCLI()
            self.assertEqual(missing.status(self.home), "missing_cli")
            self.assertEqual(missing.start_login(self.home), "missing_cli")
            self.assertEqual(missing.login(self.home), 127)
            self.assertEqual(missing.logout(self.home), 127)
            self.assertEqual(missing.run(self.home), 127)
            popen.assert_not_called()
            run.assert_not_called()

    def test_missing_cli_is_retried_after_installation(self):
        with (
            patch.object(codex_cli.shutil, "which", side_effect=[None, str(self.executable)]) as which,
            patch.object(codex_cli.subprocess, "run") as run,
        ):
            cli = CodexCLI(str(self.executable))
            run.return_value = subprocess.CompletedProcess([], 1, stdout=b"Not logged in\n")
            self.assertEqual(cli.status(self.home), "signed_out")
            self.assertEqual(cli.status(self.home), "signed_out")
            self.assertEqual(which.call_args_list, [call(str(self.executable))] * 2)

    def test_windows_npm_shim_is_resolved_without_running_cmd(self):
        prefix = self.root / "npm & tools"
        shim = prefix / "codex.cmd"
        cases = (
            ("AMD64", "x64", "x86_64-pc-windows-msvc", "bin"),
            ("ARM64", "arm64", "aarch64-pc-windows-msvc", "bin"),
            ("ARM64", "x64", "x86_64-pc-windows-msvc", "bin"),
            ("ARM64", "arm64", "aarch64-pc-windows-msvc", ""),
        )
        for architecture, package, target, subdir in cases:
            native = (
                prefix / "node_modules" / "@openai" / f"codex-win32-{package}"
                / "vendor" / target / subdir / "codex.exe"
            )
            native.parent.mkdir(parents=True, exist_ok=True)
            native.touch()
            with (
                self.subTest(architecture=architecture, package=package, subdir=subdir),
                patch.object(codex_cli.sys, "platform", "win32"),
                patch.object(codex_cli.platform, "machine", return_value=architecture),
                patch.object(codex_cli.shutil, "which", return_value=str(shim)),
                patch.object(codex_cli.subprocess, "run") as run,
            ):
                cli = CodexCLI()
                cli.run(self.home)
                self.assertEqual(run.call_args.args[0], [str(native), *self.command[1:]])
                self.assertFalse(run.call_args.kwargs.get("shell", False))
                native.unlink()
                self.assertEqual(CodexCLI().status(self.home), "missing_cli")


if __name__ == "__main__":
    unittest.main()
