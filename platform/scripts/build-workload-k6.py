#!/usr/bin/env python3
"""Rebuild the instrumented Linux amd64 k6 with vendored dependencies."""

import argparse
from hashlib import file_digest
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import tomllib


def run(*args, **options):
    return subprocess.check_output(args, text=True, **options).strip()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory for the runner and fixture binaries")
    args = parser.parse_args()
    platform = Path(__file__).resolve().parents[1]
    pins = tomllib.loads((platform / "k6/lock.toml").read_text())
    output = args.output.absolute()
    output.mkdir()
    try:
        with tempfile.TemporaryDirectory(prefix="wb-k6-") as temporary:
            work = Path(temporary)
            source = work / "k6"
            run("git", "-c", "advice.detachedHead=false", "clone", "--quiet", "--depth", "1", "--branch", pins["tag"], pins["source"], str(source))
            if run("git", "rev-parse", "HEAD", cwd=source) != pins["commit"]:
                raise ValueError("k6 source commit differs from the lock")
            run("git", "apply", "--unidiff-zero", str(platform / "k6/executor.patch"), cwd=source)
            for source_name, target_dir in (("trace.go", "lib/wbtrace"), ("module.go", "internal/js/modules/k6/wb")):
                destination = source / target_dir
                destination.mkdir()
                shutil.copyfile(platform / "k6" / source_name, destination / source_name)
            shutil.copyfile(platform / "k6/fixture.go", source / "wbfixture.go")
            (work / "cache").mkdir()
            # Building consumes at most two logical CPUs. The result is independent
            # of the staging and output paths and uses no network on build steps.
            command = (
                "docker", "run", "--rm", "--network", "none", "--platform", "linux/amd64", "--cpus", "2",
                "--memory", "4g", "--user", f"{os.getuid()}:{os.getgid()}",
                "-e", "GOCACHE=/cache", "-e", "CGO_ENABLED=0", "-e", "GOTOOLCHAIN=local", "-e", "GOMAXPROCS=2",
                "-v", f"{source}:/src", "-v", f"{output}:/out", "-v", f"{work / 'cache'}:/cache",
                "-w", "/src", pins["goImage"], "go", "build", "-p", "2", "-mod=vendor", "-trimpath",
                "-buildvcs=false", "-ldflags=-buildid=",
            )
            run(*command, "-o", "/out/k6-wb", "main.go")
            run(*command, "-o", "/out/wb-fixture", "wbfixture.go")
            for name, key in (("k6-wb", "binarySha256"), ("wb-fixture", "fixtureSha256")):
                with (output / name).open("rb") as file:
                    actual = file_digest(file, "sha256").hexdigest()
                if actual != pins[key]:
                    raise ValueError(f"{name}: expected {pins[key]}, rebuilt {actual}")
                print(f"{actual}  {output / name}")
    except BaseException:
        shutil.rmtree(output)
        raise


if __name__ == "__main__":
    main()
