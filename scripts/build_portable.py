import argparse
import importlib.metadata
import platform
import shutil
import ssl
import stat
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import zipfile
from pathlib import Path

from checksum import write_checksum

PROJECT = Path(__file__).resolve().parents[1]
SYSTEMS = {"Darwin": "macos", "Linux": "linux", "Windows": "windows"}
ARCHITECTURES = {"aarch64": "arm64", "arm64": "arm64", "amd64": "x64", "x86_64": "x64"}


def license_files() -> dict[str, Path]:
    vendor = PROJECT / "scripts" / "licenses"
    python_candidates = [
        Path(sysconfig.get_path("stdlib")) / "LICENSE.txt",
        Path(sys.base_prefix) / "LICENSE.txt",
    ]
    if sys.version_info[:2] == (3, 14):
        python_candidates.append(vendor / "CPython-3.14.txt")
    python_license = next((path for path in python_candidates if path.is_file()), None)
    if python_license is None or "PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2" not in (
        python_license.read_text(encoding="utf-8-sig")
    ):
        raise SystemExit("The build Python has no Python Software Foundation license notice")

    pyinstaller = importlib.metadata.distribution("pyinstaller")
    copying = next((file for file in pyinstaller.files or ()
                    if file.parts[-2:] == ("licenses", "COPYING.txt")), None)
    if copying is None:
        raise SystemExit("The PyInstaller distribution has no COPYING.txt")
    pyinstaller_license = pyinstaller.locate_file(copying)
    if "Bootloader Exception" not in pyinstaller_license.read_text(encoding="utf-8"):
        raise SystemExit("The PyInstaller license is missing the bootloader exception")

    openssl = "OpenSSL-3.txt" if ssl.OPENSSL_VERSION_INFO[0] >= 3 else "OpenSSL-legacy.txt"
    files = {
        "THIRD-PARTY-NOTICES.txt": vendor / "THIRD-PARTY-NOTICES.txt",
        "licenses/Python.txt": python_license,
        "licenses/PyInstaller.txt": pyinstaller_license,
        "licenses/OpenSSL.txt": vendor / openssl,
    }
    for name in ("Expat.txt", "Zstandard.txt", "bzip2.txt", "libffi.txt",
                 "liblzma.txt", "zlib.txt", "zlib-ng.txt"):
        files[f"licenses/{name}"] = vendor / name
    return files


def build(output: Path, expected_platform: str | None) -> Path:
    system = SYSTEMS.get(platform.system())
    machine = platform.machine().lower()
    if system == "windows":
        # The host might run an emulated Python. Its platform determines the executable's architecture.
        machine = sysconfig.get_platform().removeprefix("win-")
    architecture = ARCHITECTURES.get(machine)
    if not system or not architecture:
        raise SystemExit(f"Unsupported Python platform: {sysconfig.get_platform()} ({machine})")
    target = f"{system}-{architecture}"
    if expected_platform and target != expected_platform:
        raise SystemExit(f"Expected {expected_platform}, found {target}")

    version = importlib.metadata.version("codex-pool-profiles")
    exe_name = "codex-pool.exe" if system == "windows" else "codex-pool"
    extension = ".zip" if system == "windows" else ".tar.gz"
    archive_name = f"codex-pool-profiles-{version}-{target}{extension}"
    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    notices = license_files()

    with tempfile.TemporaryDirectory(prefix="codex-pool-build-") as temporary:
        workspace = Path(temporary)
        executable = workspace / "dist" / exe_name
        mac_target = ["--target-arch", machine] if system == "macos" else []
        subprocess.run(
            [sys.executable, "-I", "-m", "PyInstaller", "--onefile", "--noconfirm", "--noupx",
             "--name", "codex-pool", "--python-option", "X utf8",
             "--collect-data", "codex_pool_profiles", "--hidden-import", "codex_pool_profiles.guides",
             *mac_target, str(PROJECT / "scripts" / "portable_entry.py")],
            cwd=workspace,
            check=True,
        )
        files = {
            exe_name: executable,
            "README.txt": PROJECT / "README.txt",
            "LICENSE": PROJECT / "LICENSE",
            "examples/response.json": PROJECT / "examples" / "response.json",
            **notices,
        }
        if system == "macos":
            files.update({name: PROJECT / name for name in ("Start.command", "Start.sh")})
        executables = {exe_name, "Start.command", "Start.sh"}

        def file_mode(name: str) -> int:
            return 0o755 if name in executables else 0o644

        def tar_metadata(member: tarfile.TarInfo) -> tarfile.TarInfo:
            member.mode = file_mode(member.name)
            member.uid = member.gid = 0
            member.uname = member.gname = ""
            return member

        archive = workspace / archive_name
        smoke_dir = workspace / "portable check Ж"
        smoke_dir.mkdir()
        if system == "windows":
            with zipfile.ZipFile(archive, "w") as zipped:
                for name, path in files.items():
                    member = zipfile.ZipInfo.from_file(path, name)
                    member.create_system = 3
                    member.external_attr = (stat.S_IFREG | file_mode(name)) << 16
                    member.compress_type = zipfile.ZIP_DEFLATED
                    with path.open("rb") as source, zipped.open(member, "w") as bundled:
                        shutil.copyfileobj(source, bundled)
            with zipfile.ZipFile(archive) as zipped:
                zipped.extractall(smoke_dir)
        else:
            with tarfile.open(archive, "w:gz", dereference=True) as tarred:
                for name, path in files.items():
                    tarred.add(path, name, recursive=False, filter=tar_metadata)
            with tarfile.open(archive, "r:gz") as tarred:
                tarred.extractall(smoke_dir, filter="data")
        launch = smoke_dir / ("Start.command" if system == "macos" else exe_name)
        subprocess.run(
            [sys.executable, str(PROJECT / "scripts" / "smoke_install.py"), "--default-launch", str(launch)],
            check=True,
        )
        shutil.copyfile(archive, output / archive_name)
    released = output / archive_name
    write_checksum(released)
    return released


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build and check a native Codex Pool Profiles archive.")
    parser.add_argument("--output", type=Path, default=PROJECT / "dist" / "portable")
    parser.add_argument("--expect-platform")
    args = parser.parse_args()
    print(build(args.output, args.expect_platform))
