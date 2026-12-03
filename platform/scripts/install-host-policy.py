"""Install runtime slice authorization for one Web Benchmark operator."""

import argparse
import json
import os
from pathlib import Path
import pwd
import stat
import tempfile

HELPER = Path("/usr/local/libexec/wb-attempt-slice")
RULE = Path("/etc/polkit-1/rules.d/49-web-benchmark.rules")
SOURCE = Path(__file__).resolve().parents[1] / "src/wb/runtime/slice_helper.py"


def policy(user):
    return f"""// Installed by Web Benchmark for one operator.
polkit.addRule(function(action, subject) {{
    if (action.id === "org.freedesktop.policykit.exec" &&
        action.lookup("program") === {json.dumps(str(HELPER))} &&
        subject.user === {json.dumps(user)}) {{
        return polkit.Result.YES;
    }}
}});
""".encode()


def install_file(path, contents, mode):
    parent = path.parent.stat()
    if parent.st_uid != 0 or parent.st_mode & 0o022:
        raise ValueError(f"expected a root-owned directory without group or other write access: {path.parent}")
    try:
        info = path.lstat()
    except FileNotFoundError:
        pass
    else:
        if (
            stat.S_ISREG(info.st_mode) and info.st_uid == 0 and stat.S_IMODE(info.st_mode) == mode
            and path.read_bytes() == contents
        ):
            return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(contents)
            output.flush()
            os.fchmod(output.fileno(), mode)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--user", required=True, help="Existing, unprivileged benchmark operator")
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.error("run the reviewed installer once with sudo")
    try:
        account = pwd.getpwnam(args.user)
        if account.pw_uid == 0:
            raise ValueError("choose an unprivileged benchmark operator")
        HELPER.parent.mkdir(mode=0o755, exist_ok=True)
        install_file(HELPER, SOURCE.read_bytes(), 0o755)
        install_file(RULE, policy(account.pw_name), 0o644)
    except (KeyError, OSError, ValueError) as error:
        parser.exit(1, f"host policy installation failed: {error}\n")
    print(f"Installed {HELPER} and {RULE} for {account.pw_name}.")


if __name__ == "__main__":
    main()
