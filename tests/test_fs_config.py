from pathlib import Path

from ziro.core.config import load_fs_config
from ziro.fs.models import FsConfig


def test_defaults_feature_on():
    cfg = FsConfig()
    assert cfg.enabled is True
    assert cfg.confine is True
    assert ".git" in cfg.ignore_dirs


def test_load_missing_file_returns_defaults():
    cfg = load_fs_config(Path("does-not-exist.yaml"))
    assert isinstance(cfg, FsConfig)
    assert cfg.enabled is True


def test_load_yaml_overrides(tmp_path):
    p = tmp_path / "fs_policy.yaml"
    p.write_text("enabled: false\nmax_read_lines: 50\n")
    cfg = load_fs_config(p)
    assert cfg.enabled is False
    assert cfg.max_read_lines == 50
