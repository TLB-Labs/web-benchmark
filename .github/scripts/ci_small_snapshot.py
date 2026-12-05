"""Locate or prepare the entry-neutral Small snapshot for hosted smoke."""

import argparse
import os
from pathlib import Path

from wb.dataset.model import DEFAULT_REVISION
from wb.runtime import snapshots
from wb.runtime.entry import read_json
from wb.runtime.host import RuntimeFailure, check_host
from wb.runtime.lifecycle import Lifecycle, transition_lock
from wb.runtime.services import image_reference, stage_image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("path", "prepare"))
    args = parser.parse_args()
    if os.environ.get("GITHUB_ACTIONS") != "true":
        parser.error("this snapshot producer runs in GitHub Actions")

    runtime = Lifecycle(Path.cwd(), Path(os.environ["WB_STATE_DIR"]).resolve(), ci_without_slice=True)
    selection = {"scale": "small", "revision": DEFAULT_REVISION, "smoke": False}
    canonical = snapshots.shared_directory(runtime, **selection) / "canonical"
    if args.action == "path":
        print(canonical.relative_to(runtime.state))
        return

    with transition_lock():
        if runtime.active.exists():
            raise RuntimeFailure("stop the active runtime before preparing")
        if not canonical.is_dir():
            check_host(ci_without_slice=True)
            for name in (*snapshots.CANONICAL_SERVICES, "nginx"):
                stage_image(image_reference(runtime.pins[name]))
        canonical, _ = snapshots.ensure_canonical(runtime, **selection)
        runtime.verify_snapshot(canonical, read_json(canonical / "receipt.json"))


if __name__ == "__main__":
    main()
