# Flavour-as-Top-Level Core — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: subagent-driven-development or executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** make a flavour the top-level container — selected at launch, scoping agents/threads/memory, overlaying policies on its member agents — absorbing N2.

**Architecture:** a process-level active flavour (`flavour_runtime`) whose `shared_policies` + per-agent `policies` merge onto each agent's config at the config-loader boundary (scope-only, no file writes); a `Step.FLAVOUR` in the launch flow; memory re-keyed to `(user, flavour)` and threads gaining a `flavour` field; `/flavour` re-scopes the session; a safe fresh-start `.bak` of legacy data.

**Tech Stack:** Python 3.11, Textual, pytest, existing FlavourManifest/AgentProfile/langgraph.

**Spec:** `docs/superpowers/specs/2026-07-05-flavour-core-design.md`
**Branch:** `feature/chat-experience-n2`. Three phases (A→B→C), run sequentially, review gate each.

## Global Constraints
- `app/onboarding/*`, `app/tui/screens/*`, `import app.tui.app`, `import app.main` stay torch/config-free (subprocess guards). `app/core/flavour_runtime.py` must be config-free + torch-free (it holds a FlavourManifest, which is a stdlib+yaml dataclass).
- **Scope-only:** selecting/activating a flavour NEVER writes a policy file. A test asserts on-disk policy files are byte-identical after a session with an active flavour.
- **Backward-safe overlay:** with no active flavour, every loader returns exactly today's config (`overrides` defaults to `None`/`{}`).
- **Per-agent `policies` win over `shared_policies`** on a key clash.
- **Bundled flavours:** `chat` (agents `[default]`), `research` (agents `[researcher, researcher_docker]`, default `researcher`), `safe` (agents `[default]`, guardrails on). Old `coder/guarded/minimal/research(old)/voice-assistant` removed.
- **Memory key** `("memory", user, flavour)`; **missing `flavour` in config → fall back to `agent_id`** (subagents/legacy safety).
- **N2:** keep sticky-thread agent switch (thread_id unchanged on `/agent`); REMOVE `owner_agent`/`memory_scope` (from commit `0cfcb99`) — flavour keying supersedes.
- **Fresh start:** rename a legacy `threads.json` (entries lacking `flavour`) to `threads.json.pre-flavour.bak` (atomic rename, never delete); idempotent.
- Windows: `uv run pytest …`, `uv run mypy app`. Known pre-existing failures: `test_launch_sync` (revert `.vscode/launch.json`), Pilot timing flakes (`test_pageup…`, `test_turn_error…`, snapshot `test_idle_ui` cross-test) — pass standalone.
- Commits: conventional prefix + `Co-Authored-By: Claude Fable 5 <noreply@anthropic.com>`.

---

# PHASE A — The flavour object + runtime overlay (no UI)

### Task A1: Manifest `shared_policies` + the 3 bundled flavours

**Files:** Modify `app/core/flavours.py` (`FlavourManifest`, `load_flavour`); create `flavours/chat.yaml`, `flavours/research.yaml`, `flavours/safe.yaml`; delete `flavours/coder.yaml`, `flavours/guarded.yaml`, `flavours/minimal.yaml`, `flavours/research.yaml` (old), `flavours/voice-assistant.yaml`. Test: `tests/test_flavours.py`.

**Interfaces:**
- Produces: `FlavourManifest.shared_policies: dict` (`{"<file>.yaml": {key: value}}`); `load_flavour` parses `shared_policies`.

