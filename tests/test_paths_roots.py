"""F19a — three-root model (PACKAGE_ROOT / WORKSPACE_ROOT / USER_ROOT).

The resolver *functions* re-read the environment on every call (no import-time
caching) so a test can `monkeypatch.setenv` and observe the effect. The module
constants (`DATA_DIR`, `MODELS_DIR`, `WORKSPACE_ROOT`, `USER_ROOT`) are
import-time snapshots and are asserted only for their dev-checkout value.

Dev-checkout invariant: this repo has a `pyproject.toml` at PACKAGE_ROOT, so
with no env overrides every root collapses to the repo root — F19a is a
zero-behavior-change refactor in a dev checkout.

One wrinkle: the repo also ships a checked-in `.ziro/` (it dogfoods ziro on
itself), which `find_project_root()` discovers. A discovered project wins over
the dev-checkout fallback, so per-project data resolves to the home copy
`<user root>/projects/<key>/data` (`data.location: home`, the default) while the
per-user sinks still collapse to `<repo>/data`.
"""
from __future__ import annotations

from pathlib import Path

from ziro.core import paths


def test_package_root_is_repo_root() -> None:
    # PACKAGE_ROOT is the monorepo root (holds pyproject.toml + packages/).
    # APP_DIR is the bundled-data root — the ziro package dir post-move, no
    # longer literally PACKAGE_ROOT / "app" (src-layout, see ZIRO_PKG_DIR).
    assert (paths.PACKAGE_ROOT / "pyproject.toml").is_file()
    assert paths.APP_DIR == paths.ZIRO_PKG_DIR


def test_project_root_is_package_root_alias() -> None:
    # 26 importers still reach for PROJECT_ROOT; it must equal the bundled root.
    assert paths.PROJECT_ROOT == paths.PACKAGE_ROOT


def test_is_dev_checkout_true_here() -> None:
    assert paths._is_dev_checkout() is True


def test_dev_checkout_collapses_all_roots(monkeypatch) -> None:
    monkeypatch.delenv("ZIRO_HOME", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    assert paths.resolve_workspace_root() == paths.PACKAGE_ROOT
    # The checked-in `.ziro/` makes the repo a discovered project, so per-project
    # data lives under it; the per-user sinks still collapse to the repo root.
    assert paths.resolve_workspace_data_dir() == paths.home_data_dir(paths.PACKAGE_ROOT)
    assert paths.resolve_user_data_dir() == paths.PACKAGE_ROOT / "data"
    assert paths.resolve_models_dir() == paths.PACKAGE_ROOT / "data" / "models"


def test_ziro_home_redirects_user_data(monkeypatch, tmp_path: Path) -> None:
    home = tmp_path / "userhome"
    monkeypatch.setenv("ZIRO_HOME", str(home))
    # Per-user sinks follow the user, even in a dev checkout.
    assert paths.resolve_user_data_dir() == home.resolve()
    assert paths.resolve_models_dir() == home.resolve() / "models"
    # Per-project data follows the user root too: it lives in the home copy.
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)
    assert paths.resolve_workspace_data_dir() == home.resolve() / "projects" / paths.workspace_key(paths.PACKAGE_ROOT) / "data"


def test_ziro_workspace_redirects_project_data(monkeypatch, tmp_path: Path) -> None:
    ws = tmp_path / "proj"
    monkeypatch.setenv("ZIRO_WORKSPACE", str(ws))
    assert paths.resolve_workspace_root() == ws.resolve()
    # Per-project data lands in the home copy for this workspace, never in its folder.
    assert paths.resolve_workspace_data_dir() == paths.resolve_project_dir(ws.resolve()) / "data"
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
    from ziro.fs import tools as fs_tools

    assert hasattr(fs_tools, "WORKSPACE_ROOT")


def test_shell_gate_anchors_to_workspace_root() -> None:
    import ziro.tools.shell as shell

    assert hasattr(shell, "WORKSPACE_ROOT")


