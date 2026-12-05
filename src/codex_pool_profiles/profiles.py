"""Local metadata and isolated Codex homes for named profiles."""

import os
import re
import sqlite3
import stat
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

_IDENTIFIER = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_DEVICE_NAMES = frozenset({"aux", "con", "nul", "prn"}).union(
    f"{device}{number}" for device in ("com", "lpt") for number in range(1, 10)
)
_APP_NAME = "Codex Pool Profiles"


@dataclass(frozen=True)
class Profile:
    identifier: str
    label: str
    api_key_env: str


class ProfileExistsError(ValueError):
    """A create request matched an existing profile ID."""


def default_data_dir() -> Path:
    if sys.platform == "win32":
        local_appdata = Path(os.environ.get("LOCALAPPDATA", ""))
        base = (
            local_appdata
            if local_appdata.is_absolute()
            else Path.home() / "AppData" / "Local"
        )
        return base / _APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / _APP_NAME

    xdg_data_home = Path(os.environ.get("XDG_DATA_HOME", ""))
    base = (
        xdg_data_home
        if xdg_data_home.is_absolute()
        else Path.home() / ".local" / "share"
    )
    return base / "codex-pool-profiles"


def _normalize_identifier(identifier: str) -> str:
    if not isinstance(identifier, str) or not identifier.isascii():
        raise ValueError("Profile identifier must use ASCII characters.")
    normalized = identifier.strip().lower()
    if not _IDENTIFIER.fullmatch(normalized) or normalized in _DEVICE_NAMES:
        raise ValueError(
            "Profile identifier must be 1–40 letters, digits, hyphens or underscores, "
            "start with a letter or digit and avoid reserved device names."
        )
    return normalized


def is_indirect_path(info: os.stat_result) -> bool:
    attributes = getattr(info, "st_file_attributes", 0)
    return stat.S_ISLNK(info.st_mode) or bool(
        attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )


def ensure_private_directory(path: Path, *, parents: bool = False) -> None:
    try:
        path.mkdir(mode=0o700, parents=parents, exist_ok=True)
    except FileExistsError as error:
        raise ValueError(f"Expected a real directory at {path}.") from error
    verify_private_directory(path)


def verify_private_directory(path: Path) -> None:
    info = path.lstat()
    if is_indirect_path(info) or not stat.S_ISDIR(info.st_mode):
        raise ValueError(f"Expected a real directory at {path}.")
    if os.name == "posix" and (info.st_uid != os.getuid() or info.st_mode & 0o022):
        raise ValueError(
            "The profile directory must be owned by this user and protected from other writers."
        )


class Profiles:
    def __init__(self, data_dir: Path):
        self._data_dir = Path(data_dir).absolute()
        self._database = self._data_dir / "profiles.sqlite3"

    @property
    def data_dir(self) -> Path:
        return self._data_dir

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        ensure_private_directory(self._data_dir, parents=True)
        try:
            fd = os.open(self._database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            pass
        else:
            os.close(fd)

        info = self._database.lstat()
        if is_indirect_path(info) or not stat.S_ISREG(info.st_mode):
            raise ValueError(f"Expected a regular database file at {self._database}.")
        if os.name == "posix" and (info.st_uid != os.getuid() or info.st_nlink != 1):
            raise ValueError(
                "The profile database must be a private file owned by this user."
            )
        if os.name == "posix" and stat.S_IMODE(info.st_mode) != 0o600:
            self._database.chmod(0o600)

        connection = sqlite3.connect(self._database, timeout=10)
        try:
            with connection:
                connection.execute(
                    """CREATE TABLE IF NOT EXISTS profiles (
                        identifier TEXT PRIMARY KEY NOT NULL,
                        label TEXT NOT NULL,
                        api_key_env TEXT NOT NULL
                    )"""
                )
                yield connection
        finally:
            connection.close()

    def list(self) -> list[Profile]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT identifier, label, api_key_env FROM profiles ORDER BY identifier"
            )
            return [Profile(*row) for row in rows]

    def get(self, identifier: str) -> Profile:
        normalized = _normalize_identifier(identifier)
        with self._connect() as connection:
            row = connection.execute(
                "SELECT identifier, label, api_key_env FROM profiles WHERE identifier = ?",
                (normalized,),
            ).fetchone()
        if row is None:
            raise ValueError(f"Unknown profile: {normalized}")
        return Profile(*row)

    def put(
        self,
        identifier: str,
        label: str,
        api_key_env: str = "",
        *,
        create_only: bool = False,
    ) -> Profile:
        normalized = _normalize_identifier(identifier)
        if not isinstance(label, str):
            raise ValueError("Profile label must be text.")
        label = label.strip()
        if not 1 <= len(label) <= 120 or not label.isprintable():
            raise ValueError("Profile label must contain 1–120 printable characters.")
        if not isinstance(api_key_env, str) or (
            api_key_env and not _ENV_NAME.fullmatch(api_key_env)
        ):
            raise ValueError(
                "API key environment variable must be empty or a valid variable name "
                "of up to 128 characters."
            )

        profile = Profile(normalized, label, api_key_env)
        with self._connect() as connection:
            on_conflict = (
                "DO NOTHING"
                if create_only
                else "DO UPDATE SET label = excluded.label, api_key_env = excluded.api_key_env"
            )
            result = connection.execute(
                f"""INSERT INTO profiles (identifier, label, api_key_env)
                VALUES (?, ?, ?) ON CONFLICT(identifier) {on_conflict}""",
                (profile.identifier, profile.label, profile.api_key_env),
            )
            if result.rowcount == 0:
                raise ProfileExistsError(f"Profile already exists: {normalized}")
        return profile

    def panel_language(self, language: str | None = None) -> str | None:
        with self._connect() as connection:
            connection.execute(
                "CREATE TABLE IF NOT EXISTS panel_preferences (name TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            if language is not None:
                connection.execute(
                    """INSERT INTO panel_preferences (name, value) VALUES ('language', ?)
                    ON CONFLICT(name) DO UPDATE SET value = excluded.value""",
                    (language,),
                )
                return language
            row = connection.execute(
                "SELECT value FROM panel_preferences WHERE name = 'language'"
            ).fetchone()
            return row[0] if row is not None else None

    def codex_home(self, identifier: str) -> Path:
        profile = self.get(identifier)
        profiles_dir = self._data_dir / "profiles"
        profile_dir = profiles_dir / profile.identifier
        home = profile_dir / "codex"
        for directory in (profiles_dir, profile_dir, home):
            ensure_private_directory(directory)
        return home