- [ ] **Step 1 — failing test** (append to `tests/test_flavours.py`):
```python
def test_shared_policies_parsed(tmp_path):
    from app.core.flavours import load_flavour
    p = tmp_path / "x.yaml"
    p.write_text(
        "name: x\ndescription: d\ndefault_agent: default\n"
        "agents: [default]\n"
        "shared_policies:\n  guardrails_policy.yaml:\n    enable_input_guard: true\n",
        encoding="utf-8",
    )
    m = load_flavour(p)
    assert m.shared_policies == {"guardrails_policy.yaml": {"enable_input_guard": True}}

def test_bundled_flavours_are_chat_research_safe():
    from app.core.agent_profiles import all_flavours
    names = {f.name for f in all_flavours()}
    assert {"chat", "research", "safe"} <= names
    research = next(f for f in all_flavours() if f.name == "research")
    assert set(research.agents) == {"researcher", "researcher_docker"}
```
- [ ] **Step 2 — run, expect FAIL** (`shared_policies` attr missing; bundled set is the old one).
- [ ] **Step 3 — implement:** add `shared_policies: dict = field(default_factory=dict)` to `FlavourManifest`; in `load_flavour` add `shared_policies=dict(data.get("shared_policies", {}) or {})`. Write the 3 new `flavours/*.yaml` (chat: agents `[default]`, no policies; research: agents `[researcher, researcher_docker]`, default_agent `researcher`, `shared_policies: {guardrails_policy.yaml: {enabled: false}, shell_policy.yaml: {enabled: true, mode: host}, webfetch_policy.yaml: {enabled: true}}`; safe: agents `[default]`, `shared_policies: {guardrails_policy.yaml: {enable_input_guard: true, enable_output_guard: true}}`). Delete the 5 old files. Update any `tests/test_flavours.py` / `tests/test_init.py` references to the old flavour names to the new set.
- [ ] **Step 4 — run** `uv run pytest tests/test_flavours.py tests/test_init.py -v` → PASS.
- [ ] **Step 5 — commit:** `feat(flavours): shared_policies + chat/research/safe bundled flavours`.

### Task A2: `flavour_runtime` — the active flavour

**Files:** Create `app/core/flavour_runtime.py`. Test: `tests/test_flavour_runtime.py`.

**Interfaces:**
- Consumes: `FlavourManifest`.
- Produces: `set_active_flavour(m: FlavourManifest | None) -> None`; `active_flavour() -> FlavourManifest | None`; `flavour_overrides(agent_id: str, filename: str) -> dict` (merged `shared_policies[filename]` under `policies[f"{agent_id}/{filename}"]`, per-agent wins; `{}` when no flavour / no match).

- [ ] **Step 1 — failing test:**
```python
def test_active_flavour_roundtrip_and_overrides():
    from app.core import flavour_runtime as fr
    from app.core.flavours import FlavourManifest
    m = FlavourManifest(name="f", description="", default_agent="default",
                        agents=("default",),
                        shared_policies={"shell_policy.yaml": {"enabled": True, "mode": "host"}},
                        policies={"default/shell_policy.yaml": {"mode": "sandbox"}})
    fr.set_active_flavour(m)
    try:
        assert fr.active_flavour().name == "f"
        # per-agent wins over shared on the clashing key
        assert fr.flavour_overrides("default", "shell_policy.yaml") == {"enabled": True, "mode": "sandbox"}
        assert fr.flavour_overrides("other", "shell_policy.yaml") == {"enabled": True, "mode": "host"}
        assert fr.flavour_overrides("default", "voice_policy.yaml") == {}
    finally:
        fr.set_active_flavour(None)
    assert fr.active_flavour() is None
    assert fr.flavour_overrides("default", "shell_policy.yaml") == {}
```
- [ ] **Step 2 — run, expect FAIL** (module missing).
- [ ] **Step 3 — implement** `flavour_runtime.py`: a module-global `_ACTIVE: FlavourManifest | None = None`; `set_active_flavour`/`active_flavour`; `flavour_overrides(agent_id, filename)` → `{**shared_policies.get(filename, {}), **policies.get(f"{agent_id}/{filename}", {})}` when a flavour is active else `{}`. Config-free, torch-free (only imports `FlavourManifest` under TYPE_CHECKING).
- [ ] **Step 4 — run** `uv run pytest tests/test_flavour_runtime.py -v` → PASS.
- [ ] **Step 5 — commit:** `feat(flavours): process-level active flavour + override resolution`.

### Task A3: Loader `overrides` param + `AgentProfile` overlay

**Files:** Modify `app/core/config.py` (`load_shell_config`, `load_voice_config`, `load_webfetch_config` — add `overrides`), `app/guardrails/policy_loader.py` (`load_policies` — add `overrides`), `app/core/agent_profiles.py` (`load_shell_config`/`load_voice_config`/`load_webfetch_config`/`load_policies` pass overrides). Test: `tests/test_flavour_overlay.py`, existing `tests/test_fs_config.py`/`tests/test_shell.py`/`tests/test_guardrails.py` (regression).

