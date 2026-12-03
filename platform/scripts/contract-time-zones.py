"""Emit the contract's time-zone names from a verified IANA tzdata archive."""

import argparse
from hashlib import file_digest
from pathlib import Path
import sys
import tarfile
import tomllib


ROOT = Path(__file__).resolve().parents[2]
SOURCES = (
    "africa", "antarctica", "asia", "australasia", "europe",
    "northamerica", "southamerica", "etcetera", "backward",
)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    args = parser.parse_args()
    pin = tomllib.loads((ROOT / "platform/toolchain.lock.toml").read_text(encoding="utf-8"))["tzdata"]

    with args.archive.open("rb") as source:
        if file_digest(source, "sha256").hexdigest() != pin["sha256"]:
            parser.error("archive SHA-256 does not match the tzdata pin in platform/toolchain.lock.toml")
        source.seek(0)
        with tarfile.open(fileobj=source, mode="r:gz") as archive:
            if archive.extractfile("version").read().decode("ascii").strip() != pin["version"]:
                parser.error("archive version does not match the tzdata pin")
            names = {b"UTC"}
            for name in SOURCES:
                for line in archive.extractfile(name):
                    columns = line.split(b"#", 1)[0].split()
                    if not columns:
                        continue
                    if columns[0] == b"Zone":
                        names.add(columns[1])
                    elif columns[0] == b"Link":
                        names.add(columns[2])
    names.discard(b"Factory")
    sys.stdout.buffer.write(b"\n".join(sorted(names)) + b"\n")


if __name__ == "__main__":
    main()
