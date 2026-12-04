import os
import re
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


def test_http_upstream_idle_timeout_is_shorter_than_app_server_keepalive():
    # Uvicorn and Gunicorn close idle connections after 5 s by default. With
    # proxy_next_upstream off, nginx reusing a connection the server is closing
    # returns an intermittent 502, so nginx must give up idle connections first.
    upstream = ingress_files("http")["upstream.conf"].decode()
    timeouts = re.findall(r"^\s*keepalive_timeout\s+(\d+)s;", upstream, re.MULTILINE)
    assert len(timeouts) == 1
    assert int(timeouts[0]) < 5
