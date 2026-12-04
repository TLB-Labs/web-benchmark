"""Print the CI smoke matrix for the entries a change can affect.

Usage: affected_entries.py [CHANGED_FILE...]. With no arguments, or when a
change touches shared code, every entry is selected. Changes under one
implementation select that implementation's entries, which share its source.
Documentation-only and results-site-only changes select none.
"""

import json
from pathlib import Path
import sys

DOCS = {"README.md", "LICENSE", "GLOSSARY.md", "RUNBOOK.md", "AGENTS.md"}
# The static results site reads publications only and never affects an entry.
DOC_DIRS = ("docs/", "assets/", "site/")


def entries():
    found = ({"implementation": path.parts[1], "entry": path.parts[3]}
             for path in Path("implementations").glob("*/entries/*/entry.yaml"))
    return sorted(found, key=lambda item: (item["implementation"], item["entry"]))


def select(changed):
    every = entries()
    if not changed:
        return every
    implementations = set()
    for name in changed:
        if name in DOCS or name.startswith(DOC_DIRS):
            continue
        parts = name.split("/")
        if parts[0] == "implementations" and len(parts) > 2:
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
        for item in select([line for line in sys.argv[1:] if line])
    ]
    print(json.dumps(matrix, separators=(",", ":")))


if __name__ == "__main__":
    main()
