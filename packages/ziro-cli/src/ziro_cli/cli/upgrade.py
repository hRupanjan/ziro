"""``ziro upgrade`` — install the next release beside the running one, then flip.

The old implementation asked pip to upgrade the environment it was running from.
That cannot work on Windows: the running ``ziro.exe`` is a mapped image, so
pip's uninstall step fails with ``WinError 32`` and leaves a half-removed dist
behind (which is where the stray ``~iro`` dist-info comes from). Waiting for the
launcher to exit only narrows the window; a second session or an already-loaded
``.pyd`` still loses it.

So a managed install never writes to anything that is running. Each release gets
its own environment under ``~/.ziro/versions/<version>``, and a one-line pointer
file selects the live one (see :mod:`ziro.core.install_layout`). An upgrade
builds the new environment to completion, verifies it, and only then replaces
the pointer, which is a single atomic rename. Anything that goes wrong before
that leaves the working install exactly as it was, and a bad release is one
``ziro upgrade --rollback`` away from undone.

Installs that we do not own (pipx, ``uv tool``, a source checkout) still get the
old in-place pip upgrade, which is correct for them: their launcher is not ours
to re-point.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path

from packaging.version import InvalidVersion, Version

from ziro.core import install_layout as layout
from ziro.core.safepath import which_on_path
from ziro.core.update_check import DIST, PYPI_HOST, fetch_latest_version

USAGE = """\
Usage: ziro upgrade [options]

  --version <v>   install a specific version instead of the latest
  --testpypi      take ziro from TestPyPI, to try a build before its release
  --without-extras  leave out installed opt-in extras when building a version
  --rollback      go back to the previously installed version
  --list          show the installed versions and which one is live
  --help          this message
