"""Resolve deployed dependency inventories from the staged production locks."""

import json
from pathlib import Path
import re
import tarfile
from tempfile import TemporaryDirectory

from wb.results.format import require
from wb.runtime.host import docker, mount
from wb.runtime.services import digest_file, image_reference


def package(name, version, source, direct, *, replaces=None):
    row = {"name": name, "version": version, "source": source, "direct": direct}
    if replaces:
        row["replaces"] = replaces
    return row


def composer(manifest, lock):
    installed = {row["name"]: row for row in lock["packages"]}
    direct = set(manifest["require"]) & installed.keys()
    for name in manifest["require"].keys() - installed.keys():
        providers = [row["name"] for row in installed.values() if
                     name in (row.get("provide", {}) | row.get("replace", {}))]
        require(len(providers) <= 1, f"ambiguous Composer provider for {name}")
        direct.update(providers)
    result = []
    for name, row in installed.items():
        source = row.get("source") or row["dist"]
        result.append(package(name, row["version"], f"{source['url']}#{source['reference']}", name in direct))
    return result


def json_objects(output):
    text = output.decode()
    decoder = json.JSONDecoder()
    while text := text.lstrip():
        value, end = decoder.raw_decode(text)
        yield value
        text = text[end:]


def go_packages(packages):
    by_import = {row["ImportPath"]: row for row in packages}
    direct = {imported for row in packages if row.get("Module", {}).get("Main")
              for imported in row.get("Imports", [])}
    modules = {}
    for path, row in by_import.items():
        module = row.get("Module")
        if not module or module.get("Main"):
            continue
        resolved = module.get("Replace", module)
        # Local replacements are entry-owned source. Their imports still contribute
        # to the production graph, including direct imports of other modules.
        require("Version" in resolved, "local Go replacements need a reviewed inventory rule")
        key = resolved["Path"], resolved["Version"]
        current = modules.setdefault(key, package(*key, "https://proxy.golang.org", False))
        current["direct"] |= path in direct
        if resolved is not module:
            replacements = current.setdefault("replaces", [])
            if module["Path"] not in replacements:
                replacements.append(module["Path"])
    for row in modules.values():
        if "replaces" in row:
            row["replaces"].sort()
    return list(modules.values())


def cargo_packages(metadata):
    graph = {node["id"]: node for node in metadata["resolve"]["nodes"]}
    packages = {row["id"]: row for row in metadata["packages"]}

    def normal_edges(identity):
        return {edge["pkg"] for edge in graph[identity]["deps"]
                if any(kind["kind"] is None for kind in edge["dep_kinds"])}

    direct = normal_edges(metadata["resolve"]["root"])
    pending = set(direct)
    seen = set()
    while pending:
        identity = pending.pop()
        seen.add(identity)
        pending.update(normal_edges(identity) - seen)
    return [package(row["name"], row["version"], row["source"], identity in direct)
            for identity in seen if (row := packages[identity])["source"]]


def python_packages(manifest, lock):
    def pinned_lines(text):
        for line in text.splitlines():
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            row = re.fullmatch(r"([A-Za-z0-9_.-]+)(?:\[[^\]]+\])?==([^\s;]+)((?: --hash=sha256:[a-f0-9]{64})*)",
                               line.strip())
            require(row is not None, "expected a platform-resolved Python requirements file")
            name, version, hashes = row.groups()
            yield re.sub(r"[-_.]+", "-", name).lower(), version, hashes.split()

    direct = {name: version for name, version, _ in pinned_lines(manifest)}
    resolved = list(pinned_lines(lock))
    installed = {name: version for name, version, _ in resolved}
    require(direct.items() <= installed.items(), "Python production roots do not match the lock")
    require(all(len(hashes) == 1 for _, _, hashes in resolved), "expected one locked Linux amd64 wheel per distribution")
    return [package(name, version, "pypi:" + hashes[0].removeprefix("--hash="), name in direct)
            for name, version, hashes in resolved]


def tool_run(entry, image, executable, *args, options=()):
    workdir = entry.path.parents[2]
    return docker("run", "--rm", "--pull=never", "--network=none", "--platform=linux/amd64",
                  "--mount", mount(workdir, "/entry", readonly=True), "-w", "/entry", *options,
                  "--entrypoint", executable, image_reference(image), *args, timeout=300).stdout


def cargo_metadata(entry, directory):
    crates = entry.path.parents[2] / ".build/crates"
    with TemporaryDirectory(dir=directory, prefix="cargo-vendor-") as temporary:
        vendor = Path(temporary)
        for archive in sorted(crates.glob("*.crate")):
            with tarfile.open(archive) as stream:
                stream.extractall(vendor, filter="data")
            checksum = {"files": {}, "package": digest_file(archive)}
            (vendor / archive.stem / ".cargo-checksum.json").write_text(json.dumps(checksum))
        builder = entry.data["build"]["baseImages"]["builder"]
        data = tool_run(entry, builder, "cargo", "metadata", "--format-version=1", "--offline", "--locked",
                        "--filter-platform", "x86_64-unknown-linux-gnu",
                        "--config", 'source.crates-io.replace-with="vendor"',
                        "--config", 'source.vendor.directory="/vendor"',
                        options=("--mount", mount(vendor, "/vendor", readonly=True)))
    return json.loads(data)


def dependency_inventory(entry, directory):
    build = entry.data["build"]
    [manifest] = [entry.repo_path(path) for path in build["dependencyManifests"]]
    [lock] = [entry.repo_path(path) for path in build["dependencyLocks"]]
    match lock.name:
        case "composer.lock":
            ecosystem = "composer"
            packages = composer(json.loads(manifest.read_text()), json.loads(lock.read_text()))
        case "Cargo.lock":
            ecosystem = "cargo"
            packages = cargo_packages(cargo_metadata(entry, directory))
        case "go.sum":
            ecosystem = "go"
            target = "." if entry.data["implementation"] == "laravel-go" else "./cmd/web-benchmark"
            flags = ("-tags=" + ",".join(build["tags"]),) if build["tags"] else ()
            output = tool_run(entry, build["baseImages"]["golang"], "go", "list", "-deps", "-json",
                              "-mod=readonly", *flags, target,
                              options=("-e", "CGO_ENABLED=0", "-e", "GOTOOLCHAIN=local", "-e", "GOWORK=off",
                                       "-e", "GOSUMDB=off", "-e", "GOPROXY=file:///entry/.build/modproxy"))
            packages = go_packages(list(json_objects(output)))
        case "requirements.lock":
            ecosystem = "python"
            packages = python_packages(manifest.read_text(), lock.read_text())
        case _:
            raise ValueError(f"unsupported production dependency lock {lock.name}")
    return {"ecosystem": ecosystem, "packages": sorted(packages, key=lambda row: (
        row["name"], row["version"], row["source"],
    )), "files": {str(path.relative_to(entry.root)): digest_file(path) for path in (manifest, lock)}}