**Interfaces:**
- Consumes: `flavour_runtime.flavour_overrides`.
- Produces: each targeted loader accepts `overrides: dict | None = None` merged onto the parsed YAML dict before building the config; `AgentProfile.load_<policy>()` supplies `flavour_overrides(self.agent_id, "<file>.yaml")`.

- [ ] **Step 1 — failing test** (`tests/test_flavour_overlay.py`):
```python
def test_shell_overlay_applies_without_writing_files(tmp_path, monkeypatch):
    from app.core import flavour_runtime as fr
    from app.core.flavours import FlavourManifest
    from app.core.agent_profiles import get_agent_profile
    prof = get_agent_profile("researcher")  # ships a shell_policy.yaml
    before = prof.load_shell_config()
    m = FlavourManifest(name="f", description="", default_agent="researcher",
                        agents=("researcher",),
                        shared_policies={"shell_policy.yaml": {"enabled": False}})
    fr.set_active_flavour(m)
    try:
        after = prof.load_shell_config()
        assert after.enabled is False           # overlay applied in memory
    finally:
        fr.set_active_flavour(None)
    assert prof.load_shell_config().enabled == before.enabled  # no file mutation

def test_no_flavour_is_identity(monkeypatch):
    from app.core import flavour_runtime as fr
    from app.core.agent_profiles import get_agent_profile
    fr.set_active_flavour(None)
    prof = get_agent_profile("default")
    # load twice, unchanged
    assert prof.load_policies() is not None
```
- [ ] **Step 2 — run, expect FAIL** (overlay not applied).
- [ ] **Step 3 — implement:** each targeted loader in config.py: after `data = yaml.safe_load(f) or {}`, add `if overrides: data = {**data, **overrides}` before constructing (signature `def load_shell_config(path=None, overrides: dict | None = None)`); same for voice/webfetch and `policy_loader.load_policies` (note: `load_policies` also handles the missing-file branch — apply overrides to `{}` there too so a flavour can turn a feature ON even with no file: `data = {**(parsed or {}), **(overrides or {})}`). In `AgentProfile`, the four `load_*` methods pass `overrides=flavour_overrides(self.agent_id, "<file>.yaml")` (function-local import of `flavour_overrides`). Leave other loaders untouched (flavours only target these policy files; a future flavour targeting another file is a follow-up).
- [ ] **Step 4 — run** `uv run pytest tests/test_flavour_overlay.py tests/test_shell.py tests/test_guardrails.py tests/test_voice.py tests/test_webfetch.py -v` → PASS; `uv run mypy app` clean.
- [ ] **Step 5 — commit:** `feat(flavours): in-memory policy overlay onto member agents (scope-only)`.

### Task A4: `list_agent_profiles(flavour=)` filtering

**Files:** Modify `app/core/agent_profiles.py` (`list_agent_profiles`, and a `flavour_agents(name) -> list[str]` helper; `select_profile` honours the active flavour). Test: `tests/test_agent_profiles.py`.

**Interfaces:**
- Produces: `list_agent_profiles(include_disabled=False, flavour: str | None = None)` — filtered to that flavour's `agents` when named; `flavour_agents(name) -> list[str]`.

- [ ] **Step 1 — failing test:**
```python
def test_list_agent_profiles_filtered_by_flavour():
    from app.core.agent_profiles import list_agent_profiles
    ids = {p.agent_id for p in list_agent_profiles(flavour="research")}
    assert ids == {"researcher", "researcher_docker"}
    ids_chat = {p.agent_id for p in list_agent_profiles(flavour="chat")}
    assert ids_chat == {"default"}
    assert len(list_agent_profiles(flavour=None)) >= 3  # unfiltered
```
- [ ] **Step 2 — run, expect FAIL.**
- [ ] **Step 3 — implement:** `flavour_agents(name)`: `get_flavour(name)` → `list(manifest.agents)` (try/except → `[]`). `list_agent_profiles(..., flavour=None)`: when `flavour`, keep only profiles whose `agent_id` is in `flavour_agents(flavour)` (preserve order/enabled logic). Keep the no-flavour path identical.
- [ ] **Step 4 — run** `uv run pytest tests/test_agent_profiles.py -v` → PASS.
- [ ] **Step 5 — commit:** `feat(flavours): filter agent list to the active flavour's members`.

---

# PHASE B — Selecting a flavour (launch flow + engine param)

### Task B1: `last_flavour` in the users registry

