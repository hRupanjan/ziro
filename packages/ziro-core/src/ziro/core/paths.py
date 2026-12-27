"""Filesystem locations — the three-root model (F19a).

Three roots replace the single repo-anchored ``PROJECT_ROOT``:

- ``PACKAGE_ROOT`` — the bundled code root. ``ZIRO_PKG_DIR`` (this module's
  grandparent, i.e. ``packages/ziro-core/src/ziro``) is always the engine
  package dir; ``_find_repo_root()`` walks up from there for the nearest
  ancestor holding both ``pyproject.toml`` and a ``packages/`` dir. In a
  source checkout that ancestor is the monorepo root and becomes
  ``PACKAGE_ROOT`` (bundled defaults live under it: agents (``ziro/agents``),
  skills (``skills/``), themes). In an installed wheel no such ancestor exists,
  so ``PACKAGE_ROOT`` falls back to ``ZIRO_PKG_DIR.parent`` (site-packages).
  This is the old ``PROJECT_ROOT`` value.
- ``WORKSPACE_ROOT`` — the project / working directory. The **confinement
  anchor** for the fs tools, ``ShellGate``, and RAG. Its *per-project* data
  (checkpoints, FAISS, audit, logs, transcripts) lives under
  ``~/.ziro/projects/<key>/data`` unless ``data.location: project`` keeps it in
  ``<workspace>/.ziro/data`` (see :func:`resolve_workspace_data_dir`).
- ``USER_ROOT`` — ``~/.ziro``. *Per-user* data that follows the user across
  projects: memories, MCP OAuth tokens, the model catalog, UI prefs, and
  downloaded models.

**Dev-checkout invariant:** when ``PACKAGE_ROOT`` holds a ``pyproject.toml``
(a source checkout) and no env override is set, all three roots collapse to the
repo root and every data dir resolves to the repo ``./data`` / ``./models`` —
so F19a is a zero-behavior-change refactor in dev. Overrides ``ZIRO_HOME`` and
``ZIRO_WORKSPACE`` opt into the split for tests and installed use.

Layered ``.ziro/`` config discovery, folder trust, and ``ziro init`` are F19b;
this module only introduces the roots and the data partition.
"""
from __future__ import annotations

import hashlib
import os
import re
import stat
import sys
import tempfile
from pathlib import Path

CONFIG_DIRNAME = ".ziro"

# ziro/core/paths.py -> parents[0]=core parents[1]=ziro (the package dir)
ZIRO_PKG_DIR = Path(__file__).resolve().parents[1]


def _find_repo_root() -> Path | None:
    """The Ziro monorepo root when running from a source checkout: the ancestor
    whose packages/ziro-core/src/ziro IS this package. Installed wheels
    (site-packages, or a consumer repo's .venv) find nothing and return None."""
    for d in ZIRO_PKG_DIR.parents:
        if (d / "pyproject.toml").is_file() and ZIRO_PKG_DIR == d / "packages" / "ziro-core" / "src" / "ziro":
            return d
    return None


_REPO_ROOT = _find_repo_root()

# The bundled-defaults root: the monorepo root in a dev checkout (skills/ etc.
# live there), site-packages when installed (the root dist ships skills/ there).
PACKAGE_ROOT = _REPO_ROOT if _REPO_ROOT is not None else ZIRO_PKG_DIR.parent
# Back-compat alias — many importers still reference PROJECT_ROOT.
PROJECT_ROOT = PACKAGE_ROOT

# Back-compat alias: the bundled data root (was the old app/ dir; data moved into
# the ziro package itself).
APP_DIR = ZIRO_PKG_DIR

# Bundled defaults.
AGENTS_DIR = ZIRO_PKG_DIR / "agents"
BUNDLED_AGENTS_DIR = AGENTS_DIR
BUNDLED_SKILLS_DIR = ZIRO_PKG_DIR / "skills"
SKILLS_DIR = BUNDLED_SKILLS_DIR
BUNDLED_FLAVOURS_DIR = ZIRO_PKG_DIR / "flavours"


def _is_dev_checkout() -> bool:
    """True when running from the monorepo source checkout."""
    return _REPO_ROOT is not None


def resolve_user_root() -> Path:
    """The per-user root (``~/.ziro``), overridable with ``ZIRO_HOME``."""
    override = os.environ.get("ZIRO_HOME")
    return Path(override).resolve() if override else (Path.home() / CONFIG_DIRNAME)


