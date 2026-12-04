"""Build with private BuildKit instances and offline digest-pinned base images."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import tarfile
from tempfile import TemporaryDirectory
from time import monotonic_ns

from wb.runtime.cgroups import ALLOCATIONS
from wb.runtime.entry import oci_manifest, read_json
from wb.runtime.host import InvalidSetup, RuntimeFailure, docker
from wb.runtime.services import digest_file, image_reference, stage_image

BUILDER_CPUS = ALLOCATIONS["baseline"][0]
FROM = re.compile(r"(?im)^(FROM[ \t]+(?:--platform=\S+[ \t]+)?)(\S+)")


def save_image(reference, archive):
    stage_image(reference)
    docker("image", "save", "--platform", "linux/amd64", "-o", archive, reference, timeout=300)


def checked_manifest(bundle, digest):
    digest, manifest = oci_manifest(bundle, digest)
    config = manifest["config"]
    for descriptor in [config, *manifest["layers"]]:
        identity = descriptor["digest"].removeprefix("sha256:")
        member = bundle.getmember(f"blobs/sha256/{identity}")
        if not member.isfile() or member.size != descriptor["size"]:
            raise InvalidSetup("OCI descriptor size differs from the retained blob")
    metadata = json.load(bundle.extractfile(f"blobs/sha256/{config['digest'].removeprefix('sha256:')}"))
    if (metadata["os"], metadata["architecture"]) != ("linux", "amd64"):
        raise InvalidSetup("deployment image is not linux/amd64")
    return digest, manifest


def image_inventory(archive, digest):
    with tarfile.open(archive) as bundle:
        identity, manifest = checked_manifest(bundle, digest)
        if any(not row["mediaType"].endswith(("+gzip", ".gzip", "+zstd")) for row in manifest["layers"]):
            raise InvalidSetup("deployment image contains a layer without a compressed OCI descriptor")
    return {"manifestDigest": identity, "layers": [
        {"digest": row["digest"], "bytes": row["size"]} for row in manifest["layers"]
    ]}


def offline_inputs(entry, directory):
    bases = {}
    options = []
    for i, pin in enumerate(entry.data["build"]["baseImages"].values()):
        digest = pin["digest"]
        if digest in bases:
            continue
        name = f"wbbase{i}"
        path = directory / name
        path.mkdir()
        archive = directory / f"{name}.tar"
        save_image(image_reference(pin), archive)
        with tarfile.open(archive) as bundle:
            _, manifest = checked_manifest(bundle, digest)
            descriptors = [manifest["config"], *manifest["layers"]]
            members = [f"blobs/sha256/{row['digest'].removeprefix('sha256:')}" for row in descriptors]
            members.append(f"blobs/sha256/{digest.removeprefix('sha256:')}")
            bundle.extractall(path, members=[bundle.getmember(member) for member in members], filter="data")
            if any(digest_file(path / member) != member.rsplit("/", 1)[-1] for member in members):
                raise InvalidSetup("staged OCI blob does not match its digest")
            index = json.load(bundle.extractfile("index.json"))
        [descriptor] = [row for row in index["manifests"] if row["digest"] == digest]
        descriptor.setdefault("annotations", {})["org.opencontainers.image.ref.name"] = "staged"
        index["manifests"] = [descriptor]
        (path / "index.json").write_text(json.dumps(index))
        (path / "oci-layout").write_text('{"imageLayoutVersion":"1.0.0"}')
        archive.unlink()
        bases[digest] = name
        options.extend(("--build-context", f"{name}=oci-layout://{path}:staged"))

    def local_from(match):
        prefix, reference = match.groups()
        if "@sha256:" not in reference:
            return match[0]
        digest = reference.rsplit("@", 1)[1]
        if digest not in bases:
            raise InvalidSetup("Dockerfile base image is absent from the entry manifest")
        return prefix + bases[digest]

    dockerfiles = {}
    for name, image in entry.data["images"].items():
        if name != "nginx":
            original = entry.repo_path(image["dockerfile"])
            path = directory / f"Dockerfile.{name}"
            path.write_text(FROM.sub(local_from, original.read_text()))
            specific_ignore = original.with_name(original.name + ".dockerignore")
            if specific_ignore.is_file():
                path.with_name(path.name + ".dockerignore").write_bytes(specific_ignore.read_bytes())
            dockerfiles[name] = path
    return dockerfiles, options


@contextmanager
def isolated_builder(pin):
    name = "wb-deploy-" + os.urandom(8).hex()
    docker("buildx", "create", "--name", name, "--driver", "docker-container",
           "--driver-opt", f"image={image_reference(pin)}", "--driver-opt", "network=none",
           "--driver-opt", f'"cpuset-cpus={BUILDER_CPUS}"')
    try:
        docker("buildx", "inspect", "--bootstrap", name, timeout=120)
        placement = json.loads(docker("inspect", "--format", "{{json .HostConfig}}",
                                      f"buildx_buildkit_{name}0").stdout)
        if (placement["CpusetCpus"], placement["Memory"], placement["NetworkMode"]) != (BUILDER_CPUS, 0, "none"):
            raise InvalidSetup("cold build worker has unexpected resource placement")
        yield name
    finally:
        docker("buildx", "rm", name, timeout=120)


def cold_builds(entry, key, repetitions, pin):
    measurements = []
    entry.directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=entry.directory, prefix="cold-build-") as temporary:
        directory = Path(temporary)
        dockerfiles, options = offline_inputs(entry, directory)
        selected = None
        for number in range(1, repetitions + 1):
            export = directory / str(number)
            export.mkdir()
            with isolated_builder(pin) as builder:
                start = monotonic_ns()
                try:
                    entry.export_images(key, export, options=("--builder", builder, *options), dockerfiles=dockerfiles)
                except RuntimeFailure:
                    measurements.append({"outcome": "failed", "elapsedNS": monotonic_ns() - start})
                else:
                    measurements.append({"outcome": "success", "elapsedNS": monotonic_ns() - start})
                    selected = export
            if selected is not export:
                for archive in export.glob("*.tar"):
                    archive.unlink()
            print(f"Cold build {number}/{repetitions}: {measurements[-1]['outcome']}.", flush=True)
        # Preserve the normal runtime's pinned images if they already exist.
        current = read_json(entry.build_path) if entry.build_path.exists() else {}
        if current.get("key") != key and selected is not None:
            entry.install_images(key, selected)
    return measurements
