# F28 First-Run Onboarding & Session Pickers — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `pipx install ziro` → `ziro` → in-TUI wizard (API key mandatory, rest skippable) → user/thread/agent pickers → chat; all reconfigurable in-chat via `/settings`, `/threads`, `/user`; headless paths untouched.

**Architecture:** A torch-free `app/onboarding/` package (env file store, users registry, threads index, pure flow decision function) consumed by two renderers: full-screen Textual screens (`app/tui/screens/`) pushed before the chat screen, and rich/`input()` console prompts for the REPL path. The engine build (`ziro-graph` bg thread) starts only after the flow resolves `(user, agent, thread)` — F26's late-bound runner already supports this.

**Tech Stack:** Python 3.11, Textual, python-dotenv, httpx, pytest, pytest-textual-snapshot.

**Spec:** `docs/superpowers/specs/2026-07-04-first-run-onboarding-design.md`

## Global Constraints

- **Torch-free rule (F26):** `import app.main`, `import app.tui.app`, and everything in `app/onboarding/` and `app/tui/screens/` must not import torch (subprocess-guarded tests).
- **Config-freeze rule:** `app/core/config.py` freezes env into module constants at import. Nothing in `app/onboarding/` may import `app.core.config`, and the TUI flow must complete (setting `os.environ`) before the bg build imports it.
- **Env precedence:** real env vars > trusted project `.env` > `~/.ziro/.env`. Dev checkout loads repo `.env` first, unchanged. `load_dotenv` never overrides existing vars, so load order = precedence.
- **User ids:** `^[A-Za-z0-9_-]{1,64}$` (embedded in thread ids and store namespaces).
- **All JSON/env writes atomic:** temp file in same dir + `os.replace`; `chmod 0600` best-effort for `~/.ziro/.env` (no-op on Windows).
- **Headless is never interactive:** `-p`/`ziro-once` error to stderr and exit 1 when user/key are unresolvable. JSON contract unchanged.
- **Thread ids containing `::` are never indexed** (subagent/job threads).
- Windows dev box: run tests with `uv run pytest …`; type-check with `uv run mypy .`.
- Commit messages: conventional prefix + `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>` trailer (project convention).

---

### Task 1: `app/onboarding/fileio.py` + `env_store.py` — atomic IO and the user env layer

**Files:**
- Create: `app/onboarding/__init__.py`
- Create: `app/onboarding/fileio.py`
- Create: `app/onboarding/env_store.py`
- Test: `tests/test_onboarding_env_store.py`

**Interfaces:**
- Consumes: `app.core.paths.resolve_user_root`, `find_project_root`, `_is_dev_checkout`; `app.core.trust.is_trusted`; `dotenv.load_dotenv`, `dotenv.dotenv_values`.
- Produces (later tasks rely on these exact names):
  - `fileio.load_json(path: Path) -> dict` (missing/corrupt → `{}`)
  - `fileio.atomic_write_json(path: Path, data: dict) -> None`
  - `fileio.atomic_write_text(path: Path, text: str, *, secret: bool = False) -> None`
  - `env_store.USER_ENV_KEYS: tuple[str, ...]`
  - `env_store.user_env_path() -> Path`
  - `env_store.read_env_file(path: Path | None = None) -> dict[str, str]`
  - `env_store.persist_env(updates: dict[str, str], *, path: Path | None = None) -> Path`
  - `env_store.load_env_layers() -> None`
  - `env_store.api_key_present() -> bool`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_env_store.py
"""F28 — user env layer: atomic writes, precedence, key detection."""
from __future__ import annotations

import os
import stat
import sys

import pytest


@pytest.fixture()
def user_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    # isolate from any real project layer / repo .env — the dev-checkout branch
    # of load_env_layers() finds .env from CWD, so chdir into the tmp dir too.
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path / "home"


def test_persist_env_creates_file_and_sets_environ(user_home, monkeypatch):
    from app.onboarding.env_store import persist_env, read_env_file, user_env_path

    path = persist_env({"OPENROUTER_API_KEY": "sk-or-test123"})
    assert path == user_env_path()
    assert read_env_file()["OPENROUTER_API_KEY"] == "sk-or-test123"
    assert os.environ["OPENROUTER_API_KEY"] == "sk-or-test123"


def test_persist_env_merges_and_clears(user_home):
    from app.onboarding.env_store import persist_env, read_env_file

    persist_env({"OPENROUTER_API_KEY": "k1", "OPENROUTER_MODEL": "m1"})
    persist_env({"OPENROUTER_MODEL": "m2"})
    data = read_env_file()
    assert data == {"OPENROUTER_API_KEY": "k1", "OPENROUTER_MODEL": "m2"}
    persist_env({"OPENROUTER_MODEL": ""})  # empty ⇒ clear
    assert "OPENROUTER_MODEL" not in read_env_file()
    assert "OPENROUTER_MODEL" not in os.environ


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX perms only")
def test_persist_env_is_0600(user_home):
    from app.onboarding.env_store import persist_env

    path = persist_env({"OPENROUTER_API_KEY": "secret"})
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_load_env_layers_user_layer_never_overrides(user_home, monkeypatch):
    from app.onboarding.env_store import load_env_layers, persist_env

    persist_env({"OPENROUTER_API_KEY": "from-file"})
    monkeypatch.setenv("OPENROUTER_API_KEY", "from-env")
    load_env_layers()
    assert os.environ["OPENROUTER_API_KEY"] == "from-env"  # real env wins


def test_api_key_present(user_home, monkeypatch):
    from app.onboarding import env_store

    assert env_store.api_key_present() is False
    env_store.persist_env({"OPENROUTER_API_KEY": "sk-x"})
    assert env_store.api_key_present() is True


def test_load_json_tolerates_corrupt(tmp_path):
    from app.onboarding.fileio import atomic_write_json, load_json

    p = tmp_path / "x.json"
    assert load_json(p) == {}
    p.write_text("{not json", encoding="utf-8")
    assert load_json(p) == {}
    atomic_write_json(p, {"a": 1})
    assert load_json(p) == {"a": 1}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_onboarding_env_store.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'app.onboarding'`

- [ ] **Step 3: Implement**

```python
# app/onboarding/__init__.py
"""F28 — first-run onboarding & session pickers.

Torch-free, config-free foundations: the user env layer (~/.ziro/.env), the
users registry, the threads index, and the pure launch-flow decision function.
Nothing in this package may import ``app.core.config`` (it freezes env vars
into module constants at import — the wizard must run first)."""
```

```python
# app/onboarding/fileio.py
"""Atomic, tolerant file IO for the onboarding state files.

Every write goes to a temp file in the same directory then ``os.replace``, so
a crash mid-write can never leave a truncated registry/index; every read
treats a missing or corrupt file as empty (these files are rebuildable
metadata, never the source of truth)."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path


def load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 — missing / corrupt → empty
        return {}
    return data if isinstance(data, dict) else {}


def _atomic_write(path: Path, text: str, *, secret: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        if secret:
            try:
                os.chmod(tmp, 0o600)  # best-effort; no-op semantics on Windows
            except OSError:
                pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path: Path, text: str, *, secret: bool = False) -> None:
    _atomic_write(path, text, secret=secret)


def atomic_write_json(path: Path, data: dict) -> None:
    _atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2))
```

```python
# app/onboarding/env_store.py
"""The user env layer: ``~/.ziro/.env`` (F28).

Owns the full layered env load (dev repo ``.env`` / trusted project ``.env`` /
user ``~/.ziro/.env``) so both onboarding and ``app.core.config._load_env``
resolve identically. Precedence: real env vars > project > user — enforced by
load order, because ``load_dotenv`` never overrides an existing variable.

MUST NOT import ``app.core.config`` (it freezes env at import; the wizard has
to be able to run before config is ever imported)."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import dotenv_values, load_dotenv

from app.onboarding.fileio import atomic_write_text

# The keys the wizard / settings screen may write. Anything else in the file
# is preserved verbatim on merge but never authored by us.
USER_ENV_KEYS: tuple[str, ...] = (
    "OPENROUTER_API_KEY",
    "OPENROUTER_MODEL",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
    "LANGFUSE_HOST",
    "DATABASE_URL",
)


def user_env_path() -> Path:
    from app.core.paths import resolve_user_root

    return resolve_user_root() / ".env"


def read_env_file(path: Path | None = None) -> dict[str, str]:
    p = path or user_env_path()
    if not p.is_file():
        return {}
    return {k: v for k, v in dotenv_values(p).items() if v is not None}


def persist_env(updates: dict[str, str], *, path: Path | None = None) -> Path:
    """Merge ``updates`` into the user env file (atomic) AND apply them to
    ``os.environ`` so the current process sees them immediately (the engine
    build imports config later and reads correct values). An empty-string
    value clears the key from both."""
    p = path or user_env_path()
    data = read_env_file(p)
    for key, value in updates.items():
        if value:
            data[key] = value
            os.environ[key] = value
        else:
            data.pop(key, None)
            os.environ.pop(key, None)
    lines = "".join(f"{k}={v}\n" for k, v in data.items())
    atomic_write_text(p, lines, secret=True)
    return p


def load_env_layers() -> None:
    """The single layered env load (F19b trust rules + the F28 user layer).

    Dev checkout → repo ``.env`` first (unchanged behavior); installed → the
    trusted project's ``.env`` if any; then ALWAYS the user ``~/.ziro/.env``
    as the lowest file layer. Real env vars beat every file (no-override)."""
    from app.core.paths import _is_dev_checkout, find_project_root

    if _is_dev_checkout():
        load_dotenv()
    else:
        proj = find_project_root()
        if proj is not None:
            from app.core import trust

            if trust.is_trusted(proj):
                load_dotenv(proj / ".env")
    user_env = user_env_path()
    if user_env.is_file():
        load_dotenv(user_env)


def api_key_present() -> bool:
    """True when OPENROUTER_API_KEY is resolvable from any layer."""
    load_env_layers()
    return bool(os.environ.get("OPENROUTER_API_KEY"))
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_onboarding_env_store.py -v`
Expected: all PASS (the 0600 test skips on Windows)

- [ ] **Step 5: Commit**

```bash
git add app/onboarding tests/test_onboarding_env_store.py
git commit -m "feat(onboarding): user env layer ~/.ziro/.env with atomic IO (F28)"
```

---

### Task 2: Wire config to the shared env layers + dynamic API key

**Files:**
- Modify: `app/core/config.py:13-36` (`_load_env` body; add `get_api_key`; swap the three `api_key=OPENROUTER_API_KEY` call sites at ~383, ~435, ~488)
- Test: `tests/test_onboarding_env_store.py` (append)

**Interfaces:**
- Consumes: `app.onboarding.env_store.load_env_layers`.
- Produces: `app.core.config.get_api_key() -> str` — re-reads `os.environ` at call time so a `/settings` key change + graph rebuild picks up the new key without a process restart. `OPENROUTER_API_KEY` module constant kept for back-compat readers.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_onboarding_env_store.py`:

```python
def test_config_get_api_key_reads_environ_dynamically(monkeypatch):
    from app.core import config

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-live-rotated")
    assert config.get_api_key() == "sk-live-rotated"
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    # falls back to the import-time constant when unset
    assert config.get_api_key() == config.OPENROUTER_API_KEY
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_onboarding_env_store.py::test_config_get_api_key_reads_environ_dynamically -v`
Expected: FAIL — `AttributeError: module 'app.core.config' has no attribute 'get_api_key'`

- [ ] **Step 3: Implement**

In `app/core/config.py`, replace the body of `_load_env` (keep the docstring, updated):

```python
def _load_env() -> None:
    """Load env layers (F19b trust + F28 user layer): real env vars > trusted
    project ``.env`` > ``~/.ziro/.env``; dev checkout loads the repo ``.env``
    first, unchanged. Single source of truth: app.onboarding.env_store."""
    from app.onboarding.env_store import load_env_layers

    load_env_layers()
```

Directly under the `OPENROUTER_API_KEY = os.getenv(...)` line add:

```python
def get_api_key() -> str:
    """The CURRENT key — re-read from os.environ so an in-session key change
    (/settings, F28) takes effect on the next LLM (re)build. Falls back to the
    import-time constant."""
    return os.getenv("OPENROUTER_API_KEY", OPENROUTER_API_KEY)
```