def find_project_root(start: Path | None = None) -> Path | None:
    """Nearest ancestor of ``start`` (default cwd) that contains a ``.ziro/``
    directory — a git-style walk-up, so running in a subdirectory of a project
    still finds it. ``ZIRO_WORKSPACE`` / ``ZIRO_PROJECT`` force an explicit root.
    Returns ``None`` when no project layer exists anywhere up the tree."""
    override = os.environ.get("ZIRO_WORKSPACE") or os.environ.get("ZIRO_PROJECT")
    if override:
        return Path(override).resolve()
    cur = (start or Path.cwd()).resolve()
    # The per-user config dir (``~/.ziro`` / ``ZIRO_HOME``) is NOT a project
    # workspace. On CI the checkout lives under ``$HOME`` (e.g.
    # ``/home/runner/work/...``), so a naive walk-up would find ``~/.ziro`` and
    # mistake the user root for a project root.
    home = Path.home()
    user_cfg = resolve_user_root().resolve()
    for d in (cur, *cur.parents):
        cfg = d / CONFIG_DIRNAME
        if not cfg.is_dir():
            continue
        if d == home or cfg.resolve() == user_cfg:
            continue
        return d
    return None


def project_config_dir() -> Path | None:
    """The project ``.ziro/`` directory (``find_project_root()/.ziro``) or None."""
    root = find_project_root()
    return (root / CONFIG_DIRNAME) if root is not None else None


def resolve_workspace_root() -> Path:
    """The project / working directory — the confinement anchor for fs, shell,
    and RAG. Precedence: an explicit ``ZIRO_WORKSPACE`` / a discovered project
    root (``.ziro`` walk-up) → a dev checkout's PACKAGE_ROOT → the cwd."""
    override = os.environ.get("ZIRO_WORKSPACE")
    if override:
        return Path(override).resolve()
    proj = find_project_root()
    if proj is not None:
        return proj
    if _is_dev_checkout():
        return PACKAGE_ROOT
    return Path.cwd().resolve()


def workspace_key(workspace: Path | None = None) -> str:
    """A stable, filesystem-safe key naming a workspace: ``<basename>-<8hex>``
    where the hash is ``sha256`` of the resolved real path. Readable under
    ``ls``, bounded (no MAX_PATH risk), collision-free across two repos that
    share a basename. Symlinks normalize (the real path is hashed). This is the
    primary key for per-project memory and per-workspace scratch, and the join
    key a gateway uses to enumerate projects."""
    root = (workspace or resolve_workspace_root()).resolve()
    digest = hashlib.sha256(str(root).encode("utf-8")).hexdigest()[:8]
    return f"{root.name}-{digest}"


def workspace_layer_keys(workspace: Path) -> list[str]:
    root = workspace.resolve()
    keys = [workspace_key(root)]
    main = _git_main_worktree(root)
    if main is not None and main.resolve() != root:
        keys.append(workspace_key(main))
    return keys


def resolve_project_dir(workspace: Path | None = None) -> Path:
    """The per-project state root outside the repo: ``~/.ziro/projects/<key>``.
    Holds project memory today; the gateway migration moves checkpoints / FAISS
    here later via this same seam."""
    root = workspace or resolve_workspace_root()
    return resolve_user_root() / "projects" / workspace_key(root)


def _git_main_worktree(root: Path) -> Path | None:
    """If ``root`` is a linked git worktree, return its MAIN repo working dir;
    else None. A worktree's ``.git`` is a FILE ``gitdir: <main>/.git/worktrees/
    <name>`` — the main working tree is the grandparent-of-``worktrees`` parent.
    Never shells out to git (torch-free, off the startup path); any parse
    failure yields None (→ no inheritance)."""
    gitfile = root / ".git"
    if not gitfile.is_file():
        return None  # a real repo (.git dir) or no repo → no parent to inherit
    try:
        text = gitfile.read_text("utf-8").strip()
        m = re.match(r"gitdir:\s*(.+)$", text)
        if not m:
            return None
        gitdir = Path(m.group(1).strip())
        # .../<main>/.git/worktrees/<name>  → main working dir is gitdir.parents[2]
        parts = gitdir.parts
        if "worktrees" not in parts or gitdir.name == "":
            return None
        git_root = gitdir.parent.parent  # the <main>/.git dir
        if git_root.name != ".git":
            return None
        return git_root.parent
    except (OSError, UnicodeDecodeError):
        return None


