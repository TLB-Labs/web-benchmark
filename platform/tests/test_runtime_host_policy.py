from pathlib import Path
import runpy
import stat
from types import SimpleNamespace

import pytest

INSTALLER = Path(__file__).resolve().parents[1] / "scripts/install-host-policy.py"


def test_installer_replaces_its_file_once(monkeypatch, tmp_path):
    install_file = runpy.run_path(str(INSTALLER))["install_file"]
    destination = tmp_path / "policy.rules"
    unrelated = tmp_path / "unrelated"
    unrelated.write_text("keep")
    destination.symlink_to(unrelated)
    real_stat = Path.stat
    real_lstat = Path.lstat

    def simulate_root(path, **kwargs):
        info = real_stat(path, **kwargs)
        if path in (tmp_path, destination):
            return SimpleNamespace(st_uid=0, st_mode=info.st_mode)
        return info

    def simulate_root_lstat(path):
        info = real_lstat(path)
        return SimpleNamespace(st_uid=0, st_mode=info.st_mode) if path == destination else info

    monkeypatch.setattr(Path, "stat", simulate_root)
    monkeypatch.setattr(Path, "lstat", simulate_root_lstat)
    install_file(destination, b"policy", 0o644)
    installed = real_stat(destination)
    assert stat.S_IMODE(installed.st_mode) == 0o644
    assert not destination.is_symlink()
    assert destination.read_bytes() == b"policy"
    assert unrelated.read_text() == "keep"
    install_file(destination, b"policy", 0o644)
    assert real_stat(destination).st_ino == installed.st_ino


def test_installer_refuses_an_untrusted_directory(monkeypatch, tmp_path):
    install_file = runpy.run_path(str(INSTALLER))["install_file"]
    monkeypatch.setattr(Path, "stat", lambda *_: SimpleNamespace(st_uid=0, st_mode=stat.S_IFDIR | 0o775))
    with pytest.raises(ValueError, match="without group or other write access"):
        install_file(tmp_path / "policy.rules", b"policy", 0o644)
