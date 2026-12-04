"""Stage a verified-by-checksum results catalog for a plain file server."""

import argparse
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from ruamel.yaml import YAML

from wb.results.export import git
from wb.results.format import VERSION, check_file, json_file, require, safe_child, write_json
from wb.results.publication import registry
from wb.results.publication import catalog as write_catalog
from wb.results.redact import entry_pins
from wb.results.release import download

ROOT = Path(__file__).resolve().parents[2]
BROWSER_RECORDS = {"summary", "campaign", "condition", "attempt", "phase", "attempt-index", "gates", "prices"}
SITE_FILES = ("index.html", "site.css", "app.mjs", "data.mjs", "views.mjs", "evidence.mjs", "ratios.mjs", "verify.sh")


def inventory(root, commit):
    records = {}
    yaml = YAML(typ="safe")
    paths = git(root, "ls-tree", "-r", "--name-only", commit, "--", "implementations").decode().splitlines()
    for path in paths:
        parts = Path(path).parts
        if len(parts) != 5 or parts[2] != "entries" or parts[-1] != "entry.yaml":
            continue
        body = git(root, "show", f"{commit}:{path}")
        entry = yaml.load(body)
        review = entry["review"]
        records[f"{parts[1]}/{parts[3]}"] = {
            "manifest": path, "manifestSha256": sha256(body).hexdigest(),
            "pins": entry_pins(entry), "sourceRecord": entry["sourceRecord"],
            "review": {key: review[key] for key in ("kind", "status", "record", "scope", "findings") if key in review},
            "allocations": list(entry["resources"]["idiomatic-production"]),
        }
    return records


def stage_asset(destination, asset, local):
    target = safe_child(destination, f"assets/{asset['release']}/{asset['name']}")
    target.parent.mkdir(parents=True, exist_ok=True)
    if asset["locator"].startswith("https://"):
        download(asset, target)
    else:
        require(local is not None, "local result publications require --assets")
        source = safe_child(local, f"{asset['release']}/{asset['name']}")
        if not source.is_file():
            source = safe_child(local, asset["name"])
        copyfile(source, target)
        check_file(target, asset)


def assemble(root, registry_dir, local, output, source_url):
    require(not output.exists() and not output.is_symlink(), "output must be a new directory")
    manifests, corrections = registry(registry_dir)
    indexed = {manifest["id"]: manifest for manifest in manifests}
    catalog_file = registry_dir / "catalog.json"
    catalog = json_file(catalog_file) if catalog_file.is_file() else {"formatVersion": VERSION, "publications": []}
    output.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=output.parent, prefix=".results-site-") as temp:
        stage = Path(temp) / "site"
        stage.mkdir()
        require(catalog == json_file(write_catalog(stage, manifests, corrections)),
                "catalog does not match the v1 registry")
        commit = git(root, "rev-parse", "HEAD").decode().strip()
        catalog["site"] = {"sourceUrl": source_url.rstrip("/"), "sourceCommit": commit, "inventory": inventory(root, commit)}
        for name in SITE_FILES:
            copyfile(root / "site" / name, stage / name)
        for edition in catalog["publications"]:
            if edition["status"] == "withdrawn":
                continue
            identity = edition["id"]
            manifest = indexed[identity]
            require(edition["manifest"] == f"manifests/{identity}.json"
                    and edition["summary"] in manifest["assets"], "catalog links differ from publication manifest")
            target = safe_child(stage, edition["manifest"])
            target.parent.mkdir(exist_ok=True)
            copyfile(registry_dir / edition["manifest"], target)
            checksums = []
            for asset in manifest["assets"]:
                if asset["role"] in BROWSER_RECORDS or not asset["locator"].startswith("https://"):
                    stage_asset(stage, asset, local)
                checksums.append(f"{asset['sha256']}  {asset['name']}\n")
            target.with_suffix(".sha256").write_text("".join(checksums), encoding="utf-8")
        write_json(stage / "catalog.json", catalog)
        stage.rename(output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--registry", type=Path, required=True, help="publication registry containing catalog.json")
    parser.add_argument("--assets", type=Path, help="release asset directory for local publications")
    parser.add_argument("--output", type=Path, required=True, help="new directory to serve or copy to a static host")
    parser.add_argument("--source-url", default="https://github.com/TLB-Labs/web-benchmark",
                        help="GitHub repository URL for commit-pinned source links (set this for forks)")
    args = parser.parse_args()
    try:
        assemble(ROOT, args.registry.resolve(), args.assets.resolve() if args.assets else None,
                 args.output.absolute(), args.source_url)
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"assemble-site: {error}\n")
    print(f"Assembled {args.output}")


if __name__ == "__main__":
    main()
