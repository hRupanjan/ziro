# Embeddable Sources, Plan A (behaviour-preserving) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `ziro.sources` (sources plus per-instance `SkillLibrary`/`SubagentLibrary`), re-implement today's skill and subagent globals over a `ZiroDefaults` source, late-bind the skill tools through `configurable["skill_library"]`, and resolve subagents through `SpawnContext.subagents` with a library-aware LRU graph cache, with no user-visible change.

**Architecture:** A `Source` is a read-only file tree (`files`/`read`/`version`). Each library owns its cache, keyed by a monotonic `token` and its sources' combined `version()`. The process-wide `ZiroDefaults` pair reproduces today's chain (project `.ziro` > `~/.ziro` > bundled > plugins); `skills_index`, `reindex_skills`, `list_skills`, `all_subagent_profiles` become adapters over it. Skill tools hold no library; each call reads one from its injected `RunnableConfig`.

**Tech Stack:** Python 3.11/3.12, LangGraph `BaseStore`, `langchain_core`, stdlib BM25 (`ziro.rag.lexical`), pytest + xdist, mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-10-embeddable-sources-design.md` (2.1, 2.2, 2.4, 3, 3.1, 3.3, 5.1, 5.2, 6; section 7 steps 1-2; success criteria 1, 2, 4, 7). Plan B (steps 3-6): `docs/superpowers/plans/2026-10-16-embeddable-sources-plan-b.md`.

## Global Constraints

- Branch `spec/embeddable-sources`. Never push, never open PRs. One commit per task, conventional message ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Tick the task's checkboxes and include this plan file in every task commit (the `git add` lists below omit it; add it).
- Behaviour-preserving (spec requirement 7): the Task 1 golden test must pass after every task and is never re-recorded in this plan.
- No em-dashes in user-facing text (tool results, errors, model-visible docstrings).
- Never write stdout/stderr from the graph background thread: `ziro.sources` and skill tools log with loguru (`from loguru import logger`, which the CLI redirects to a file), never stdlib `logging` (its last-resort handler writes warnings to stderr) and never `print`.
- `RunnableConfig` injects only when annotated exactly `RunnableConfig`: tool params stay `config: Annotated[RunnableConfig, InjectedToolArg]`, never `| None`.
- Provider and model resolve as one pair: a child definition's `model`/`provider` are copied together; orchestrator resolution is untouched.
- A subagent evaluates its own permission policy, so a HITL-gated parent must not allow a shell-capable or write-capable child. Plan A changes no permission behaviour (the ceiling is Plan B).
- Keep `uv run mypy .` green; no new `Any` (including bare `dict`/`list` annotations in new code); replace a declared `Any` with the concrete type.
- UI snapshot tests are Linux-only (self-skip elsewhere); Plan A touches no UI.
- `ziro-core` never imports `ziro_cli`. No new dependencies, no new `settings.yaml` fields (no schema change).
- Import cycles: `ziro.sources.*` imports `ziro.skills.loader`, `ziro.core.agent_profiles`, `ziro.plugins.discovery`, `ziro.profiles.*` only inside functions; `ziro.skills.loader`, `ziro.core.skills_catalog`, `ziro.core.agent_profiles`, `ziro.rag.retriever` import `ziro.sources` only inside functions.
- Tests live in repo-root `tests/`. Targeted: `uv run pytest <paths> -q -p no:cacheprovider`. Full: `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider`. Never `-n auto`.
- Exact spec values: `max_file_bytes=262_144`, `max_entries=500`, `StoreSource.ttl=5.0`, child graph cache bound `64`, `skill_discovery="legacy"`.

## Review Focus

1. Skill folder with reference files but no `SKILL.md`: `load_skill_ref` returns `File '<f>' not found in skill '<id>'.` (libraries only know skills with a `SKILL.md`). Test: Task 8.
2. Non-UTF-8 reference file: result starts `Error reading file:`, never `Invalid path.` (`UnicodeDecodeError` is a `ValueError`, so path errors use a dedicated `UnsafePathError`). Test: Task 8.
3. Native skill shadowing a same-id skill of an inactive plugin: the native hit is kept; plugin filtering applies to `origin == "plugin"` only. Test: Task 8.
4. Symlink inside a skill pointing outside it: `UnsafePathError` in the source, `Invalid path.` from the tool. Tests: Tasks 3 and 8 (skip when `os.symlink` raises `OSError`).
5. Spawning an unknown child through a `SubagentLibrary`: status `denied`, summary ends `Children you can spawn: <ids>.` exactly as today. Test: Task 9.

## Surface handed to Plan B

Re-exported from `ziro.sources`: `Source`, `LocalSource`, `Origin`, `Diagnostic`, `UnsafePathError`, `check_rel_path`, `safe_id`, `next_token`, `DirectorySource`, `MappingSource` (Task 3); `StoreSource` (Task 4); `SkillLibrary`, `SkillMeta`, `SkillHit`, `SkillDiscovery`, `DEFAULT_REF_EXTENSIONS` (Task 5); `SubagentLibrary`, `AgentMeta`, `ProfileLike` (Task 6); `ZiroDefaults`, `default_skill_library`, `default_subagent_library` (Task 7). `ziro.core.agent_md.AgentDefinition`/`parse_agent_md_text`, `ziro.core.agent_profiles.subagent_profile`/`AgentProfile.definition` (Task 2). `ziro.rag.retriever.make_skill_tools()` (Task 8). `SpawnContext.subagents`/`.skills`, `get_child_graph(..., subagents=)` (Task 9). Left to Plan B: `create_agent`/`AgentSpec` args and building host libraries in `SpecProfile`, setting `configurable["skill_library"]` in `TurnRunner._build_config`, `context_snapshot`, turn pinning and once-per-turn version checks (Plan A checks per call, today's cadence), ceiling, queue.

## Decisions made where the spec is open

- Version checks stay per call (today's cadence); "at most once per turn" (3.3) needs turn pinning, which is Plan B.
- Malformed `*.agent.md` frontmatter keeps today's degrade-to-empty behaviour instead of "skip entry" (5.2), because requirement 7 wins for `ZiroDefaults`; only unreadable entries are skipped.
- `skills_index(roots=)` uses a single-slot memo, not a throwaway library, to keep the identity and `skipped` contracts pinned by `tests/test_skills_loader.py`.
- Existing tests that monkeypatch removed private seams get their seam swapped (listed per task); their assertions stay byte-identical. `tests/test_plugin_skill_scope.py` is untouched.
- `make_rag_tools()` keeps returning all three tools so `tools/bootstrap.py` and registration order are unchanged.
- The 256 KB read cap applies to the CLI too, as the spec states (5.1).

---

### Task 1: Baseline and golden fixture (before any code change)

**Files:**
- Create: `tests/test_embeddable_sources_golden.py`, `tests/fixtures/embeddable_sources_golden.json` (written by the recorder)

**Interfaces:**
- Produces: fixture keys `cli_default`, `sdk_bare`, each `{"system_prompt": str, "compaction_base_prompt": str, "bound_tool_names": list[str]}` (both `BASE_SYSTEM.format` call sites: `graph/nodes.py:412` via the agent node, `graph/graph.py:112` via the build-time `count_tokens` call). Every later task re-runs this test.

- [x] **Step 1: Confirm the code is master's**

Run: `git status --short && git diff --stat master -- packages tests`
Expected: no output from either (the branch adds docs only). Otherwise stop.

- [x] **Step 2: Confirm the suite baseline**

Run: `wc -l < .nightly/baseline-failures.txt`
Expected: the file exists (written by the runbook Setup from this unchanged tree) and prints the pre-existing failure count (may be non-zero; Task 10 compares against it). If it is missing, run the runbook Setup commands first.

- [x] **Step 3: Write the golden test**

```python
"""Golden pin for embeddable sources (spec 2026-10-10, criterion 4). Recorded ONCE
from the pre-refactor tree with ZIRO_RECORD_GOLDEN=1; never re-record in Plan A."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Callable
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

GOLDEN = Path(__file__).parent / "fixtures" / "embeddable_sources_golden.json"


@pytest.fixture
def hermetic(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no project .ziro, AGENTS.md or faiss_docs
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("ZIRO_WORKSPACE", raising=False)


def _capture(profile, monkeypatch) -> dict[str, object]:
    import ziro.compaction.tokenizer as tok
    import ziro.graph.graph as graph_mod
    from ziro.tools.bootstrap import build_local_registry

    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    texts: list[str] = []
    nodes: list[Callable[..., object]] = []
    real_count, real_make = tok.count_tokens, graph_mod.make_agent_node

    def spy_count(messages, model):
        if isinstance(messages, str):
            texts.append(messages)
        return real_count(messages, model)

    def spy_make(*a, **k):
        nodes.append(real_make(*a, **k))
        return nodes[-1]

    monkeypatch.setattr(tok, "count_tokens", spy_count)
    monkeypatch.setattr(graph_mod, "make_agent_node", spy_make)
    store = InMemoryStore()
    registry = build_local_registry(store, profile=profile)
    graph_mod.build_graph(llm, store, MemorySaver(), registry=registry, profile=profile)
    base = list(texts)
    nodes[0](  # call the agent node directly: no input guard, no model downloads
        {"messages": [HumanMessage(content="hi")], "active_tools": []},
        {"configurable": {"thread_id": "golden", "user_id": "u1", "agent_id": profile.agent_id}},
    )
    system = next(m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage))
    return {
        "system_prompt": system.content,
        "compaction_base_prompt": base[0] if base else "",
        "bound_tool_names": [t.name for t in llm.bind_tools.call_args[0][0]],
    }


def _check(key: str, captured: dict[str, object]) -> None:
    if os.environ.get("ZIRO_RECORD_GOLDEN") == "1":
        data = json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.exists() else {}
        data[key] = captured
        GOLDEN.write_text(json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    assert captured == json.loads(GOLDEN.read_text(encoding="utf-8"))[key]


def test_golden_cli_default_profile(hermetic, monkeypatch):
    from ziro.core.agent_profiles import get_agent_profile

    _check("cli_default", _capture(get_agent_profile("default"), monkeypatch))


def test_golden_bare_create_agent(hermetic, monkeypatch):
    from ziro import create_agent
    from ziro.profiles.spec_profile import SpecProfile

    _check("sdk_bare", _capture(SpecProfile(create_agent()._spec), monkeypatch))
```

- [x] **Step 4: Record from the unchanged tree**

Run: `ZIRO_RECORD_GOLDEN=1 uv run pytest tests/test_embeddable_sources_golden.py -q -p no:cacheprovider`
Expected: `2 passed`; the JSON fixture exists.

- [x] **Step 5: Sanity-check, then verify compare mode**

Run: `uv run python -c "import json;d=json.load(open('tests/fixtures/embeddable_sources_golden.json'));c=d['cli_default'];assert set(d)=={'cli_default','sdk_bare'} and 'search_skills' in c['bound_tool_names'] and 'search_tools' in c['bound_tool_names'] and c['compaction_base_prompt'];print('ok')" && uv run pytest tests/test_embeddable_sources_golden.py -q -p no:cacheprovider`
Expected: `ok`, then `2 passed`. If `compaction_base_prompt` is empty, fix the spy, delete the JSON and redo Step 4 (still before any source change).

- [x] **Step 6: Commit**

```bash
git add tests/test_embeddable_sources_golden.py tests/fixtures/embeddable_sources_golden.json
git commit -F - <<'EOF'
test(golden): pin system prompt and tool binding before embeddable sources

Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>
EOF
```

---

### Task 2: Text-backed agent definitions

**Files:**
- Modify: `packages/ziro-core/src/ziro/core/agent_md.py:52-80`
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py:158-166` (field), `:289-333` (`load_agent_config`, `load_tool_policy`), `:679-722` (subagent loaders)
- Test: `tests/test_agent_definition.py`

**Interfaces:**
- `ziro/core/agent_md.py`: `def parse_agent_md_text(text: str) -> tuple[dict, str]` (today's parsing exactly; malformed YAML degrades to `({}, body)`, never raises); `parse_agent_md(path)` keeps its signature and wraps it. `@dataclass(frozen=True) class AgentDefinition: frontmatter: dict[str, object]; body: str; source_id: str`.
- `ziro/core/agent_profiles.py`: new last field `AgentProfile.definition: AgentDefinition | None = None`. `def subagent_profile(agent_id: str, frontmatter: Mapping[str, object], *, agent_md_path: Path | None = None, definition: AgentDefinition | None = None) -> AgentProfile` holds today's `_load_subagent_md` body (typed helpers `_fm_str(fm, key) -> str | None`, `_fm_list(fm, key) -> list[str]`, no `Any`); `_load_subagent_md`/`_load_plugin_subagent_md` become one-line wrappers. Persona and tool-policy precedence: `definition` (`validate_lenient(source=definition.source_id)`) > `agent_md_path` > sections, same dict shapes as today.

- [x] **Step 1: Write the failing tests**

```python
from ziro.core.agent_md import AgentDefinition, parse_agent_md, parse_agent_md_text
from ziro.core.agent_profiles import _load_subagent_md, subagent_profile

TEXT = "---\nname: H\ntools: [rag:search_skills]\n---\nBody line\n"


def test_parse_text_matches_file_and_degrades(tmp_path):
    (tmp_path / "h.agent.md").write_text(TEXT, encoding="utf-8")
    expected = ({"name": "H", "tools": ["rag:search_skills"]}, "Body line")
    assert parse_agent_md_text(TEXT) == parse_agent_md(tmp_path / "h.agent.md") == expected
    assert parse_agent_md_text("---\nname: [\n---\nbody") == ({}, "body")


def test_profile_from_definition():
    fm: dict[str, object] = {"name": "Helper", "soul": "calm", "tools": ["rag:search_skills"],
                             "namespaces": ["fs"], "skills": ["pdf"], "model": "m/x", "provider": "anthropic"}
    d = AgentDefinition(fm, "You are helper.", "mapping:test")
    p = subagent_profile("helper", fm, definition=d)
    assert p.agent_md_path is None and p.definition is d
    assert (p.load_agent_config().system_prompt, p.load_agent_config().soul_prompt) == ("You are helper.", "calm")
    assert p.load_tool_policy().core_tools == ["rag:search_skills", "fs"]
    assert p.skills == ["pdf"] and (p.model, p.provider) == ("m/x", "anthropic")


def test_load_subagent_md_still_disk_backed(tmp_path):
    (tmp_path / "h.agent.md").write_text(TEXT, encoding="utf-8")
    p = _load_subagent_md(tmp_path / "h.agent.md")
    assert (p.agent_id, p.agent_md_path, p.definition) == ("h", tmp_path / "h.agent.md", None)
    assert p.load_agent_config().system_prompt == "Body line"
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_agent_definition.py -q -p no:cacheprovider`
Expected: FAIL, `ImportError: cannot import name 'AgentDefinition'`.

- [x] **Step 3: Implement** per Interfaces.

- [x] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_agent_definition.py tests/test_subagent_md.py tests/test_agent_profile_provider.py tests/test_agent_persona_loader.py tests/test_tool_policy_loader.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider && uv run mypy .`
Expected: all pass; `Success: no issues found`.

- [x] **Step 5: Commit** `git add packages/ziro-core/src/ziro/core tests/test_agent_definition.py` with message `feat(agent-md): text-backed AgentDefinition and parse_agent_md_text` plus the Co-Authored-By line (same `git commit -F - <<'EOF'` form as Task 1).

---

### Task 3: `ziro.sources` base, `DirectorySource`, `MappingSource`

**Files:**
- Create: `packages/ziro-core/src/ziro/sources/__init__.py` (re-exports, grows each task), `base.py`, `impl.py`
- Test: `tests/test_sources_base.py`

**Interfaces:**
- `base.py`:
  - `Origin = Literal["bundled", "workspace", "plugin", "host"]`; `SKIP_DIRS = frozenset({"__pycache__", "node_modules"})`; `class UnsafePathError(ValueError)`.
  - `@runtime_checkable class Source(Protocol)`: `id: str`; `files(self, prefix: str) -> list[str]` (relative posix paths under `prefix`, recursive, `""` = all); `read(self, path: str) -> str` (`FileNotFoundError` if absent, `UnsafePathError` on escape); `version(self) -> str`.
  - `@runtime_checkable class LocalSource(Source, Protocol)`: `local_path(self, path: str) -> Path | None`.
  - `@dataclass(frozen=True) class Diagnostic: source_id: str; path: str; message: str`.
  - `check_rel_path(path: str) -> str`: `UnsafePathError` for empty, leading `/`, any `\`, any `:`, any empty segment, any `..` segment (spec 5.1).
  - `safe_id(name: str) -> bool`: non-empty, no `..`/`/`/`\`, not starting with `.` or `__`.
  - `next_token() -> int`: lock-guarded `itertools.count(1)`, never reused.
- `impl.py`:
  - `DirectorySource(path: str | Path, layout: Literal["bundle", "skills", "agents"] = "bundle", *, id: str | None = None)`; attrs `root: Path`, `layout`, `id` (default `f"dir:{root.resolve().as_posix()}"`). `"skills"` maps logical `skills/` to `root`; `"agents"` maps `agents/` to `root`; `"bundle"` maps them to `root/skills`, `root/agents`. `files` walks sorted, skipping names starting with `.` and `SKIP_DIRS`; missing root gives `[]`. `read`: `check_rel_path`, realpath must stay inside the skill folder for `skills/<id>/...` (today's `load_skill_ref` check) or the mapped root otherwise, strict UTF-8. `version()`: sha256 of `skills_fingerprint([skills root])` (imported inside the method) plus a size/`st_mtime_ns` sweep of `agents/*.agent.md`. `local_path`: mapped file path or `None` (also for unsafe paths).
  - `MappingSource(files: Mapping[str, str], *, id: str | None = None)`: copies, every key through `check_rel_path` (raises at construction); `version()` = sha256 of `json.dumps(sorted(items))` computed once; `id` default `f"mapping:{version[:12]}"`.

- [x] **Step 1: Write the failing tests**

```python
import os

import pytest

from ziro.sources import DirectorySource, MappingSource, UnsafePathError, check_rel_path, next_token, safe_id


@pytest.mark.parametrize("bad", ["", "/abs/x", "../x", "a/../b", "a\\b", "C:/x", "a//b", "a/"])
def test_check_rel_path_rejects_unsafe(bad):
    with pytest.raises(UnsafePathError):
        check_rel_path(bad)


def test_helpers():
    assert check_rel_path("skills/pdf/SKILL.md") == "skills/pdf/SKILL.md"
    assert safe_id("pdf-report") and not any(map(safe_id, ["..", ".git", "__pycache__", "a/b"]))
    a, b = next_token(), next_token()
    assert b > a


def test_mapping_source():
    src = {"skills/a/SKILL.md": "A", "agents/h.agent.md": "H"}
    m = MappingSource(src)
    src["skills/b/SKILL.md"] = "B"  # copied at construction
    assert m.files("skills/") == ["skills/a/SKILL.md"] and m.read("agents/h.agent.md") == "H"
    assert m.version() == MappingSource({"agents/h.agent.md": "H", "skills/a/SKILL.md": "A"}).version()
    assert m.version() != MappingSource({"skills/a/SKILL.md": "A2"}).version()
    with pytest.raises(FileNotFoundError):
        m.read("skills/zzz/SKILL.md")
    with pytest.raises(UnsafePathError):
        MappingSource({"../x": ""})


def _w(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_directory_layouts_and_skips(tmp_path):
    _w(tmp_path / "s/pdf/SKILL.md"); _w(tmp_path / "s/pdf/.git/x.md"); _w(tmp_path / "s/pdf/__pycache__/c.py")
    _w(tmp_path / "a/h.agent.md"); _w(tmp_path / "b/skills/pdf/SKILL.md"); _w(tmp_path / "b/agents/h.agent.md")
    assert DirectorySource(tmp_path / "s", layout="skills").files("") == ["skills/pdf/SKILL.md"]
    assert DirectorySource(tmp_path / "a", layout="agents").files("agents/") == ["agents/h.agent.md"]
    assert DirectorySource(tmp_path / "b").files("") == ["agents/h.agent.md", "skills/pdf/SKILL.md"]
    missing = DirectorySource(tmp_path / "nope")
    assert missing.files("") == [] and missing.local_path("skills/x/SKILL.md") is None


def test_directory_version_tracks_skill_md_only(tmp_path):
    md, ref = _w(tmp_path / "pdf/SKILL.md"), _w(tmp_path / "pdf/ref.md", "r")
    src = DirectorySource(tmp_path, layout="skills")
    v1 = src.version()
    ref.write_text("a longer reference body", encoding="utf-8")
    assert src.version() == v1
    md.write_text("changed body", encoding="utf-8")
    os.utime(md, ns=(md.stat().st_atime_ns, md.stat().st_mtime_ns + 10**9))
    assert src.version() != v1


def test_directory_rejects_symlink_escape(tmp_path):
    _w(tmp_path / "s/pdf/SKILL.md"); _w(tmp_path / "outside.md", "secret")
    try:
        os.symlink(tmp_path / "outside.md", tmp_path / "s/pdf/link.md")
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(UnsafePathError):
        DirectorySource(tmp_path / "s", layout="skills").read("skills/pdf/link.md")
```

- [x] **Step 2: Run to verify failure**

Run: `uv run pytest tests/test_sources_base.py -q -p no:cacheprovider`
Expected: FAIL, `ModuleNotFoundError: No module named 'ziro.sources'`.

- [x] **Step 3: Implement** per Interfaces.

- [x] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_sources_base.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider && uv run mypy .`
Expected: all pass; `Success: no issues found`.

- [x] **Step 5: Commit** `git add packages/ziro-core/src/ziro/sources tests/test_sources_base.py`, message `feat(sources): Source protocol, DirectorySource and MappingSource` plus the Co-Authored-By line.

---

### Task 4: `StoreSource`

**Files:**
- Modify: `packages/ziro-core/src/ziro/sources/impl.py`, `__init__.py`
- Test: `tests/test_sources_store.py`

**Interfaces (spec 2.1.1):** `StoreSource(store: BaseStore, namespace: tuple[str, ...], ttl: float = 5.0, *, id: str | None = None)`, `id` default `"store:" + "/".join(namespace)`. Listing loops `store.search(namespace, limit=100, offset=n)` until a short page; items whose `value` lacks a `str` `"text"` are skipped and recorded as `Diagnostic(self.id, item.key, "value has no str 'text'")`. Sub-namespace items are included; the listing remembers each key's `item.namespace` (first by sorted namespace) so `read` finds them. `files(prefix)`: sorted keys. `read(path)`: `store.get(<remembered ns or namespace>, path)`, `FileNotFoundError` if missing or malformed. `version()`: sha256 of sorted `(key, updated_at.isoformat())`, cached `ttl` seconds (`time.monotonic`). `diagnostics() -> list[Diagnostic]`. `@staticmethod put(store, namespace, path: str, text: str) -> None`: `check_rel_path` then `store.put(namespace, path, {"text": text})`.

- [ ] **Step 1: Write the failing tests**

```python
import pytest
from langgraph.store.memory import InMemoryStore

from ziro.sources import StoreSource, UnsafePathError

NS = ("acme", "skills")


def test_roundtrip_and_shape():
    store = InMemoryStore()
    StoreSource.put(store, NS, "skills/pdf/SKILL.md", "hello")
    StoreSource.put(store, NS + ("team",), "skills/deep/SKILL.md", "deep")  # sub-namespace is owned
    src = StoreSource(store, NS)
    assert store.get(NS, "skills/pdf/SKILL.md").value == {"text": "hello"}
    assert src.files("skills/") == ["skills/deep/SKILL.md", "skills/pdf/SKILL.md"]
    assert (src.read("skills/pdf/SKILL.md"), src.read("skills/deep/SKILL.md")) == ("hello", "deep")
    with pytest.raises(FileNotFoundError):
        src.read("skills/nope/SKILL.md")
    with pytest.raises(UnsafePathError):
        StoreSource.put(store, NS, "../x", "t")


def test_bad_value_skipped_and_pagination():
    store = InMemoryStore()
    store.put(NS, "skills/bad/SKILL.md", {"body": 1})
    for i in range(250):
        StoreSource.put(store, NS, f"skills/s{i:03}/SKILL.md", "x")
    src = StoreSource(store, NS)
    assert len(src.files("skills/")) == 250
    assert [d.path for d in src.diagnostics()] == ["skills/bad/SKILL.md"]


def test_version_respects_ttl():
    store = InMemoryStore()
    StoreSource.put(store, NS, "skills/a/SKILL.md", "a")
    cached, live = StoreSource(store, NS, ttl=60), StoreSource(store, NS, ttl=0)
    v_cached, v_live = cached.version(), live.version()
    StoreSource.put(store, NS, "skills/b/SKILL.md", "b")
    assert cached.version() == v_cached and live.version() != v_live
```

- [ ] **Step 2: Run to verify failure** `uv run pytest tests/test_sources_store.py -q -p no:cacheprovider`; Expected: FAIL, `ImportError: cannot import name 'StoreSource'`.

- [ ] **Step 3: Implement** per Interfaces.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_sources_store.py tests/test_sources_base.py -q -p no:cacheprovider && uv run mypy .`
Expected: all pass; `Success: no issues found`.

- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro/sources tests/test_sources_store.py`, message `feat(sources): StoreSource over a LangGraph BaseStore namespace` plus the Co-Authored-By line.

---

### Task 5: `SkillLibrary`

**Files:**
- Create: `packages/ziro-core/src/ziro/sources/skills.py`
- Modify: `packages/ziro-core/src/ziro/rag/lexical.py:47-63`, `packages/ziro-core/src/ziro/sources/__init__.py`
- Test: `tests/test_skill_library.py`

**Interfaces:**
- `BM25Index.search_scored(self, query: str, k: int) -> list[tuple[T, float]]` (today's loop); `search` returns its items.
- `ziro/sources/skills.py`:
  - `SkillDiscovery = Literal["legacy", "auto", "catalog", "search"]`; `DEFAULT_REF_EXTENSIONS: frozenset[str]` = `DEFAULT_SKILL_REF_EXTENSIONS` (from `ziro.core.resources`) normalised with `_normalise_ext`; `CHUNK_SIZE = 1000`, `CHUNK_OVERLAP = 200` (same values as `skills/loader.py:111`, whose copies Task 7 deletes); `SkillMeta`, `SkillHit` exactly as spec 2.2 (frozen dataclasses).
  - `class SkillLibrary(sources: Sequence[Source], *, ref_extensions: frozenset[str] | Callable[[], frozenset[str]] = DEFAULT_REF_EXTENSIONS, max_file_bytes: int = 262_144, max_entries: int = 500)`, no I/O in `__init__`; attrs `token: int`, `scope: frozenset[str] | None`.
  - `catalog() -> list[SkillMeta]` (sorted by id), `meta(skill_id) -> SkillMeta | None`.
  - `search(query: str, k: int) -> list[SkillHit]`: chunk-level BM25 hits. A scoped view searches its root with `4 * k` and keeps the first `k` in scope (today's `k=12` for `k=3`).
  - `ref_files(skill_id) -> list[str]`: files relative to the skill folder minus top-level `SKILL.md`, dot-segments and `SKIP_DIRS`.
  - `read(skill_id, rel_path) -> str`: `check_rel_path`; source errors propagate (`FileNotFoundError`, `UnsafePathError`, `UnicodeDecodeError`); text over `max_file_bytes` UTF-8 bytes is cut (decode `errors="ignore"`) and suffixed `f"\n[truncated at {max_file_bytes} bytes]"`.
  - `ref_files`/`read` raise `KeyError` for an unknown or out-of-scope id.
  - `ref_extensions() -> frozenset[str]` (calls the callable each time).
  - `scoped(ids: Iterable[str]) -> SkillLibrary`: memoized per `frozenset(ids)` on the root (a view's `scoped()` intersects and delegates to the root), own `token`, shares the root's cache, `version()`, `stats()`, `index()`, `ref_extensions()`.
  - `version() -> str`: sha256 over `f"{source.id}={source_version}"` in source order.
  - `refresh(force: bool = False) -> bool`: rebuild the merged catalog when any source version changed or `force`, drop the index (rebuilt lazily); returns whether it rebuilt (first build is `True`).
  - `diagnostics() -> list[Diagnostic]`: own plus `source.diagnostics()` where present.
  - Legacy adapters: `index() -> BM25Index[Document]` built exactly like `skills/loader.py:132-145` (metadata `{"skill_name", "source": str(path) or f"{source_id}:{rel}", "type": "skill"}`), and `stats() -> dict[str, int]` with keys `skills`, `chunks`, `roots` (`roots` = number of sources, but a source with `skill_roots()` counts `len(skill_roots())`).
  - Rules: `catalog`/`search`/`index`/`stats` call `refresh()` first. Ids come from `skills/<id>/SKILL.md` entries with `safe_id`; first source wins. More than `max_entries` skills in one source (sorted) are skipped with a `Diagnostic` mentioning `max_entries`. `name = str(fm.get("name") or skill_id)`, `description = str(fm.get("description") or "").strip()` via `parse_agent_md_text`. `origin, plugin = source.skill_origin(id)` when the source has it (Task 7) else `("host", None)`; `path = source.local_path(...)` for a `LocalSource` else `None`. Last good snapshot (spec 3.3): per source keep the last `(version, entries)`; if `version()`/`files()` raises, warn and reuse it, else contribute nothing and record a `Diagnostic`. One `threading.RLock` per root library.

- [ ] **Step 1: Write the failing tests**

```python
import pytest
from loguru import logger

from ziro.sources import DEFAULT_REF_EXTENSIONS, MappingSource, SkillLibrary, UnsafePathError


def _src(skills: dict[str, str], sid: str = "m", extra: dict[str, str] | None = None) -> MappingSource:
    return MappingSource({**{f"skills/{k}/SKILL.md": v for k, v in skills.items()}, **(extra or {})}, id=sid)


def test_catalog_first_source_wins_and_search():
    a = _src({"pdf": "---\nname: PDF A\ndescription: from a\n---\nreportlab pdf body", "zip": "z"}, "a")
    lib = SkillLibrary([a, _src({"pdf": "---\nname: PDF B\n---\nb", "csv": "c"}, "b")])
    assert [m.skill_id for m in lib.catalog()] == ["csv", "pdf", "zip"]
    m = lib.meta("pdf")
    assert (m.name, m.description, m.source_id, m.origin, m.path) == ("PDF A", "from a", "a", "host", None)
    hit = lib.search("reportlab", k=3)[0]
    assert hit.skill_id == "pdf" and hit.score > 0 and "reportlab" in hit.text
    assert lib.index().search("reportlab", k=1)[0].metadata["skill_name"] == "pdf"


def test_two_libraries_are_isolated():  # success criterion 1
    lib_a, lib_b = SkillLibrary([_src({"alpha": "alpha body"})]), SkillLibrary([_src({"beta": "beta body"})])
    assert [m.skill_id for m in lib_b.catalog()] == ["beta"] and lib_b.search("alpha", k=3) == []
    idx_b = lib_b.index()
    assert lib_a.refresh(force=True) is True and lib_b.index() is idx_b


def test_scoped_view_and_tokens():
    lib = SkillLibrary([_src({"alpha": "alpha", "beta": "beta", "gamma": "gamma"})])
    s = lib.scoped(["alpha", "gamma"])
    assert [m.skill_id for m in s.catalog()] == ["alpha", "gamma"] and s.search("beta", k=3) == []
    assert s.scope == frozenset({"alpha", "gamma"}) and lib.scope is None
    assert lib.scoped(["gamma", "alpha"]) is s and s.token != lib.token and s.version() == lib.version()
    with pytest.raises(KeyError):
        s.read("beta", "SKILL.md")
    tokens = [SkillLibrary([]).token for _ in range(3)]
    assert tokens == sorted(set(tokens))


def test_read_safety_and_truncation():
    lib = SkillLibrary([_src({"big": "x"}, extra={
        "skills/big/references/huge.md": "a" * 300_000, "skills/big/.git/x.md": "x",
        "skills/big/scripts/__pycache__/c.py": "c"})])
    out = lib.read("big", "references/huge.md")
    marker = "\n[truncated at 262144 bytes]"
    assert out.endswith(marker) and len(out.encode()) <= 262_144 + len(marker)
    assert lib.ref_files("big") == ["references/huge.md"]
    with pytest.raises(UnsafePathError):
        lib.read("big", "../x")
    with pytest.raises(KeyError):
        lib.read("nope", "SKILL.md")


def test_max_entries_refresh_and_stats():
    capped = SkillLibrary([_src({"a": "x", "b": "x", "c": "x"})], max_entries=2)
    assert [m.skill_id for m in capped.catalog()] == ["a", "b"]
    assert any("max_entries" in d.message for d in capped.diagnostics())
    lib = SkillLibrary([_src({"a": "alpha"}, "1"), _src({"b": "beta"}, "2")])
    assert lib.refresh() is True and lib.refresh() is False and lib.refresh(force=True) is True
    st = lib.stats()
    assert set(st) == {"skills", "chunks", "roots"} and (st["skills"], st["roots"]) == (2, 2)


class _Flaky:
    def __init__(self, inner: MappingSource, broken: bool = False) -> None:
        self.inner, self.id, self.broken = inner, inner.id, broken

    def files(self, prefix: str) -> list[str]:
        if self.broken:
            raise RuntimeError("down")
        return self.inner.files(prefix)

    def read(self, path: str) -> str:
        return self.inner.read(path)

    def version(self) -> str:
        if self.broken:
            raise RuntimeError("down")
        return self.inner.version()


def test_last_good_snapshot():
    flaky = _Flaky(_src({"a": "x"}))
    lib = SkillLibrary([flaky])
    assert [m.skill_id for m in lib.catalog()] == ["a"]
    flaky.broken = True
    warnings: list[str] = []
    sink = logger.add(warnings.append, level="WARNING", format="{message}")
    try:
        assert [m.skill_id for m in lib.catalog()] == ["a"]
    finally:
        logger.remove(sink)
    assert warnings
    cold = SkillLibrary([_Flaky(_src({"a": "x"}), broken=True)])
    assert cold.catalog() == [] and cold.diagnostics()


def test_ref_extensions_isolated_from_ambient_settings(tmp_path, monkeypatch):
    from ziro.core.resources import skill_ref_extensions

    (tmp_path / "settings.yaml").write_text("skills:\n  ref_extensions: [md]\n", encoding="utf-8")
    monkeypatch.setattr("ziro.core.resources.resolve_config_layers", lambda: [tmp_path])
    assert SkillLibrary([]).ref_extensions() == DEFAULT_REF_EXTENSIONS and ".json" in DEFAULT_REF_EXTENSIONS
    assert SkillLibrary([], ref_extensions=skill_ref_extensions).ref_extensions() == frozenset({".md"})
```

- [ ] **Step 2: Run to verify failure** `uv run pytest tests/test_skill_library.py -q -p no:cacheprovider`; Expected: FAIL, `ImportError: cannot import name 'DEFAULT_REF_EXTENSIONS'`.

- [ ] **Step 3: Implement** per Interfaces.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_skill_library.py tests/test_sources_base.py tests/test_skills_loader.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider && uv run mypy .`
Expected: all pass; `Success: no issues found`.

- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro/sources packages/ziro-core/src/ziro/rag/lexical.py tests/test_skill_library.py`, message `feat(sources): per-instance SkillLibrary with tokens, scoped views and legacy adapters` plus the Co-Authored-By line.

---

### Task 6: `SubagentLibrary`

**Files:**
- Create: `packages/ziro-core/src/ziro/sources/subagents.py`; modify `__init__.py`
- Test: `tests/test_subagent_library.py`

**Interfaces:**
- `class ProfileLike(Protocol)`: read-only properties `agent_id`, `name`, `description: str`; `enabled: bool`; `model`, `provider`, `reasoning_effort: str | None`; `skills: list[str]`; methods `load_tool_policy() -> ToolPolicy`, `load_agent_config() -> PersonaConfig`, `load_compaction_config() -> CompactionConfig`, `load_retry_config() -> RetryConfig`. `AgentProfile` and `SpecProfile` satisfy it.
- `@dataclass(frozen=True) class AgentMeta: agent_id: str; name: str; description: str; enabled: bool; source_id: str; origin: Origin; plugin: str | None`.
- `class SubagentLibrary(sources: Sequence[Source], specs: Sequence[AgentSpec] = (), *, max_entries: int = 500)`, attr `token: int`:
  - `catalog(include_disabled: bool = True) -> list[AgentMeta]`: specs first (id `spec_profile._slug(spec.name)`, `source_id="spec"`, `origin="host"`), then entries in source order and each source's file order, first wins; a spec beats any file with its id.
  - `profile(agent_id) -> ProfileLike`, built fresh per call: spec gives `SpecProfile(spec)`; an entry with a `local_path` gives `subagent_profile(id, parse_agent_md(path)[0], agent_md_path=path)` (live disk reads, today's behaviour); otherwise `subagent_profile(id, fm, definition=AgentDefinition(fm, body, source.id))` from `parse_agent_md_text(source.read(path))`. Unknown id: `ValueError(f"Unknown subagent '{agent_id}'. Available: {ids or '(none)'}")` (today's text).
  - `profiles(include_disabled: bool = True) -> list[ProfileLike]`; `version()`, `diagnostics()` with the `SkillLibrary` last-good and `max_entries` rules.
  - Generic layout: entries are `files("agents/")` paths exactly `agents/<id>.agent.md` (no nesting) with `safe_id`. Malformed frontmatter keeps today's degrade (entry kept); a failing `read` skips the entry with a `Diagnostic`. A source with `subagent_entries()` (Task 7) is used through it instead.

- [ ] **Step 1: Write the failing tests**

```python
import pytest

from ziro.core.agent_profiles import AgentProfile
from ziro.profiles.spec_profile import SpecProfile
from ziro.sources import AgentMeta, DirectorySource, MappingSource, SubagentLibrary
from ziro.spec import AgentSpec

HELPER = ("---\nname: Helper\ndescription: helps\ntools: [rag:search_skills]\nskills: [pdf]\n"
          "model: m/x\nprovider: anthropic\n---\nYou are helper.")


def test_text_backed_profile():
    lib = SubagentLibrary([MappingSource({"agents/helper.agent.md": HELPER}, id="m")])
    assert lib.catalog() == [AgentMeta("helper", "Helper", "helps", True, "m", "host", None)]
    p = lib.profile("helper")
    assert isinstance(p, AgentProfile) and p.agent_md_path is None and p.definition is not None
    assert p.load_agent_config().system_prompt == "You are helper."
    assert p.load_tool_policy().core_tools == ["rag:search_skills"]
    assert p.skills == ["pdf"] and (p.model, p.provider) == ("m/x", "anthropic")
    with pytest.raises(ValueError, match=r"Unknown subagent 'nope'\. Available: helper"):
        lib.profile("nope")


def test_directory_definition_stays_disk_backed(tmp_path):
    (tmp_path / "h.agent.md").write_text(HELPER, encoding="utf-8")
    p = SubagentLibrary([DirectorySource(tmp_path, layout="agents")]).profile("h")
    assert p.agent_md_path == tmp_path / "h.agent.md" and p.definition is None


def test_precedence_and_filtering():
    a = MappingSource({"agents/helper.agent.md": "---\nname: A\n---\na"}, id="a")
    b = MappingSource({"agents/helper.agent.md": "b", "agents/off.agent.md": "---\nenabled: false\n---\nx",
                       "agents/sub/x.agent.md": "x", "agents/notes.md": "x"}, id="b")
    lib = SubagentLibrary([a, b])
    assert [(m.agent_id, m.source_id) for m in lib.catalog()] == [("helper", "a"), ("off", "b")]
    assert [m.agent_id for m in lib.catalog(include_disabled=False)] == ["helper"]
    spec_lib = SubagentLibrary([a], specs=[AgentSpec(name="helper", system_prompt="spec body")])
    assert isinstance(spec_lib.profile("helper"), SpecProfile)
    assert [(m.agent_id, m.source_id) for m in spec_lib.catalog()] == [("helper", "spec")]
```

- [ ] **Step 2: Run to verify failure** `uv run pytest tests/test_subagent_library.py -q -p no:cacheprovider`; Expected: FAIL, `ImportError: cannot import name 'AgentMeta'`.

- [ ] **Step 3: Implement** per Interfaces.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_subagent_library.py tests/test_agent_definition.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider && uv run mypy .`
Expected: all pass; `Success: no issues found`.

- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro/sources tests/test_subagent_library.py`, message `feat(sources): SubagentLibrary over sources and code-defined specs` plus the Co-Authored-By line.

---

### Task 7: `ZiroDefaults` and the legacy globals over it (rollout step 1 done)

**Files:**
- Create: `packages/ziro-core/src/ziro/sources/defaults.py`; modify `skills.py`, `subagents.py`, `__init__.py`
- Modify: `packages/ziro-core/src/ziro/skills/loader.py:111-180` (remove `_CHUNK_*`, `_Built`, `_lock`, `_built`, `_default_roots`, `_build`, `_current`; keep `collect_skill_documents`, `_indexed_files`, `skills_fingerprint`, `__main__`)
- Modify: `packages/ziro-core/src/ziro/core/skills_catalog.py:45-179` (remove `_read_frontmatter`, `_plugin_skill_roots`, `_plugin_skill_owners_safe`, `_skills_in_root`, unused imports; rewrite `list_skills`)
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py:725-753`
- Modify (seam swaps only, assertions untouched): `tests/test_skills_catalog.py`, `tests/test_skills_catalog_sources.py`
- Test: `tests/test_ziro_defaults.py`

**Interfaces:**
- `ziro/sources/defaults.py` (imports `BUNDLED_SKILLS_DIR` from `ziro.core.paths` at module top, so tests patch `ziro.sources.defaults.BUNDLED_SKILLS_DIR`): `class ZiroDefaults(plugins: bool = True)`, `id = "ziro-defaults"`, a `LocalSource` plus:
  - `skill_roots() -> list[Path]`: `discovery.combined_skill_roots()` if `plugins` (module attribute at call time; on exception `paths.skill_roots()`), else `paths.skill_roots()`.
  - `skill_origin(skill_id) -> tuple[Origin, str | None]` by the winning root (first with `<id>/SKILL.md`): `BUNDLED_SKILLS_DIR` gives `("bundled", None)`; a root in `discovery.enabled_plugin_skill_roots()` gives `("plugin", owner.rsplit("/", 1)[-1] or None)` from `discovery.plugin_skill_owners()`; else `("workspace", None)`. Plugin lookups fail open.
  - `subagent_entries() -> list[tuple[str, Path, Origin, str | None]]` = `agent_profiles._subagent_md_entries(plugins=self.plugins)`.
  - `files`/`read`/`local_path` resolve `skills/<id>/...` in the winning root (escape check against that skill folder) and `agents/<id>.agent.md` to native entries. `version()`: sha256 of joined roots, `skills_fingerprint(roots)`, and a size/`st_mtime_ns` sweep of every entry path.
- `agent_profiles._subagent_md_entries(*, plugins: bool = True) -> list[tuple[str, Path, Origin, str | None]]`: today's loop from `all_subagent_profiles` (module-level `resolve_config_layers()`, `_subagents_root(layer)`, `find_agent_mds`, then `enabled_plugin_agent_specs()` in today's try/except), first id wins; origin `"bundled"` under `SUBAGENTS_DIR`, `"workspace"` for other layers, `"plugin"` (plugin = id before `:`) for plugin specs. `all_subagent_profiles()` returns `[p for p in default_subagent_library().profiles() if isinstance(p, AgentProfile)]`; `list_subagent_profiles`/`get_subagent_profile` keep their bodies.
- `default_skill_library() -> SkillLibrary` (in `skills.py`: `SkillLibrary([ZiroDefaults()], ref_extensions=skill_ref_extensions)`) and `default_subagent_library() -> SubagentLibrary` (in `subagents.py`: `SubagentLibrary([ZiroDefaults()])`), lazy lock-guarded process singletons.
- Legacy adapters, signatures unchanged (spec 2.4):
  - `skills_index(roots=None)`: `default_skill_library().index()`; with `roots`, `_roots_library(roots).index()`, a single-slot memo `(tuple(str(r) for r in roots), SkillLibrary([DirectorySource(r, layout="skills") for r in roots]))`. Resolved ambiguity: the spec says "throwaway", but `tests/test_skills_loader.py` pins "same roots, same index object" and the `skipped` status, so the memo keeps them.
  - `reindex_skills(force=False, *, roots=None) -> dict`: `{"status": "rebuilt" if lib.refresh(force=force) else "skipped", **lib.stats()}`.
  - `list_skills(skills_dir=None, *, scope=None)`: default library catalog, or `SkillLibrary([DirectorySource(skills_dir, layout="skills")]).catalog()`; convert with `assert meta.path is not None`, `source = "bundled" if meta.origin == "host" else meta.origin`, `plugin = meta.plugin`; filter by `scope`.
- Seam swaps: `tests/test_skills_catalog.py`: `monkeypatch.setattr(skills_catalog, "skill_roots", X)` becomes `monkeypatch.setattr("ziro.plugins.discovery.skill_roots", X)`. `tests/test_skills_catalog_sources.py`: `sc.skill_roots` becomes `"ziro.plugins.discovery.skill_roots"`, `sc.BUNDLED_SKILLS_DIR` becomes `"ziro.sources.defaults.BUNDLED_SKILLS_DIR"`, `sc._plugin_skill_roots` becomes `"ziro.plugins.discovery.enabled_plugin_skill_roots"`, `sc._plugin_skill_owners_safe` becomes `"ziro.plugins.discovery.plugin_skill_owners"`.

- [ ] **Step 1: Write the failing tests**

```python
from pathlib import Path

from ziro.core.agent_profiles import AgentProfile, all_subagent_profiles
from ziro.sources import ZiroDefaults, default_skill_library, default_subagent_library


def _skill(root: Path, sid: str, name: str, extra: str = "") -> None:
    (root / sid).mkdir(parents=True, exist_ok=True)
    (root / sid / "SKILL.md").write_text(f"---\nname: {name}\ndescription: d\n---\n{extra}\n", encoding="utf-8")


def _roots(monkeypatch, native: list[Path], plugin: list[Path], owners: dict[str, str] | None = None) -> None:
    monkeypatch.setattr("ziro.plugins.discovery.skill_roots", lambda: native)
    monkeypatch.setattr("ziro.core.paths.skill_roots", lambda: native)
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: plugin)
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: owners or {})


def test_roots_origins_shadowing_and_read(tmp_path, monkeypatch):
    ws, bundled, plug = tmp_path / "ws", tmp_path / "b", tmp_path / "p"
    _skill(ws, "shared", "Sw"); _skill(bundled, "shared", "Sb"); _skill(bundled, "b_skill", "B"); _skill(plug, "p_skill", "P")
    (ws / "shared" / "g.md").write_text("from ws", encoding="utf-8")
    (bundled / "shared" / "g.md").write_text("from bundled", encoding="utf-8")
    _roots(monkeypatch, [ws, bundled], [plug], {"p_skill": "market/acme"})
    monkeypatch.setattr("ziro.sources.defaults.BUNDLED_SKILLS_DIR", bundled)
    assert ZiroDefaults().skill_roots() == [ws, bundled, plug] and ZiroDefaults(plugins=False).skill_roots() == [ws, bundled]
    by_id = {m.skill_id: m for m in default_skill_library().catalog()}
    assert (by_id["shared"].name, by_id["shared"].origin) == ("Sw", "workspace")
    assert by_id["b_skill"].origin == "bundled" and by_id["b_skill"].path == bundled / "b_skill" / "SKILL.md"
    assert (by_id["p_skill"].origin, by_id["p_skill"].plugin) == ("plugin", "acme")
    assert ZiroDefaults().read("skills/shared/g.md") == "from ws"


def test_subagents_follow_layers(tmp_path, monkeypatch):
    hi, lo = tmp_path / "hi", tmp_path / "lo"
    for layer, ids in ((hi, ["b", "shared"]), (lo, ["a", "shared"])):
        (layer / ".subagents").mkdir(parents=True)
        for i in ids:
            (layer / ".subagents" / f"{i}.agent.md").write_text(f"---\nname: {layer.name}\n---\nx", encoding="utf-8")
    monkeypatch.setattr("ziro.core.agent_profiles.resolve_config_layers", lambda: [hi, lo])
    monkeypatch.setattr("ziro.plugins.discovery._REGISTRY", None)
    profiles = all_subagent_profiles()
    assert [p.agent_id for p in profiles] == ["b", "shared", "a"] and all(isinstance(p, AgentProfile) for p in profiles)
    assert profiles[1].name == "hi" and profiles[1].agent_md_path == hi / ".subagents" / "shared.agent.md"
    assert default_skill_library() is default_skill_library() and default_subagent_library() is default_subagent_library()
```

- [ ] **Step 2: Run to verify failure** `uv run pytest tests/test_ziro_defaults.py -q -p no:cacheprovider`; Expected: FAIL, `ImportError: cannot import name 'ZiroDefaults'`.

- [ ] **Step 3: Implement** per Interfaces, including the two seam swaps.

- [ ] **Step 4: Run to verify pass, and that the removed seams are gone**

Run: `git grep -n "_plugin_skill_owners_safe\|_skills_in_root\|_plugin_skill_roots\|_default_roots\|_built\b" -- packages tests; uv run pytest tests/test_ziro_defaults.py tests/test_skills_loader.py tests/test_skills_catalog.py tests/test_skills_catalog_sources.py tests/test_subagent_md.py tests/test_plugin_agents.py tests/test_plugins_discovery.py tests/test_agent_profile_provider.py tests/test_tool_policy_loader.py tests/test_agent_persona_loader.py tests/test_commands.py tests/test_plugin_config_seams.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider && uv run mypy .`
Expected: `git grep` prints nothing; all tests pass; `Success: no issues found`.

- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro tests/test_ziro_defaults.py tests/test_skills_catalog.py tests/test_skills_catalog_sources.py`, message `refactor(skills): back skills_index, list_skills and subagent profiles with ZiroDefaults libraries` plus the Co-Authored-By line.

---

### Task 8: Late-bound skill tools

**Files:**
- Modify: `packages/ziro-core/src/ziro/rag/retriever.py`: drop now-unused imports at `:16-21`; delete `:98-116` (`_SKILLS_DIR`, `_skill_roots`, `_resolve_skill_root`) and `:251-264` (`_scoped_skills`); rewrite `:230-248` and `:326-457`. Keep `_filter_plugin_skills`, `_skill_plugin_blocked` unchanged (`tests/test_plugin_skill_scope.py` stays untouched).
- Modify: `packages/ziro-core/src/ziro/core/agent_profiles.py` (`AgentProfile`), `packages/ziro-core/src/ziro/profiles/spec_profile.py:58-77` (properties)
- Modify (seam swaps only): `tests/test_rag_tools.py`; delete `test_retriever_skill_roots_delegates_to_shared_helper` and `test_retriever_skill_roots_appends_enabled_plugin_roots` from `tests/test_rag_gating.py:43-62` (now covered by Task 7)
- Test: `tests/test_skill_tools_late_binding.py`

**Interfaces:**
- `ziro/rag/retriever.py`:
  - `make_skill_tools() -> list[BaseTool]`: `[search_skills, load_skill_ref]`, no library captured. `make_rag_tools()` returns `[search_rag, *make_skill_tools()]` (registration order unchanged, `tools/bootstrap.py` untouched).
  - `_skill_library(config: RunnableConfig | None) -> SkillLibrary`: `configurable["skill_library"]` if a `SkillLibrary`, else `ziro.sources.skills.default_skill_library()` looked up via `from ziro.sources import skills as _skills` at call time.
  - `_list_skill_refs(library: SkillLibrary, skill_name: str) -> list[str]`: today's listing rule over `library.ref_files` (`[]` on `KeyError`) and `library.ref_extensions()`.
  - `search_skills`: `lib.stats()["chunks"] == 0` gives `No skills found in the skill library.`; hits = `lib.search(query, k=3)`; scoped no-hit message `No relevant skills found within your scoped skills: <", ".join(sorted(lib.scope))>.`; drop a hit only if `lib.meta(id).origin == "plugin"` and `_skill_plugin_blocked(id, config)` is not `None`; content joins `hit.text` with `\n\n---\n\n` plus today's reference lines.
  - `load_skill_ref`: today's order (`_ref_parts`/`_safe_name`, scope via `lib.scope` with today's message, plugin block for plugin origin only, extension check with today's message), then for each `subdir in _REF_SUBDIRS` read `lib.read(skill_name, "/".join(p for p in (subdir, *parts) if p))`: `FileNotFoundError` tries the next, `KeyError` stops, `UnsafePathError` returns `Invalid path.`, any other exception returns `f"Error reading file: {e}"`; nothing found returns today's `File '<f>' not found in skill '<id>'.<hint>`.
- `AgentProfile` and `SpecProfile` gain `@property` `skill_library -> SkillLibrary`, `subagent_library -> SubagentLibrary`, `skill_discovery -> SkillDiscovery` (`"legacy"`), returning the default singletons (not dataclass fields).
- `tests/test_rag_tools.py` swaps: add `_map_lib(files)` (over `MappingSource`), `_dir_lib(root)` (`SkillLibrary([DirectorySource(root, layout="skills")], ref_extensions=skill_ref_extensions)`), `_cfg(lib)` (`{"configurable": {"skill_library": lib}}`). Replace `loader.skills_index` patches with a `_map_lib` whose `SKILL.md` text contains the query word (query that word); `_resolve_skill_root` patches with `config=_cfg(_dir_lib(<same root>))`, adding a `SKILL.md` to any fixture skill folder lacking one; `scoped_skills` configs with `_cfg(lib.scoped([...]))`; `_list_skill_refs` patches with two-argument lambdas; direct `r._list_skill_refs("alpha")` calls with `r._list_skill_refs(_dir_lib(<root>), "alpha")`. Every expected string stays byte-identical.

- [ ] **Step 1: Write the failing tests**

```python
import os
import typing
from typing import Annotated

import pytest
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import InjectedToolArg

import ziro.rag.retriever as r
from ziro.sources import DirectorySource, MappingSource, SkillLibrary, ZiroDefaults


def _lib(skills: dict[str, str]) -> SkillLibrary:
    return SkillLibrary([MappingSource({f"skills/{k}/SKILL.md": v for k, v in skills.items()})])


def _t(name):
    return {t.name: t for t in r.make_skill_tools()}[name].func


def _cfg(lib):
    return {"configurable": {"skill_library": lib}}


def _dir(tmp_path, files: dict[str, bytes]) -> SkillLibrary:
    for rel, data in files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    return SkillLibrary([DirectorySource(tmp_path, layout="skills")])


@pytest.fixture(autouse=True)
def _no_plugins(monkeypatch):
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: {})


def test_library_from_config_or_default(monkeypatch):  # success criterion 1, tool level
    a, b = _lib({"alpha": "alpha guide"}), _lib({"beta": "beta guide"})
    assert "alpha guide" in _t("search_skills")("alpha", config=_cfg(a))
    assert _t("search_skills")("alpha", config=_cfg(b)) == "No relevant skills found for this query."
    monkeypatch.setattr("ziro.sources.skills.default_skill_library", lambda: a)
    assert "alpha guide" in _t("search_skills")("alpha", config=None)
    for t in r.make_skill_tools():
        assert typing.get_type_hints(t.func, include_extras=True)["config"] == Annotated[RunnableConfig, InjectedToolArg]


def test_review_focus_read_errors(tmp_path):
    lib = _dir(tmp_path, {"nomd/references/guide.md": b"x", "alpha/SKILL.md": b"x",
                          "alpha/references/bin.md": b"\xff\xfe\x00bad"})
    assert _t("load_skill_ref")("nomd", "guide.md", config=_cfg(lib)) == "File 'guide.md' not found in skill 'nomd'."
    assert _t("load_skill_ref")("alpha", "bin.md", config=_cfg(lib)).startswith("Error reading file:")
    (tmp_path / "secret.md").write_text("secret", encoding="utf-8")
    try:
        os.symlink(tmp_path / "secret.md", tmp_path / "alpha" / "leak.md")
    except OSError:
        pytest.skip("symlinks unavailable")
    assert _t("load_skill_ref")("alpha", "leak.md", config=_cfg(lib)) == "Invalid path."


def test_plugin_filter_spares_native_shadow(tmp_path, monkeypatch):
    native, plug = tmp_path / "n", tmp_path / "p"
    for root, sid, body in ((native, "shared", "shared native guide"), (plug, "shared", "shared plugin guide"),
                            (plug, "plugonly", "shared plugonly guide")):
        (root / sid).mkdir(parents=True)
        (root / sid / "SKILL.md").write_text(body, encoding="utf-8")
    monkeypatch.setattr("ziro.plugins.discovery.skill_roots", lambda: [native])
    monkeypatch.setattr("ziro.plugins.discovery.enabled_plugin_skill_roots", lambda: [plug])
    monkeypatch.setattr("ziro.plugins.discovery.plugin_skill_owners", lambda: {"shared": "cc/off", "plugonly": "cc/off"})
    monkeypatch.setattr("ziro.plugins.discovery.active_ids_from_configurable", lambda cfg: set())
    out = _t("search_skills")("shared guide", config=_cfg(SkillLibrary([ZiroDefaults()])))
    assert "shared native guide" in out and "plugonly" not in out


def test_profiles_expose_default_pair():
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.sources import default_skill_library, default_subagent_library
    from ziro.spec import AgentSpec

    p, s = get_agent_profile("default"), SpecProfile(AgentSpec())
    assert p.skill_library is default_skill_library() and p.skill_discovery == "legacy"
    assert s.subagent_library is default_subagent_library() and s.skill_discovery == "legacy"
```

- [ ] **Step 2: Run to verify failure** `uv run pytest tests/test_skill_tools_late_binding.py -q -p no:cacheprovider`; Expected: FAIL, `AttributeError: module 'ziro.rag.retriever' has no attribute 'make_skill_tools'`.

- [ ] **Step 3: Implement** per Interfaces, including the `tests/test_rag_tools.py` and `tests/test_rag_gating.py` changes.

- [ ] **Step 4: Run to verify pass, and that the removed helpers are gone**

Run: `git grep -n "_resolve_skill_root\|_scoped_skills\|_SKILLS_DIR\b\|r\._skill_roots" -- packages tests; uv run pytest tests/test_skill_tools_late_binding.py tests/test_rag_tools.py tests/test_rag_gating.py tests/test_plugin_skill_scope.py tests/test_commands.py tests/test_agents_md_injection.py tests/test_modes.py tests/test_modes_gate.py tests/test_create_agent.py tests/test_spec_injection.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider && uv run mypy .`
Expected: `git grep` prints nothing; all pass; `Success: no issues found`.

- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro tests/test_skill_tools_late_binding.py tests/test_rag_tools.py tests/test_rag_gating.py`, message `refactor(skills): late-bind search_skills and load_skill_ref to configurable skill_library` plus the Co-Authored-By line.

---

### Task 9: Orchestrator on `SpawnContext` libraries, LRU graph cache (rollout step 2 done)

**Files:**
- Modify: `packages/ziro-core/src/ziro/subagents/orchestrator.py:55-85`, `:151-187`, `:194-204`, `:332-392`
- Modify: `packages/ziro-core/src/ziro/subagents/tool.py:41-59`, `:95-96`
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py:652-661`, `packages/ziro-cli/src/ziro_cli/commands/session.py:323-326`
- Test: `tests/test_subagent_sources.py`

**Interfaces:**
- `SpawnContext` gains last fields `subagents: "SubagentLibrary | None" = None`, `skills: "SkillLibrary | None" = None`.
- `_GRAPH_CACHE: OrderedDict[tuple[str, str, str | None, str, str | None, int, str], tuple[object, "SubagentLibrary | None"]]`, `_GRAPH_CACHE_MAX = 64`. Key `(agent_id, rights_fp, provider, model, reasoning_effort, token, version)`, with `(0, "")` when no library. Hit: `move_to_end`. Miss: build, evict entries with the same `(agent_id, token)` and another version, then `popitem(last=False)` while over 64. Entries hold their library. `reset_subagent_cache()` unchanged.
- `get_child_graph(agent_id, parent_rights, *, store, checkpointer, registry, provider, model, reasoning_effort=None, subagents: "SubagentLibrary | None" = None)`.
- `_child_profile(agent_id: str, subagents: "SubagentLibrary | None") -> ProfileLike`: `subagents.profile(agent_id)` if set, else module-level `get_subagent_profile(agent_id)` (existing tests monkeypatch it). `_spawnable_profiles(subagents) -> list[ProfileLike]`: `subagents.profiles(include_disabled=False)` or `list_subagent_profiles()`. `_is_allowed_child(agent_id, policy, subagents: "SubagentLibrary | None" = None) -> bool`.
- `_child_skill_library(parent_configurable: Mapping[str, object], spawn_ctx: SpawnContext, child_profile: ProfileLike) -> SkillLibrary`: the child's own `skill_library` if a `SkillLibrary` that is not `default_skill_library()`; else parent = `parent_configurable["skill_library"]` if a `SkillLibrary`, else `spawn_ctx.skills`, else `default_skill_library()`; return `parent.scoped(child.skills)` when the child declares skills, else `parent`.
- `run_subagent` passes `spawn_ctx.subagents` to every lookup and `get_child_graph`, and adds `"skill_library": _child_skill_library(cfg, spawn_ctx, child_profile)` to the child `configurable`, keeping `"scoped_skills"` (subagent marker for `permissions/mode.py:70`, prompt line `graph/nodes.py:426-435`).
- `tool.py`: `_enumerate_children(policy: SpawnPolicy, subagents: "SubagentLibrary | None" = None) -> str` over `_spawnable_profiles`, same text; `make_subagent_tools` passes `spawn_ctx.subagents`.
- Wiring: both `SpawnContext(...)` calls add `subagents=getattr(self.profile, "subagent_library", None), skills=getattr(self.profile, "skill_library", None)` (test doubles lack the properties).

- [ ] **Step 1: Write the failing tests**

```python
import os

from langgraph.store.memory import InMemoryStore

from tests.test_subagents import _config, _FakeChildGraph, _policy
from ziro.sources import DirectorySource, MappingSource, SkillLibrary, SubagentLibrary
from ziro.subagents import orchestrator
from ziro.subagents.orchestrator import SpawnContext
from ziro.tools.registry import ToolRegistry


def _helper(body: str, extra: str = "") -> MappingSource:
    return MappingSource({"agents/helper.agent.md": f"---\nname: Helper\ndescription: helps\n{extra}---\n{body}"})


def _skills(*ids: str) -> SkillLibrary:
    return SkillLibrary([MappingSource({f"skills/{i}/SKILL.md": i for i in ids})])


def _ctx(subagents=None, skills=None):
    return SpawnContext(llm=object(), store=InMemoryStore(), checkpointer=None, registry=ToolRegistry(),
                        subagents=subagents, skills=skills)


def _builds(monkeypatch) -> list[tuple[object, _FakeChildGraph]]:
    built: list[tuple[object, _FakeChildGraph]] = []

    def fake_build(llm, store, cp, *, registry, profile, **kw):
        built.append((profile, _FakeChildGraph()))
        return built[-1][1]

    monkeypatch.setattr(orchestrator, "build_graph", fake_build)
    monkeypatch.setattr("ziro.core.config.get_llm", lambda *a, **k: object())
    monkeypatch.setattr(orchestrator, "resolve_subagent_run_config", lambda *a, **k: (["test/model"], None))
    orchestrator.reset_subagent_cache()
    return built


def _graph(lib, model="test/model"):
    return orchestrator.get_child_graph("helper", set(), store=InMemoryStore(), checkpointer=None,
                                        registry=ToolRegistry(), provider="openrouter", model=model, subagents=lib)


async def _spawn(agent_id, ctx):
    return await orchestrator.run_subagent(agent_id, "t", state={"subagent_runs": []}, config=_config(),
                                           spawn_ctx=ctx, policy=_policy())


def test_same_child_id_in_two_libraries(monkeypatch):  # criterion 2, first half
    built = _builds(monkeypatch)
    assert _graph(SubagentLibrary([_helper("You are A.")])) is not _graph(SubagentLibrary([_helper("You are B.")]))
    assert [p.load_agent_config().system_prompt for p, _ in built] == ["You are A.", "You are B."]


async def test_shared_library_children_see_parent_skills(monkeypatch):  # criterion 2, second half
    built = _builds(monkeypatch)
    shared = SubagentLibrary([_helper("You are helper.")])
    for skills in (_skills("alpha"), _skills("beta")):
        assert (await _spawn("helper", _ctx(shared, skills))).status == "completed"
    assert len(built) == 1  # one compiled child graph serves both scopes
    seen = [[m.skill_id for m in c["configurable"]["skill_library"].catalog()] for _, c in built[0][1].calls]
    assert seen == [["alpha"], ["beta"]]


async def test_declared_skills_scope_and_unknown_child(monkeypatch):
    built = _builds(monkeypatch)
    parent, lib = _skills("alpha", "beta"), SubagentLibrary([_helper("x", "skills: [alpha]\n")])
    await _spawn("helper", _ctx(lib, parent))
    conf = built[0][1].calls[0][1]["configurable"]
    assert conf["skill_library"] is parent.scoped(["alpha"]) and conf["scoped_skills"] == ["alpha"]
    denied = await _spawn("nope", _ctx(lib))
    assert denied.status == "denied" and denied.summary.endswith("Children you can spawn: helper.")


def test_cache_eviction_lru_and_ownership(tmp_path, monkeypatch):
    built = _builds(monkeypatch)
    md = tmp_path / "helper.agent.md"
    md.write_text("---\nname: H\n---\nv1", encoding="utf-8")
    lib = SubagentLibrary([DirectorySource(tmp_path, layout="agents")])
    _graph(lib)
    md.write_text("---\nname: H\n---\nversion two", encoding="utf-8")
    os.utime(md, ns=(md.stat().st_atime_ns, md.stat().st_mtime_ns + 10**9))
    _graph(lib)
    assert len(built) == 2 and [k for k in orchestrator._GRAPH_CACHE if k[5] == lib.token] == [
        next(reversed(orchestrator._GRAPH_CACHE))]
    for i in range(65):
        _graph(lib, model=f"m{i}")
    assert len(orchestrator._GRAPH_CACHE) == orchestrator._GRAPH_CACHE_MAX == 64
    assert all(k[3] != "m0" for k in orchestrator._GRAPH_CACHE)
    assert all(entry[1] is lib for entry in orchestrator._GRAPH_CACHE.values())


def test_spawn_menu_uses_library():
    from ziro.subagents.tool import make_subagent_tools

    spawn = make_subagent_tools(_ctx(SubagentLibrary([_helper("x", "tools: [rag:search_skills]\n")])), _policy())[0]
    assert "Children available: helper: helps [tools: search_skills]" in spawn.description
```

- [ ] **Step 2: Run to verify failure** `uv run pytest tests/test_subagent_sources.py -q -p no:cacheprovider`; Expected: FAIL, `TypeError: SpawnContext.__init__() got an unexpected keyword argument 'subagents'`.

- [ ] **Step 3: Implement** per Interfaces.

- [ ] **Step 4: Run to verify pass**

Run: `uv run pytest tests/test_subagent_sources.py tests/test_subagents.py tests/test_subagent_failover.py tests/test_hooks_subagent_stop.py tests/test_plugin_subagent_gate.py tests/test_background_subagents.py tests/test_background_routing.py tests/test_clarify.py tests/test_autonomous_agent_hardening.py tests/test_embeddable_sources_golden.py -q -p no:cacheprovider && uv run mypy .`
Expected: all pass; `Success: no issues found`.

- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro/subagents packages/ziro-core/src/ziro/runtime/runner.py packages/ziro-cli/src/ziro_cli/commands/session.py tests/test_subagent_sources.py`, message `refactor(subagents): resolve children via SpawnContext libraries with an LRU, version-aware graph cache` plus the Co-Authored-By line.

---

### Task 10: Repo map and final gates

**Files:**
- Modify: `AGENTS.md` ("Key modules" table, after the `ziro/skills/` row)

- [ ] **Step 1: Add the row**

```markdown
| `ziro/sources/` | Skill/subagent sources (`DirectorySource`/`MappingSource`/`StoreSource`/`ZiroDefaults`) and per-instance `SkillLibrary`/`SubagentLibrary`; skill tools read `configurable["skill_library"]` (fallback: the `ZiroDefaults` pair); children resolve via `SpawnContext.subagents` |
```

- [ ] **Step 2: Full suite against the baseline**

Run: `uv run pytest tests -q -n 4 -m "not e2e" -p no:cacheprovider 2>&1 | tee .nightly/plan-a-final.log; grep -E "^(FAILED|ERROR) " .nightly/plan-a-final.log | sed 's/ - .*//' | sort > .nightly/plan-a-final-failures.txt; comm -13 .nightly/baseline-failures.txt .nightly/plan-a-final-failures.txt`
Expected: `comm` prints nothing. Any printed line is a regression introduced by this plan: fix it, re-run, and amend nothing (fix in a new commit).

- [ ] **Step 3: Types, schema drift, golden**

Run: `uv run mypy . && uv run ziro schema --check && uv run pytest tests/test_embeddable_sources_golden.py tests/test_config_schemas.py -q -p no:cacheprovider`
Expected: `Success: no issues found`; `schema --check` exits 0 (no config model changed, so `ziro schema --write` would write nothing); `4 passed`.

- [ ] **Step 4: Invariant greps**

Run: `git diff master -- packages | grep -E '^\+' | grep -vE '^\+\s*#' | grep -E '\bAny\b'; git diff master -- packages | grep -E '^\+' | grep -vE '^\+\s*#' | grep -E '—'; grep -rn "print(" packages/ziro-core/src/ziro/sources; git diff master --stat -- apps/web/public/schemas`
Expected: no output from any of the four. Comment lines are excluded because code moved by Tasks 7-9 carries existing comments; a hit in a moved but unchanged non-comment line is not a regression (check it against `master` before fixing).

- [ ] **Step 5: Log and commit.** Append the Plan A entry to `docs/superpowers/plans/2026-10-16-nightly-log.md` (tasks, commits, decisions where the plan left a choice, deviations, gate results). `git add AGENTS.md docs/superpowers/plans/2026-10-16-embeddable-sources-plan-a.md docs/superpowers/plans/2026-10-16-nightly-log.md`, message `docs(agents): map ziro.sources in the key modules table` plus the Co-Authored-By line.
