"""Fetch and verify the offline build's Linux amd64 inputs."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
import tomllib
from urllib.request import Request, urlopen

ENTRY = Path(__file__).resolve().parent
ROOT = ENTRY.parents[3]


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def stage(lock):
    def fetch(item):
        relative, expected = item
        target = ROOT / relative
        if target.is_file() and digest(target) == expected:
            target.chmod(0o644)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=target.parent, delete_on_close=False) as output:
            url = lock["downloads"].get(relative)
            if url:
                request = Request(url, headers={"User-Agent": "Web-Benchmark-artifact-stage"})
                with urlopen(request, timeout=60) as source:
                    copyfileobj(source, output)
            else:
                with (ROOT / "contract/time-zones.txt").open("rb") as source:
                    copyfileobj(source, output)
            output.flush()
            staged = Path(output.name)
            if digest(staged) != expected:
                raise ValueError(f"{relative} does not match its locked SHA-256")
            staged.chmod(0o644)
            staged.replace(target)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(fetch, lock["artifacts"].items()))


if __name__ == "__main__":
    stage(tomllib.loads((ENTRY / "artifacts.toml").read_text()))
    print("Staged verified Laravel PHP-FPM build inputs.")
