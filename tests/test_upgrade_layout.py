"""The versioned install layout and the ``ziro upgrade`` front end.

The point of the layout is that an upgrade never writes to a running install,
so the invariants worth pinning are: the pointer only ever names a complete
environment, a failed build leaves the live one untouched, and the shim keeps
resolving through the pointer rather than a baked-in version.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ziro_cli.cli import upgrade
from ziro.core import install_layout as layout


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "ziro-home"))
    monkeypatch.setattr(upgrade, "find_spec", lambda _: None)
    return layout.home()


def make_version(name: str, *, complete: bool = True) -> Path:
    """A stand-in for a built environment: the two files ``is_usable`` checks."""
    env = layout.versions_dir() / name
    layout.bin_dir(env).mkdir(parents=True, exist_ok=True)
    layout.python_exe(env).write_text("", encoding="utf-8")
    if complete:
        layout.exe(env, "ziro").write_text("", encoding="utf-8")
    return env


# ------------------------------------------------------------------- the layout


def test_version_dir_rejects_a_traversal(home: Path) -> None:
    # versions/ is a directory we create and rmtree by name, so a version string
    # that escapes it must never reach a path join.
    for bad in ("../evil", "", ".", "a/b", "..\\evil"):
        assert not layout.is_safe_version(bad)
        with pytest.raises(ValueError):
            layout.version_dir(bad)


def test_set_current_records_the_outgoing_version(home: Path) -> None:
    make_version("0.2.10")
    make_version("0.2.11")

    layout.set_current("0.2.10")
    assert layout.current_version() == "0.2.10"
    assert layout.previous_version() is None

    layout.set_current("0.2.11")
    assert layout.current_version() == "0.2.11"
    assert layout.previous_version() == "0.2.10"


def test_set_current_refuses_an_incomplete_environment(home: Path) -> None:
    make_version("0.2.10")
    layout.set_current("0.2.10")
    make_version("0.2.11", complete=False)  # no ziro entry point

    with pytest.raises(ValueError):
        layout.set_current("0.2.11")
    assert layout.current_version() == "0.2.10"  # the live install is untouched


def test_a_truncated_pointer_reads_as_absent(home: Path) -> None:
    # A crash mid-write must not leave every shim pointing at "".
    make_version("0.2.11")
    layout.set_current("0.2.11")
    (home / "current").write_text("   ", encoding="utf-8")
    assert layout.current_version() is None


def test_prune_keeps_only_what_it_is_told(home: Path) -> None:
    for name in ("0.2.9", "0.2.10", "0.2.11"):
        make_version(name)
    removed = layout.prune({"0.2.11", "0.2.10"})
    assert removed == ["0.2.9"]
    assert not (layout.versions_dir() / "0.2.9").exists()
    assert (layout.versions_dir() / "0.2.10").exists()


def test_bin_dir_answers_for_an_environment_that_does_not_exist_yet(home: Path) -> None:
    # The shim points at a path inside a version that may not be built yet, so
    # this has to fall back to the platform's own name. Falling back to "bin" on
    # Windows made every shim miss its target.
    unbuilt = layout.versions_dir() / "0.3.0"
    assert layout.bin_dir(unbuilt).name == ("Scripts" if sys.platform == "win32" else "bin")
    assert layout.bin_dir(unbuilt).name in layout.shim_body("ziro")


def test_shim_resolves_the_version_at_run_time(home: Path) -> None:
    body = layout.shim_body("ziro")
    # No version may be baked in, or an upgrade would have to rewrite the shim
    # while the interpreter running it holds the file open.
    assert "0.2." not in body
    assert "current" in body
    assert "versions" in body
    assert str(home) in body


def test_legacy_layout_is_detected_by_the_missing_pointer(home: Path) -> None:
    assert not layout.is_legacy_layout()
    layout.legacy_venv().mkdir(parents=True)
    assert layout.is_legacy_layout()
    make_version("0.2.11")
    layout.set_current("0.2.11")
    assert not layout.is_legacy_layout()


# -------------------------------------------------------------------- the CLI


def test_rollback_swaps_the_pointer(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    make_version("0.2.10")
    make_version("0.2.11")
    layout.set_current("0.2.10")
    layout.set_current("0.2.11")

    assert upgrade._rollback() == 0
    assert layout.current_version() == "0.2.10"
    # The version we rolled off is the way back, so a rollback is reversible.
    assert layout.previous_version() == "0.2.11"


def test_rollback_refuses_when_the_environment_is_gone(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    make_version("0.2.10")
    make_version("0.2.11")
    layout.set_current("0.2.10")
    layout.set_current("0.2.11")
    layout.prune({"0.2.11"})

    assert upgrade._rollback() == 1
    assert layout.current_version() == "0.2.11"
    assert "no longer on disk" in capsys.readouterr().err


def test_install_switches_to_an_already_built_version(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_version("0.2.10")
    make_version("0.2.11")
    layout.set_current("0.2.10")
    monkeypatch.setattr(upgrade, "_build", lambda v, extras=(): pytest.fail("should not rebuild"))

    assert upgrade._install("0.2.11") == 0
    assert layout.current_version() == "0.2.11"


def test_a_failed_build_leaves_the_live_install_alone(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_version("0.2.10")
    layout.set_current("0.2.10")

    def boom(version: str, extras: tuple[str, ...] = ()) -> Path:
        raise subprocess.CalledProcessError(1, "pip")

    monkeypatch.setattr(upgrade, "_build", boom)
    assert upgrade._install("0.2.11") == 1
    assert layout.current_version() == "0.2.10"
    assert "untouched" in capsys.readouterr().err


def test_install_prunes_down_to_current_and_previous(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("0.2.9", "0.2.10"):
        make_version(name)
    layout.set_current("0.2.9")
    layout.set_current("0.2.10")
    monkeypatch.setattr(upgrade, "_build", lambda v, extras=(): make_version(v))

    assert upgrade._install("0.2.11") == 0
    assert sorted(p.name for p in layout.versions_dir().iterdir()) == ["0.2.10", "0.2.11"]


def test_build_pins_both_dists_to_the_target_version(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The ziro wheel requires ziro-core unversioned, so pinning only ziro would
    # let the resolver pair it with a newer ziro-core from the other source.
    calls: list[list[str]] = []

    def run(cmd: list[str], **_: object) -> None:
        calls.append(cmd)
        if "install" in cmd:
            make_version("0.3.3")

    monkeypatch.setattr(upgrade, "_find_uv", lambda: "uv")
    monkeypatch.setattr(upgrade.subprocess, "run", run)
    upgrade._build("0.3.3")
    install = calls[-1]
    assert install[-2:] == ["ziro==0.3.3", "ziro-core==0.3.3"]


def test_install_refuses_a_version_it_would_not_create(
    home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert upgrade._install("../../etc") == 1
    assert "implausible" in capsys.readouterr().err


def test_legacy_install_migrates_once(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    layout.legacy_venv().mkdir(parents=True)
    monkeypatch.setattr(upgrade, "_build", lambda v, extras=(): make_version(v))
    calls: list[int] = []
    monkeypatch.setattr(upgrade, "_migrate_from_legacy", lambda: calls.append(1))

    assert upgrade._install("0.2.11") == 0
    assert calls == [1]

    # Second upgrade is on the versioned layout already; nothing to migrate.
    assert upgrade._install("0.2.12") == 0
    assert calls == [1]


def test_only_legacy_shims_are_rewritten(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    bin_dir = home / "bin"
    bin_dir.mkdir(parents=True)
    monkeypatch.setenv("ZIRO_BIN_DIR", str(bin_dir))

    layout.shim_path("ziro").write_text(
        f'exec "{layout.legacy_venv()}/bin/ziro"', encoding="utf-8"
    )
    layout.shim_path("ziro-once").write_text(layout.shim_body("ziro-once"), encoding="utf-8")
    # A same-named binary someone else put there is not ours to rewrite.
    layout.shim_path("manage-agents").write_text("#!/bin/sh\nexec /usr/bin/true", encoding="utf-8")

    rewritten = {Path(p).name for p, _ in upgrade._shim_rewrites()}
    assert rewritten == {layout.shim_path("ziro").name}


def test_unmanaged_installs_keep_the_in_place_upgrade(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A pipx or uv-tool install has a launcher we do not own: building a version
    # beside it would produce an environment nothing points at.
    monkeypatch.setattr(sys, "prefix", str(home / "elsewhere"))
    assert not upgrade._is_managed()

    called: list[list[str]] = []
    def _pip_in_place() -> int:
        called.append([])
        return 0

    monkeypatch.setattr(upgrade, "_pip_in_place", _pip_in_place)
    with pytest.raises(SystemExit) as exc:
        upgrade.main([])
    assert exc.value.code == 0
    assert called


def test_managed_when_running_from_a_versioned_environment(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = make_version("0.2.11")
    monkeypatch.setattr(sys, "prefix", str(env))
    assert upgrade._is_managed()


@pytest.mark.parametrize(
    ("argv", "code"),
    [(["--help"], 0), (["--version"], 2), (["--nope"], 2)],
)
def test_argument_errors(
    home: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], code: int
) -> None:
    monkeypatch.setattr(upgrade, "_is_managed", lambda: True)
    with pytest.raises(SystemExit) as exc:
        upgrade.main(argv)
    assert exc.value.code == code


def test_another_ziro_home_does_not_move_the_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "install"
    (root / "versions" / "1.0").mkdir(parents=True)
    (root / "current").write_text("1.0", encoding="utf-8")
    monkeypatch.setattr("sys.prefix", str(root / "versions" / "1.0"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "work"))
    assert layout.home() == root
    # the shims and both installers bake the root in; ZIRO_HOME at run time is the settings home only
    assert "ZIRO_HOME" not in layout.shim_body("ziro")
    public = Path(__file__).parents[1] / "apps" / "web" / "public"
    assert 'ZIRO_ROOT="$ZIRO_HOME"' in (public / "install.sh").read_text(encoding="utf-8")
    assert "if defined ZIRO_HOME" not in (public / "install.ps1").read_text(encoding="utf-8")


def test_installers_and_packages_agree_on_python_versions() -> None:
    root = Path(__file__).resolve().parents[1]
    for package in ("ziro-core", "ziro-cli"):
        text = (root / "packages" / package / "pyproject.toml").read_text(encoding="utf-8")
        assert 'requires-python = ">=3.11.9,<3.15"' in text
    public = root / "apps" / "web" / "public"
    sh = (public / "install.sh").read_text(encoding="utf-8")
    ps1 = (public / "install.ps1").read_text(encoding="utf-8")
    assert "(3, 11, 9) <= sys.version_info < (3, 15)" in sh
    assert "(3,11,9) <= sys.version_info < (3,15)" in ps1


@pytest.mark.parametrize(("argv", "host"), [([], "pypi.org"), (["--testpypi"], "test.pypi.org")])
def test_testpypi_is_used_only_when_asked(
    home: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], host: str
) -> None:
    monkeypatch.setattr(upgrade, "PYPI_HOST", upgrade.PYPI_HOST)  # restored after the test
    monkeypatch.setattr(upgrade, "_is_managed", lambda: True)
    asked: list[str] = []
    monkeypatch.setattr(upgrade, "fetch_latest_version", lambda h: asked.append(h))
    with pytest.raises(SystemExit):
        upgrade.main(argv)
    assert asked == [host]
    assert any("test.pypi.org" in a for a in upgrade._index_args()) == bool(argv)


def test_installers_default_to_pypi() -> None:
    public = Path(__file__).resolve().parents[1] / "apps" / "web" / "public"
    sh = (public / "install.sh").read_text(encoding="utf-8")
    ps1 = (public / "install.ps1").read_text(encoding="utf-8")
    assert "${ZIRO_INDEX_URL:-https://pypi.org/simple/}" in sh
    assert "else { 'https://pypi.org/simple/' }" in ps1
    # the only place either names TestPyPI is behind its flag
    assert [line.strip()[:11] for line in sh.splitlines() if "test.pypi.org" in line] == ["--testpypi)"]
    assert [line[:14] for line in ps1.splitlines() if "test.pypi.org" in line] == ["if ($TestPyPI)"]


def test_a_plain_upgrade_never_goes_back(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    make_version("0.4.10")
    make_version("0.4.9")
    layout.set_current("0.4.10")
    monkeypatch.setattr(upgrade, "fetch_latest_version", lambda _host: "0.4.9")
    assert upgrade._install(None) == 0
    assert layout.current_version() == "0.4.10"
    assert "newer than the latest release" in capsys.readouterr().out
    # asking for that version by name still works
    assert upgrade._install("0.4.9") == 0
    assert layout.current_version() == "0.4.9"


# --------------------------------------------------------------- opt-in extras


def test_installed_extras_needs_every_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    present = {"piper"}
    monkeypatch.setattr(upgrade, "find_spec", lambda name: object() if name in present else None)
    assert upgrade.installed_extras() == ()
    present.add("faster_whisper")
    assert upgrade.installed_extras() == ("voice-local",)
    present.update(("presidio_analyzer", "llama_cpp", "spacy"))
    assert upgrade.installed_extras() == ("guardrails-local", "voice-local")


def test_every_ziro_extra_has_a_probe() -> None:
    import tomllib

    project = Path(__file__).parents[1] / "packages/ziro-cli/pyproject.toml"
    extras = tomllib.loads(project.read_text())["project"]["optional-dependencies"]
    assert set(upgrade.OPT_IN_EXTRAS) == set(extras) - {"all"}


def test_extra_without_a_capability_is_carried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(upgrade.OPT_IN_EXTRAS, "x", ("json",))
    monkeypatch.setattr(upgrade, "find_spec", lambda name: object() if name == "json" else None)
    assert upgrade.installed_extras() == ("x",)


def test_probes_match_the_capabilities() -> None:
    from ziro.capabilities.builtins import BUILTIN_CAPABILITIES

    for capability in BUILTIN_CAPABILITIES:
        for extra in capability.extras:
            assert upgrade.OPT_IN_EXTRAS[extra] == capability.probe_imports


@pytest.mark.parametrize("uv", ["uv", None])
@pytest.mark.parametrize("host", ["pypi.org", "test.pypi.org"])
@pytest.mark.parametrize("extras", [(), ("voice-local",), ("guardrails-local", "voice-local")])
def test_build_carries_extras(
    home: Path, monkeypatch: pytest.MonkeyPatch, uv: str | None, host: str, extras: tuple[str, ...]
) -> None:
    from packaging.requirements import Requirement

    calls: list[list[str]] = []

    def run(cmd: list[str], **_: object) -> None:
        calls.append(cmd)
        if "install" in cmd:
            make_version("0.3.3")

    monkeypatch.setattr(upgrade, "_find_uv", lambda: uv)
    monkeypatch.setattr(upgrade, "PYPI_HOST", host)
    monkeypatch.setattr(upgrade.subprocess, "run", run)
    upgrade._build("0.3.3", extras)
    spec = "ziro" + (f"[{','.join(extras)}]" if extras else "") + "==0.3.3"
    install = calls[-1]
    assert install[-2:] == [spec, "ziro-core==0.3.3"]
    requirement = Requirement(install[-2])
    assert requirement.extras == set(extras)
    assert str(requirement.specifier) == "==0.3.3"
    if host == "test.pypi.org":
        assert install.count("--find-links") == 2
        assert "https://test.pypi.org/simple/ziro/" in install
        assert "https://test.pypi.org/simple/ziro-core/" in install
        assert "https://pypi.org/simple/" in install
    else:
        assert "--find-links" not in install


@pytest.mark.parametrize("uv", ["uv", None])
@pytest.mark.parametrize("model_present", [False, True])
@pytest.mark.parametrize("fail_step", [None, "pip", "download"])
def test_guardrails_extra_downloads_spacy_model(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    uv: str | None, model_present: bool, fail_step: str | None,
) -> None:
    calls: list[list[str]] = []

    def run(cmd: list[str], **_: object) -> None:
        calls.append(cmd)
        if "ziro[guardrails-local]==0.3.3" in cmd:
            make_version("0.3.3")
        elif (fail_step == "download" and "download" in cmd) or (
            fail_step == "pip" and cmd[-1] == "pip"
        ):
            raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(upgrade, "_find_uv", lambda: uv)
    monkeypatch.setattr(upgrade, "find_spec", lambda name: object() if model_present else None)
    monkeypatch.setattr(upgrade.subprocess, "run", run)
    env = upgrade._build("0.3.3", ("guardrails-local",))
    assert layout.is_usable("0.3.3")
    download = [str(layout.python_exe(env)), "-m", "spacy", "download", "en_core_web_lg"]
    if model_present:
        if not (uv and fail_step == "pip"):
            assert download in calls
        if uv:
            assert calls[2] == [uv, "pip", "install", "--python", str(layout.python_exe(env)), "pip"]
        if fail_step == "download" or (uv and fail_step == "pip"):
            assert "en_core_web_lg" in capsys.readouterr().out
    else:
        assert len(calls) == 2


@pytest.mark.parametrize("without_extras", [False, True])
@pytest.mark.parametrize("testpypi", [False, True])
def test_version_option_carries_extras_and_can_skip_them(
    home: Path, monkeypatch: pytest.MonkeyPatch, without_extras: bool, testpypi: bool,
) -> None:
    make_version("0.4.0")
    layout.set_current("0.4.0")
    monkeypatch.setattr(upgrade, "_is_managed", lambda: True)
    monkeypatch.setattr(upgrade, "PYPI_HOST", "pypi.org")
    monkeypatch.setattr(upgrade, "installed_extras", lambda: ("voice-local",))
    builds: list[tuple[str, tuple[str, ...]]] = []

    def build(version: str, extras: tuple[str, ...] = ()) -> Path:
        builds.append((version, extras))
        return make_version(version)

    monkeypatch.setattr(upgrade, "_build", build)
    monkeypatch.setattr(upgrade, "fetch_latest_version", lambda _: pytest.fail("explicit version must not query latest"))
    args = ["--version", "0.3.3"]
    if without_extras:
        args.append("--without-extras")
    if testpypi:
        args.append("--testpypi")
    with pytest.raises(SystemExit) as exc:
        upgrade.main(args)
    assert exc.value.code == 0
    assert builds == [("0.3.3", () if without_extras else ("voice-local",))]
    assert layout.current_version() == "0.3.3"
    # Rollback reuses the original environment without rebuilding it.
    with pytest.raises(SystemExit) as exc:
        upgrade.main(["--rollback"])
    assert exc.value.code == 0
    assert layout.current_version() == "0.4.0"
    assert len(builds) == 1


@pytest.mark.parametrize("target_has_extra", [False, True])
def test_finished_target_missing_an_extra_is_rebuilt(
    home: Path, monkeypatch: pytest.MonkeyPatch, target_has_extra: bool,
) -> None:
    make_version("0.3.2")
    target = make_version("0.3.3")
    layout.set_current("0.3.2")
    monkeypatch.setattr(upgrade, "installed_extras", lambda: ("voice-local",))
    monkeypatch.setattr(upgrade, "_find_uv", lambda: "uv")
    calls: list[list[str]] = []

    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "-c" in cmd:
            assert cmd[0] == str(layout.python_exe(target))
            assert "faster_whisper" in cmd[2] and "piper" in cmd[2]
            return subprocess.CompletedProcess(cmd, 0 if target_has_extra else 1)
        if "install" in cmd:
            make_version("0.3.3")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(upgrade.subprocess, "run", run)
    assert upgrade._install("0.3.3") == 0
    assert layout.current_version() == "0.3.3"
    assert any("install" in cmd for cmd in calls) != target_has_extra


def test_failed_extra_leaves_live_install(
    home: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    make_version("0.3.2")
    layout.set_current("0.3.2")
    monkeypatch.setattr(upgrade, "installed_extras", lambda: ("voice-local",))
    monkeypatch.setattr(upgrade, "_find_uv", lambda: "uv")

    def run(cmd: list[str], **_: object) -> None:
        make_version("0.3.3", complete=False)
        if "install" in cmd:
            assert "ziro[voice-local]==0.3.3" in cmd
            raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(upgrade.subprocess, "run", run)
    assert upgrade._install("0.3.3") == 1
    assert layout.current_version() == "0.3.2"
    assert not layout.version_dir("0.3.3").exists()
    assert "ziro upgrade --without-extras" in capsys.readouterr().err


def test_failed_rebuild_keeps_the_rollback_version(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    make_version("0.3.2")
    make_version("0.3.3")
    layout.set_current("0.3.2")
    layout.set_current("0.3.3")
    monkeypatch.setattr(upgrade, "installed_extras", lambda: ("voice-local",))
    monkeypatch.setattr(upgrade, "_find_uv", lambda: "uv")

    def run(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if "-c" in cmd:  # the probe: the extra is missing there
            return subprocess.CompletedProcess(cmd, 1)
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(upgrade.subprocess, "run", run)
    assert upgrade._install("0.3.2") == 1
    assert layout.is_usable("0.3.2")
    assert sorted(p.name for p in layout.versions_dir().iterdir()) == ["0.3.2", "0.3.3"]
