"""Use the frozen baseline values with a source build in a hosted checkout."""

import argparse
import os
from pathlib import Path

from wb.runtime.entry import Entry, write_json
from wb.runtime.lifecycle import Lifecycle
from wb.tuning.freeze import digest


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("entry", type=Path)
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("this source build uses a disposable GitHub Actions checkout")

    runtime = Lifecycle(Path.cwd(), Path(os.environ["WB_STATE_DIR"]).resolve())
    entry = Entry(runtime.root, runtime.root / args.entry, "baseline", runtime.state, runtime.pins)
    if entry.receipt is None:
        return

    # The hosted images come from source. Keep the settings but leave the
    # deployment binding to the benchmark host and its retained images.
    entry.registration["frozen"] = {
        "values": entry.values,
        "argvSha256": digest(entry.data["processes"]),
        "configSha256": digest(entry.values),
    }
    write_json(entry.path, entry.data)
    entry.receipt_path.unlink()


if __name__ == "__main__":
    main()
