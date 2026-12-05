"""Print the CI smoke matrix for the entries a change can affect.

Usage: affected_entries.py [--core-only] [CHANGED_FILE...]. With no arguments, or when a
change touches shared code, every entry is selected. Changes under one
implementation select that implementation's entries, which share its source.
Documentation-only and results-site-only changes select none, as do
Markdown files under an implementation and entry manifest edits confined
to the top-level review block, which never reach an image or runtime.
Set BASE to the base commit so manifest edits can be compared.
Daily scheduled runs use --core-only. Weekly and manual runs use all shards.
"""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess

DOCS = {"README.md", "LICENSE", "GLOSSARY.md", "RUNBOOK.md", "AGENTS.md"}
# The static results site reads publications only and never affects an entry.
DOC_DIRS = ("docs/", "assets/", "site/")
FAULT_SHARDS = ("recovery", "attempt-limits")
MUTANT_REFERENCE = {"implementation": "laravel", "entry": "php-fpm"}

# Limit core-only selection to web-only modules and offline platform tests or
# analysis. Unknown paths, shared dependencies and runtime configuration may
# affect a fault case, so they retain the long shards.
WEB_ONLY = re.compile(
    r"implementations/(?:"
    r"(?:go|gin)/internal/api/(?:dashboard|identity|memberships?|organisation|roles?)\.go|"
    r"(?:axum|laravel-rust)/src/directory/[^/]+\.rs|"
    r"(?:django/directory|fastapi/wb_fastapi/directory)/[^/]+\.py|"
    r"laravel-go/app/directory/[^/]+\.go|"
    r"loco/src/controllers/(?:customers|dashboard|identity|memberships|organisations|projects|roles)\.rs|"
    r"(?:laravel/app/Http/Controllers|symfony/src/Controller)/"
    r"(?:Customer|Dashboard|Identity|Me|Membership|Organisation|Project|Registration|Role|Session)Controller\.php"
    r")"
)
OFFLINE_PLATFORM = "platform/tests/test_"


def entries():
    found = ({"implementation": path.parts[1], "entry": path.parts[3]}
             for path in Path("implementations").glob("*/entries/*/entry.yaml"))
    return sorted(found, key=lambda item: (item["implementation"], item["entry"]))


def without_review(text):
    """Return manifest text without its top-level review block."""
    kept, skipping = [], False
    for line in text.splitlines():
        if line and not line[0].isspace() and not line.startswith("#"):
            skipping = line.startswith("review:")
        if not skipping:
            kept.append(line)
    return kept


def review_only(name, base):
    if not base or not name.endswith("/entry.yaml"):
        return False
    try:
        before = subprocess.run(["git", "show", f"{base}:{name}"], capture_output=True, text=True, check=True).stdout
        after = Path(name).read_text()
    except (subprocess.CalledProcessError, OSError):
        return False
    return without_review(before) == without_review(after)


def relevant(changed, base):
    for name in changed:
        if name in DOCS or name.startswith(DOC_DIRS):
            continue
        if name.startswith("implementations/") and (name.endswith(".md") or review_only(name, base)):
            continue
        yield name


def select(changed, base=None):
    every = entries()
    if not changed:
        return every
    implementations = set()
    for name in relevant(changed, base):
        parts = name.split("/")
        if parts[0] == "implementations" and len(parts) > 2:
            implementations.add(parts[1])
            continue
        return every
    return [item for item in every if item["implementation"] in implementations]


def matrices(changed, base, *, core_only=False):
    selected = select(changed, base)
    # Prefer the established reference when it is already in the matrix. For
    # PRs without entry smoke, run just the five clean and mutated cases.
    unscoped = [item for item in selected if not (
        Path("implementations") / item["implementation"] / "entries" / item["entry"] / "compliance-scope.txt"
    ).exists()]
    reference = MUTANT_REFERENCE if MUTANT_REFERENCE in unscoped or not unscoped else unscoped[0]
    targets = selected if reference in selected else [*selected, reference]
    shared_faults = not changed
    implementation_faults = set()
    for name in relevant(changed, base):
        if WEB_ONLY.fullmatch(name) or name.startswith(OFFLINE_PLATFORM):
            continue
        if name.startswith("implementations/"):
            implementation_faults.add(name.split("/")[1])
        else:
            shared_faults = True

    builds, smoke = [], []
    for item in targets:
        implementation, entry = item["implementation"], item["entry"]
        target = {"name": f"{implementation}-{entry}", "entry": f"{implementation}/entries/{entry}",
                  "id": f"{implementation}/{entry}"}
        builds.append(target)
        shards = ["core"] if item in selected else ["mutants"]
        if not core_only and item in selected and (shared_faults or implementation in implementation_faults):
            shards.extend(FAULT_SHARDS)
        smoke.extend(
            target | {"shard": shard, "mutants": item == reference and shard in {"core", "mutants"}}
            for shard in shards
        )
    return {"entries": builds, "smoke": smoke}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-only", action="store_true")
    parser.add_argument("changed", nargs="*")
    args = parser.parse_args()
    outputs = matrices(args.changed, os.environ.get("BASE"), core_only=args.core_only)
    for name, matrix in outputs.items():
        print(f"{name}={json.dumps(matrix, separators=(',', ':'))}")


if __name__ == "__main__":
    main()