def test_pkg_dir_is_the_ziro_package():
    from ziro.core import paths

    assert paths.ZIRO_PKG_DIR.name == "ziro"
    assert (paths.ZIRO_PKG_DIR / "core" / "paths.py").is_file()


def test_dev_checkout_roots_collapse_to_repo_root():
    from ziro.core import paths

    # Dev invariant: PACKAGE_ROOT is the workspace repo root; bundled skills ship
    # inside the ziro package (F48), so an engine-only install still has them.
    assert (paths.PACKAGE_ROOT / "pyproject.toml").is_file()
    assert paths.BUNDLED_SKILLS_DIR == paths.ZIRO_PKG_DIR / "skills"
    assert paths.BUNDLED_SKILLS_DIR.is_dir()


def test_bundled_data_lives_inside_the_package():
    from ziro.core import paths

    assert paths.AGENTS_DIR == paths.ZIRO_PKG_DIR / "agents"
    assert (paths.AGENTS_DIR / "registry.yaml").is_file()
    assert paths.BUNDLED_FLAVOURS_DIR == paths.ZIRO_PKG_DIR / "flavours"


def test_find_repo_root_requires_this_monorepo(tmp_path, monkeypatch):
    """A consumer repo with pyproject.toml + packages/ must NOT be detected as
    the Ziro dev checkout when ziro is installed under its .venv."""
    from ziro.core import paths

    consumer = tmp_path / "userproj"
    (consumer / "packages").mkdir(parents=True)
    (consumer / "pyproject.toml").write_text("[project]\nname='x'\n")
    fake_pkg = consumer / ".venv" / "Lib" / "site-packages" / "ziro"
    fake_pkg.mkdir(parents=True)

    monkeypatch.setattr(paths, "ZIRO_PKG_DIR", fake_pkg)
    assert paths._find_repo_root() is None


# --- F39: layered, bottom-to-top skill roots -------------------------------

def test_skill_roots_layers_project_user_bundled(monkeypatch, tmp_path: Path):
    """In a project: <proj>/.ziro/skills → <user>/skills → bundled skills/,
    most-specific first, existing dirs only."""
    proj = tmp_path / "proj"
    (proj / ".ziro" / "skills").mkdir(parents=True)
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(proj))
    monkeypatch.setenv("ZIRO_HOME", str(home))
    monkeypatch.setenv("ZIRO_TRUST_ALL", "1")

    roots = paths.skill_roots()
    assert roots[0] == (proj / ".ziro" / "skills").resolve()
    assert roots[1] == (home / "skills").resolve()
    assert roots[-1] == paths.BUNDLED_SKILLS_DIR  # bundled always last


def test_skill_roots_global_only_when_no_project(monkeypatch, tmp_path: Path):
    """At a global root (no project .ziro): only <user>/skills + bundled — no
    project layer."""
    proj = tmp_path / "proj"  # ZIRO_WORKSPACE set but NO .ziro created
    proj.mkdir()
    home = tmp_path / "home"
    (home / "skills").mkdir(parents=True)
    monkeypatch.setenv("ZIRO_WORKSPACE", str(proj))
    monkeypatch.setenv("ZIRO_HOME", str(home))

    roots = paths.skill_roots()
    assert (proj / ".ziro" / "skills").resolve() not in roots
    assert roots[0] == (home / "skills").resolve()
    assert roots[-1] == paths.BUNDLED_SKILLS_DIR


def test_skill_roots_drops_layers_without_a_skills_dir(monkeypatch, tmp_path: Path):
    """A config layer that exists but has no skills/ subdir is skipped."""
    proj = tmp_path / "proj"
    (proj / ".ziro").mkdir(parents=True)  # project layer exists, but no skills/
    home = tmp_path / "home"
    (home / ".ziro").mkdir(parents=True)  # ZIRO_HOME dir but no skills/
    monkeypatch.setenv("ZIRO_WORKSPACE", str(proj))
    monkeypatch.setenv("ZIRO_HOME", str(home))

    roots = paths.skill_roots()
    # Only the bundled root survives (the one dir that actually holds skills).
    assert roots == [paths.BUNDLED_SKILLS_DIR]