"""

# The only distributions we publish; everything else must come from prod PyPI.
OWN_DISTS = (DIST, "ziro-core")

# Every opt-in extra of ziro needs an entry, with or without a capability,
# or an upgrade drops it. "all" is the union, not a separate feature.
OPT_IN_EXTRAS: dict[str, tuple[str, ...]] = {
    "guardrails-local": ("presidio_analyzer", "llama_cpp", "spacy"),
    "voice-local": ("faster_whisper", "piper"),
    "code": ("pydantic_monty",),
}


def installed_extras() -> tuple[str, ...]:
    """Opt-in features present in the running interpreter, without importing them."""
    return tuple(sorted(
        extra for extra, modules in OPT_IN_EXTRAS.items()
        if all(find_spec(module) is not None for module in modules)
    ))


def _has_extras(version: str, extras: tuple[str, ...]) -> bool:
    """Check a previously built target with its own interpreter before reusing it."""
    if not extras:
        return True
    modules = tuple(module for extra in extras for module in OPT_IN_EXTRAS[extra])
    script = (
        "import sys; from importlib.util import find_spec; "
        f"sys.exit(0 if all(find_spec(m) is not None for m in {modules!r}) else 1)"
    )
    try:
        return subprocess.run(
            [str(layout.python_exe(layout.version_dir(version))), "-c", script],
            capture_output=True, check=False,
        ).returncode == 0
    except OSError:
        return False


# ---------------------------------------------------------------- index / build


def _index_args() -> list[str]:
    """Extra pip/uv arguments for the release index the update check watches."""
    if PYPI_HOST == "pypi.org":
        return []
    # A non-prod host (--testpypi) does not mirror third-party deps,
    # so prod PyPI stays the only index and the release host contributes just
    # our own project pages. Adding it as a full index instead would let anyone
    # who squats a dependency name there (TestPyPI uploads are unreviewed) win
    # the resolve with a higher version.
    return [
        "--index-url", "https://pypi.org/simple/",
        *(arg for dist in OWN_DISTS
          for arg in ("--find-links", f"https://{PYPI_HOST}/simple/{dist}/")),
    ]


def _base_python() -> str:
    """The interpreter new environments are built from. Inside a venv this is the
    base install, so a new version never depends on the one it replaces."""
    base = getattr(sys, "_base_executable", None) or sys.executable
    return base if base and os.path.exists(base) else sys.executable


def _find_uv() -> str | None:
    """uv if we can reach it, else None.

    Worth the trouble: a ziro environment is ~1.2 GB across ~55k files, and uv
    hard-links them out of its own cache. A second version then costs only the
    wheels that actually changed, and builds in seconds instead of minutes. pip
    copies every file, so the fallback is correct but slow.
    """
    found = which_on_path("uv")
    if found:
        return found
    tools = layout.tools_dir()
    cached = layout.exe(tools, "uv")
    if cached.exists():
        return str(cached)
    print("Fetching uv (used to build the new environment)...")
    try:
        subprocess.run([_base_python(), "-m", "venv", str(tools)], check=True)
        subprocess.run(
            [str(layout.python_exe(tools)), "-m", "pip", "install", "--quiet",
             "--disable-pip-version-check", "uv"],
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as exc:
        print(f"    could not install uv ({exc}); falling back to pip")
        return None
    return str(cached) if cached.exists() else None


def _build(version: str, extras: tuple[str, ...] = ()) -> Path:
    """Create and populate ``versions/<version>``. Raises on any failure, having
    removed the partial tree so a retry starts clean."""
    env = layout.version_dir(version)
    kept = env.with_name(f"{env.name}.old")
    shutil.rmtree(kept, ignore_errors=True)
    if layout.is_usable(version):
        os.replace(env, kept)  # rebuilt for a missing extra: it may be the rollback target
    elif env.exists():
        shutil.rmtree(env, ignore_errors=True)
    env.parent.mkdir(parents=True, exist_ok=True)

    uv = _find_uv()
    # Pin both: the ziro wheel requires ziro-core unversioned, so pinning ziro
    # alone lets the resolver pair it with whatever ziro-core is newest on
    # either source, which is not the build released alongside it.
    specs = [f"{dist}=={version}" for dist in OWN_DISTS]
    if extras:
        specs[0] = f"{DIST}[{','.join(extras)}]=={version}"
    try:
        if uv:
            subprocess.run([uv, "venv", str(env), "--python", _base_python()], check=True)
            subprocess.run(
                [uv, "pip", "install", "--python", str(layout.python_exe(env)),
                 *_index_args(), *specs],
                check=True,
            )
        else:
            subprocess.run([_base_python(), "-m", "venv", str(env)], check=True)
            subprocess.run(
                [str(layout.python_exe(env)), "-m", "pip", "install",
                 "--disable-pip-version-check", *_index_args(), *specs],
                check=True,
            )
        if not layout.is_usable(version):
            raise RuntimeError(f"{specs[0]} installed but left no ziro entry point")
        if "guardrails-local" in extras and find_spec("en_core_web_lg") is not None:
            python = str(layout.python_exe(env))
            download = [python, "-m", "spacy", "download", "en_core_web_lg"]
            try:
                # spaCy's downloader invokes pip, absent from uv-created venvs.
                if uv:
                    subprocess.run([uv, "pip", "install", "--python", python, "pip"], check=True)
                subprocess.run(download, check=True)
            except (OSError, subprocess.CalledProcessError) as exc:
                print(f"Warning: could not carry the spaCy model ({exc}).")
                print("Install it after the upgrade with:")
                if uv:
                    print(f'  "{uv}" pip install --python "{python}" pip')
                print(f'  "{python}" -m spacy download en_core_web_lg')
    except BaseException:
        # Includes KeyboardInterrupt: a half-built environment must never be
        # left where a later run could mistake it for a complete one.
        shutil.rmtree(env, ignore_errors=True)
        if kept.exists():
            os.replace(kept, env)
        raise
    shutil.rmtree(kept, ignore_errors=True)
    return env


# ------------------------------------------------------------------- migration

# Runs detached, after we have exited. Windows holds the running ``ziro.exe``
# open, and `cmd.exe` reads a `.cmd` by byte offset as it executes it, so
# neither the old environment nor the shim that launched us can be touched from
# here. Waiting for the exe to become writable is how we know we are gone.
_MIGRATE = r"""
import json, os, shutil, sys, time
exe, legacy, shims = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
for _ in range(600):  # up to 60s, then proceed anyway
    try:
        open(exe, "r+b").close()
        break
    except OSError:
        time.sleep(0.1)
for path, body in shims:
    try:
        tmp = path + ".new"
        with open(tmp, "w", encoding="ascii", newline="") as fh:
            fh.write(body)
        os.replace(tmp, path)
    except OSError:
        pass