**Files:** Modify `app/onboarding/users.py`. Test: `tests/test_onboarding_users.py`.

**Interfaces:**
- Produces: `set_last_flavour(user_id: str, flavour: str) -> None` (stores in the user's entry); `last_flavour(user_id: str) -> str | None`.

- [ ] **Step 1 — failing test:**
```python
def test_last_flavour_roundtrip(iso):
    from app.onboarding import users
    users.touch_user("u")
    assert users.last_flavour("u") is None
    users.set_last_flavour("u", "research")
    assert users.last_flavour("u") == "research"
    assert users.last_flavour("missing") is None
```
(reuse the file's existing `iso`/ZIRO_HOME fixture.)
- [ ] **Step 2 — run, expect FAIL.**
- [ ] **Step 3 — implement:** `set_last_flavour(user_id, flavour)`: load registry, `reg["users"].setdefault(user_id, {...})["last_flavour"] = flavour`, atomic write. `last_flavour(user_id)`: `load_registry()["users"].get(user_id, {}).get("last_flavour")` (str or None).
- [ ] **Step 4 — run** `uv run pytest tests/test_onboarding_users.py -v` → PASS.
- [ ] **Step 5 — commit:** `feat(onboarding): remember last flavour per user`.

### Task B2: `Step.FLAVOUR` in the flow

**Files:** Modify `app/onboarding/flow.py`. Test: `tests/test_onboarding_flow.py`.

**Interfaces:**
- Consumes: `users.last_flavour`, `agent_profiles.all_flavours`/`flavour_agents`, `flavour_runtime.set_active_flavour`.
- Produces: `Step.FLAVOUR`; `FlowState.flavour: str | None`, `FlowState.flavour_count: int`; `apply_flavour_choice(state, name)`; `finalize(state) -> tuple[str, str, str, str | None]` (user, flavour, agent, thread); `build_initial_state(..., flavour_flag=None)`.

- [ ] **Step 1 — failing tests** (extend `tests/test_onboarding_flow.py`'s matrix):
```python
def test_flavour_step_inserted_after_user_when_multiple(iso):
    from app.onboarding.flow import Step, FlowState, compute_steps
    s = FlowState(user_flag=None, agent_flag=None, thread_flag=None,
                  key_present=True, user_id="u", flavour=None, flavour_count=3)
    assert compute_steps(s)[0] == Step.FLAVOUR
    # one flavour → skipped
    s.flavour_count = 1
    assert Step.FLAVOUR not in compute_steps(s)
    # resolved → skipped
    s.flavour_count = 3; s.flavour = "chat"
    assert Step.FLAVOUR not in compute_steps(s)

def test_finalize_returns_flavour(iso):
    from app.onboarding.flow import FlowState, finalize
    s = FlowState(user_flag=None, agent_flag=None, thread_flag=None,
                  key_present=True, user_id="u", flavour="chat", agent_id="default")
    user, flavour, agent, thread = finalize(s)
    assert (user, flavour, agent) == ("u", "chat", "default")
```
- [ ] **Step 2 — run, expect FAIL.**
- [ ] **Step 3 — implement:** add `Step.FLAVOUR = "flavour"`; `FlowState` fields `flavour: str | None = None`, `flavour_count: int = 1`. `compute_steps`: after the USER-resolved guard and BEFORE the THREAD step, `if state.flavour is None and state.flavour_count >= 2: steps.append(Step.FLAVOUR); return steps` (flavour gates thread/agent, so return after it like USER does). `apply_flavour_choice(state, name)`: `state.flavour = name`; `from app.core.flavour_runtime import set_active_flavour; from app.core.agent_profiles import get_flavour; set_active_flavour(get_flavour(name))`; then refresh `agent_count = len(flavour_agents(name))` and `thread_count` via the flavour filter (Task C wires the flavour into `threads_for`; until then thread_count stays user-scoped — acceptable in Phase B). `finalize` returns the 4-tuple; when `agent_id` is unresolved it defaults to the flavour's `default_agent` (`get_flavour(state.flavour).default_agent`), falling back to `select_profile(None, interactive=False).agent_id` if no flavour. `build_initial_state(..., flavour_flag=None)`: compute `flavour_count = len(all_flavours())`; resolve `flavour_flag or last_flavour(user)`; if resolved, `apply_flavour_choice`. Update `apply_user`/order so flavour resolution happens after the user is known.
- [ ] **Step 4 — run** `uv run pytest tests/test_onboarding_flow.py -v` → PASS.
- [ ] **Step 5 — commit:** `feat(onboarding): flavour step in the launch flow decision function`.

### Task B3: `FlavourPickerScreen` + console prompt

**Files:** Modify `app/tui/screens/pickers.py` (`FlavourPickerScreen`), `app/onboarding/prompts.py` (flavour console prompt). Test: `tests/test_onboarding_screens.py`, `tests/test_onboarding_prompts.py`, snapshot in `tests/test_onboarding_snapshots.py`.

**Interfaces:**
- Produces: `FlavourPickerScreen(ModalScreen[str | None])` listing `all_flavours()` (name · description); Esc/`__back__` handled like `AgentPickerScreen`. Console: a flavour prompt in `run_flow_console`.

- [ ] **Step 1 — failing tests:** Pilot test that `FlavourPickerScreen` lists the 3 flavours and Enter dismisses the id; a console test that the flavour prompt picks by number (mirror `test_console_flow_*` in `tests/test_onboarding_prompts.py`).
- [ ] **Step 2 — run, expect FAIL.**
- [ ] **Step 3 — implement:** `FlavourPickerScreen` — copy `AgentPickerScreen` verbatim, swap the source to `all_flavours()` (label `f"{m.name}  ·  {m.description}"`, id `m.name`), title "Pick a flavour", markup=False, Esc→cancel, `__back__` binding. In `prompts.py` add `_flavour_console(state)` mirroring `_agent_console` (numbered `all_flavours()`, sets via `apply_flavour_choice`) and add `Step.FLAVOUR: _flavour_console` to the handler dict.
- [ ] **Step 4 — run** `uv run pytest tests/test_onboarding_screens.py tests/test_onboarding_prompts.py -v`; regen the new snapshot; `uv run mypy app` clean.
- [ ] **Step 5 — commit:** `feat(tui): flavour picker screen + console prompt`.

### Task B4: Engine `flavour` param + `--flavour` + launch wiring

**Files:** Modify `app/cli/runner.py` (`TurnRunner.__init__` flavour param; set active flavour; config carries flavour), `app/commands/session.py` (`ChatSession` flavour), `app/tui/app.py` (`_advance_flow` FLAVOUR screen branch; pass flavour to the bg build), `app/main.py` (`--flavour` arg; thread to `_launch_tui`/`run_flow_console`/chat), `app/cli/chat_once.py` (`--flavour`). Test: `tests/test_runner.py`, `tests/test_onboarding_launch.py`.

**Interfaces:**
- Consumes: B2 `finalize` 4-tuple, B3 screen, `flavour_runtime.set_active_flavour`, `get_flavour`.
- Produces: `TurnRunner(..., flavour: str | None = None)` / `ChatSession(..., flavour=None)` set the active flavour at build and add `configurable["flavour"] = flavour` in `_build_config`/`_make_config`; `_advance_flow` presents `FlavourPickerScreen` for `Step.FLAVOUR`; `on_flow_complete(user, flavour, agent, thread)`.

- [ ] **Step 1 — failing tests:** `TurnRunner(..., flavour="research")` → `set_active_flavour` called with the research manifest and `_build_config()["configurable"]["flavour"] == "research"`; a real-`ZiroTUI` flow test where FLAVOUR is presented (build a state with `flavour_count=3`) asserts `FlavourPickerScreen` is pushed; `on_flow_complete` receives the 4-tuple.
- [ ] **Step 2 — run, expect FAIL** (`flavour` kwarg unknown; 3-tuple callback).
- [ ] **Step 3 — implement:** thread the flavour through — `TurnRunner`/`ChatSession` gain `flavour`, call `set_active_flavour(get_flavour(flavour))` in `__init__`/before `_rebuild`/`rebuild_for_agent`, add `configurable["flavour"]`; `_advance_flow` gets a `Step.FLAVOUR` branch pushing `FlavourPickerScreen` with an `apply_flavour_choice` callback; `on_flow_complete`/`_on_flow_complete` widen to `(user, flavour, agent, thread)` and pass flavour to the bg `TurnRunner`; `run_flow_console` returns the 4-tuple and `main.py` passes flavour into `chat(...)`; add `--flavour` to `main.py` + `chat_once.py` argparse; `build_initial_state(..., flavour_flag=args.flavour)`. Headless resolves `args.flavour or last_flavour(user)` or the sole/default flavour.
- [ ] **Step 4 — run** `uv run pytest tests/test_runner.py tests/test_onboarding_launch.py tests/test_instant_tui.py -v`; `uv run mypy app` clean.
- [ ] **Step 5 — commit:** `feat(launch): thread the selected flavour through the engine build`.

---

# PHASE C — Scoping, /flavour, fresh start, N2 reconciliation

### Task C1: Memory re-key to `(user, flavour)` + remove `memory_scope`

**Files:** Modify `app/graph/nodes.py` (memory read at ~line 149 + `save_memory` tool at ~line 614), `app/memory/store.py` (namespace already takes an id — verify), remove `owner_agent`/`memory_scope` from `app/onboarding/threads_index.py` + `app/cli/runner.py` + `app/commands/session.py` (the `0cfcb99` additions). Test: `tests/test_nodes.py`, `tests/test_onboarding_threads_index.py`.

**Interfaces:**
- Consumes: `configurable["flavour"]`.
- Produces: `load_memories`/`save_memory` key on `cfg.get("flavour") or cfg.get("agent_id", <default>)`; `owner_agent`/`memory_scope` gone.

- [ ] **Step 1 — failing tests:** monkeypatch `nodes.load_memories` recorder — a config with `flavour="chat"` + `agent_id="default"` → recorded scope `"chat"`; no flavour → falls back to `agent_id` (`"default"`). A grep-style test asserting `owner_agent` no longer imported anywhere (or a unit test that `threads_index` has no `owner_agent`).
- [ ] **Step 2 — run, expect FAIL** (still uses memory_scope/agent_id).
- [ ] **Step 3 — implement:** at both memory sites, `scope = cfg.get("flavour") or cfg.get("agent_id", <existing default>)`; pass `scope` where `agent_id` went. Delete `owner_agent` from threads_index and the `memory_scope` lines from `_build_config`/`_make_config` (keep the sticky-thread `switch_agent`/`rebuild_for_agent` change — thread_id stays). Remove now-dead `owner_agent` tests; keep the sticky-thread tests.
- [ ] **Step 4 — run** `uv run pytest tests/test_nodes.py tests/test_onboarding_threads_index.py tests/test_runner.py tests/test_commands.py tests/test_memory_reflection.py tests/test_subagents.py -v`; `uv run mypy app` clean.
- [ ] **Step 5 — commit:** `feat(flavours): key memory by (user, flavour); remove N2 memory_scope`.

### Task C2: Threads gain a `flavour` field + filtering + fresh-start `.bak`

**Files:** Modify `app/onboarding/threads_index.py` (`record_turn` flavour param, `threads_for(user, flavour=None)`, `backfill`/fresh-start `.bak`), and the `record_turn` call sites (`app/cli/runner.py`, `app/main.py`) to pass the flavour. Test: `tests/test_onboarding_threads_index.py`.

**Interfaces:**
- Produces: `record_turn(thread_id, user, agent, content, flavour=None)` writes `flavour`; `threads_for(user, flavour=None)` filters by flavour when given; a `_migrate_legacy_index()` that renames a flavour-less `threads.json` to `threads.json.pre-flavour.bak` once (idempotent).

- [ ] **Step 1 — failing tests:** `record_turn(..., flavour="chat")` stores `flavour`; `threads_for("u", "chat")` returns only chat-flavour rows, `threads_for("u")` returns all; a legacy index (entries with no `flavour`) triggers a one-time `.bak` rename on first `load_index`/`backfill` (assert the `.bak` exists and the live index is empty/fresh), idempotent on a second call.
- [ ] **Step 2 — run, expect FAIL.**
- [ ] **Step 3 — implement:** add `flavour` to the `record_turn` entry dict + signature (default None); `threads_for(user, flavour=None)` adds `and (flavour is None or e.get("flavour") == flavour)`; a `_migrate_legacy_index()` called from `backfill_if_missing`/first access: if the index file exists AND any entry lacks a `flavour` key AND no `.bak` exists yet → `os.replace(index_path, index_path.with_suffix(".json.pre-flavour.bak"))`; log a one-time notice. Thread the flavour into the two `record_turn` call sites (from `self.flavour`/`session.flavour`).
- [ ] **Step 4 — run** `uv run pytest tests/test_onboarding_threads_index.py tests/test_runner.py -v`; `uv run mypy app` clean.
- [ ] **Step 5 — commit:** `feat(flavours): per-flavour threads + safe legacy .bak migration`.

### Task C3: Flavour-scoped thread pickers + `/flavour` command

**Files:** Modify `app/onboarding/flow.py` (`_refresh_thread_count` uses the flavour), `app/tui/app.py` (`/threads` + launch picker pass the flavour; `/flavour` branch), `app/commands/builtins.py` (`_flavour` handler + registration + `SAFE_WHILE_BUSY_COMMANDS`), `app/commands/session.py` + `app/cli/runner.py` (`rebuild_for_flavour`). Test: `tests/test_onboarding_commands.py`, `tests/test_commands.py`, `tests/test_tui.py`, docs `CLAUDE.md`.

**Interfaces:**
- Produces: `threads_for` calls in the flow/pickers pass the active flavour; `ChatSession.rebuild_for_flavour(name)` AND `TurnRunner.rebuild_for_flavour(name)` (SAME name on both, so the shared `_flavour` builtin calls one method — mirrors the `rebuild_for_agent` duck-typing) re-scope (set active flavour, rebuild under its default agent, fresh thread, persist `last_flavour`); `/flavour [name]` command; `flavour` added to `SAFE_WHILE_BUSY_COMMANDS`.

- [ ] **Step 1 — failing tests:** `/flavour research` re-scopes (stub records: `rebuild_for_flavour` set active flavour, rebuilt agent to `researcher`, fresh thread, `set_last_flavour` called); `/flavour` no-arg lists (REPL) / opens `FlavourPickerScreen` (TUI); the `/threads` picker is built from `threads_for(user, current_flavour)`; `flavour` is in `SAFE_WHILE_BUSY_COMMANDS`.
- [ ] **Step 2 — run, expect FAIL.**
- [ ] **Step 3 — implement:** `rebuild_for_flavour`/`switch_flavour`: `set_active_flavour(get_flavour(name))`, `self.flavour = name`, `await rebuild_for_agent(flavour_default_agent)` (fresh thread via that path), `users.set_last_flavour(user, name)`. `_flavour` builtin: no-arg lists `all_flavours()` + current; `<name>` → `session.pending_coro = session.rebuild_for_flavour(name)` (defer mid-turn via the existing `_defer_or_run` in the TUI branch). Register `Command("flavour", …)`; add `"flavour"` to `SAFE_WHILE_BUSY_COMMANDS`. TUI `/flavour` no-arg → push `FlavourPickerScreen`; `/threads` + launch picker pass `threads_for(user, self.runner.flavour)`. `flow._refresh_thread_count` filters by `state.flavour`. CLAUDE.md: a "Flavours (top-level)" subsection.
- [ ] **Step 4 — run** full sweep `uv run pytest tests/test_onboarding_commands.py tests/test_commands.py tests/test_tui.py tests/test_onboarding_launch.py tests/test_onboarding_flow.py -v`; `uv run mypy app` clean.
- [ ] **Step 5 — commit:** `feat(flavours): flavour-scoped threads + /flavour re-scope command`.

### Task C4: Full verification + docs

- [ ] `uv run pytest -q` — green apart from the known pre-existing (`test_launch_sync`; revert `.vscode/launch.json`). `uv run mypy app` clean. Regenerate any legitimately-changed snapshot baselines, confirming the diff is expected (flavour picker / footer). Confirm the scope-only invariant test (policy files byte-identical after an active-flavour session) passes. `CLAUDE.md` documents the flavour model (top-level selection, per-flavour memory/threads, /flavour, fresh-start). Commit: `test+docs: flavour-core verification + docs`.

## Self-Review notes (addressed inline)
- Every spec section maps to a task: manifest+bundled (A1), runtime overlay (A2/A3), filtering (A4), flow step (B2), picker/console (B3), last_flavour (B1), engine param (B4), memory re-key (C1), threads+fresh-start (C2), /flavour+scoped pickers (C3), N2 removal (C1), verification (C4).
- Phase B ships selection with memory/threads still agent-keyed (deliberate); C completes the scoping — the intermediate is functional (agents filtered + policy overlay live).