def memory_layers(workspace: Path | None = None) -> list[Path]:
    """Project-memory directories, most-specific first. A plain dir or a main
    repo → one layer. A linked git worktree → its own layer, then the main
    repo's as an inherited lower layer (reads merge, child shadows; writes
    always target layer 0)."""
    root = (workspace or resolve_workspace_root()).resolve()
    layers = [resolve_project_dir(root) / "memory"]
    main = _git_main_worktree(root)
    if main is not None and main.resolve() != root:
        layers.append(resolve_project_dir(main) / "memory")
    return layers


def sanitize_thread_id(thread_id: str) -> str:
    """A readable, separator-free folder name for a thread id. Not injective ("a b" and "a_b"
    share one); :func:`thread_dirname` adds the hash that makes it so."""
    sanitized = re.sub(r"[^A-Za-z0-9_.-]", "_", thread_id) or "_"
    if re.match(r"^\.+$", sanitized):
        return "_"
    # media keys reject a leading "." or "-", so those threads' blobs would read back missing
    return sanitized if re.match(r"[A-Za-z0-9_]", sanitized) else "_" + sanitized


def thread_dirname(thread_id: str) -> str:
    """One folder name per thread id on every OS: never ``..``, a separator or a drive, and
    the hash of the raw id keeps ids that sanitize or case-fold alike ("a b"/"a_b", "A"/"a",
    "a."/"a") apart (#219, #223), so the readable prefix can be cut short enough for
    Windows' 260-char paths (nested subagent ids)."""
    digest = hashlib.sha256(thread_id.encode("utf-8", "surrogatepass")).hexdigest()[:16]
    prefix = sanitize_thread_id(thread_id)[:48]
    # Windows opens "con.x-<hash>" as the console device, whatever follows the first dot
    if re.match(r"(?i)(con|prn|aux|nul|com[0-9]|lpt[0-9])\.", prefix):
        prefix = "_" + prefix
    return f"{prefix}-{digest}"


_SCRATCH_FALLBACK: dict[str, Path] = {}  # temp dir -> this process's private fallback root


def scratch_root() -> Path:
    """This user's private scratch root, created on first use (#223).

    POSIX: ``<temp>/ziro-<uid>``, mode 0o700, used only while it is a real dir (not a
    link) owned by us with no group/other bits. A shared ``/tmp`` lets anyone create that
    name first; such a dir is left alone (never chmodded or deleted) and this process
    falls back to a fresh ``mkdtemp`` folder, which the OS temp cleaner ages out.
    Windows: ``%TEMP%`` is already per-user, so ``<temp>/ziro`` with its inherited ACL."""
    temp = tempfile.gettempdir()
    if sys.platform == "win32":
        root = Path(temp) / "ziro"
        root.mkdir(exist_ok=True)
        return root
    if temp in _SCRATCH_FALLBACK:
        return _SCRATCH_FALLBACK[temp]
    uid = os.getuid()
    root = Path(temp) / f"ziro-{uid}"
    try:
        os.mkdir(root, 0o700)
        os.chmod(root, 0o700)  # the umask may have dropped bits; never adds group/other
    except FileExistsError:
        pass
    st = os.lstat(root)
    if stat.S_ISDIR(st.st_mode) and st.st_uid == uid and not st.st_mode & 0o077:
        return root
    from loguru import logger

    made = Path(tempfile.mkdtemp(prefix=f"ziro-{uid}-"))
    fallback = _SCRATCH_FALLBACK.setdefault(temp, made)  # atomic: racing threads share the first one
    if fallback != made:
        made.rmdir()
        return fallback
    logger.warning("scratch root {} is not a private folder you own; using {}", root, fallback)
    return fallback


def resolve_scratch_dir(thread_id: str, workspace: Path | None = None) -> Path:
    """Per-thread scratch under the private root: ``<root>/<key>/<thread_dirname>``,
    both levels created here with mode 0o700 (inherited ACL on Windows, see :func:`scratch_root`)."""
    key_dir = scratch_root() / workspace_key(workspace or resolve_workspace_root())
    thread_dir = key_dir / thread_dirname(thread_id)
    mode = 0o777 if sys.platform == "win32" else 0o700  # 3.13+ Windows maps 0o700 to an owner-only ACL
    key_dir.mkdir(mode=mode, exist_ok=True)
    thread_dir.mkdir(mode=mode, exist_ok=True)
    return thread_dir


