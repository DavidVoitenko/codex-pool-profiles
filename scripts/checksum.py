import argparse
import hashlib
from pathlib import Path


def write_checksum(path: Path) -> None:
    with path.open("rb") as stream:
        sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    path.with_name(path.name + ".sha256").write_text(
        f"{sha256}  {path.name}\n", encoding="ascii", newline="\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Write SHA-256 files beside release archives.")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    files = sorted(path for path in args.directory.iterdir() if path.is_file() and path.suffix != ".sha256")
    if not files:
        parser.error("The release directory has no archives.")
    for path in files:
        write_checksum(path)
