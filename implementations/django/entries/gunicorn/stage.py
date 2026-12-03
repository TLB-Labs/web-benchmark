"""Stage the locked CPython wheels and the normative time-zone inventory."""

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


def stage_artifact(relative, expected, url):
    target = ROOT / relative
    if target.is_file() and digest(target) == expected:
        target.chmod(0o644)
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as output:
        staged = Path(output.name)
        try:
            source = urlopen(url, timeout=60) if url else (ROOT / "contract/time-zones.txt").open("rb")
            with source:
                copyfileobj(source, output)
            output.flush()
            if digest(staged) != expected:
                raise ValueError(f"{relative} does not match its locked SHA-256")
            staged.chmod(0o644)
            staged.replace(target)
        finally:
            staged.unlink(missing_ok=True)


def main():
    lock = tomllib.loads((ENTRY / "artifacts.toml").read_text())
    with ThreadPoolExecutor(max_workers=4) as pool:
        tasks = [
            pool.submit(stage_artifact, path, expected, lock["downloads"].get(path))
            for path, expected in lock["artifacts"].items()
        ]
        for task in tasks:
            task.result()
    print("Staged verified Django Gunicorn build inputs.")


if __name__ == "__main__":
    main()
