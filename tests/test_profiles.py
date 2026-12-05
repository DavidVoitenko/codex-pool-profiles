import os
import sqlite3
import stat
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from codex_pool_profiles.profiles import Profile, Profiles, default_data_dir


class ProfilesTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.data_dir = self.root / "app"
        self.profiles = Profiles(self.data_dir)

    def test_create_update_and_reload(self):
        self.assertEqual(self.profiles.list(), [])
        self.profiles.put("z", "Last")
        self.assertEqual(
            self.profiles.put(" Work-1 ", "  Работа  ", "WORK_API_KEY"),
            Profile("work-1", "Работа", "WORK_API_KEY"),
        )
        reloaded = Profiles(self.data_dir)
        self.assertEqual(reloaded.get("WORK-1"), Profile("work-1", "Работа", "WORK_API_KEY"))
        reloaded.put("work-1", "New label")
        self.assertEqual(
            self.profiles.list(),
            [Profile("work-1", "New label", ""), Profile("z", "Last", "")],
        )

    def test_existing_unicode_data_directory_and_profile_limits(self):
        data_dir = self.root / "Мария 李" / "Профили 🛰"
        initial = Profiles(data_dir)
        identifier = "A" * 40
        label = "🛰" * 120
        api_key_env = "_" + "A" * 127
        initial.put(identifier, label, api_key_env)
        home = initial.codex_home(identifier)
        existing_auth = home / "auth.json"
        existing_auth.write_text("synthetic", encoding="utf-8")

        reopened = Profiles(data_dir)
        self.assertEqual(reopened.get(identifier), Profile(identifier.lower(), label, api_key_env))
        reopened.put(identifier.lower(), "Updated", api_key_env)
        self.assertEqual(reopened.list(), [Profile(identifier.lower(), "Updated", api_key_env)])
        self.assertEqual(reopened.codex_home(identifier), home)
        self.assertEqual(existing_auth.read_text(encoding="utf-8"), "synthetic")

    def test_database_stores_only_environment_variable_name(self):
        with patch.dict(os.environ, {"TEST_KEY": "synthetic-secret-value"}):
            self.profiles.put("work", "Work", "TEST_KEY")

        database = self.data_dir / "profiles.sqlite3"
        with closing(sqlite3.connect(database)) as connection:
            row = connection.execute("SELECT * FROM profiles").fetchone()
        self.assertEqual(row, ("work", "Work", "TEST_KEY"))
        self.assertNotIn(b"synthetic-secret-value", database.read_bytes())

    def test_invalid_inputs(self):
        invalid_identifiers = (
            "", " ", "../outside", "a/b", r"a\b", "-start", "a" * 41,
            "NUL", "lpt9", "con", "K", "ид", None,
        )
        for identifier in invalid_identifiers:
            with self.subTest(identifier=identifier), self.assertRaises(ValueError):
                self.profiles.put(identifier, "Work")
        for label in (" ", "A\nB", "a" * 121, None):
            with self.subTest(label=label), self.assertRaises(ValueError):
                self.profiles.put("work", label)
        for name in ("TEST-NAME", "1_TEST", "TEST=oops", "A" * 129, None):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.profiles.put("work", "Work", name)

    def test_codex_homes_are_isolated_and_exist_only_for_known_profiles(self):
        with self.assertRaises(ValueError):
            self.profiles.get("missing")
        with self.assertRaises(ValueError):
            self.profiles.codex_home("missing")
        self.assertFalse((self.data_dir / "profiles").exists())

        self.profiles.put("work", "Work")
        self.profiles.put("personal", "Personal")
        work = self.profiles.codex_home("WORK")
        personal = self.profiles.codex_home("personal")
        (work / "synthetic.txt").write_text("work", encoding="utf-8")
        self.assertEqual(work, self.data_dir / "profiles" / "work" / "codex")
        self.assertEqual(personal, self.data_dir / "profiles" / "personal" / "codex")
        self.assertEqual(list(personal.iterdir()), [])
        self.assertEqual(self.profiles.codex_home("work"), work)

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_posix_permissions(self):
        self.profiles.put("work", "Work")
        home = self.profiles.codex_home("work")
        with self.subTest(path=home):
            self.assertEqual(stat.S_IMODE(home.stat().st_mode), 0o700)
        with self.subTest(path=home.parent):
            self.assertEqual(stat.S_IMODE(home.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.data_dir / "profiles.sqlite3").stat().st_mode), 0o600)

    def test_rejects_symlink_at_any_codex_home_component(self):
        self.profiles.put("work", "Work")
        outside = self.root / "outside"
        outside.mkdir()
        profiles_dir = self.data_dir / "profiles"
        profile_dir = profiles_dir / "work"
        home = profile_dir / "codex"
        for directory in (profiles_dir, profile_dir, home):
            with self.subTest(directory=directory):
                try:
                    directory.symlink_to(outside, target_is_directory=True)
                except (OSError, NotImplementedError):
                    self.skipTest("Directory symlinks are unavailable")
                with self.assertRaises(ValueError):
                    self.profiles.codex_home("work")
                self.assertEqual(list(outside.iterdir()), [])
                directory.unlink()
                directory.mkdir()

    def test_rejects_symlink_database(self):
        self.data_dir.mkdir()
        outside = self.root / "outside.sqlite3"
        outside.write_bytes(b"synthetic outside data")
        try:
            (self.data_dir / "profiles.sqlite3").symlink_to(outside)
        except (OSError, NotImplementedError):
            self.skipTest("File symlinks are unavailable")
        with self.assertRaises(ValueError):
            self.profiles.put("work", "Work")
        self.assertEqual(outside.read_bytes(), b"synthetic outside data")

    def test_rejects_symlink_data_directory(self):
        outside = self.root / "outside"
        outside.mkdir()
        try:
            self.data_dir.symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("Directory symlinks are unavailable")
        with self.assertRaises(ValueError):
            self.profiles.put("work", "Work")
        self.assertEqual(list(outside.iterdir()), [])

    def test_concurrent_initialization_and_saves(self):
        identifiers = [f"work-{index}" for index in range(12)]
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(
                lambda identifier: Profiles(self.data_dir).put(identifier, "Work"), identifiers
            ))
        self.assertEqual([profile.identifier for profile in self.profiles.list()], sorted(identifiers))


class DefaultDataDirTests(unittest.TestCase):
    def test_platform_paths(self):
        home = Path("Мария 李 🛰").absolute()
        xdg = home / "xdg"
        local = home / "local"
        app = "Codex Pool Profiles"
        linux_default = home / ".local" / "share" / "codex-pool-profiles"
        cases = (
            ("darwin", {}, home / "Library" / "Application Support" / app),
            ("win32", {}, home / "AppData" / "Local" / app),
            ("win32", {"LOCALAPPDATA": str(local)}, local / app),
            ("win32", {"LOCALAPPDATA": "relative"}, home / "AppData" / "Local" / app),
            ("linux", {}, linux_default),
            ("linux", {"XDG_DATA_HOME": str(xdg)}, xdg / "codex-pool-profiles"),
            ("linux", {"XDG_DATA_HOME": "relative"}, linux_default),
        )
        for platform, environment, expected in cases:
            with self.subTest(platform=platform, environment=environment):
                with (
                    patch("sys.platform", platform),
                    patch.object(Path, "home", return_value=home),
                    patch.dict(os.environ, environment, clear=True),
                ):
                    self.assertEqual(default_data_dir(), expected)
