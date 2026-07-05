"""F19a — three-root model (PACKAGE_ROOT / WORKSPACE_ROOT / USER_ROOT).

The resolver *functions* re-read the environment on every call (no import-time
caching) so a test can `monkeypatch.setenv` and observe the effect. The module
constants (`DATA_DIR`, `MODELS_DIR`, `WORKSPACE_ROOT`, `USER_ROOT`) are
import-time snapshots and are asserted only for their dev-checkout value.

Dev-checkout invariant: this repo has a `pyproject.toml` at PACKAGE_ROOT, so
with no env overrides every root collapses to the repo root — F19a is a
zero-behavior-change refactor in a dev checkout.
"""
from __future__ import annotations

from pathlib import Path

from app.core import paths


def test_package_root_is_repo_root() -> None:
    # parents[2] of app/core/paths.py == repo root, and it holds pyproject.toml.
    assert (paths.PACKAGE_ROOT / "pyproject.toml").is_file()
    assert paths.APP_DIR == paths.PACKAGE_ROOT / "app"


def test_project_root_is_package_root_alias() -> None:
    # 26 importers still reach for PROJECT_ROOT; it must equal the bundled root.
    assert paths.PROJECT_ROOT == paths.PACKAGE_ROOT


def test_is_dev_checkout_true_here() -> None:
    assert paths._is_dev_checkout() is True


def test_dev_checkout_collapses_all_roots(monkeypatch) -> None:
    monkeypatch.delenv("ZIRO_HOME", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    assert paths.resolve_workspace_root() == paths.PACKAGE_ROOT
    assert paths.resolve_workspace_data_dir() == paths.PACKAGE_ROOT / "data"
    assert paths.resolve_user_data_dir() == paths.PACKAGE_ROOT / "data"
    assert paths.resolve_models_dir() == paths.PACKAGE_ROOT / "data" / "models"


def test_ziro_home_redirects_user_data(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "userhome"
    monkeypatch.setenv("ZIRO_HOME", str(home))
    # Per-user sinks follow the user, even in a dev checkout.
    assert paths.resolve_user_data_dir() == home.resolve()
    assert paths.resolve_models_dir() == home.resolve() / "models"
    # Per-project data is NOT redirected by ZIRO_HOME.
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    assert paths.resolve_workspace_data_dir() == paths.PACKAGE_ROOT / "data"


def test_ziro_workspace_redirects_project_data(monkeypatch, tmp_path: Path) -> None:
    ws = tmp_path / "proj"
    monkeypatch.setenv("ZIRO_WORKSPACE", str(ws))
    assert paths.resolve_workspace_root() == ws.resolve()
    # Per-project data lands under the workspace's .ziro/data.
    assert paths.resolve_workspace_data_dir() == ws.resolve() / ".ziro" / "data"
    # Per-user data is NOT redirected by ZIRO_WORKSPACE.
    monkeypatch.delenv("ZIRO_HOME", raising=False)
    assert paths.resolve_user_data_dir() == paths.PACKAGE_ROOT / "data"


def test_user_root_honors_ziro_home(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "h"
    monkeypatch.setenv("ZIRO_HOME", str(home))
    assert paths.resolve_user_root() == home.resolve()
    monkeypatch.delenv("ZIRO_HOME", raising=False)
    assert paths.resolve_user_root() == Path.home() / ".ziro"


def test_fs_tools_anchor_to_workspace_root() -> None:
    # Confinement re-anchored from PROJECT_ROOT to WORKSPACE_ROOT (C2).
    from app.fs import tools as fs_tools

    assert hasattr(fs_tools, "WORKSPACE_ROOT")


def test_shell_gate_anchors_to_workspace_root() -> None:
    import app.tools.shell as shell

    assert hasattr(shell, "WORKSPACE_ROOT")