Then change the three LLM-factory call sites (`get_llm`, `get_summary_llm`, `get_reflection_llm` — grep `api_key=OPENROUTER_API_KEY`) to `api_key=get_api_key(),`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_env_store.py tests/test_config.py -v`
Expected: all PASS (test_config.py guards no regression in the wrapper)

- [ ] **Step 5: Commit**

```bash
git add app/core/config.py tests/test_onboarding_env_store.py
git commit -m "feat(config): delegate env load to onboarding layers; dynamic get_api_key (F28)"
```

---

### Task 3: Users registry (`~/.ziro/users.json`)

**Files:**
- Create: `app/onboarding/users.py`
- Test: `tests/test_onboarding_users.py`

**Interfaces:**
- Consumes: `fileio.load_json` / `atomic_write_json`; `app.core.paths.resolve_user_root`.
- Produces:
  - `users.users_path() -> Path`
  - `users.load_registry() -> dict` — `{"last_user": str|None, "users": {id: {"created_at","last_used_at"}}}`
  - `users.list_users() -> list[str]` — most-recently-used first
  - `users.last_user() -> str | None`
  - `users.touch_user(user_id: str) -> None` — create-if-missing, stamp, set last_user; raises `ValueError` on invalid id
  - `users.validate_user_id(user_id: str) -> bool`
  - `users.suggest_user_id() -> str`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_users.py
"""F28 — users registry lifecycle."""
from __future__ import annotations

import pytest


@pytest.fixture()
def user_home(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path))
    return tmp_path


def test_empty_registry(user_home):
    from app.onboarding import users

    assert users.list_users() == []
    assert users.last_user() is None


def test_touch_creates_stamps_and_sets_last(user_home):
    from app.onboarding import users

    users.touch_user("ribhu")
    users.touch_user("alex")
    assert users.last_user() == "alex"
    assert users.list_users() == ["alex", "ribhu"]  # MRU first
    reg = users.load_registry()
    assert reg["users"]["ribhu"]["created_at"] <= reg["users"]["ribhu"]["last_used_at"]


def test_touch_rejects_invalid_id(user_home):
    from app.onboarding import users

    for bad in ("", "a b", "x" * 65, "sp/ash", "dot.dot"):
        with pytest.raises(ValueError):
            users.touch_user(bad)


def test_validate_and_suggest(user_home, monkeypatch):
    from app.onboarding import users

    assert users.validate_user_id("A-b_9")
    assert not users.validate_user_id("no way")
    monkeypatch.setattr("getpass.getuser", lambda: "Weird Name!")
    assert users.validate_user_id(users.suggest_user_id())


def test_corrupt_registry_treated_as_empty(user_home):
    from app.onboarding import users

    users.users_path().parent.mkdir(parents=True, exist_ok=True)
    users.users_path().write_text("[]", encoding="utf-8")  # wrong shape
    assert users.list_users() == []
    users.touch_user("ok")  # rewrites cleanly
    assert users.last_user() == "ok"
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_onboarding_users.py -v`
Expected: FAIL — `ModuleNotFoundError` / `ImportError` for `app.onboarding.users`

- [ ] **Step 3: Implement**

```python
# app/onboarding/users.py
"""F28 — the local users registry (``~/.ziro/users.json``).

Users are memory-scoping profiles, not accounts: a flat MRU registry so the
launcher can auto-apply the last user and the picker can list the rest."""
from __future__ import annotations

import getpass
import re
from datetime import datetime, timezone
from pathlib import Path

from app.onboarding.fileio import atomic_write_json, load_json

USER_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def users_path() -> Path:
    from app.core.paths import resolve_user_root

    return resolve_user_root() / "users.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_registry() -> dict:
    data = load_json(users_path())
    users = data.get("users")
    last = data.get("last_user")
    return {
        "last_user": last if isinstance(last, str) else None,
        "users": users if isinstance(users, dict) else {},
    }


def validate_user_id(user_id: str) -> bool:
    return bool(USER_ID_RE.match(user_id or ""))


def list_users() -> list[str]:
    """User ids, most-recently-used first."""
    users = load_registry()["users"]
    return sorted(users, key=lambda u: users[u].get("last_used_at", ""), reverse=True)


def last_user() -> str | None:
    return load_registry()["last_user"]


def touch_user(user_id: str) -> None:
    """Create-if-missing + stamp ``last_used_at`` + set ``last_user``."""
    if not validate_user_id(user_id):
        raise ValueError(
            f"Invalid user id {user_id!r} — use 1-64 chars of [A-Za-z0-9_-]."
        )
    reg = load_registry()
    entry = reg["users"].setdefault(user_id, {"created_at": _now()})
    entry["last_used_at"] = _now()
    reg["last_user"] = user_id
    atomic_write_json(users_path(), reg)


def suggest_user_id() -> str:
    """The OS username sanitized to a valid id (fallback: ``you``)."""
    try:
        raw = getpass.getuser()
    except Exception:  # noqa: BLE001 — env-dependent lookup
        raw = ""
    clean = re.sub(r"[^A-Za-z0-9_-]", "", raw)[:64]
    return clean or "you"
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_users.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/users.py tests/test_onboarding_users.py
git commit -m "feat(onboarding): users registry with MRU + last_user (F28)"
```

---

### Task 4: Threads index (`<DATA_DIR>/threads.json`) + backfill

**Files:**
- Create: `app/onboarding/threads_index.py`
- Test: `tests/test_onboarding_threads_index.py`

**Interfaces:**
- Consumes: `fileio`; `app.core.paths.resolve_workspace_data_dir`; stdlib `sqlite3`; `app.core.agent_profiles.all_agent_profiles` (backfill agent matching, lazy import).
- Produces:
  - `threads_index.index_path() -> Path`
  - `threads_index.load_index() -> dict[str, dict]`
  - `threads_index.threads_for(user_id: str) -> list[tuple[str, dict]]` — `last_at` desc
  - `threads_index.title_from_content(content) -> str` — str or multimodal block list → ≤60-char title
  - `threads_index.record_turn(thread_id, user_id, agent_id, content) -> None`
  - `threads_index.backfill_if_missing() -> None`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_threads_index.py
"""F28 — threads index: upsert, title-once, ordering, backfill."""
from __future__ import annotations

import sqlite3

import pytest


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    return tmp_path


def test_record_turn_upserts_and_titles_once(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "  Plan   my week please, it is a long one truly  ")
    entry = ti.load_index()["u1_default_aaaa0001"]
    assert entry["user"] == "u1" and entry["agent"] == "default"
    assert entry["title"] == "Plan my week please, it is a long one truly"
    first_created = entry["created_at"]
    ti.record_turn("u1_default_aaaa0001", "u1", "default", "second turn text")
    entry2 = ti.load_index()["u1_default_aaaa0001"]
    assert entry2["title"] == entry["title"]  # title set once
    assert entry2["created_at"] == first_created


