"""Stage the verified Laravel Go build inputs and a local Go module proxy."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
import json
import tomllib
from urllib.request import urlopen

ENTRY = Path(__file__).resolve().parent
IMPLEMENTATION = ENTRY.parents[1]
ROOT = IMPLEMENTATION.parents[1]
PROXY = "https://proxy.golang.org/"


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def stage(target, source, expected=None):
    if target.is_file() and (expected is None or digest(target) == expected):
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            stream = source.open("rb") if isinstance(source, Path) else urlopen(source, timeout=60)
            with stream:
                copyfileobj(stream, output)
            output.flush()
            if expected is not None and digest(temporary) != expected:
                raise ValueError(f"{target} does not match its locked SHA-256")
            temporary.chmod(0o644)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)


def proxy_path(module, version):
    # The module proxy escapes uppercase letters with an exclamation mark.
    escaped = "".join(f"!{c.lower()}" if c.isupper() else c for c in module)
    return f"{escaped}/@v/{version}"


def stage_modules():
    files = set()
    for line in (IMPLEMENTATION / "go.sum").read_text().splitlines():
        module, version, _ = line.split()
        if version.endswith("/go.mod"):
            files.add(proxy_path(module, version.removesuffix("/go.mod")) + ".mod")
        else:
            base = proxy_path(module, version)
            files.update((base + ".info", base + ".zip"))

    def fetch(relative):
        stage(IMPLEMENTATION / ".build/modproxy" / relative, PROXY + relative)

    # The offline Go compiler validates module hashes against go.sum.
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(fetch, sorted(files)))


def main():
    lock = tomllib.loads((ENTRY / "artifacts.toml").read_text())
    for relative, expected in lock["artifacts"].items():
        source = lock["sources"][relative]
        stage(ROOT / relative, source if source.startswith("https://") else ROOT / source, expected)
    stage_modules()
    pin = lock["framework"]
    base = IMPLEMENTATION / ".build/modproxy" / proxy_path(pin["module"], pin["version"])
    info = json.loads(Path(f"{base}.info").read_text())
    origin = info["Origin"]
    if (info["Version"], origin["URL"], origin["Hash"], origin["Ref"]) != (
        pin["version"], pin["repository"], pin["commit"], f"refs/tags/{pin['version']}"
    ):
        raise ValueError("Laravel Go module proxy origin does not match the release pin")
    sums = (IMPLEMENTATION / "go.sum").read_text().splitlines()
    module = f"{pin['module']} {pin['version']}"
    if f"{module} {pin['module_checksum']}" not in sums or (
        f"{module}/go.mod {pin['go_mod_checksum']}" not in sums
    ):
        raise ValueError("Laravel Go module checksums do not match the release pin")
    print("Staged verified Laravel Go build inputs.")


if __name__ == "__main__":
    main()