shutil.rmtree(legacy, ignore_errors=True)
"""


def _shim_rewrites() -> list[tuple[str, str]]:
    """(path, new body) for every shim that still points at the legacy venv.

    A shim we did not write, or one already on the pointer form, is left alone.
    """
    legacy = str(layout.legacy_venv())
    out: list[tuple[str, str]] = []
    for name in layout.SHIMS:
        path = layout.shim_path(name)
        try:
            existing = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if legacy in existing:
            out.append((str(path), layout.shim_body(name)))
    return out


def _migrate_from_legacy() -> None:
    """Re-point the pre-versioned shims and drop the old single environment.

    Only reached once, on the first upgrade of an install made before the
    versioned layout. The new environment and the pointer are already in place,
    so the worst case here is a stale shim, not a broken install.
    """
    rewrites = _shim_rewrites()
    legacy = layout.legacy_venv()
    if not rewrites:
        # We could not find a launcher that points at the old environment, so it
        # lives somewhere we do not know about (a custom ZIRO_BIN_DIR, a hand-made
        # alias). Deleting it would strand that launcher, so leave it alone.
        print(f"Note: {legacy} is no longer used, but the launcher that points at it")
        print("is not where the installer puts it. Re-run the install script to move it,")
        print("or delete that directory yourself once nothing uses it.")
        return
    if sys.platform != "win32":
        # POSIX renames the directory entry and keeps the running inode alive,
        # so this is safe to do in-process.
        for path, body in rewrites:
            tmp = Path(path + ".new")
            tmp.write_text(body, encoding="utf-8")
            tmp.chmod(0o755)
            os.replace(tmp, path)
        shutil.rmtree(legacy, ignore_errors=True)
        return
    try:
        subprocess.Popen(
            [_base_python(), "-c", _MIGRATE, str(layout.exe(legacy, "ziro")),
             str(legacy), json.dumps(rewrites)],
            creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
            close_fds=True,
        )
    except OSError as exc:
        print(f"warning: could not re-point the launcher ({exc}).")
        print("Run the install script once to finish the move:")
        print("  iwr -useb https://ziro-agent.com/install.ps1 | iex")


# ----------------------------------------------------------- unmanaged fallback

_WAIT_THEN_PIP = """
import subprocess, sys, time
exe = sys.argv[1]
for _ in range(300):  # ~30s, then try anyway
    try:
        open(exe, "r+b").close()
        break
    except OSError:
        time.sleep(0.1)
code = subprocess.call(sys.argv[2:])
input("\\nUpgrade finished (exit %d). Press Enter to close." % code)
sys.exit(code)
"""


def upgrade_argv() -> list[str]:
    """The pip command that upgrades ziro in the CURRENT interpreter's environment."""
    return [sys.executable, "-m", "pip", "install", "--upgrade", *_index_args(), DIST]


def _running_console_script() -> str | None:
    """Path of the ``ziro.exe`` launcher that started us, if that is how we ran."""
    argv0 = sys.argv[0] or ""
    return argv0 if argv0.lower().endswith(".exe") and os.path.exists(argv0) else None


def _pip_in_place() -> int:
    """The pre-versioning upgrade, kept for installs we do not own (pipx, uv tool).

    Their launcher belongs to another tool, so building a version beside it would
    produce an environment nothing points at.
    """
    cmd = upgrade_argv()
    print("$ " + " ".join(cmd))
    exe = _running_console_script() if sys.platform == "win32" else None
    if exe:
        subprocess.Popen([sys.executable, "-c", _WAIT_THEN_PIP, exe, *cmd])
        print("Upgrading after this process exits (pip output follows below).")
        return 0
    try:
        return subprocess.call(cmd)
    except OSError as exc:  # pip missing (e.g. a uv-tool install without pip)
        print(f"upgrade failed to launch pip: {exc}", file=sys.stderr)
        print("Try: uv tool upgrade ziro  (or reinstall via your installer).",
              file=sys.stderr)
        return 1


def _is_managed() -> bool:
    """True when we are running out of an install whose pointer we own."""
    prefix = Path(sys.prefix).resolve()
    try:
        if prefix.is_relative_to(layout.versions_dir().resolve()):
            return True
    except OSError:
        return False
    return layout.is_legacy_layout() and prefix == layout.legacy_venv().resolve()


# ------------------------------------------------------------------- subcommands