def test_namespaced_threads_never_indexed(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("t1::sub::scout::1", "u1", "scout", "child run")
    assert ti.load_index() == {}


def test_threads_for_filters_and_sorts(ws):
    from app.onboarding import threads_index as ti

    ti.record_turn("u1_default_aaaa0001", "u1", "default", "one")
    ti.record_turn("u2_default_bbbb0002", "u2", "default", "two")
    ti.record_turn("u1_researcher_cccc0003", "u1", "researcher", "three")
    rows = ti.threads_for("u1")
    assert [tid for tid, _ in rows] == ["u1_researcher_cccc0003", "u1_default_aaaa0001"]


def test_title_from_multimodal_content(ws):
    from app.onboarding.threads_index import title_from_content

    blocks = [{"type": "text", "text": "look at this"}, {"type": "image_url", "image_url": {}}]
    assert title_from_content(blocks) == "look at this"
    assert title_from_content("x" * 100) == "x" * 60


def test_backfill_from_sqlite_checkpoints(ws):
    from app.core.paths import resolve_workspace_data_dir
    from app.onboarding import threads_index as ti

    db_dir = resolve_workspace_data_dir()
    db_dir.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(db_dir / "checkpoints.db")
    con.execute("CREATE TABLE checkpoints (thread_id TEXT, checkpoint_id TEXT)")
    con.executemany(
        "INSERT INTO checkpoints VALUES (?, ?)",
        [
            ("ribhu_default_aaaa0001", "c1"),
            ("ribhu_default_aaaa0001", "c2"),          # dup thread → one entry
            ("t1::sub::scout::1", "c3"),               # namespaced → skipped
            ("weird-no-agent-match", "c4"),            # unparseable → skipped
        ],
    )
    con.commit()
    con.close()

    ti.backfill_if_missing()
    idx = ti.load_index()
    assert list(idx) == ["ribhu_default_aaaa0001"]
    assert idx["ribhu_default_aaaa0001"]["user"] == "ribhu"
    assert idx["ribhu_default_aaaa0001"]["agent"] == "default"
    assert idx["ribhu_default_aaaa0001"]["title"] == ""  # untitled backfill

    # second call is a no-op (index exists now)
    ti.backfill_if_missing()
    assert list(ti.load_index()) == ["ribhu_default_aaaa0001"]
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_onboarding_threads_index.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Implement**

```python
# app/onboarding/threads_index.py
"""F28 — the per-workspace threads index (``<DATA_DIR>/threads.json``).

Metadata only (user, agent, title, timestamps) — checkpoints remain the source
of truth for content. Written at turn completion; backfilled once from an
existing checkpoint DB so pre-F28 installs see their old threads."""
from __future__ import annotations

import os
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.onboarding.fileio import atomic_write_json, load_json

_TITLE_MAX = 60
# {user}_{agent}_{8 hex} — user/agent may themselves contain '_', so backfill
# matches the agent segment against the KNOWN agent ids instead of guessing.
_SUFFIX_RE = re.compile(r"^(?P<base>.+)_(?P<hex>[0-9a-f]{8})$")


def index_path() -> Path:
    from app.core.paths import resolve_workspace_data_dir

    return resolve_workspace_data_dir() / "threads.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_index() -> dict[str, dict]:
    return load_json(index_path())


def threads_for(user_id: str) -> list[tuple[str, dict]]:
    """This user's threads, most recent activity first."""
    idx = load_index()
    rows = [(tid, e) for tid, e in idx.items()
            if isinstance(e, dict) and e.get("user") == user_id]
    rows.sort(key=lambda r: r[1].get("last_at", ""), reverse=True)
    return rows


def title_from_content(content: object) -> str:
    """First-message text → a ≤60-char, whitespace-collapsed title. Handles the
    multimodal block-list form of ``HumanMessage.content``."""
    if isinstance(content, list):
        text = " ".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("type") == "text"
        )
    else:
        text = str(content or "")
    return " ".join(text.split())[:_TITLE_MAX]


def record_turn(thread_id: str, user_id: str, agent_id: str, content: object) -> None:
    """Upsert at turn completion: ``created_at``/``title`` once, ``last_at``
    every turn. Namespaced ids (subagent/job threads) are never indexed."""
    if "::" in thread_id:
        return
    idx = load_index()
    entry = idx.setdefault(thread_id, {
        "user": user_id, "agent": agent_id, "title": "", "created_at": _now(),
    })
    if not entry.get("title"):
        entry["title"] = title_from_content(content)
    entry["user"], entry["agent"] = user_id, agent_id
    entry["last_at"] = _now()
    atomic_write_json(index_path(), idx)


def _parse_thread_id(thread_id: str, agent_ids: list[str]) -> tuple[str, str] | None:
    """``{user}_{agent}_{hex8}`` → (user, agent), matching agent against the
    known ids (longest first — both segments may contain '_')."""
    m = _SUFFIX_RE.match(thread_id)
    if not m:
        return None
    base = m.group("base")
    for aid in sorted(agent_ids, key=len, reverse=True):
        if base.endswith("_" + aid):
            user = base[: -(len(aid) + 1)]
            if user:
                return user, aid
    return None


def backfill_if_missing() -> None:
    """One-time: no ``threads.json`` yet but a checkpoint DB exists → seed
    untitled entries from its distinct thread ids. Best-effort on both
    backends; any failure leaves the index absent (index-forward from there)."""
    if index_path().is_file():
        return
    thread_ids: list[str] = []
    from app.core.paths import resolve_workspace_data_dir

    db = resolve_workspace_data_dir() / "checkpoints.db"
    if db.is_file():
        try:
            con = sqlite3.connect(db)
            thread_ids = [r[0] for r in con.execute(
                "SELECT DISTINCT thread_id FROM checkpoints"
            )]
            con.close()
        except sqlite3.Error:
            return
    elif os.getenv("DATABASE_URL"):
        try:  # prod: best-effort, never fatal, no hard psycopg dependency here
            import psycopg

            with psycopg.connect(os.environ["DATABASE_URL"]) as con:
                thread_ids = [r[0] for r in con.execute(
                    "SELECT DISTINCT thread_id FROM checkpoints"
                )]
        except Exception:  # noqa: BLE001
            return
    if not thread_ids:
        return
    from app.core.agent_profiles import all_agent_profiles

    agent_ids = [p.agent_id for p in all_agent_profiles()]
    idx: dict[str, dict] = {}
    stamp = _now()
    for tid in thread_ids:
        if "::" in tid:
            continue
        parsed = _parse_thread_id(tid, agent_ids)
        if parsed is None:
            continue
        user, agent = parsed
        idx[tid] = {"user": user, "agent": agent, "title": "",
                    "created_at": stamp, "last_at": stamp}
    atomic_write_json(index_path(), idx)
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_threads_index.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/threads_index.py tests/test_onboarding_threads_index.py
git commit -m "feat(onboarding): threads index with title-once upsert + checkpoint backfill (F28)"
```

---

### Task 5: Record turns into the index (TurnRunner + REPL)

**Files:**
- Modify: `app/cli/runner.py` — `run_turn` (after the `TurnResult(...)` is constructed, ~line 497)
- Modify: `app/main.py` — the REPL `_process` (after `reply_text` is computed, ~line 286)
- Test: `tests/test_onboarding_threads_index.py` (append)

**Interfaces:**
- Consumes: `threads_index.record_turn`, `threads_index.title_from_content`.
- Produces: every completed turn (TUI, headless `-p`, REPL) upserts the index.

- [ ] **Step 1: Write the failing test**

Append to `tests/test_onboarding_threads_index.py`:

```python
def test_run_turn_records_thread(ws, monkeypatch):
    """run_turn upserts the index with the human text as title."""
    import asyncio

    from langchain_core.messages import AIMessage, HumanMessage

    from app.cli.runner import TurnRunner
    from app.onboarding import threads_index as ti

    runner = TurnRunner.__new__(TurnRunner)  # no engine build — stub what run_turn touches
    runner.user_id = "u1"
    runner.thread_id = "u1_default_deadbeef"
    from tests.test_tui_snapshots import _FakeProfile

    runner.profile = _FakeProfile(agent_id="default")
    runner._config = {}

    async def fake_invoke(self, _input, _sink):  # class-level patch → bound: self first
        return {"messages": [AIMessage(content="hi")]}

    monkeypatch.setattr(TurnRunner, "_invoke", fake_invoke, raising=True)

    from app.graph.interrupts import InterruptResponse

    res = asyncio.run(runner.run_turn(
        HumanMessage(content="hello world"),
        renderer=lambda req: InterruptResponse(action="deny", source="auto"),
    ))
    assert res.reply == "hi"
    assert ti.load_index()["u1_default_deadbeef"]["title"] == "hello world"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_onboarding_threads_index.py::test_run_turn_records_thread -v`
Expected: FAIL — `KeyError: 'u1_default_deadbeef'` (nothing recorded)

- [ ] **Step 3: Implement**

In `app/cli/runner.py::run_turn`, right BEFORE the `return TurnResult(...)` statement, add:

```python
        # F28: index this thread for the launch/threads pickers (never namespaced ids).
        try:
            from app.onboarding.threads_index import record_turn

            record_turn(self.thread_id, self.user_id, self.profile.agent_id, human.content)
        except Exception:  # noqa: BLE001 — metadata write must never break a turn
            pass
```

In `app/main.py::chat`, inside `_process` right after `reply_text` is computed (after the `collect_turn_reply` else-branch, before `console.print("\n[agent]Agent:[/agent]")`), add:

```python
                # F28: index this thread for the pickers (best-effort metadata).
                try:
                    from app.onboarding.threads_index import record_turn

                    record_turn(session.thread_id, session.user_id,
                                session.profile.agent_id, human.content)
                except Exception:  # noqa: BLE001
                    pass
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_threads_index.py tests/test_runner.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/cli/runner.py app/main.py tests/test_onboarding_threads_index.py
git commit -m "feat(onboarding): record every completed turn into the threads index (F28)"
```

---

### Task 6: OpenRouter key validation helper

**Files:**
- Create: `app/onboarding/validate.py`
- Test: `tests/test_onboarding_validate.py`

**Interfaces:**
- Consumes: `httpx` (already a dependency).
- Produces: `validate.check_openrouter_key(key: str, *, transport: httpx.AsyncBaseTransport | None = None) -> str` returning `"ok" | "invalid" | "network"`; `validate.KEY_CHECK_URL`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_validate.py
"""F28 — live key validation against OpenRouter (stubbed transport)."""
from __future__ import annotations

import asyncio

import httpx


def _transport(status: int | None):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"].startswith("Bearer ")
        if status is None:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(status)

    return httpx.MockTransport(handler)


def test_ok_invalid_network():
    from app.onboarding.validate import check_openrouter_key

    assert asyncio.run(check_openrouter_key("k", transport=_transport(200))) == "ok"
    assert asyncio.run(check_openrouter_key("k", transport=_transport(401))) == "invalid"
    assert asyncio.run(check_openrouter_key("k", transport=_transport(None))) == "network"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_validate.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Implement**

```python
# app/onboarding/validate.py
"""F28 — live OpenRouter key check for the wizard/settings forms."""
from __future__ import annotations

import httpx

KEY_CHECK_URL = "https://openrouter.ai/api/v1/key"


async def check_openrouter_key(
    key: str, *, transport: httpx.AsyncBaseTransport | None = None
) -> str:
    """``ok`` (2xx) | ``invalid`` (any HTTP error status) | ``network``
    (transport failure — the caller offers save-anyway)."""
    try:
        async with httpx.AsyncClient(transport=transport, timeout=8.0) as client:
            r = await client.get(
                KEY_CHECK_URL, headers={"Authorization": f"Bearer {key}"}
            )
    except httpx.HTTPError:
        return "network"
    return "ok" if r.is_success else "invalid"
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_validate.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/validate.py tests/test_onboarding_validate.py
git commit -m "feat(onboarding): OpenRouter key validation helper (F28)"
```

---

### Task 7: Flow decision function (`app/onboarding/flow.py`)

**Files:**
- Create: `app/onboarding/flow.py`
- Test: `tests/test_onboarding_flow.py`

**Interfaces:**
- Consumes: `env_store.api_key_present`, `users.last_user`/`touch_user`, `threads_index.backfill_if_missing`/`threads_for`/`load_index`, `app.core.agent_profiles.list_agent_profiles`/`select_profile` (lazy).
- Produces (Tasks 10/11 build the two renderers on exactly these):
  - `Step(str, Enum)` — `WIZARD`, `USER`, `THREAD`, `AGENT`
  - `@dataclass FlowState` — fields shown below
  - `compute_steps(state: FlowState) -> list[Step]` — pure; recomputed after each step
  - `build_initial_state(*, user_flag, agent_flag, thread_flag, setup_forced=False) -> FlowState`
  - `apply_user(state, user_id: str) -> None` — touch registry + refresh `thread_count`
  - `apply_thread_choice(state, thread_id: str | None) -> None` — `None` ⇒ new thread; else resolve agent from index
  - `finalize(state) -> tuple[str, str, str | None]` — `(user_id, agent_id, thread_id_or_None)`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_flow.py
"""F28 — compute_steps decision matrix + state transitions (the feature's heart)."""
from __future__ import annotations

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


def _state(**kw):
    from app.onboarding.flow import FlowState

    base = dict(user_flag=None, agent_flag=None, thread_flag=None,
                setup_forced=False, key_present=True, user_id=None,
                thread_id=None, new_thread=False, agent_id=None,
                thread_count=0, agent_count=1)
    base.update(kw)
    return FlowState(**base)


def test_matrix():
    from app.onboarding.flow import Step, compute_steps

    # first run, nothing anywhere → wizard then user (thread/agent wait on user)
    assert compute_steps(_state(key_present=False)) == [Step.WIZARD, Step.USER]
    # key ok, no user resolved → user only
    assert compute_steps(_state()) == [Step.USER]
    # user resolved, no threads, one agent → done
    assert compute_steps(_state(user_id="u")) == []
    # user resolved, threads exist → thread step
    assert compute_steps(_state(user_id="u", thread_count=3)) == [Step.THREAD]
    # new thread chosen + 2 agents → agent step
    assert compute_steps(_state(user_id="u", new_thread=True, agent_count=2)) == [Step.AGENT]
    # no threads at all + 2 agents → agent step (a new thread is implied)
    assert compute_steps(_state(user_id="u", agent_count=2)) == [Step.AGENT]
    # resumed thread → no agent step even with many agents
    assert compute_steps(_state(user_id="u", thread_id="t", agent_count=5)) == []
    # agent flag pre-resolved → no agent step
    assert compute_steps(_state(user_id="u", new_thread=True, agent_id="default",
                                agent_count=5)) == []
    # setup forced → wizard even with a key present
    assert compute_steps(_state(setup_forced=True, user_id="u")) == [Step.WIZARD]


def test_build_initial_state_resolves_flags_and_last_user(iso):
    from app.onboarding import users
    from app.onboarding.flow import build_initial_state

    s = build_initial_state(user_flag="cli-user", agent_flag=None, thread_flag=None)
    assert s.user_id == "cli-user"          # flag applied + registry touched
    assert users.last_user() == "cli-user"

    s2 = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    assert s2.user_id == "cli-user"         # last_user auto-applies


def test_apply_thread_choice_resolves_agent_from_index(iso):
    from app.onboarding import threads_index as ti
    from app.onboarding.flow import apply_thread_choice

    ti.record_turn("u_researcher_aaaa0001", "u", "researcher", "hi")
    s = _state(user_id="u", thread_count=1)
    apply_thread_choice(s, "u_researcher_aaaa0001")
    assert s.thread_id == "u_researcher_aaaa0001"
    assert s.agent_id == "researcher"
    s2 = _state(user_id="u", thread_count=1)
    apply_thread_choice(s2, None)
    assert s2.new_thread is True and s2.thread_id is None


def test_finalize_defaults_agent(iso):
    from app.onboarding.flow import finalize

    user, agent, thread = finalize(_state(user_id="u"))
    assert user == "u" and thread is None
    assert isinstance(agent, str) and agent  # manifest default resolves
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_flow.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Implement**

```python
# app/onboarding/flow.py
"""F28 — the pure launch-flow decision function.

Both renderers (Textual screens, console prompts) run the same loop:
``compute_steps(state)`` → present the FIRST step → fold the answer into the
state → recompute — until no steps remain, then ``finalize`` yields the
``(user, agent, thread)`` trio the engine build needs.

Torch-free and config-free (see the package docstring)."""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class Step(str, Enum):
    WIZARD = "wizard"
    USER = "user"
    THREAD = "thread"
    AGENT = "agent"


@dataclass
class FlowState:
    # CLI flags (pre-resolutions)
    user_flag: str | None
    agent_flag: str | None
    thread_flag: str | None
    setup_forced: bool = False  # `ziro setup` — cleared by the wizard on completion
    # environment
    key_present: bool = False
    # progressively resolved
    user_id: str | None = None
    thread_id: str | None = None
    new_thread: bool = False
    agent_id: str | None = None
    # counts for the resolved user / install
    thread_count: int = 0
    agent_count: int = 1


def compute_steps(state: FlowState) -> list[Step]:
    """The remaining steps, in order. Pure — recompute after each answer."""
    steps: list[Step] = []
    if state.setup_forced or not state.key_present:
        steps.append(Step.WIZARD)
    if state.user_id is None:
        steps.append(Step.USER)
        return steps  # thread/agent depend on WHO the user is
    if state.thread_id is None and not state.new_thread and state.thread_count > 0:
        steps.append(Step.THREAD)
    starts_new = state.new_thread or (state.thread_id is None and state.thread_count == 0)
    if state.agent_id is None and starts_new and state.agent_count >= 2:
        steps.append(Step.AGENT)
    return steps


def _refresh_thread_count(state: FlowState) -> None:
    from app.onboarding.threads_index import threads_for

    state.thread_count = len(threads_for(state.user_id)) if state.user_id else 0


def apply_user(state: FlowState, user_id: str) -> None:
    """Fold a resolved user in: touch the registry, refresh their threads."""
    from app.onboarding.users import touch_user

    touch_user(user_id)
    state.user_id = user_id
    from app.onboarding.threads_index import backfill_if_missing

    backfill_if_missing()
    _refresh_thread_count(state)


def apply_thread_choice(state: FlowState, thread_id: str | None) -> None:
    """``None`` ⇒ '+ New thread'; else resume + auto-resolve its agent."""
    if thread_id is None:
        state.new_thread = True
        return
    state.thread_id = thread_id
    if state.agent_id is None:
        from app.onboarding.threads_index import load_index

        entry = load_index().get(thread_id)
        if isinstance(entry, dict) and entry.get("agent"):
            state.agent_id = entry["agent"]


def build_initial_state(
    *, user_flag: str | None, agent_flag: str | None, thread_flag: str | None,
    setup_forced: bool = False,
) -> FlowState:
    """Gather everything cheap + torch-free: env layers, registry, agent count.
    Flags pre-resolve their steps; last_user auto-applies (spec: remember last)."""
    from app.onboarding.env_store import api_key_present
    from app.onboarding.users import last_user

    state = FlowState(
        user_flag=user_flag, agent_flag=agent_flag, thread_flag=thread_flag,
        setup_forced=setup_forced, key_present=api_key_present(),
    )
    if agent_flag:
        state.agent_id = agent_flag
    try:
        from app.core.agent_profiles import list_agent_profiles

        state.agent_count = max(1, len(list_agent_profiles()))
    except Exception:  # noqa: BLE001 — a broken agent layer must not kill launch
        state.agent_count = 1
    resolved_user = user_flag or last_user()
    if resolved_user:
        apply_user(state, resolved_user)
    if thread_flag:
        apply_thread_choice(state, thread_flag)
    return state


def finalize(state: FlowState) -> tuple[str, str, str | None]:
    """The trio the engine build needs. ``thread_id=None`` means TurnRunner /
    ChatSession mints a fresh one (exactly today's default)."""
    assert state.user_id, "flow finalized without a resolved user"
    agent = state.agent_id
    if agent is None:
        from app.core.agent_profiles import select_profile

        agent = select_profile(None, interactive=False).agent_id
    return state.user_id, agent, state.thread_id
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_flow.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/flow.py tests/test_onboarding_flow.py
git commit -m "feat(onboarding): pure launch-flow decision function (F28)"
```

---

### Task 8: WizardScreen (Textual)

**Files:**
- Create: `app/tui/screens/__init__.py`
- Create: `app/tui/screens/wizard.py`
- Test: `tests/test_onboarding_screens.py`

**Interfaces:**
- Consumes: `env_store.persist_env`/`read_env_file`, `validate.check_openrouter_key`, `app.core.ui_prefs.set_theme_pref`, `app.tui.theme.discover_palettes`/`set_active`/`to_textual_theme`.
- Produces: `WizardScreen(Screen[bool])` — `WizardScreen(sections=WIZARD_SECTIONS)`; walks its sections linearly; dismisses `True` when finished. `WIZARD_SECTIONS = ("key", "model", "theme", "advanced")`; `WIZARD_MODELS: list[str]`. Task 13 reuses single-section instances (`WizardScreen(sections=("model",))`).

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_screens.py
"""F28 — wizard + picker screens (Textual Pilot)."""
from __future__ import annotations

import pytest
from textual.app import App


class _Host(App):
    """Minimal host app: pushes one screen, records its dismissal result."""

    def __init__(self, screen_factory):
        super().__init__()
        self._factory = screen_factory
        self.result = "UNSET"

    def on_mount(self) -> None:
        def _done(res) -> None:
            self.result = res

        self.push_screen(self._factory(), _done)


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


async def test_wizard_key_validated_then_skip_all(iso, monkeypatch):
    from app.onboarding import env_store
    from app.tui.screens import wizard as wz

    async def fake_check(key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_openrouter_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        key_input = app.screen.query_one("#wizard-key-input")
        key_input.focus()
        await pilot.pause()
        for ch in "sk-or-abc":
            await pilot.press(ch)
        await pilot.press("enter")          # validate + save + advance to model
        await pilot.pause()
        await pilot.press("ctrl+a")         # "skip all & start"
        await pilot.pause()
    assert app.result is True
    assert env_store.read_env_file()["OPENROUTER_API_KEY"] == "sk-or-abc"


async def test_wizard_invalid_key_blocks(iso, monkeypatch):
    from app.tui.screens import wizard as wz

    async def fake_check(key, *, transport=None):
        return "invalid"

    monkeypatch.setattr(wz, "check_openrouter_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        app.screen.query_one("#wizard-key-input").focus()
        await pilot.pause()
        for ch in "bad":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        status = app.screen.query_one("#wizard-status")
        assert "invalid" in str(status.render()).lower()
    assert app.result == "UNSET"  # never dismissed


async def test_wizard_esc_skips_optional_not_key(iso, monkeypatch):
    from app.tui.screens import wizard as wz

    async def fake_check(key, *, transport=None):
        return "ok"

    monkeypatch.setattr(wz, "check_openrouter_key", fake_check)
    app = _Host(lambda: wz.WizardScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("escape")         # on the KEY section: no-op
        await pilot.pause()
        assert app.result == "UNSET"
        app.screen.query_one("#wizard-key-input").focus()
        for ch in "sk-x":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        # now on model / theme / advanced — Esc walks through each remaining one
        await pilot.press("escape")
        await pilot.press("escape")
        await pilot.press("escape")
        await pilot.pause()
    assert app.result is True
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_screens.py -v`
Expected: FAIL — `app.tui.screens` missing

- [ ] **Step 3: Implement**

```python
# app/tui/screens/__init__.py
"""F28 — full-screen onboarding/session screens (wizard + pickers)."""
```

```python
# app/tui/screens/wizard.py
"""F28 — the first-run setup wizard as a full-screen Textual screen.

Sections: key (mandatory) → model → theme → advanced. Esc skips the current
OPTIONAL section; Ctrl+A finishes early once the key is saved ("skip all").
Each section persists atomically the moment it completes, so quitting
mid-wizard loses nothing already entered."""
from __future__ import annotations

from typing import ClassVar

from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Button, Input, OptionList, Static
from textual.widgets.option_list import Option

from app.onboarding.env_store import persist_env, read_env_file
from app.onboarding.validate import check_openrouter_key

WIZARD_SECTIONS: tuple[str, ...] = ("key", "model", "theme", "advanced")

# Curated, key-less shortlist (the OpenRouter catalog needs a working key).
WIZARD_MODELS: list[str] = [
    "google/gemini-2.5-flash-lite",
    "google/gemini-2.5-flash",
    "anthropic/claude-sonnet-4.5",
    "openai/gpt-5-mini",
    "deepseek/deepseek-chat-v3.1",
]

_TITLES = {
    "key": "OpenRouter API key  ·  required",
    "model": "Default model  ·  Esc to skip",
    "theme": "Theme  ·  Esc to skip",
    "advanced": "Langfuse & database  ·  Esc to skip",
}


class WizardScreen(Screen[bool]):
    """Dismisses ``True`` when the flow may proceed (key saved or was present)."""

    BINDINGS: ClassVar = [
        Binding("escape", "skip_section", "Skip", show=True),
        Binding("ctrl+a", "skip_all", "Skip all & start", show=True),
    ]

    DEFAULT_CSS = """
    WizardScreen { align: center middle; }
    #wizard-box { width: 76; max-width: 96%; height: auto; padding: 1 3;
                  border: round $primary; }
    #wizard-wordmark { text-style: bold; color: $primary; }
    #wizard-dots { color: $text-muted; margin-bottom: 1; }
    #wizard-title { text-style: bold; margin-bottom: 1; }
    #wizard-status { height: 2; color: $text-muted; }
    WizardScreen Input { margin-bottom: 1; }
    WizardScreen OptionList { max-height: 8; margin-bottom: 1; }
    """

    def __init__(self, sections: tuple[str, ...] = WIZARD_SECTIONS) -> None:
        super().__init__()
        self._sections = list(sections)
        self._idx = 0
        self._key_saved = bool(read_env_file().get("OPENROUTER_API_KEY"))
        self._network_soft_fail = False  # validation unreachable → allow save-anyway

    # ---- layout -----------------------------------------------------------
    def compose(self) -> ComposeResult:
        with Vertical(id="wizard-box"):
            yield Static("ZIRO — setup", id="wizard-wordmark")
            yield Static("", id="wizard-dots")
            yield Static("", id="wizard-title")
            yield Vertical(id="wizard-body")
            yield Static("", id="wizard-status")

    def on_mount(self) -> None:
        self._show_section()

    # ---- section machinery --------------------------------------------------
    def _section(self) -> str:
        return self._sections[self._idx]

    def _show_section(self) -> None:
        body = self.query_one("#wizard-body", Vertical)
        body.remove_children()
        sec = self._section()
        dots = "  ".join(
            ("●" if i == self._idx else "○") + " " + name
            for i, name in enumerate(self._sections)
        )
        self.query_one("#wizard-dots", Static).update(dots)
        self.query_one("#wizard-title", Static).update(_TITLES[sec])
        self.query_one("#wizard-status", Static).update("")
        if sec == "key":
            current = read_env_file().get("OPENROUTER_API_KEY", "")
            hint = f"current: ····{current[-4:]}  (Enter keeps it)" if current else \
                "Get one at openrouter.ai/keys — pasted input is hidden."
            body.mount(Static(hint))
            body.mount(Input(password=True, placeholder="sk-or-…",
                             id="wizard-key-input"))
        elif sec == "model":
            ol = OptionList(*[Option(m, id=m) for m in WIZARD_MODELS],
                            id="wizard-model-list")
            body.mount(Static("Pick a default model, type a custom id, or Esc:"))
            body.mount(ol)
            body.mount(Input(placeholder="custom model id (optional) — Enter to set",
                             id="wizard-model-input"))
            ol.focus()
        elif sec == "theme":
            from app.tui.theme import discover_palettes

            names = sorted(discover_palettes().keys())
            ol = OptionList(*[Option(n, id=n) for n in names], id="wizard-theme-list")
            body.mount(Static("Highlight previews live; Enter keeps it, Esc reverts:"))
            body.mount(ol)
            ol.focus()
        else:  # advanced
            body.mount(Static("All optional — leave blank to skip a field."))
            body.mount(Input(placeholder="LANGFUSE_PUBLIC_KEY", id="wizard-lf-pub"))
            body.mount(Input(placeholder="LANGFUSE_SECRET_KEY", password=True,
                             id="wizard-lf-sec"))
            body.mount(Input(placeholder="LANGFUSE_HOST (default cloud.langfuse.com)",
                             id="wizard-lf-host"))
            body.mount(Input(placeholder="DATABASE_URL (Postgres/pgvector — advanced)",
                             id="wizard-db-url"))
            body.mount(Button("Save & continue", id="wizard-adv-save",
                              variant="primary"))
            self.query_one("#wizard-lf-pub", Input).focus()
        if sec == "key":
            self.query_one("#wizard-key-input", Input).focus()

    def _advance(self) -> None:
        self._idx += 1
        if self._idx >= len(self._sections):
            self.dismiss(True)
            return
        self._show_section()

    # ---- actions ------------------------------------------------------------
    def action_skip_section(self) -> None:
        if self._section() == "key" and not self._key_saved:
            self.query_one("#wizard-status", Static).update(
                "The API key is required — Ziro cannot run without it."
            )
            return
        self._advance()

    def action_skip_all(self) -> None:
        if not self._key_saved:
            self.query_one("#wizard-status", Static).update(
                "Enter the API key first, then you can skip the rest."
            )
            return
        self.dismiss(True)

    # ---- events ---------------------------------------------------------------
    async def on_input_submitted(self, event: Input.Submitted) -> None:
        sec = self._section()
        if event.input.id == "wizard-key-input":
            key = event.value.strip()
            if not key and self._key_saved:
                self._advance()  # keeping the existing key
                return
            if not key:
                self.query_one("#wizard-status", Static).update("Paste a key first.")
                return
            self._validate_key(key)
        elif event.input.id == "wizard-model-input" and sec == "model":
            model = event.value.strip()
            if model:
                persist_env({"OPENROUTER_MODEL": model})
            self._advance()

    @work(exclusive=True)
    async def _validate_key(self, key: str) -> None:
        status = self.query_one("#wizard-status", Static)
        status.update("validating…")
        verdict = await check_openrouter_key(key)
        if verdict == "ok" or (verdict == "network" and self._network_soft_fail):
            persist_env({"OPENROUTER_API_KEY": key})
            self._key_saved = True
            note = " (saved unverified — network unreachable)" if verdict != "ok" else ""
            status.update(f"key saved{note}")
            self._advance()
        elif verdict == "network":
            self._network_soft_fail = True
            status.update("Could not reach openrouter.ai — press Enter again to save anyway.")
        else:
            status.update("That key looks invalid (401 from OpenRouter) — check and retry.")

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        sec = self._section()
        if sec == "model" and event.option_list.id == "wizard-model-list":
            persist_env({"OPENROUTER_MODEL": str(event.option.id)})
            self._advance()
        elif sec == "theme" and event.option_list.id == "wizard-theme-list":
            from app.core.ui_prefs import set_theme_pref

            set_theme_pref(str(event.option.id))
            self._advance()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if self._section() == "theme" and event.option_list.id == "wizard-theme-list":
            try:  # live preview — same machinery as /theme
                from app.tui.theme import set_active, to_textual_theme

                set_active(str(event.option.id))
                from app.tui.theme import active

                self.app.register_theme(to_textual_theme(active()))
                self.app.theme = active().name
            except Exception:  # noqa: BLE001 — preview must never crash the wizard
                pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "wizard-adv-save":
            updates = {
                "LANGFUSE_PUBLIC_KEY": self.query_one("#wizard-lf-pub", Input).value.strip(),
                "LANGFUSE_SECRET_KEY": self.query_one("#wizard-lf-sec", Input).value.strip(),
                "LANGFUSE_HOST": self.query_one("#wizard-lf-host", Input).value.strip(),
                "DATABASE_URL": self.query_one("#wizard-db-url", Input).value.strip(),
            }
            persist_env({k: v for k, v in updates.items() if v})
            self._advance()
```

Note for the implementer: if `app.tui.theme` exposes a different apply-helper name, mirror whatever `app/tui/app.py::_switch_theme` calls — the preview block must reuse that exact mechanism.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_screens.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/tui/screens tests/test_onboarding_screens.py
git commit -m "feat(tui): first-run setup wizard screen (F28)"
```

---

### Task 9: Picker screens (user / thread / agent)

**Files:**
- Create: `app/tui/screens/pickers.py`
- Test: `tests/test_onboarding_screens.py` (append)

**Interfaces:**
- Consumes: `users.list_users`/`suggest_user_id`/`validate_user_id`; rows from `threads_index.threads_for`; `app.core.agent_profiles.list_agent_profiles`.
- Produces:
  - `UserPickerScreen(Screen[str])` — dismisses with the chosen/created user id
  - `ThreadPickerScreen(Screen[str | None])` — `ThreadPickerScreen(rows, allow_new=True)`; dismisses `None` for "+ New thread", else the thread id
  - `AgentPickerScreen(Screen[str])` — dismisses with the agent id
  - `_age(iso_ts: str) -> str` — relative-age formatting helper

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_onboarding_screens.py`:

```python
async def test_user_picker_create_and_pick(iso):
    from app.onboarding import users
    from app.tui.screens.pickers import UserPickerScreen

    users.touch_user("existing")
    app = _Host(lambda: UserPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")  # first option = suggested/new-user input flow
        await pilot.pause()
        # the create-input is prefilled with the OS suggestion; Enter accepts
        await pilot.press("enter")
        await pilot.pause()
    assert isinstance(app.result, str) and users.validate_user_id(app.result)


async def test_thread_picker_new_default_and_resume(iso):
    from app.tui.screens.pickers import ThreadPickerScreen

    rows = [("u_default_aaaa0001", {"title": "Plan week", "agent": "default",
                                    "last_at": "2026-07-04T10:00:00+00:00"})]
    app = _Host(lambda: ThreadPickerScreen(rows))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")  # highlighted default = "+ New thread"
        await pilot.pause()
    assert app.result is None

    app2 = _Host(lambda: ThreadPickerScreen(rows))
    async with app2.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "enter")
        await pilot.pause()
    assert app2.result == "u_default_aaaa0001"


async def test_agent_picker_lists_enabled_agents(iso):
    from app.tui.screens.pickers import AgentPickerScreen

    app = _Host(lambda: AgentPickerScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("enter")
        await pilot.pause()
    assert isinstance(app.result, str) and app.result  # a real agent id
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_screens.py -k picker -v`
Expected: FAIL — `pickers` module missing

- [ ] **Step 3: Implement**

```python
# app/tui/screens/pickers.py
"""F28 — user / thread / agent full-screen pickers.

Same visual family as the wizard (centered box, OptionList, Enter picks).
Reused by the launch flow AND the in-chat /user + /threads commands."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import ClassVar

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import Screen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

_BOX_CSS = """
{cls} {{ align: center middle; }}
#pick-box {{ width: 76; max-width: 96%; height: auto; padding: 1 3;
             border: round $primary; }}
#pick-title {{ text-style: bold; color: $primary; margin-bottom: 1; }}
#pick-hint {{ color: $text-muted; height: 2; }}
{cls} OptionList {{ max-height: 14; margin-bottom: 1; }}
"""


def _age(iso_ts: str) -> str:
    """'3h ago' style relative age from an ISO timestamp ('' on garbage)."""
    try:
        then = datetime.fromisoformat(iso_ts)
    except (TypeError, ValueError):
        return ""
    delta = datetime.now(timezone.utc) - then
    secs = int(delta.total_seconds())
    if secs < 90:
        return "just now"
    for unit, span in (("m", 60), ("h", 3600), ("d", 86400)):
        if secs < span * 99:
            return f"{max(1, secs // span)}{unit} ago"
    return f"{secs // 86400}d ago"


class UserPickerScreen(Screen[str]):
    """List existing users (MRU first) + a create row; dismisses the user id."""

    DEFAULT_CSS = _BOX_CSS.format(cls="UserPickerScreen")
    _NEW = "__new__"

    def compose(self) -> ComposeResult:
        from app.onboarding.users import list_users, suggest_user_id

        existing = list_users()
        options = [Option(f"+ New user  ({suggest_user_id()})", id=self._NEW)]
        options += [Option(uid, id=uid) for uid in existing]
        with Vertical(id="pick-box"):
            yield Static("Who is chatting?", id="pick-title")
            yield OptionList(*options, id="user-list")
            yield Input(placeholder="new user id (letters, digits, - _)",
                        id="user-new-input", classes="hidden")
            yield Static("Enter to choose · type to create", id="pick-hint")

    def on_mount(self) -> None:
        self.query_one("#user-new-input", Input).display = False
        self.query_one("#user-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        from app.onboarding.users import suggest_user_id

        if event.option.id == self._NEW:
            box = self.query_one("#user-new-input", Input)
            box.display = True
            box.value = suggest_user_id()
            box.focus()
        else:
            self.dismiss(str(event.option.id))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        from app.onboarding.users import validate_user_id

        uid = event.value.strip()
        if validate_user_id(uid):
            self.dismiss(uid)
        else:
            self.query_one("#pick-hint", Static).update(
                "Invalid id — 1-64 chars of letters, digits, - and _."
            )


class ThreadPickerScreen(Screen[str | None]):
    """'+ New thread' (default) above resumable threads; dismisses id or None."""

    DEFAULT_CSS = _BOX_CSS.format(cls="ThreadPickerScreen")
    _NEW = "__new__"

    def __init__(self, rows: list[tuple[str, dict]], allow_new: bool = True) -> None:
        super().__init__()
        self._rows = rows
        self._allow_new = allow_new

    def compose(self) -> ComposeResult:
        options: list[Option] = []
        if self._allow_new:
            options.append(Option("+ New thread", id=self._NEW))
        for tid, e in self._rows:
            title = e.get("title") or tid
            label = f"{title}  ·  {e.get('agent', '?')}  ·  {_age(e.get('last_at', ''))}"
            options.append(Option(label, id=tid))
        with Vertical(id="pick-box"):
            yield Static("Pick a thread", id="pick-title")
            yield OptionList(*options, id="thread-list")
            yield Static("Enter to choose · Esc for new thread", id="pick-hint")

    BINDINGS: ClassVar = [Binding("escape", "new_thread", "New thread", show=False)]

    def action_new_thread(self) -> None:
        if self._allow_new:
            self.dismiss(None)

    def on_mount(self) -> None:
        self.query_one("#thread-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(None if event.option.id == self._NEW else str(event.option.id))


class AgentPickerScreen(Screen[str]):
    """One row per enabled agent (name · model · description); dismisses id."""

    DEFAULT_CSS = _BOX_CSS.format(cls="AgentPickerScreen")

    def compose(self) -> ComposeResult:
        from app.core.agent_profiles import list_agent_profiles

        options = []
        for p in list_agent_profiles():
            model = p.model or "env default"
            options.append(Option(f"{p.name}  ·  {model}\n  {p.description}",
                                  id=p.agent_id))
        with Vertical(id="pick-box"):
            yield Static("Pick an agent", id="pick-title")
            yield OptionList(*options, id="agent-list")
            yield Static("Enter to choose", id="pick-hint")

    def on_mount(self) -> None:
        self.query_one("#agent-list", OptionList).focus()

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        self.dismiss(str(event.option.id))
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_screens.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/tui/screens/pickers.py tests/test_onboarding_screens.py
git commit -m "feat(tui): user/thread/agent picker screens (F28)"
```

---

### Task 10: Launch integration — flow in ZiroTUI, `_launch_tui` reorder, `ziro setup`, optional `--user`, headless fallbacks

**Files:**
- Modify: `app/tui/app.py` — `__init__` (~line 114), `on_mount` (~line 256); add `_advance_flow`
- Modify: `app/main.py` — `_launch_tui` (~line 487), `main()` (~line 595): subcommand router, `--user` optional, headless resolution
- Modify: `app/cli/chat_once.py` — `--user` optional (~line 133) + same fallback
- Test: `tests/test_onboarding_launch.py`

**Interfaces:**
- Consumes: `flow.FlowState`/`compute_steps`/`apply_user`/`apply_thread_choice`/`finalize`/`build_initial_state`, `env_store.api_key_present`, `users.last_user`, the Task 8/9 screens.
- Produces:
  - `ZiroTUI(..., flow_state: FlowState | None = None, on_flow_complete: Callable[[str, str, str | None], None] | None = None)`
  - `ZiroTUI._advance_flow()` — screen-driving loop
  - `ziro setup` subcommand; `--user` optional on `ziro` and `ziro-once`
  - headless error contract: no user → stderr `run 'ziro' once interactively or pass --user`, exit 1; no key → stderr `OPENROUTER_API_KEY is not configured — run 'ziro' (or 'ziro setup') to set it`, exit 1

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_launch.py
"""F28 — launch flow wiring: TUI flow completion, headless contracts, guards."""
from __future__ import annotations

import subprocess
import sys

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


async def test_tui_flow_completes_with_trio(iso, monkeypatch):
    """Key present + last_user set + agent pre-resolved + no threads → zero
    screens; the completion callback fires immediately with the resolved trio.
    (agent_flag pins the agent: this repo ships 3 enabled agents, so an
    unresolved agent would legitimately open the agent picker.)"""
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from app.onboarding import users
    from app.onboarding.flow import build_initial_state
    from app.tui.app import ZiroTUI

    users.touch_user("ribhu")
    state = build_initial_state(user_flag=None, agent_flag="default", thread_flag=None)
    got: list = []
    app = ZiroTUI(flow_state=state,
                  on_flow_complete=lambda u, a, t: got.append((u, a, t)))
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
    assert got == [("ribhu", "default", None)]


async def test_tui_flow_pushes_user_picker_on_first_run(iso, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    from app.onboarding.flow import build_initial_state
    from app.tui.app import ZiroTUI
    from app.tui.screens.pickers import UserPickerScreen

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    app = ZiroTUI(flow_state=state, on_flow_complete=lambda u, a, t: None)
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        assert isinstance(app.screen, UserPickerScreen)


def test_headless_requires_user_and_key(iso):
    """-p with no resolvable user (fresh HOME) errors cleanly, exit 1."""
    import os

    env = dict(os.environ)
    env.pop("OPENROUTER_API_KEY", None)
    proc = subprocess.run(
        [sys.executable, "-m", "app.main", "-p", "hi"],
        capture_output=True, text=True, env=env, timeout=120,
    )
    assert proc.returncode == 1
    assert "--user" in proc.stderr or "OPENROUTER_API_KEY" in proc.stderr


def test_onboarding_imports_are_torch_and_config_free():
    code = (
        "import os, sys, tempfile\n"
        "os.environ['ZIRO_HOME'] = tempfile.mkdtemp()\n"
        "os.environ['ZIRO_WORKSPACE'] = tempfile.mkdtemp()\n"
        "from app.onboarding.flow import build_initial_state, finalize\n"
        "import app.tui.screens.wizard, app.tui.screens.pickers\n"
        "s = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)\n"
        "s.user_id = 'u'\n"
        "finalize(s)  # flow completion itself must also stay config-free\n"
        "bad = [m for m in ('torch', 'app.core.config') if m in sys.modules]\n"
        "sys.exit(1 if bad else 0)\n"
    )
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert proc.returncode == 0, f"onboarding pulled forbidden modules:\n{proc.stderr[:800]}"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_launch.py -v`
Expected: FAIL — `ZiroTUI.__init__() got an unexpected keyword argument 'flow_state'`; headless test fails on today's `--user required` argparse error (exit 2)

- [ ] **Step 3: Implement — ZiroTUI flow support**

In `app/tui/app.py::__init__`, extend the signature and store the two params (after `initial_theme`):

```python
    def __init__(self, runner: "TurnRunner | None" = None,
                 graph_loop: "asyncio.AbstractEventLoop | None" = None,
                 initial_theme: str | None = None,
                 flow_state: "FlowState | None" = None,
                 on_flow_complete: "Callable[[str, str, str | None], None] | None" = None) -> None:
```

(add `from app.onboarding.flow import FlowState` to the module's `TYPE_CHECKING` block and `Callable` to typing imports), then in the body:

```python
        # F28: pending launch-flow (wizard/pickers). None ⇒ nothing to run.
        self._flow_state = flow_state
        self._on_flow_complete = on_flow_complete
```

At the END of `on_mount`, add:

```python
        # F28: run the launch flow (wizard/pickers) before the engine build starts.
        if self._flow_state is not None:
            self._advance_flow()
```

Add the method (near `attach_runner`):

```python
    def _advance_flow(self) -> None:
        """F28: present the next launch-flow step as a full-screen Screen; when no
        steps remain, hand the resolved (user, agent, thread) trio to the launcher
        (which starts the bg engine build). Each screen's dismiss-callback folds
        the answer into the FlowState and recurses."""
        from app.onboarding.flow import Step, apply_thread_choice, apply_user, compute_steps, finalize

        state = self._flow_state
        if state is None:
            return
        steps = compute_steps(state)
        if not steps:
            self._flow_state = None
            user, agent, thread = finalize(state)
            if self._on_flow_complete is not None:
                self._on_flow_complete(user, agent, thread)
            return
        step = steps[0]
        if step is Step.WIZARD:
            from app.tui.screens.wizard import WizardScreen

            def _wizard_done(_ok: bool | None) -> None:
                from app.onboarding.env_store import api_key_present

                state.key_present = api_key_present()
                state.setup_forced = False
                self._advance_flow()

            self.push_screen(WizardScreen(), _wizard_done)
        elif step is Step.USER:
            from app.tui.screens.pickers import UserPickerScreen

            def _user_done(uid: str | None) -> None:
                if uid:
                    apply_user(state, uid)
                self._advance_flow()

            self.push_screen(UserPickerScreen(), _user_done)
        elif step is Step.THREAD:
            from app.onboarding.threads_index import threads_for
            from app.tui.screens.pickers import ThreadPickerScreen

            def _thread_done(tid: str | None) -> None:
                apply_thread_choice(state, tid)
                self._advance_flow()

            self.push_screen(ThreadPickerScreen(threads_for(state.user_id or "")),
                             _thread_done)
        else:  # Step.AGENT
            from app.tui.screens.pickers import AgentPickerScreen

            def _agent_done(aid: str | None) -> None:
                if aid:
                    state.agent_id = aid
                self._advance_flow()

            self.push_screen(AgentPickerScreen(), _agent_done)
```

- [ ] **Step 4: Implement — `_launch_tui` reorder + `main()` changes**

Rewrite `_launch_tui` (keep `_silence_console_logging`/`_make_console_encoding_safe`/loop plumbing; the diff is: no console `select_profile`, bg thread starts from the flow callback):

```python
def _launch_tui(args, setup_forced: bool = False) -> bool:
    """Launch the Textual TUI. Returns False (caller degrades) if Textual is absent.

    F28: the launch flow (wizard/pickers) runs INSIDE the app as full-screen
    Screens; the graph engine build starts only when the flow hands back the
    resolved (user, agent, thread) trio. F26 semantics unchanged after that:
    the engine builds on the dedicated background loop and attaches via
    attach_runner; input typed meanwhile queues."""
    try:
        from app.tui.app import ZiroTUI  # F26: torch-free import → shell paints fast
    except ImportError:
        return False
    import threading

    from app.onboarding.flow import build_initial_state

    state = build_initial_state(
        user_flag=args.user, agent_flag=args.agent, thread_flag=args.thread,
        setup_forced=setup_forced,
    )

    _silence_console_logging()
    _make_console_encoding_safe()

    graph_loop = asyncio.new_event_loop()
    stop = threading.Event()

    def _bg(user_id: str, agent_id: str, thread_id: str | None) -> None:
        async def _hold() -> None:
            from app.cli.runner import TurnRunner

            try:
                runner = TurnRunner(
                    user_id, agent=agent_id, thread_id=thread_id, interactive=True,
                    reasoning_effort=getattr(args, "think", None),
                )
                async with runner.session():  # build graph; keep store/cp open
                    app.call_from_thread(app.attach_runner, runner)
                    while not stop.is_set():
                        await asyncio.sleep(0.1)
            except BaseException as exc:  # surface a build failure IN the shell
                try:
                    app.call_from_thread(app.boot_failed, repr(exc))
                except Exception:  # noqa: BLE001 — app not running / shutting down
                    pass

        try:
            graph_loop.run_until_complete(_hold())
        finally:
            graph_loop.close()

    threads: list[threading.Thread] = []

    def _on_flow_complete(user_id: str, agent_id: str, thread_id: str | None) -> None:
        t = threading.Thread(target=_bg, args=(user_id, agent_id, thread_id),
                             name="ziro-graph", daemon=True)
        threads.append(t)
        t.start()

    app = ZiroTUI(
        graph_loop=graph_loop,
        initial_theme=_resolve_initial_theme(getattr(args, "theme", None)),
        flow_state=state,
        on_flow_complete=_on_flow_complete,
    )
    try:
        app.run()  # paints the shell immediately; the engine attaches when built
    finally:
        stop.set()
        graph_loop.call_soon_threadsafe(lambda: None)  # wake the hold loop
        if not threads:
            graph_loop.close()  # flow never completed → nobody else closes it
    return True
```

(Preserve whatever join/cleanup the current tail does with its `thread` variable, applied to `threads`.)

In `main()`:

1. Add the `setup` route next to `init`/`agents` (BEFORE argparse):

```python
    setup_forced = False
    if argv and argv[0] == "setup":
        setup_forced = True
        sys.argv = [sys.argv[0], *argv[1:]]  # strip the subcommand; keep flags
```

2. Make `--user` optional:

```python
    parser.add_argument("--user", default=None,
                        help="User ID (scopes long-term memory). Omit: last-used "
                             "user, or the first-run picker.")
```

3. In the `-p` headless branch, resolve the user + key FIRST (before `print_once`):

```python
    if args.print_msg is not None:
        from app.cli.runner import print_once
        from app.onboarding.env_store import load_env_layers
        from app.onboarding.users import last_user

        load_env_layers()
        user_id = args.user or last_user()
        if not user_id:
            print("error: no user configured — run 'ziro' once interactively "
                  "or pass --user", file=sys.stderr)
            sys.exit(1)
        import os as _os

        if not _os.getenv("OPENROUTER_API_KEY"):
            print("error: OPENROUTER_API_KEY is not configured — run 'ziro' "
                  "(or 'ziro setup') to set it", file=sys.stderr)
            sys.exit(1)
        ...  # existing try/except print_once block, with user_id instead of args.user
```

4. Pass `setup_forced` into `_launch_tui(args, setup_forced)`; the REPL fallback path is Task 11 (until then, `asyncio.run(chat(...))` needs `args.user or last_user()` as a stopgap — Task 11 replaces it with the console flow).

In `app/cli/chat_once.py::main`, change `--user` to `default=None` and after parsing:

```python
    from app.onboarding.env_store import load_env_layers
    from app.onboarding.users import last_user

    load_env_layers()
    user_id = args.user or last_user()
    if not user_id:
        print("error: no user configured — run 'ziro' once interactively "
              "or pass --user", file=sys.stderr)
        raise SystemExit(1)
```

and thread `user_id` through the existing calls in place of `args.user`.

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/test_onboarding_launch.py tests/test_instant_tui.py tests/test_tui.py -v`
Expected: all PASS (instant-TUI + existing TUI suites guard the F26 invariants)

- [ ] **Step 6: Commit**

```bash
git add app/tui/app.py app/main.py app/cli/chat_once.py tests/test_onboarding_launch.py
git commit -m "feat(launch): in-TUI onboarding flow, ziro setup, optional --user, headless contracts (F28)"
```

---

### Task 11: REPL console fallback (`app/onboarding/prompts.py`)

**Files:**
- Create: `app/onboarding/prompts.py`
- Modify: `app/main.py` — the REPL branch of `main()` (the `asyncio.run(chat(...))` call, ~line 684)
- Test: `tests/test_onboarding_prompts.py`

**Interfaces:**
- Consumes: `flow.*` (same loop as the TUI), `validate.check_openrouter_key`, `env_store.persist_env`, `users`, `threads_index.threads_for`; stdlib `getpass`, `input`.
- Produces: `prompts.run_flow_console(state: FlowState) -> tuple[str, str, str | None]` — blocking console version of the whole flow; used by `--no-tui`/`--voice`/no-Textual interactive launches.

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_prompts.py
"""F28 — console-prompt fallback drives the same flow as the TUI screens."""
from __future__ import annotations

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)  # dev-checkout load_dotenv() reads .env from CWD
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    return tmp_path


def test_console_flow_first_run(iso, monkeypatch):
    """Wizard key prompt (getpass) → user prompt → agent pick → done.
    (3 bundled agents ship enabled, so the agent step runs.)"""
    from app.onboarding import prompts
    from app.onboarding.flow import build_initial_state

    async def fake_check(key, *, transport=None):
        return "ok"

    monkeypatch.setattr(prompts, "check_openrouter_key", fake_check)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "sk-or-console")
    # Enter skips the model prompt; "ribhu" = user id; "1" = first agent.
    answers = iter(["", "ribhu", "1"])
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    user, agent, thread = prompts.run_flow_console(state)
    assert user == "ribhu" and thread is None and agent

    from app.onboarding.env_store import read_env_file

    assert read_env_file()["OPENROUTER_API_KEY"] == "sk-or-console"


def test_console_flow_thread_pick(iso, monkeypatch):
    from app.onboarding import prompts, threads_index as ti, users
    from app.onboarding.flow import build_initial_state

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-present")
    users.touch_user("u")
    ti.record_turn("u_default_aaaa0001", "u", "default", "old chat")
    answers = iter(["1"])  # pick thread #1 (0 = new)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))

    state = build_initial_state(user_flag=None, agent_flag=None, thread_flag=None)
    user, agent, thread = prompts.run_flow_console(state)
    assert thread == "u_default_aaaa0001" and agent == "default"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_prompts.py -v`
Expected: FAIL — module missing

- [ ] **Step 3: Implement**

```python
# app/onboarding/prompts.py
"""F28 — console-prompt renderer for the launch flow (REPL / no-Textual path).

Mirrors the TUI screens over plain ``input()``/``getpass`` — same FlowState,
same compute_steps loop, so the two renderers can never disagree about WHAT
is asked, only how."""
from __future__ import annotations

import asyncio
import getpass

from app.onboarding.env_store import persist_env
from app.onboarding.flow import (
    FlowState, Step, apply_thread_choice, apply_user, compute_steps, finalize,
)
from app.onboarding.validate import check_openrouter_key


def _wizard_console(state: FlowState) -> None:
    print("\n-- Ziro setup --")
    saved_anyway = False
    while True:
        key = getpass.getpass("OpenRouter API key (input hidden): ").strip()
        if not key:
            print("The API key is required — get one at openrouter.ai/keys.")
            continue
        verdict = asyncio.run(check_openrouter_key(key))
        if verdict == "ok" or (verdict == "network" and saved_anyway):
            persist_env({"OPENROUTER_API_KEY": key})
            break
        if verdict == "network":
            saved_anyway = True
            print("Could not reach openrouter.ai — enter it again to save unverified.")
        else:
            print("That key looks invalid (401) — check it and try again.")
    model = input("Default model [Enter keeps google/gemini-2.5-flash-lite]: ").strip()
    if model:
        persist_env({"OPENROUTER_MODEL": model})
    state.key_present = True
    state.setup_forced = False


def _user_console(state: FlowState) -> None:
    from app.onboarding.users import list_users, suggest_user_id, validate_user_id

    existing = list_users()
    if existing:
        print("\nUsers:")
        for i, uid in enumerate(existing, start=1):
            print(f"  {i}. {uid}")
    suggestion = suggest_user_id()
    while True:
        raw = input(f"User id [{suggestion}]: ").strip() or suggestion
        if raw.isdigit() and existing and 1 <= int(raw) <= len(existing):
            apply_user(state, existing[int(raw) - 1])
            return
        if validate_user_id(raw):
            apply_user(state, raw)
            return
        print("Invalid id — 1-64 chars of letters, digits, - and _.")


def _thread_console(state: FlowState) -> None:
    from app.onboarding.threads_index import threads_for

    rows = threads_for(state.user_id or "")
    print("\nThreads:")
    print("  0. + New thread")
    for i, (tid, e) in enumerate(rows, start=1):
        print(f"  {i}. {e.get('title') or tid}  ·  {e.get('agent', '?')}")
    raw = input("Pick [0]: ").strip()
    if raw.isdigit() and 1 <= int(raw) <= len(rows):
        apply_thread_choice(state, rows[int(raw) - 1][0])
    else:
        apply_thread_choice(state, None)


def _agent_console(state: FlowState) -> None:
    from app.core.agent_profiles import list_agent_profiles

    profiles = list_agent_profiles()
    print("\nAgents:")
    for i, p in enumerate(profiles, start=1):
        print(f"  {i}. {p.name} ({p.agent_id}) — {p.description}")
    raw = input("Pick [1]: ").strip()
    idx = int(raw) - 1 if raw.isdigit() and 1 <= int(raw) <= len(profiles) else 0
    state.agent_id = profiles[idx].agent_id


def run_flow_console(state: FlowState) -> tuple[str, str, str | None]:
    """Drive the whole flow with console prompts; returns the finalize trio."""
    handlers = {
        Step.WIZARD: _wizard_console,
        Step.USER: _user_console,
        Step.THREAD: _thread_console,
        Step.AGENT: _agent_console,
    }
    while steps := compute_steps(state):
        handlers[steps[0]](state)
    return finalize(state)
```

In `app/main.py::main()`, replace the REPL fallback call (`asyncio.run(chat(user_id=args.user, ...))`) with:

```python
        # 3) PLAIN FALLBACK — the rich REPL, fronted by the console launch flow (F28).
        from app.onboarding.flow import build_initial_state
        from app.onboarding.prompts import run_flow_console

        state = build_initial_state(
            user_flag=args.user, agent_flag=args.agent, thread_flag=args.thread,
            setup_forced=setup_forced,
        )
        user_id, agent_id, thread_id = run_flow_console(state)
        asyncio.run(
            chat(
                user_id=user_id,
                thread_id=thread_id,
                agent=agent_id,
                attach=args.attach,
                voice=args.voice,
                theme=args.theme,
                think=args.think,
            )
        )
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_prompts.py tests/test_onboarding_launch.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/onboarding/prompts.py app/main.py tests/test_onboarding_prompts.py
git commit -m "feat(onboarding): console-prompt flow for the REPL / no-Textual path (F28)"
```

---

### Task 12: In-chat `/user` and `/threads`

**Files:**
- Modify: `app/commands/session.py` — add `rebuild_for_user`
- Modify: `app/cli/runner.py` — add `switch_user` + `rebuild_for_user` delegate (next to the existing delegates at ~line 432)
- Modify: `app/commands/builtins.py` — `_user`, `_threads` handlers + registrations
- Modify: `app/tui/app.py::_handle_command` — `/user` and `/threads` (+`/resume`) branches pushing the pickers
- Test: `tests/test_onboarding_commands.py`

**Interfaces:**
- Consumes: `users.touch_user`/`list_users`/`validate_user_id`, `threads_index.threads_for`, pickers, `session._short_uuid`.
- Produces:
  - `ChatSession.rebuild_for_user(user_id: str) -> None` (async) — touch registry, swap `user_id`, fresh thread, remade config
  - `TurnRunner.switch_user(user_id: str) -> None` and async `rebuild_for_user` delegate
  - `/user [id]`, `/threads [n|id]` (alias `/resume`) in both faces

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_onboarding_commands.py
"""F28 — /user and /threads in-chat commands (session-level semantics)."""
from __future__ import annotations

import asyncio

import pytest


@pytest.fixture()
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _session():
    """A ChatSession with only the fields rebuild_for_user touches."""
    from app.commands.session import ChatSession
    from tests.test_tui_snapshots import _FakeProfile

    return ChatSession(
        user_id="old", profile=_FakeProfile(agent_id="default"),  # type: ignore[arg-type]
        thread_id="old_default_aaaa0001", store=None, checkpointer=None,  # type: ignore[arg-type]
    )


def test_rebuild_for_user_swaps_scope_and_thread(iso):
    from app.onboarding import users

    s = _session()
    asyncio.run(s.rebuild_for_user("newbie"))
    assert s.user_id == "newbie"
    assert s.thread_id.startswith("newbie_default_")      # fresh thread, new scope
    assert s.config["configurable"]["user_id"] == "newbie"
    assert users.last_user() == "newbie"


def test_user_command_lists_and_switches(iso, capsys):
    from rich.console import Console

    from app.commands.builtins import _user
    from app.onboarding import users

    users.touch_user("alpha")
    s = _session()
    res = _user(s, "", Console())
    assert res.handled
    res = _user(s, "beta", Console())
    assert res.handled and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert s.user_id == "beta"


def test_threads_command_resumes_and_switches_agent(iso):
    from rich.console import Console

    from app.commands.builtins import _threads
    from app.onboarding import threads_index as ti

    ti.record_turn("old_researcher_bbbb0002", "old", "researcher", "res chat")
    s = _session()

    async def fake_rebuild(agent_id):
        s.profile.agent_id = agent_id  # stand-in for the real heavy rebuild

    s.rebuild_for_agent = fake_rebuild  # type: ignore[method-assign]
    res = _threads(s, "1", Console())
    assert res.handled and s.pending_coro is not None
    asyncio.run(s.pending_coro)
    assert s.thread_id == "old_researcher_bbbb0002"
    assert s.profile.agent_id == "researcher"
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_commands.py -v`
Expected: FAIL — `rebuild_for_user`/`_user`/`_threads` missing

- [ ] **Step 3: Implement**

`app/commands/session.py` (after `clear_thread`):

```python
    async def rebuild_for_user(self, user_id: str) -> None:
        """/user <id>: switch the memory scope. Always a FRESH thread — another
        user's thread is never implicitly resumed. Graph/llm/registry are
        untouched (user flows through the RunnableConfig, not the build)."""
        from app.onboarding.users import touch_user

        touch_user(user_id)  # validates + stamps + sets last_user
        self._close_bash_session()
        self.user_id = user_id
        self.thread_id = f"{user_id}_{self.profile.agent_id}_{_short_uuid()}"
        self.config = self._make_config()
```

`app/cli/runner.py` (next to `new_thread`; plus a delegate beside `rebuild_for_agent`):

```python
    def switch_user(self, user_id: str) -> None:
        """/user <id>: swap the memory scope — fresh thread, remade config."""
        from app.onboarding.users import touch_user

        touch_user(user_id)
        self.user_id = user_id
        self.new_thread()

    async def rebuild_for_user(self, user_id: str) -> None:
        """ChatSession-duck-typed delegate (shared /user handler)."""
        self.switch_user(user_id)
```

`app/commands/builtins.py` (new handlers + registrations; imports at existing header):

```python
def _user(session: ChatSession, arg: str, console: Console) -> CommandResult:
    from app.onboarding.users import list_users, validate_user_id

    if not arg:
        console.print("[bold]Users:[/bold]")
        for uid in list_users():
            marker = " [dim](current)[/dim]" if uid == session.user_id else ""
            console.print(f"  {uid}{marker}")
        console.print("[dim]/user <id> switches (fresh thread, own memories).[/dim]")
        return CommandResult(handled=True)
    if not validate_user_id(arg):
        console.print("[red]Invalid user id — 1-64 chars of [A-Za-z0-9_-].[/red]")
        return CommandResult(handled=True)
    session.pending_coro = session.rebuild_for_user(arg)
    console.print(f"[dim]user → {arg} (fresh thread)[/dim]")
    return CommandResult(handled=True)


async def _resume_thread(session: ChatSession, thread_id: str, agent_id: str | None) -> None:
    """Resume a thread; if it belongs to a different agent, rebuild first."""
    if agent_id and agent_id != session.profile.agent_id:
        await session.rebuild_for_agent(agent_id)
    session.switch_thread(thread_id)


def _threads(session: ChatSession, arg: str, console: Console) -> CommandResult:
    from app.onboarding.threads_index import threads_for

    rows = threads_for(session.user_id)
    if not rows:
        console.print("[dim]No indexed threads yet for this user.[/dim]")
        return CommandResult(handled=True)
    if not arg:
        console.print("[bold]Threads:[/bold]")
        for i, (tid, e) in enumerate(rows, start=1):
            console.print(f"  {i}. {e.get('title') or tid}  ·  {e.get('agent', '?')}")
        console.print("[dim]/threads <n|id> resumes one.[/dim]")
        return CommandResult(handled=True)
    tid, agent = None, None
    if arg.isdigit() and 1 <= int(arg) <= len(rows):
        tid, entry = rows[int(arg) - 1]
        agent = entry.get("agent")
    else:
        for t, e in rows:
            if t == arg:
                tid, agent = t, e.get("agent")
                break
    if tid is None:
        console.print(f"[yellow]No such thread: {arg}[/yellow]")
        return CommandResult(handled=True)
    session.pending_coro = _resume_thread(session, tid, agent)
    console.print(f"[dim]thread → {tid}[/dim]")
    return CommandResult(handled=True)
```

Registrations inside `register_builtins`:

```python
    registry.register(
        Command("user", "List users / switch user (fresh thread).", _user,
                usage="/user [id]")
    )
    registry.register(
        Command("threads", "Browse / resume this user's threads.", _threads,
                usage="/threads [n|id]", aliases=("resume",))
    )
```

`app/tui/app.py::_handle_command` — add BEFORE the registry fall-through (after the `theme` branch):

```python
        if name == "user":
            if arg:
                self._switch(self.runner.rebuild_for_user(arg),
                             f"user → {arg}", clear=True)
                return True
            from app.tui.screens.pickers import UserPickerScreen

            def _picked_user(uid: str | None) -> None:
                if uid and uid != self.runner.user_id:
                    self._switch(self.runner.rebuild_for_user(uid),
                                 f"user → {uid}", clear=True)

            self.push_screen(UserPickerScreen(), _picked_user)
            return True
        if name in ("threads", "resume"):
            from app.onboarding.threads_index import threads_for
            from app.tui.screens.pickers import ThreadPickerScreen

            rows = threads_for(self.runner.user_id)
            if not rows:
                log.write("[dim]No indexed threads yet for this user.[/dim]")
                return True

            def _picked_thread(tid: str | None) -> None:
                if tid is None:
                    return
                entry = dict(rows).get(tid, {})
                agent = entry.get("agent")

                async def _go() -> None:
                    assert self.runner is not None
                    if agent and agent != self.runner.profile.agent_id:
                        await self.runner.switch_agent(agent)
                    self.runner.switch_thread(tid)

                self._switch(_go(), f"thread → {tid}", clear=True)

            self.push_screen(ThreadPickerScreen(rows, allow_new=False), _picked_thread)
            return True
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_commands.py tests/test_commands.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/commands/session.py app/cli/runner.py app/commands/builtins.py app/tui/app.py tests/test_onboarding_commands.py
git commit -m "feat(chat): /user switch and /threads browser in both faces (F28)"
```

---

### Task 13: In-chat `/settings`

**Files:**
- Modify: `app/tui/screens/wizard.py` — add `SettingsScreen`
- Modify: `app/commands/builtins.py` — `_settings` handler + registration
- Modify: `app/tui/app.py::_handle_command` — `/settings` branch
- Test: `tests/test_onboarding_commands.py` (append) + `tests/test_onboarding_screens.py` (append)

**Interfaces:**
- Consumes: `WizardScreen` single-section mode, `env_store`, `session.rebuild_for_model` / `reset_langfuse`, `runner.switch_model` / `reset_langfuse`.
- Produces:
  - `SettingsScreen(Screen[str | None])` — menu of `key/model/theme/advanced`; picking one pushes `WizardScreen(sections=(choice,))`; dismisses the edited section name (or `None`)
  - `/settings` command in both faces; live-rebind rules: key → rebuild llm at current model; default-model change → rebind only when the agent has no `model` pin; `DATABASE_URL` → "applies next launch" notice

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_onboarding_screens.py`:

```python
async def test_settings_screen_menu_opens_section(iso, monkeypatch):
    from app.tui.screens import wizard as wz

    app = _Host(lambda: wz.SettingsScreen())
    async with app.run_test(size=(100, 32)) as pilot:
        await pilot.pause()
        await pilot.press("down", "enter")  # 2nd row = "model"
        await pilot.pause()
        assert isinstance(app.screen, wz.WizardScreen)
        await pilot.press("escape")          # skip the section → back to menu
        await pilot.pause()
        await pilot.press("escape")          # close settings
        await pilot.pause()
    assert app.result is None or isinstance(app.result, str)
```

Append to `tests/test_onboarding_commands.py`:

```python
def test_settings_command_repl_persists_and_queues_rebuild(iso, monkeypatch):
    from rich.console import Console

    from app.commands.builtins import _settings
    from app.onboarding.env_store import read_env_file

    s = _session()
    s.active_model = "google/gemini-2.5-flash-lite"
    answers = iter(["2", "anthropic/claude-sonnet-4.5", ""])  # section 2 = model; then done
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))
    res = _settings(s, "", Console())
    assert res.handled
    assert read_env_file()["OPENROUTER_MODEL"] == "anthropic/claude-sonnet-4.5"
    assert s.pending_coro is not None  # profile has no model pin → live rebind queued
    s.pending_coro.close()  # not awaited in this unit test — avoid the RuntimeWarning
```

- [ ] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_onboarding_screens.py::test_settings_screen_menu_opens_section tests/test_onboarding_commands.py::test_settings_command_repl_persists_and_queues_rebuild -v`
Expected: FAIL — `SettingsScreen`/`_settings` missing

- [ ] **Step 3: Implement**

Append to `app/tui/screens/wizard.py`:

```python
_SETTINGS_ROWS = [
    ("key", "API key — OpenRouter credential (validated)"),
    ("model", "Default model — used by agents without a pinned model"),
    ("theme", "Theme — live preview + persisted"),
    ("advanced", "Langfuse & database — DATABASE_URL applies next launch"),
]


class SettingsScreen(Screen[str | None]):
    """/settings — the wizard's sections as an on-demand menu. Dismisses the
    LAST edited section name (the caller decides which live rebind applies),
    or None if nothing was edited."""

    BINDINGS: ClassVar = [Binding("escape", "close", "Close", show=True)]
    DEFAULT_CSS = WizardScreen.DEFAULT_CSS.replace("WizardScreen", "SettingsScreen")

    def __init__(self) -> None:
        super().__init__()
        self._edited: str | None = None

    def compose(self) -> ComposeResult:
        from textual.widgets.option_list import Option

        with Vertical(id="wizard-box"):
            yield Static("ZIRO — settings", id="wizard-wordmark")
            yield OptionList(
                *[Option(f"{name}  ·  {desc}", id=name) for name, desc in _SETTINGS_ROWS],
                id="settings-menu",
            )
            yield Static("Enter edits a section · Esc closes", id="wizard-status")

    def action_close(self) -> None:
        self.dismiss(self._edited)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        section = str(event.option.id)

        def _done(_ok: bool | None) -> None:
            self._edited = section

        self.app.push_screen(WizardScreen(sections=(section,)), _done)
```

Note: a single-section `WizardScreen` dismisses `True` after its one section completes (`_advance` runs past the end) — that already works; Esc on an optional single section also advances → dismisses. Esc on the `key` section keeps requiring a key only when none is saved, which is correct for settings too.

Append to `app/commands/builtins.py`:

```python
def _settings(session: ChatSession, arg: str, console: Console) -> CommandResult:
    """REPL /settings: numbered sections over input(); persists via env_store,
    then queues the safe live rebinds (key/model → llm rebuild; langfuse →
    reset handler; DATABASE_URL → next-launch notice)."""
    import getpass as _getpass

    from app.onboarding.env_store import persist_env, read_env_file

    console.print("[bold]Settings[/bold]  1. api key  2. default model  "
                  "3. langfuse  4. database url  (Enter = done)")
    picked = (arg or input("Section [done]: ")).strip()
    if picked == "1":
        key = _getpass.getpass("OpenRouter API key (hidden, Enter keeps): ").strip()
        if key:
            persist_env({"OPENROUTER_API_KEY": key})
            model = session.active_model or session.profile.model or \
                read_env_file().get("OPENROUTER_MODEL", "google/gemini-2.5-flash-lite")
            session.pending_coro = session.rebuild_for_model(model)
            console.print("[dim]key saved — rebinding the model with it[/dim]")
    elif picked == "2":
        model = input("Default model id (Enter keeps): ").strip()
        if model:
            persist_env({"OPENROUTER_MODEL": model})
            if session.profile.model is None:
                session.pending_coro = session.rebuild_for_model(model)
                console.print(f"[dim]default model → {model} (rebinding)[/dim]")
            else:
                console.print(f"[dim]default model → {model} (this agent pins "
                              f"{session.profile.model}; default applies elsewhere)[/dim]")
    elif picked == "3":
        pub = input("LANGFUSE_PUBLIC_KEY (blank clears): ").strip()
        sec = _getpass.getpass("LANGFUSE_SECRET_KEY (hidden, blank clears): ").strip()
        host = input("LANGFUSE_HOST (blank keeps): ").strip()
        updates = {"LANGFUSE_PUBLIC_KEY": pub, "LANGFUSE_SECRET_KEY": sec}
        if host:
            updates["LANGFUSE_HOST"] = host
        persist_env(updates)
        session.reset_langfuse()
        console.print("[dim]langfuse updated — tracer reset[/dim]")
    elif picked == "4":
        url = input("DATABASE_URL (blank clears): ").strip()
        persist_env({"DATABASE_URL": url})
        console.print("[yellow]DATABASE_URL saved — applies on the next launch "
                      "(the persistence backend cannot hot-swap).[/yellow]")
    return CommandResult(handled=True)
```

Registration:

```python
    registry.register(
        Command("settings", "Edit API key / model / langfuse / database.", _settings,
                usage="/settings")
    )
```

`app/tui/app.py::_handle_command` — add next to the Task 12 branches:

```python
        if name == "settings":
            from app.tui.screens.wizard import SettingsScreen

            def _settings_done(section: str | None) -> None:
                assert self.runner is not None
                if section == "key":
                    self._switch(self.runner.switch_model(self.runner.active_model),
                                 "rebinding with the new key", clear=False)
                elif section == "model" and self.runner.profile.model is None:
                    import os as _os

                    new_default = _os.getenv("OPENROUTER_MODEL")
                    if new_default:
                        self._switch(self.runner.switch_model(new_default),
                                     f"model → {new_default}", clear=False)
                elif section == "advanced":
                    self.runner.reset_langfuse()
                    self.query_one(TranscriptLog).write(
                        "[dim]langfuse reset — DATABASE_URL (if changed) applies "
                        "next launch[/dim]"
                    )

            self.push_screen(SettingsScreen(), _settings_done)
            return True
```

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_onboarding_screens.py tests/test_onboarding_commands.py -v`
Expected: all PASS

- [ ] **Step 5: Commit**

```bash
git add app/tui/screens/wizard.py app/commands/builtins.py app/tui/app.py tests/test_onboarding_screens.py tests/test_onboarding_commands.py
git commit -m "feat(chat): /settings screen + REPL editor with safe live rebinds (F28)"
```

---

### Task 14: Snapshots, docs, full verification

**Files:**
- Test: `tests/test_onboarding_snapshots.py` (new) + baselines under `tests/__snapshots__/`
- Modify: `CLAUDE.md` (Commands block + a short F28 subsection), `README.md` (quickstart)

**Interfaces:**
- Consumes: everything above.
- Produces: SVG baselines for wizard + 3 pickers; docs describing `ziro` / `ziro setup` / `/settings` / `/threads` / `/user`.

- [ ] **Step 1: Write the snapshot tests**

```python
# tests/test_onboarding_snapshots.py
"""F28 — SVG baselines for the onboarding screens (pytest-textual-snapshot).
Update deliberately: uv run pytest tests/test_onboarding_snapshots.py --snapshot-update"""
from __future__ import annotations

import pytest
from textual.app import App

_ROWS = [("u_default_aaaa0001", {"title": "Plan my week", "agent": "default",
                                 "last_at": "2026-07-04T10:00:00+00:00"})]


class _ScreenApp(App):
    def __init__(self, factory):
        super().__init__()
        self._factory = factory

    def on_mount(self) -> None:
        self.push_screen(self._factory())


@pytest.fixture(autouse=True)
def iso(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    (tmp_path / "ws").mkdir()
    monkeypatch.chdir(tmp_path)


def test_wizard_snapshot(snap_compare):
    from app.tui.screens.wizard import WizardScreen

    assert snap_compare(_ScreenApp(WizardScreen), terminal_size=(100, 32))


def test_thread_picker_snapshot(snap_compare):
    from app.tui.screens.pickers import ThreadPickerScreen

    assert snap_compare(_ScreenApp(lambda: ThreadPickerScreen(_ROWS)),
                        terminal_size=(100, 32))


def test_user_picker_snapshot(snap_compare):
    from app.tui.screens.pickers import UserPickerScreen

    assert snap_compare(_ScreenApp(UserPickerScreen), terminal_size=(100, 32))


def test_agent_picker_snapshot(snap_compare):
    from app.tui.screens.pickers import AgentPickerScreen

    assert snap_compare(_ScreenApp(AgentPickerScreen), terminal_size=(100, 32))
```

- [ ] **Step 2: Generate baselines, then verify green**

Run: `uv run pytest tests/test_onboarding_snapshots.py --snapshot-update`
Then: `uv run pytest tests/test_onboarding_snapshots.py -v`
Expected: all PASS with committed SVGs under `tests/__snapshots__/`

- [ ] **Step 3: Update docs**

In `CLAUDE.md` Commands block, add near the top:

```bash
ziro                                       # first run: in-TUI setup wizard (API key) → user/thread/agent pickers → chat
ziro setup                                 # re-run the setup wizard (prefilled)
```

And a short F28 subsection after "Instant Usable TUI (F26)" describing: `app/onboarding/` (env_store / users / threads_index / flow / prompts / validate), `app/tui/screens/` (wizard + pickers), the config-freeze rule, the three state files, and the in-chat `/settings` `/threads` `/user` commands. In `README.md`, update the quickstart to `pipx install ziro` → `ziro`.

- [ ] **Step 4: Full verification**

Run: `uv run pytest -x -q` (full suite)
Run: `uv run mypy .`
Expected: green; fix anything that surfaces before committing.

- [ ] **Step 5: Commit**

```bash
git add tests/test_onboarding_snapshots.py tests/__snapshots__ CLAUDE.md README.md
git commit -m "test+docs: onboarding screen baselines; document ziro first-run flow (F28)"
```
