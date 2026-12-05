import os
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codex_pool_profiles import terminal
from codex_pool_profiles.codex_cli import CodexCLI
from codex_pool_profiles.profiles import Profiles


class TerminalTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.project = self.root / "Проект ' & $xyz"
        self.project.mkdir()
        self.cli_exe = self.root / 'codex.exe'
        self.cli_exe.touch(mode=0o700)
        self.cli = CodexCLI(str(self.cli_exe))
        self.profiles = Profiles(self.root / 'Данные')
        self.profiles.put("work", "Work")
        self.home = self.profiles.codex_home('work')

    def picker(self, platform, output, status=0):
        self.enterContext(patch.object(terminal.sys, 'platform', platform))
        popen = self.enterContext(patch.object(terminal.subprocess, 'Popen'))
        popen.return_value.communicate.return_value = output, None
        popen.return_value.returncode = status
        return popen

    def open(self):
        return self.cli.open_terminal(self.profiles, 'work')

    def test_missing_cli_does_not_prompt(self):
        self.cli = CodexCLI(str(self.root / 'missing'))
        with patch.object(terminal, '_picker') as picker:
            self.assertEqual(self.open(), 'missing_cli')
            picker.assert_not_called()

    def test_cancel_does_not_open_terminal(self):
        self.picker('darwin', b'\n')
        with patch.object(terminal, '_open_mac') as launch:
            self.assertEqual(self.open(), 'cancelled')
            launch.assert_not_called()

    def test_invalid_project_does_not_open_terminal(self):
        process = self.picker('darwin', b'')
        with patch.object(terminal, '_open_mac') as launch:
            for path in ('.', self.cli_exe, self.root / 'missing'):
                process.return_value.communicate.return_value = os.fsencode(path), None
                self.assertEqual(self.open(), 'terminal_unavailable')
            launch.assert_not_called()

    def test_errors_are_generic(self):
        popen = self.picker('darwin', os.fsencode(self.project) + b'\n')
        with patch.object(terminal, '_open_mac', side_effect=OSError('diagnostic')):
            self.assertEqual(self.open(), 'terminal_unavailable')
        popen.return_value.returncode = 2
        self.assertEqual(self.open(), 'terminal_unavailable')

    def test_close_during_dialog_prevents_launch(self):
        process = self.picker('darwin', b'').return_value
        process.poll.return_value = None

        def during_dialog(**kwargs):
            self.assertEqual(self.open(), 'cancelled')  # Second request.
            self.cli.close()
            return os.fsencode(self.project), None

        process.communicate.side_effect = during_dialog
        with patch.object(terminal, '_open_mac') as launch:
            self.assertEqual(self.open(), 'cancelled')
            process.kill.assert_called_once()
            launch.assert_not_called()

    def test_frozen_mac_uses_same_manager_and_cli(self):
        popen = self.picker('darwin', os.fsencode(self.project) + b'\n')
        with (
            patch.object(terminal.sys, 'frozen', True, create=True),
            patch.object(terminal, '_open_mac') as launch,
        ):
            self.assertEqual(self.open(), 'opened')
        self.assertEqual(popen.call_args.args[0][0], '/usr/bin/osascript')
        launch.assert_called_once_with([
            terminal.sys.executable, '--data-dir', str(self.profiles.data_dir),
            '--codex-path', str(self.cli_exe), 'run', 'work', '--cwd', str(self.project),
        ])

    @unittest.skipUnless(os.name == 'posix' and Path('/bin/bash').exists(), 'POSIX bash required')
    def test_mac_command_file_handoff_round_trip(self):
        run = subprocess.run
        launchers = []
        self.cli_exe.write_text(
            '#!/bin/bash\nprintf "%s\\n" "$PWD" "$CODEX_HOME" "$@" "${OPENAI_API_KEY-unset}"\n',
            encoding='ascii',
        )

        def emulate_terminal(args, **kwargs):
            self.assertEqual(args[:3], ['/usr/bin/open', '-b', 'com.apple.Terminal'])
            launcher = Path(args[3])
            launchers.append(launcher)
            self.assertEqual(launcher.parent.stat().st_mode & 0o077, 0)
            self.assertEqual(launcher.read_text(), terminal._MAC_LAUNCHER)
            # Emulate a Terminal with a different current profile.
            child = run([str(launcher)], cwd=self.root, check=True, capture_output=True,
                        env={**os.environ, 'OPENAI_API_KEY': 'example', 'CODEX_HOME': '/other'})
            self.assertEqual(child.stdout.decode().splitlines(), [
                str(self.project), str(self.home), '-c', 'cli_auth_credentials_store="keyring"', 'unset',
            ])

        command = terminal._manager_run(self.profiles.data_dir, 'work', str(self.cli_exe), self.project)
        with patch.object(terminal.subprocess, 'run', side_effect=emulate_terminal):
            terminal._open_mac(command)
        self.assertFalse(launchers[0].parent.exists())

    def test_windows_picker_and_new_console(self):
        popen = self.picker('win32', str(self.project).encode())
        with (
            patch.dict(os.environ, {'SystemRoot': str(self.root), 'OPENAI_API_KEY': 'example'}),
            patch.object(subprocess, 'CREATE_NEW_CONSOLE', 16, create=True),
        ):
            self.assertEqual(self.open(), 'opened')
        picker, launch = popen.call_args_list
        self.assertEqual(Path(picker.args[0][0]).name, 'powershell.exe')
        self.assertIn('-STA', picker.args[0])
        self.assertEqual(launch.args[0], [str(self.cli_exe), '-c', 'cli_auth_credentials_store="keyring"'])
        self.assertEqual(launch.kwargs['creationflags'], 16)
        self.assertEqual(launch.kwargs['cwd'], self.project)
        self.assertEqual(launch.kwargs['env']['CODEX_HOME'], str(self.home))
        self.assertNotIn('OPENAI_API_KEY', launch.kwargs['env'])
        self.assertFalse(launch.kwargs.get('shell'))

    def test_linux_picker_and_terminal(self):
        popen = self.picker('linux', os.fsencode(self.project) + b'\n')
        popen.return_value.wait.return_value = 0
        with (
            patch.dict(os.environ, {'DISPLAY': ':0'}),
            patch.object(terminal.shutil, 'which', side_effect={'kdialog': 'kdialog', 'konsole': 'konsole'}.get),
        ):
            self.assertEqual(self.open(), 'opened')
            self.assertEqual(popen.call_args_list[0].args[0][0], 'kdialog')
            self.assertEqual(popen.call_args.args[0][:2], ['konsole', '-e'])
            self.assertEqual(popen.call_args.args[0][-4:], ['run', 'work', '--cwd', str(self.project)])
            self.assertFalse(popen.call_args.kwargs.get('shell'))
            popen.return_value.returncode = 1
            self.assertEqual(self.open(), 'cancelled')
        with patch.dict(os.environ, {'DISPLAY': '', 'WAYLAND_DISPLAY': ''}):
            self.assertEqual(self.open(), 'terminal_unavailable')
        self.assertEqual(popen.call_count, 3)
