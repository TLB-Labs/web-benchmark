import os
import stat

from wb.runtime.entry import ingress_files, write_ingress


def test_ingress_tree_is_readable_under_a_private_umask(tmp_path):
    previous = os.umask(0o077)
    try:
        write_ingress("http", tmp_path / "nginx")
    finally:
        os.umask(previous)
    root = tmp_path / "nginx"
    for path in [root, *root.rglob("*")]:
        mode = stat.S_IMODE(path.stat().st_mode)
        assert mode == (0o755 if path.is_dir() else 0o644), path
    assert {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()} == set(ingress_files("http"))
