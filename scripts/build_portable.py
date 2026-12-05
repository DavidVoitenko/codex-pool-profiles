import argparse
import importlib.metadata
import platform
import plistlib
import shutil
import ssl
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
from pathlib import Path

from checksum import write_checksum

PROJECT = Path(__file__).resolve().parents[1]
DISPLAY_NAME = "Codex Pool Profiles"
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


def run_smoke(launch: Path, *, desktop: bool = False) -> None:
    options = ["--desktop-launch"] if desktop else ["--default-launch"]
    subprocess.run(
        [sys.executable, str(PROJECT / "scripts" / "smoke_install.py"), *options, str(launch)],
        check=True,
    )


def freeze(workspace: Path, name: str, entry: str, options: list[str]) -> None:
    subprocess.run(
        [sys.executable, "-I", "-m", "PyInstaller", "--noconfirm", "--noupx",
         "--name", name, "--python-option", "X utf8",
         "--collect-data", "codex_pool_profiles", "--hidden-import", "codex_pool_profiles.guides",
         *options, str(PROJECT / "scripts" / entry)],
        cwd=workspace,
        check=True,
    )


def build(output: Path, expected_platform: str | None) -> Path:
    system = SYSTEMS.get(platform.system())
    machine = platform.machine().lower()
    if system == "windows":
        # A Windows ARM64 host may run x64 Python. The build follows Python's architecture.
        machine = sysconfig.get_platform().removeprefix("win-")
    architecture = ARCHITECTURES.get(machine)
    if not system or not architecture:
        raise SystemExit(f"Unsupported Python platform: {sysconfig.get_platform()} ({machine})")
    target = f"{system}-{architecture}"
    if expected_platform and target != expected_platform:
        raise SystemExit(f"Expected {expected_platform}, found {target}")

    output = output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    notices = {"LICENSE": PROJECT / "LICENSE", **license_files()}
    extras = {
        **notices,
        "GUIDE.txt": PROJECT / "GUIDE.txt",
        "examples/response.json": PROJECT / "examples" / "response.json",
    }
    assets = PROJECT / "scripts" / "assets"
    with tempfile.TemporaryDirectory(prefix="codex-pool-build-") as temporary:
        workspace = Path(temporary)
        distribution = workspace / "dist"
        smoke_dir = workspace / "portable check Ж"
        smoke_dir.mkdir()
        if system == "macos":
            freeze(workspace, DISPLAY_NAME, "desktop_entry.py", [
                "--onedir", "--windowed", "--target-arch", machine,
                "--osx-bundle-identifier", "com.davidvoitenko.codexpoolprofiles",
                "--icon", str(assets / "app.icns"),
            ])
            app = distribution / f"{DISPLAY_NAME}.app"
            metadata = app / "Contents" / "Info.plist"
            plist = plistlib.loads(metadata.read_bytes())
            version = importlib.metadata.version("codex-pool-profiles")
            plist.update(CFBundleShortVersionString=version, CFBundleVersion=version, LSUIElement=True)
            metadata.write_bytes(plistlib.dumps(plist))
            documentation = app / "Contents" / "Resources" / "Documentation"
            for name, path in extras.items():
                destination = documentation / name
                destination.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(path, destination)
            subprocess.run(["codesign", "--force", "--sign", "-", app], check=True)
            artifact = workspace / f"codex-pool-{target}.zip"
            subprocess.run(["ditto", "-c", "-k", "--norsrc", "--keepParent", app, artifact], check=True)
            subprocess.run(["ditto", "-x", "-k", artifact, smoke_dir], check=True)
            extracted_app = smoke_dir / app.name
            if list(smoke_dir.iterdir()) != [extracted_app]:
                raise SystemExit("The macOS ZIP must extract to a single application bundle.")
            subprocess.run(
                ["codesign", "--verify", "--deep", "--strict", "--verbose", extracted_app],
                check=True,
            )
            launch = extracted_app / "Contents" / "MacOS" / DISPLAY_NAME
            run_smoke(launch, desktop=True)
            subprocess.run(
                [sys.executable, str(PROJECT / "scripts" / "smoke_install.py"), str(launch)],
                check=True,
            )
        elif system == "windows":
            # A downloaded executable contains its own redistribution notices.
            bundled_notices = []
            for name, path in notices.items():
                staged = workspace / "notices" / name
                staged.parent.mkdir(exist_ok=True, parents=True)
                shutil.copyfile(path, staged)
                destination = staged.parent.relative_to(workspace).as_posix()
                bundled_notices.extend(["--add-data", f"{staged}:{destination}"])
            artifact = distribution / f"codex-pool-{target}.exe"
            freeze(workspace, artifact.stem, "desktop_entry.py", [
                "--onefile", "--windowed", "--icon", str(assets / "app.ico"), *bundled_notices,
            ])
            launch = smoke_dir / artifact.name
            shutil.copyfile(artifact, launch)
            run_smoke(launch, desktop=True)

            console = distribution / f"codex-pool-cli-{target}.exe"
            freeze(workspace, console.stem, "portable_entry.py", [
                "--onefile", "--icon", str(assets / "app.ico"), *bundled_notices,
            ])
            launch = smoke_dir / console.name
            shutil.copyfile(console, launch)
            run_smoke(launch)
            shutil.copyfile(console, output / console.name)
            write_checksum(output / console.name)
        else:
            freeze(workspace, "codex-pool", "portable_entry.py", ["--onefile"])
            files = {"codex-pool": distribution / "codex-pool", **extras}

            def tar_metadata(member: tarfile.TarInfo) -> tarfile.TarInfo:
                member.mode = 0o755 if member.name == "codex-pool" else 0o644
                member.uid = member.gid = 0
                member.uname = member.gname = ""
                return member

            artifact = workspace / f"codex-pool-{target}.tar.gz"
            with tarfile.open(artifact, "w:gz", dereference=True) as tarred:
                for name, path in files.items():
                    tarred.add(path, name, recursive=False, filter=tar_metadata)
            with tarfile.open(artifact, "r:gz") as tarred:
                tarred.extractall(smoke_dir, filter="data")
            run_smoke(smoke_dir / "codex-pool")
        released = output / artifact.name
        shutil.copyfile(artifact, released)
    write_checksum(released)
    return released


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Build and check a native Codex Pool Profiles download.")
    parser.add_argument("--output", type=Path, default=PROJECT / "dist" / "portable")
    parser.add_argument("--expect-platform")
    args = parser.parse_args()
    print(build(args.output, args.expect_platform))
