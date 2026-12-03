"""Stage verified wheels and the contract's time-zone inventory for Docker."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
import tomllib
from urllib.request import urlopen


ENTRY = Path(__file__).resolve().parent
ROOT = ENTRY.parents[3]


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def stage(relative, expected, url):
    destination = ROOT / relative
    if destination.is_file() and digest(destination) == expected:
        destination.chmod(0o644)
        return

    destination.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=destination.parent, delete=False) as temporary:
        path = Path(temporary.name)
        try:
            source = urlopen(url, timeout=60) if url is not None else (ROOT / "contract/time-zones.txt").open("rb")
            with source:
                copyfileobj(source, temporary)
            temporary.flush()
            if digest(path) != expected:
                raise ValueError(f"{relative} does not match its locked SHA-256")
            path.chmod(0o644)
            path.replace(destination)
        finally:
            path.unlink(missing_ok=True)


def main():
    lock = tomllib.loads((ENTRY / "artifacts.toml").read_text())
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [pool.submit(stage, path, sha256, lock["downloads"].get(path))
                 for path, sha256 in lock["artifacts"].items()]
        for task in tasks:
            task.result()
    print("Staged verified FastAPI Uvicorn build inputs.")


if __name__ == "__main__":
    main()