def resolve_config_layers() -> list[Path]:
    """Ordered config roots, **most-specific first**:

        [ <project>/.ziro , <user>/.ziro (~/.ziro) , PACKAGE_ROOT ]

    Non-existent project/user layers are dropped; ``PACKAGE_ROOT`` (the bundled
    defaults) is **always** last, so there is always a complete config. A file /
    agent / skill lookup walks this list and takes the first hit; discovery
    merges across it with the most-specific layer shadowing lower ones."""
    layers: list[Path] = []
    proj = project_config_dir()
    if proj is not None and proj.is_dir():
        layers.append(proj)
    user = resolve_user_root()
    if user.is_dir():
        layers.append(user)
    layers.append(PACKAGE_ROOT)
    return layers


def skill_roots() -> list[Path]:
    """Skill directories across config layers, **most-specific first** (F39):

        [ <project>/.ziro/skills , <user>/skills (~/.ziro/skills) , <bundled>/skills ]

    Built on :func:`resolve_config_layers`; only existing dirs are returned. In a
    project → project + user + bundled; at a global root (no project ``.ziro``) →
    user + bundled only. The bottom-to-top model both the skills catalog and the
    indexer walk: a project/user skill shadows a bundled one of the same id. An
    untrusted project's root comes last, so its skills never replace another.

    Torch-free (a filesystem walk over the layer chain) — safe to import from the
    catalog and the torch-free TUI shell. If somehow no layer has a ``skills/``
    dir, falls back to the bundled ``SKILLS_DIR`` so callers always get a root.
    """
    from ziro.core.agent_profiles import _is_within, _untrusted_project_ziro

    untrusted = _untrusted_project_ziro()
    roots: list[Path] = []
    for layer in sorted(resolve_config_layers(), key=lambda layer: _is_within(layer, untrusted)):
        r = BUNDLED_SKILLS_DIR if layer == PACKAGE_ROOT else layer / "skills"
        if r.is_dir():
            roots.append(r)
    if not roots:
        roots.append(SKILLS_DIR)
    return roots


DATA_LOCATION_ENV = "ZIRO_DATA_LOCATION"
DATA_LOCATIONS = ("home", "project")
_SETTINGS_CACHE: dict[str, tuple[tuple[int, int], object]] = {}
_TRUST_CACHE: dict[tuple[str, str], bool] = {}


def _user_data_setting() -> object:
    """``data.location`` from the USER's ``settings.yaml`` (never a project's), or None.
    Cached on the file's mtime and size: this runs on every data-dir lookup."""
    path = resolve_user_root() / "settings.yaml"
    try:
        st = path.stat()
    except OSError:
        return None
    stamp = (st.st_mtime_ns, st.st_size)
    hit = _SETTINGS_CACHE.get(str(path))
    if hit is not None and hit[0] == stamp:
        return hit[1]
    value: object = None
    try:
        import yaml

        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        section = doc.get("data") if isinstance(doc, dict) else None
        value = section.get("location") if isinstance(section, dict) else None
    except Exception:  # noqa: BLE001  a broken file is the doctor's to report; the default stands
        value = None
    _SETTINGS_CACHE[str(path)] = (stamp, value)
    return value


def data_location() -> tuple[str, str]:
    """``(location, source)``: where a project's saved chats live, ``home`` or ``project``,
    and who chose it (``env``, ``settings`` or ``default``). ``ZIRO_DATA_LOCATION`` wins over
    the user's ``data.location``; an unknown value is ``home`` (``ziro config doctor`` names it)."""
    env = os.environ.get(DATA_LOCATION_ENV, "").strip().lower()
    if env:
        return (env if env in DATA_LOCATIONS else "home"), "env"
    value = _user_data_setting()
    if value is None:
        return "home", "default"
    text = str(value).strip().lower()
    return (text if text in DATA_LOCATIONS else "home"), "settings"


