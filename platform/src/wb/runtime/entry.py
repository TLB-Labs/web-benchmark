from copy import copy
from hashlib import sha256
from importlib.resources import files
import json
from pathlib import Path
import os
import re
import tarfile
import tempfile
import tomllib

from wb import manifest, schema
from wb.dataset.model import REFERENCE_INSTANT
from wb.runtime.cgroups import ALLOCATIONS
from wb.runtime.host import HOST, InvalidSetup, RuntimeFailure, docker
from wb.runtime.services import digest_file, image_reference, stage_image
from wb.tuning.freeze import digest, load_receipt, receipt_path, reference
from wb.tuning.protocol import baseline, registered_value

PROFILE = "idiomatic-production"
WORKER_READY = "/run/wb-ready/ready"
SECRET_BINDINGS = {"WB_DATABASE_URL", "WB_REDIS_URL", "WB_S3_ACCESS_KEY_ID", "WB_S3_SECRET_ACCESS_KEY"}
ENTRY_METADATA = ["entries/*/entry.yaml", "entries/*/SOURCE.md"]


def encode(data):
    return json.dumps(data, sort_keys=True, separators=(",", ":")).encode()


def write_json(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        output.write(encode(data) + b"\n")
    Path(output.name).replace(path)


def read_json(path):
    return json.loads(path.read_bytes())


def ingress_files(transport):
    source = files("wb.runtime").joinpath("nginx")
    return {
        "nginx.conf": source.joinpath("nginx.conf").read_bytes(),
        "upstream.conf": source.joinpath(f"{transport}.upstream.conf").read_bytes(),
        "transport.conf": source.joinpath(f"{transport}.transport.conf").read_bytes(),
        **{
            f"problems/{status}.json": source.joinpath("problems", f"{status}.json").read_bytes()
            for status in (400, 413, 502, 504)
        },
    }


def ingress_revision(transport):
    return sha256(encode({name: sha256(data).hexdigest() for name, data in ingress_files(transport).items()})).hexdigest()


def write_ingress(transport, directory):
    # nginx runs as UID 101, so the bind-mounted tree must be readable whatever the caller's umask.
    directory.mkdir(parents=True, exist_ok=True)
    directory.chmod(0o755)
    for name, data in ingress_files(transport).items():
        path = directory / name
        for parent in reversed(path.relative_to(directory).parents[:-1]):
            (directory / parent).mkdir(exist_ok=True)
            (directory / parent).chmod(0o755)
        path.write_bytes(data)
        path.chmod(0o644)


class Entry:
    def __init__(self, root, path, allocation, state, pins):
        self.root = root
        self.path = path.parent.resolve() / path.name
        if not self.path.is_relative_to(root):
            raise InvalidSetup("entry manifest must be inside the checkout")
        self.allocation = allocation
        self.data = manifest.load_entry(self.path)
        relative = self.path.relative_to(root)
        if relative.parts[0] == "implementations" and not manifest.canonical_entry_path(relative):
            raise InvalidSetup("expected implementations/<implementation>/<entry>/entry.yaml")
        errors = list(manifest.entry_errors(self.data, relative, manifest.entry_validator()))
        if errors:
            raise InvalidSetup(f"{relative}: " + "\n".join(errors))
        self.relative = str(relative)
        self.id = f"{self.data['implementation']}/{self.data['id']}"
        self.directory = state / "entries" / self.id
        self.web = self.data["processes"]["web"]
        self.workers = self.data["processes"]["workers"]
        self.protocol = self.web["protocol"]
        self.resources = self.data["resources"][PROFILE][allocation]
        self.pins = pins
        self.redis = self.data["services"]["redis"]
        self.build_path = self.directory / "build.json"
        self.port = 18081 if self.protocol == "http" else 19000
        self.registration = self.data["tuning"][PROFILE][allocation]
        fixed = self.resources["fixedSettings"]
        self.receipt_path = receipt_path(root, self.id, PROFILE, allocation)
        if not self.receipt_path.resolve().is_relative_to(root):
            raise InvalidSetup("frozen configuration receipt must be inside the checkout")
        self.receipt = load_receipt(self.receipt_path, self.id, PROFILE, allocation, self.registration, fixed)
        legacy = self.registration["frozen"]
        if self.receipt and legacy:
            raise InvalidSetup("remove the inline frozen values before registering an equal tuning sweep")
        self.tuning_values = None
        self.values = self.receipt[0]["values"] if self.receipt else baseline(self.registration) | fixed | (
            legacy["values"] if legacy else {}
        )

        nginx = self.data["images"]["nginx"]
        if image_reference(nginx) != image_reference(pins["nginx"]):
            raise InvalidSetup("entry nginx does not match platform/services.lock.toml")
        if nginx["configRevision"] != ingress_revision(self.protocol):
            raise InvalidSetup(f"entry nginx configRevision must match {ingress_revision(self.protocol)}")
        if self.resources["webReplicas"] != 1:
            raise InvalidSetup("the fixed host-network upstream port supports one web process supervisor")

    def with_tuning_values(self, values):
        if self.receipt or self.registration["frozen"]:
            raise InvalidSetup("changes to the frozen configuration are refused")
        knobs = self.registration["knobs"]
        if values.keys() != knobs.keys() or any(not registered_value(knob, values[key]) for key, knob in knobs.items()):
            raise InvalidSetup("tuning trial has unregistered knob values")
        trial = copy(self)
        trial.tuning_values = values
        trial.values = values | self.resources["fixedSettings"]
        return trial

    def freeze_reference(self):
        if self.receipt is None:
            raise InvalidSetup(f"{self.id}/{self.allocation} needs a frozen configuration from wb freeze")
        return reference(self.receipt)

    def deployment_sha256(self, build):
        # Scope settings to the allocation. Git commit and review metadata
        # can change when the frozen configuration is reviewed.
        inputs = {
            "entry": self.id,
            "profile": PROFILE,
            "allocation": self.allocation,
            "resources": self.resources,
            "buildKey": build["key"],
            "images": {name: {key: image[key] for key in ("image", "config")} for name, image in build["images"].items()},
            "services": self.pins,
            "caps": ALLOCATIONS[self.allocation],
        }
        rules = self.root / "platform/src/wb"
        paths = [
            *(rules / "runtime").rglob("*.py"), rules / "schema.py",
            *(self.root / "platform" / name for name in ("uv.lock", "toolchain.lock.toml")),
            *schema.migration_paths(self.root), self.root / "schema/index-overlays/v1.json",
            *(self.repo_path(item["file"]) for item in self.data["bookkeeping"]["rowLevelSecurity"]),
        ]
        inputs["files"] = {str(path.relative_to(self.root)): digest_file(path) for path in paths}
        return digest(inputs)

    def verify_frozen_build(self, build):
        if self.receipt and self.receipt[0]["deploymentSha256"] != self.deployment_sha256(build):
            raise InvalidSetup(f"deployed inputs differ from the frozen configuration for {self.id}/{self.allocation}")

    def repo_path(self, relative):
        path = (self.root / relative).resolve(strict=True)
        if not path.is_relative_to(self.root):
            raise InvalidSetup(f"{relative} is outside the checkout")
        return path

    def environment(self, role, bindings, worker=None, *, admin_url=None, redact=False):
        selected = self.data["environment"][role]
        if worker is not None:
            selected = selected[worker]
        available = {
            **bindings, "WB_LISTEN_HOST": HOST, "WB_LISTEN_PORT": str(self.port),
            "WB_BUSINESS_NOW": REFERENCE_INSTANT,
        }
        if admin_url is not None:
            available["WB_DATABASE_URL"] = admin_url
        if worker is not None:
            available["WB_WORKER_READY_FILE"] = WORKER_READY
            if "WB_WORKER_READY_FILE" not in selected["bindings"]:
                raise InvalidSetup(f"worker {worker} must request WB_WORKER_READY_FILE")
        env = {}
        for name in selected["bindings"]:
            if name not in available:
                raise InvalidSetup(f"{role} binding {name} is unavailable")
            env[name] = None if redact and name in SECRET_BINDINGS else available[name]

        for name, setting in selected["settings"].items():
            key = setting["value"]
            match setting["kind"]:
                case "literal":
                    env[name] = key
                case "frozen":
                    if key not in self.values:
                        raise InvalidSetup(f"{role} setting {name} references an undefined setting")
                    value = self.values[key]
                    env[name] = value if isinstance(value, str) else json.dumps(value)
                case "secret":
                    reference = f"WB_SECRET_{key.upper().replace('-', '_')}"
                    if redact:
                        env[name] = None
                        continue
                    if not os.environ.get(reference):
                        raise InvalidSetup(f"environment variable {reference} is required")
                    env[name] = os.environ[reference]
        return env

    def build_key(self):
        inputs = self.data["build"]
        artifacts = tomllib.loads(self.repo_path(inputs["artifactLock"]).read_text())["artifacts"]
        for path, expected in artifacts.items():
            if not re.fullmatch("[0-9a-f]{64}", expected) or digest_file(self.repo_path(path)) != expected:
                raise InvalidSetup(f"staged artifact {path} does not match its locked SHA-256")
        required = [
            *inputs["dependencyManifests"], *inputs["dependencyLocks"], inputs["toolchainLock"],
            inputs["artifactLock"], *self.data["bookkeeping"]["migrationInputs"],
        ]
        digests = {path: digest_file(self.repo_path(path)) for path in required}
        for name, image in self.data["images"].items():
            if name == "nginx":
                continue
            context = self.repo_path(image["context"])
            dockerfile = self.repo_path(image["dockerfile"])
            digests[image["dockerfile"]] = digest_file(dockerfile)
            ignore = context / ".dockerignore"
            # Exclude changing review metadata only when the build context
            # guarantees these exact paths are excluded by Docker as well.
            omit_metadata = (
                not dockerfile.with_name(dockerfile.name + ".dockerignore").exists()
                and ignore.is_file() and ignore.read_text().splitlines()[-len(ENTRY_METADATA):] == ENTRY_METADATA
            )
            paths = []
            for directory, dirs, filenames in context.walk():
                dirs[:] = sorted(set(dirs) - {".git", ".venv"})
                for child in sorted(filenames):
                    path = directory / child
                    relative = path.relative_to(context)
                    if (omit_metadata and len(relative.parts) == 3 and relative.parts[0] == "entries"
                            and f"entries/*/{path.name}" in ENTRY_METADATA):
                        continue
                    if path.is_symlink():
                        paths.append((str(path.relative_to(context)), "symlink", os.readlink(path)))
                    elif path.is_file():
                        paths.append((str(path.relative_to(context)), path.stat().st_mode & 0o777, digest_file(path)))
            digests[name] = sha256(encode(paths)).hexdigest()
        entry = {key: value for key, value in self.data.items() if key not in ("review", "resources", "tuning")}
        return sha256(encode({"entry": entry, "inputs": digests})).hexdigest()

    def build(self, *, ci_cache=False):
        key = self.build_key()
        self.directory.mkdir(parents=True, exist_ok=True)
        if self.build_path.exists():
            record = read_json(self.build_path)
            if record["key"] == key:
                self.built_images(key)
                return
        if self.receipt:
            raise InvalidSetup("restore the retained OCI archives and build receipt for the frozen configuration")
        for pin in self.data["build"]["baseImages"].values():
            stage_image(image_reference(pin))
        with tempfile.TemporaryDirectory(dir=self.directory) as directory:
            self.export_images(key, Path(directory), ci_cache=ci_cache)
            self.install_images(key, Path(directory))

    def export_images(self, key, staging, *, options=(), dockerfiles=None, ci_cache=False):
        for name, image in self.data["images"].items():
            if name == "nginx":
                continue
            export = staging / f"{name}.tar"
            reference = f"wb-local/{self.id}/{name}:{key[:20]}"
            build_args = [arg for k, v in image["args"].items() for arg in ("--build-arg", f"{k}={v}")]
            dockerfile = dockerfiles[name] if dockerfiles is not None else self.repo_path(image["dockerfile"])
            cache = ()
            if ci_cache:
                # Share a namespace across entries that build the same target.
                # BuildKit keys each layer by its command and content inputs,
                # including the pinned base and files actually consumed.
                recipe = sha256(encode([
                    image["context"], image["dockerfile"], image["target"], image["args"], digest_file(dockerfile),
                ])).hexdigest()
                scope = f"type=gha,scope=wb-amd64-{recipe},timeout=2m"
                cache = ("--cache-from", scope, "--cache-to", f"{scope},mode=max,ignore-error=true")
            docker(
                "buildx", "build", "--platform=linux/amd64", "--network=none", "--provenance=false",
                "--sbom=false", "--output", f"type=oci,name={reference},dest={export}",
                "--target", image["target"], "--file", dockerfile,
                *options, *cache, *build_args, self.repo_path(image["context"]), timeout=1800,
            )

    def install_images(self, key, staging):
        records = {}
        for name in self.data["images"]:
            if name == "nginx":
                continue
            export = staging / f"{name}.tar"
            manifest_digest, config_digest = oci_digests(export)
            # Keep a previous receipt usable until its replacement is complete.
            checksum = digest_file(export)
            archive = f"{name}-{key}-{checksum[:12]}.oci.tar"
            records[name] = {"image": manifest_digest, "config": config_digest, "archive": archive, "sha256": checksum}
            docker("load", "--input", export, timeout=600)
            docker("image", "inspect", manifest_digest)
            export.replace(self.directory / archive)
        write_json(self.build_path, {"key": key, "images": records})
        # Archive names carry a checksum, so remove those the new receipt no longer references.
        current = {record["archive"] for record in records.values()}
        for stale in self.directory.glob("*.oci.tar"):
            if stale.name not in current:
                stale.unlink()

    def built_images(self, key=None, *, load=True):
        if not self.build_path.exists():
            raise RuntimeFailure("run wb build for this entry first")
        record = read_json(self.build_path)
        if record["key"] != (key if key is not None else self.build_key()):
            raise InvalidSetup("entry build inputs changed; run wb build again")
        self.verify_frozen_build(record)
        for image in record["images"].values():
            archive = self.directory / image["archive"]
            if digest_file(archive) != image["sha256"]:
                raise InvalidSetup(f"OCI archive {archive.name} does not match its receipt")
            if load and docker("image", "inspect", image["image"], check=False).returncode:
                docker("load", "--input", archive, timeout=600)
                docker("image", "inspect", image["image"])
        return record


def oci_manifest(bundle, digest=None):
    index = json.load(bundle.extractfile("index.json"))
    if digest is None:
        [descriptor] = index["manifests"]
        digest = descriptor["digest"]
    elif not any(row["digest"] == digest for row in index["manifests"]):
        raise InvalidSetup("OCI archive omits the pinned image manifest")
    data = bundle.extractfile(f"blobs/sha256/{digest.removeprefix('sha256:')}").read()
    if digest != f"sha256:{sha256(data).hexdigest()}":
        raise InvalidSetup("OCI export contains an invalid manifest digest")
    return digest, json.loads(data)


def oci_digests(archive):
    with tarfile.open(archive) as bundle:
        digest, image = oci_manifest(bundle)
    return digest, image["config"]["digest"]