def _list_versions() -> int:
    current, previous = layout.current_version(), layout.previous_version()
    try:
        found = sorted(p.name for p in layout.versions_dir().iterdir() if p.is_dir())
    except OSError:
        found = []
    if not found:
        print("No versioned environments yet. This install predates them.")
        return 0
    for name in found:
        marks = []
        if name == current:
            marks.append("live")
        if name == previous:
            marks.append("rollback target")
        suffix = f"  ({', '.join(marks)})" if marks else ""
        print(f"  {name}{suffix}")
    return 0


def _rollback() -> int:
    target = layout.previous_version()
    if not target:
        print("Nothing to roll back to: no previous version recorded.", file=sys.stderr)
        return 1
    if not layout.is_usable(target):
        print(f"The previous version ({target}) is no longer on disk.", file=sys.stderr)
        print(f"Reinstall it with: ziro upgrade --version {target}", file=sys.stderr)
        return 1
    layout.set_current(target)
    print(f"Rolled back to ziro {target}. It applies to the next launch.")
    return 0


def _is_older(version: str, than: str) -> bool:
    try:
        return Version(version) < Version(than)
    except InvalidVersion:
        return False


def _install(version: str | None, *, without_extras: bool = False) -> int:
    target = version or fetch_latest_version(PYPI_HOST)
    if not target:
        print(f"Could not reach {PYPI_HOST} to find the latest version.", file=sys.stderr)
        return 1
    if not layout.is_safe_version(target):
        print(f"Refusing to install an implausible version: {target!r}", file=sys.stderr)
        return 1

    live = layout.current_version()
    if target == live and layout.is_usable(target):
        print(f"Already on ziro {target}.")
        return 0
    if version is None and live and _is_older(target, live):
        print(f"Already on ziro {live}, which is newer than the latest release ({target}).")
        print(f"To go back to it: ziro upgrade --version {target}")
        return 0

    extras = () if without_extras else installed_extras()
    if layout.is_usable(target) and _has_extras(target, extras):
        print(f"ziro {target} is already built; switching to it.")
    else:
        print(f"Building ziro {target} in {layout.version_dir(target)}")
        try:
            _build(target, extras)
        except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
            print(f"\nupgrade failed: {exc}", file=sys.stderr)
            print(f"Your install is untouched and still on {live or 'its current version'}.",
                  file=sys.stderr)
            if extras:
                print("To retry without opt-in extras: ziro upgrade --without-extras"
                      f" --version {target}" + (" --testpypi" if PYPI_HOST == "test.pypi.org" else ""),
                      file=sys.stderr)
            return 1

    was_legacy = layout.is_legacy_layout()
    layout.set_current(target)
    if was_legacy:
        _migrate_from_legacy()

    # Keep the live version and one rollback target; everything older goes. The
    # environment we are running from is one of those two, so this never tries
    # to delete itself.
    keep = {v for v in (target, layout.previous_version()) if v}
    for gone in layout.prune(keep):
        print(f"    removed the old environment for {gone}")

    print(f"\nUpgraded to ziro {target}. Restart ziro to use it.")
    if layout.previous_version():
        print(f"Roll back with: ziro upgrade --rollback  ({layout.previous_version()})")
    return 0


def main(argv: list[str] | None = None) -> None:
    global PYPI_HOST
    args = list(sys.argv[1:] if argv is None else argv)
    version: str | None = None
    action = "install"
    without_extras = False
    while args:
        arg = args.pop(0)
        if arg in ("--help", "-h"):
            print(USAGE)
            raise SystemExit(0)
        elif arg == "--rollback":
            action = "rollback"
        elif arg == "--testpypi":
            PYPI_HOST = "test.pypi.org"
        elif arg == "--without-extras":
            without_extras = True
        elif arg == "--list":
            action = "list"
        elif arg == "--version":
            if not args:
                print("--version needs a value", file=sys.stderr)
                raise SystemExit(2)
            version = args.pop(0)
        elif arg.startswith("--version="):
            version = arg.split("=", 1)[1]
        else:
            print(f"unknown option: {arg}\n\n{USAGE}", file=sys.stderr)
            raise SystemExit(2)

    if not _is_managed():
        if action != "install" or version or without_extras:
            print("This install was not made by the ziro installer, so versions are"
                  " managed by whatever installed it (pipx, uv tool, or your checkout).",
                  file=sys.stderr)
            raise SystemExit(2)
        raise SystemExit(_pip_in_place())

    if action == "list":
        raise SystemExit(_list_versions())
    if action == "rollback":
        raise SystemExit(_rollback())
    raise SystemExit(_install(version, without_extras=without_extras))
