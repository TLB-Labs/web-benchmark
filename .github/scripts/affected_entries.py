"""Print the CI smoke matrix for the entries a change can affect.

Usage: affected_entries.py [CHANGED_FILE...]. With no arguments, or when a
change touches shared code, every entry is selected. Changes under one
implementation select that implementation's entries, which share its source.
Documentation-only and results-site-only changes select none, as do
Markdown files under an implementation and entry manifest edits confined
to the top-level review block, which never reach an image or runtime.
Set BASE to the base commit so manifest edits can be compared.
"""

import json
import os
from pathlib import Path
import subprocess
import sys

DOCS = {"README.md", "LICENSE", "GLOSSARY.md", "RUNBOOK.md", "AGENTS.md"}
# The static results site reads publications only and never affects an entry.
DOC_DIRS = ("docs/", "assets/", "site/")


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


def select(changed, base=None):
    every = entries()
    if not changed:
        return every
    implementations = set()
    for name in changed:
        if name in DOCS or name.startswith(DOC_DIRS):
            continue
        parts = name.split("/")
        if parts[0] == "implementations" and len(parts) > 2:
            if not name.endswith(".md") and not review_only(name, base):
                implementations.add(parts[1])
            continue
        return every
    return [item for item in every if item["implementation"] in implementations]


def main():
    matrix = [
        {
            "name": f"{item['implementation']}-{item['entry']}",
            "entry": f"{item['implementation']}/entries/{item['entry']}",
            "id": f"{item['implementation']}/{item['entry']}",
        }
        for item in select([line for line in sys.argv[1:] if line], os.environ.get("BASE"))
    ]
    print(json.dumps(matrix, separators=(",", ":")))


if __name__ == "__main__":
    main()
