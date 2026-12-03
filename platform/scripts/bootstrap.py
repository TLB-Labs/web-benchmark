"""Install the locked Linux amd64 Python and uv into a local directory."""

import argparse
from hashlib import file_digest
from pathlib import Path
import shutil
import tarfile
import tempfile
import tomllib
from urllib.request import urlopen


def unpack(artifact, name: str, staging: Path) -> None:
    archive = staging / f"{name}.tar.gz"
    with urlopen(artifact["url"], timeout=60) as response, archive.open("wb") as output:
        shutil.copyfileobj(response, output)
    with archive.open("rb") as downloaded:
        digest = file_digest(downloaded, "sha256").hexdigest()
    if digest != artifact["sha256"]:
        raise SystemExit(f"SHA-256 mismatch for {name} {artifact['version']}")
    with tarfile.open(archive) as bundle:
        bundle.extractall(staging, filter="data")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="New directory for the tools")
    args = parser.parse_args()

    destination = args.directory.resolve()
    if destination.exists():
        parser.error(f"directory already exists: {destination}")
    lock_file = Path(__file__).resolve().parents[1] / "toolchain.lock.toml"
    with lock_file.open("rb") as source:
        lock = tomllib.load(source)

    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=destination.parent) as temporary:
        staging = Path(temporary)
        unpack(lock["uv"], "uv", staging)
        unpack(lock["python"], "python", staging)

        tools = staging / "tools"
        tools.mkdir()
        (staging / "uv-x86_64-unknown-linux-gnu").rename(tools / "bin")
        (staging / "python").rename(tools / "python")
        tools.rename(destination)


if __name__ == "__main__":
    main()