def _trusted_for_data(workspace: Path) -> bool:
    """Folder trust, cached per process until ``trusted.json`` changes: the data dir must
    not move under a running session because a config file was edited."""
    store = resolve_user_root() / "trusted.json"
    try:
        st = store.stat()
        stamp = f"{st.st_mtime_ns}:{st.st_size}"
    except OSError:
        stamp = "-"
    key = (str(workspace), f"{store}|{stamp}|{os.environ.get('ZIRO_TRUST_ALL', '')}")
    if key not in _TRUST_CACHE:
        from ziro.core.trust import is_trusted

        _TRUST_CACHE[key] = is_trusted(workspace)
    return _TRUST_CACHE[key]


def _has_project() -> bool:
    return bool(os.environ.get("ZIRO_WORKSPACE")) or find_project_root() is not None


def project_data_dir(workspace: Path | None = None) -> Path:
    """The in-folder data dir, ``<workspace>/.ziro/data``: where chats lived before they
    moved home, and where they live in ``project`` mode."""
    return (workspace or resolve_workspace_root()) / CONFIG_DIRNAME / "data"


def home_data_dir(workspace: Path | None = None) -> Path:
    """The per-project data dir in the user's home: ``~/.ziro/projects/<key>/data``."""
    return resolve_project_dir(workspace) / "data"


def uses_project_data(workspace: Path | None = None) -> bool:
    """True when this project's chats live in its own folder. A project's saved chat can
    carry approvals, so the folder copy is believed only when the person running ziro
    chose it: the env var always (they set the process up), the settings key only in a
    trusted folder (a hostile clone must not inherit a global preference)."""
    location, source = data_location()
    if location != "project":
        return False
    return source == "env" or _trusted_for_data((workspace or resolve_workspace_root()).resolve())


def resolve_workspace_data_dir() -> Path:
    """Per-project data (checkpoints, FAISS, audit, logs, transcripts).

    - explicit ``ZIRO_WORKSPACE`` or a discovered project ``.ziro`` →
      ``~/.ziro/projects/<key>/data`` (``home``, the default), or
      ``<workspace>/.ziro/data`` when :func:`uses_project_data`;
    - dev checkout (no project) → repo ``./data`` (zero change);
    - installed with no project → per-user ``~/.ziro/data`` (a global run keeps
      its threads under the user root, not the launch directory)."""
    if _has_project():
        root = resolve_workspace_root()
        return project_data_dir(root) if uses_project_data(root) else home_data_dir(root)
    if _is_dev_checkout():
        return PACKAGE_ROOT / "data"
    return resolve_user_root() / "data"


def data_identity() -> str:
    """The string that tags rows saved outside the data dir (spawn records, the tool
    journal, subagent transcripts, turn leases). In a project it is the in-folder path
    whichever location is active, so a chat copied home keeps matching its rows."""
    if _has_project():
        return str(project_data_dir())
    return str(resolve_workspace_data_dir())


def resolve_user_data_dir() -> Path:
    """Per-user data (memories, OAuth tokens, model catalog, UI prefs).

    Secrets never live inside a repo — they follow the user under ``~/.ziro``.
    Dev checkout (no ``ZIRO_HOME``) → repo ``./data`` (zero change)."""
    if _is_dev_checkout() and not os.environ.get("ZIRO_HOME"):
        return PACKAGE_ROOT / "data"
    return resolve_user_root()


def resolve_models_dir() -> Path:
    """Downloaded model artifacts (Llama-Guard GGUF, Piper voices) — large and
    user-global. Dev checkout (no ``ZIRO_HOME``) → repo ``./data/models``
    (consolidated under ``data/`` with the other runtime artifacts); otherwise
    ``~/.ziro/models``."""
    if _is_dev_checkout() and not os.environ.get("ZIRO_HOME"):
        return PACKAGE_ROOT / "data" / "models"
    return resolve_user_root() / "models"


# Import-time snapshots of the roots (dev: all == repo root). Hot / cwd-sensitive
# call sites should prefer the resolve_*() functions, which re-read the env.
WORKSPACE_ROOT = resolve_workspace_root()
USER_ROOT = resolve_user_root()

# Back-compat data constants. Their *value* now honors the partition (DATA_DIR is
# per-project workspace data; MODELS_DIR is per-user), but in a dev checkout both
# resolve to the repo dirs exactly as before. Per-USER sinks (ui_prefs, model
# catalog, OAuth tokens) import resolve_user_data_dir() directly, not DATA_DIR.
DATA_DIR = resolve_workspace_data_dir()
MODELS_DIR = resolve_models_dir()
