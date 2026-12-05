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

    def test_interactive_run_keeps_directory_and_credentials_out_of_command(self):
        project = self.root / "project & another name"
        project.mkdir()
        parent_environment = {
            "CODEX_HOME": str(self.root / "other home"),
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
            self.command, env={"CODEX_HOME": str(self.home), "PATH": "trusted path"}, cwd=project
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

    def test_windows_npm_shim_is_resolved_without_running_cmd(self):
        prefix = self.root / "npm & tools"
        shim = prefix / "codex.cmd"
        native = (
            prefix / "node_modules" / "@openai" / "codex-win32-x64" / "vendor"
            / "x86_64-pc-windows-msvc" / "bin" / "codex.exe"
        )
        native.parent.mkdir(parents=True)
        native.touch()
        with (
            patch("codex_pool_profiles.codex_cli.sys.platform", "win32"),
            patch("codex_pool_profiles.codex_cli.platform.machine", return_value="AMD64"),
            patch("codex_pool_profiles.codex_cli.shutil.which", return_value=str(shim)),
            patch("codex_pool_profiles.codex_cli.subprocess.run") as run,
        ):
            cli = CodexCLI()
            cli.run(self.home)
            self.assertEqual(run.call_args.args[0], [str(native), *self.command[1:]])
            self.assertFalse(run.call_args.kwargs.get("shell", False))
            native.unlink()
            self.assertEqual(CodexCLI().status(self.home), "missing_cli")


if __name__ == "__main__":
    unittest.main()
