"""Stage the contract inventory and every checksum-pinned Cargo archive."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import file_digest
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile
import tomllib
from urllib.request import Request, urlopen

ENTRY = Path(__file__).resolve().parent
IMPLEMENTATION = ENTRY.parents[1]
ROOT = IMPLEMENTATION.parents[1]
BUILD = IMPLEMENTATION / ".build"
REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"


def digest(path: Path) -> str:
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def stage(target: Path, checksum: str, *, url: str | None = None) -> None:
    if target.is_file() and digest(target) == checksum:
        target.chmod(0o644)
        return

    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, delete_on_close=False) as output:
        if url is None:
            source = (ROOT / "contract/time-zones.txt").open("rb")
        else:
            request = Request(url, headers={"User-Agent": "Web-Benchmark-artifact-stage"})
            source = urlopen(request, timeout=60)
        with source:
            copyfileobj(source, output)
        output.flush()
        staged = Path(output.name)
        if digest(staged) != checksum:
            raise ValueError(f"{target.relative_to(ROOT)} does not match its locked SHA-256")
        staged.chmod(0o644)
        staged.replace(target)


def crate_input(package: dict) -> tuple[Path, str, str]:
    if package["source"] != REGISTRY:
        raise ValueError(f"Unsupported Cargo source for {package['name']}")
    name, version = package["name"], package["version"]
    archive = f"{name}-{version}.crate"
    return BUILD / "crates" / archive, package["checksum"], f"https://static.crates.io/crates/{name}/{archive}"


def main() -> None:
    cargo = tomllib.loads((IMPLEMENTATION / "Cargo.lock").read_text())
    artifacts = tomllib.loads((ENTRY / "artifacts.toml").read_text())["artifacts"]
    crates = [crate_input(package) for package in cargo["package"] if "source" in package]
    inventory = BUILD / "time-zones.txt"
    inventory_key = str(inventory.relative_to(ROOT))
    if artifacts.keys() != {inventory_key, *(str(path.relative_to(ROOT)) for path, _, _ in crates)}:
        raise ValueError("The staged input list does not match Cargo.lock and the contract inventory")
    for path, checksum, _ in crates:
        if artifacts[str(path.relative_to(ROOT))] != checksum:
            raise ValueError(f"The artifact lock disagrees with Cargo.lock for {path.name}")

    stage(inventory, artifacts[inventory_key])

    def fetch(crate: tuple[Path, str, str]) -> None:
        path, checksum, url = crate
        stage(path, checksum, url=url)

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(fetch, crates))
    print(f"Staged {len(crates)} verified Cargo archives and the contract time-zone inventory.")


if __name__ == "__main__":
    main()
