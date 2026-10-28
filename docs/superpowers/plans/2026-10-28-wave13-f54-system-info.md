# F54 System info, `<env>` block and cache routing hints Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The agent sees its host and today's date in a per-thread frozen `<env>` block at the end of the system prompt, gets a one-line tail note when the date or timezone changes, can call a read-only `system_info` tool for the rest, and every OpenAI / OpenRouter request carries a stable per-thread cache routing key.

**Architecture:** A new `EnvProvider` (context channel) computes the live env text each turn; the context node stores the first one as the frozen pin `state["context"]["env"]`, never renders it into `<ziro-context>`, and announces later differences once through the existing changes path (`env@tail`). `agent_node` appends `<env>` from the pin. `tools/system_info.py` reuses the same host helpers. The OpenAI adapter sends `prompt_cache_key`, the OpenRouter adapter gains the per-request header templates and sends `x-session-id`, both keyed on the root of the thread's fork chain.

**Tech Stack:** Python 3.11/3.12, langgraph, langchain-openai 1.3.5 (`ChatOpenAI.invoke(..., prompt_cache_key=...)`), pydantic v2, psutil ~7.0 (already declared in `packages/ziro-core/pyproject.toml`), httpx `MockTransport` for adapter tests, pytest (plain `async def test_*`), mypy, uv.

**Spec:** `docs/superpowers/specs/2026-10-28-system-info-env-block-design.md` sections 1 to 6 and 8. Section 7 is OUT of scope (issues #208/#209). F43 spec `docs/superpowers/specs/2026-10-28-subagent-routes-design.md` sections 3.4 and 4.2 define the `models.yaml` loader PR 3 reads.

**Preconditions:** F43 phase 1 (the `models.yaml` loader in `ziro/core/config.py`) is merged to `master`. F44 (session fork) is NOT merged: `forked_from` may be absent from `threads.json` entries. Paths: `ziro/<x>` = `packages/ziro-core/src/ziro/<x>`. Tests are flat files in repo-root `tests/`. Locate code by the named symbol, never by line number. Process (branching, baseline, logs, PR) follows `docs/superpowers/plans/2026-10-28-wave13-runbook.md`.

**Stacking:** PR 1 `feat/wave13-f54-1-env` from `master`; PR 2 `feat/wave13-f54-2-system-info` from PR 1's branch; PR 3 `feat/wave13-f54-3-cache-hints` from PR 2's branch.

## Global Constraints

- The system prompt is byte-identical for the life of a thread; nothing in F54 may read the live clock in `agent_node`.
- `<env>` exact shape (one field per line, in this order): `Working directory: <path>`, `Platform: <family> (<System> <major.minor>, <machine>)`, `Shell: <label>`, `Today's date: YYYY-MM-DD (<Weekday>)`, `Timezone: <name> (UTC+HH:MM)`.
- Date change note copy, verbatim: `The date has changed. Today's date is now 2026-10-29 (Thursday).`
- Change note section header: `## Environment (changed)` inside the normal `<ziro-context>` changes message.
- No time of day in the prompt. No environment variables in `system_info` output, ever.
- Never write stdout/stderr from the graph background thread (use `loguru.logger` only).
- A tool's injected config is annotated exactly `Annotated[RunnableConfig, InjectedToolArg] = None` with the repo's `# type: ignore[assignment]` comment (see `ziro/fs/tools.py`); `RunnableConfig | None` silently disables injection.
- No em-dashes in user-facing text (tool docstrings, notes, log lines, PR bodies).
- `uv run mypy .` stays green; no new declared `Any`.
- Windows must work: no `/etc/localtime` assumption, no locale-dependent `%A`, tests that need symlinks skip on Windows.
- `system_info` namespace is `system`; qualified name `system:system_info`.
- Opt-out key: `models.yaml` `cache: {routing_hints: false}`. Default on.

## Decisions made where the spec is open

1. **Clock seam:** `ziro/context/env.py::_now() -> datetime` (`datetime.now().astimezone()`); every F54 reader of the time (EnvProvider, `system_info`) calls it through the module so tests `monkeypatch.setattr(env, "_now", ...)`.
2. **Timezone name order:** `TZ` env (leading `:` stripped) -> the target of `_LOCALTIME = Path("/etc/localtime")` after `zoneinfo/` -> `now.tzname()` -> `unknown`. Reading `TZ` first makes tests OS-independent.
3. **Weekday:** from a fixed English tuple `WEEKDAYS[now.weekday()]`, not `%A` (locale-dependent).
4. **Platform line:** `f"{platform.system().lower()} ({platform.system()} {major.minor}, {platform.machine()})"`, `major.minor` = first two digit groups of `platform.release()` (`7.0.0-28-generic` -> `7.0`; Windows `11` -> `11`).
5. **Shell label:** interpreter `bash` -> `bash` when `_resolve_bash(cfg)` succeeds (also via WSL); `host` -> `Path(cfg.shell_executable).stem` if set, else `cmd` on Windows, `sh` elsewhere. Any failure, or no shell config on the profile -> `unavailable`. Shown even when `shell_policy.enabled` is false.
6. **Escaping:** new `escape_env(text)` in `context/render.py` = `escape_context` plus `<` -> `&lt;` before `/?env\b` (case-insensitive). `escape_context` itself is unchanged (it only handles `ziro-context`).
7. **Pin keys:** `"env"` (frozen) and `"env@tail"` (last announced). Both are skipped by `_ordered_pins`, so neither ever appears in a `full` render. The mid-turn reset branch of the context node (no providers run there) leaves both untouched; compaction only runs at turn entry, where the turn-start path re-pins.
8. **Owner change** (agent or flavour switch) already clears all pins; `env` is re-pinned with the rest. The system prompt changes on a switch anyway.
9. **Other change-note lines:** `The {noun} has changed. {Label} is now {value}.` one line per changed field, in env-line order; nouns: working directory, platform, shell, date, timezone. Example: `The timezone has changed. Timezone is now Asia/Tokyo (UTC+09:00).`
10. **Placement:** `<env>` is appended after `_budget_note` (spec literal), as `"\n\n<env>\n" + pin_text + "\n</env>"`. No pin -> no block (graphs without a context node, old unit tests).
11. **Fork pin copy** is F44's deliverable and test; F54 does not touch fork code.
12. **`system_info` scratch** is reported as the URI prefix `tmp://` (`fs/scratch.py::SCRATCH_PREFIX`), not the real temp path: `fs/scratch.py` documents that the real location must not leak to the model.
13. **`system_info` failures:** `shell` section becomes the string `"unavailable"`; `resources` becomes `{"error": "<ExcType>: <msg>"}`; requesting `identity` while `include_identity` is false gives `"identity": "disabled"`.
14. **Config model** lives in `ziro/tools/system_info_models.py` (keeps `schemas/sections.py` imports light, mirrors `tools/shell_models.py`); settings section key `system_info`, legacy file `system_info_policy.yaml`.
15. **Subagents** get `<env>` but get the tool only if their `.agent.md` lists it (rights intersection, see `tests/test_clarify.py::test_clarify_tool_excluded_from_subagents_by_rights_intersection`); no `.agent.md` changes.
16. **`system`** joins both `permissions/validate.py::_TRUSTED_LOCAL_NS` and `plugins/tool_map.py::LOCAL_NAMESPACES` (otherwise a plugin agent's `system:system_info` maps to `mcp__system__system_info`).
17. **Cache key:** `cache_routing_key(config, fallback_id)` = `fork_root(thread_id)` from `ziro/state/threads_index.py`, else `fallback_id`. `fork_root` reads `entry["forked_from"]["thread"]` when present, guards cycles, and returns the thread id itself when F44 has not landed.
18. **Routing hints flag** is read once in each adapter's `build()` (import inside `build()` so tests can monkeypatch `ziro.llm.adapter.routing_hints_enabled`). A `models.yaml` edit applies on the next adapter build.
19. **`prompt_cache_key` rejection:** an exception whose `status_code` is 400 or 422 and whose text contains `prompt_cache_key` drops the kwarg for that adapter (state shared with `bind_tools` copies through a one-key dict), logs one `logger.warning`, and retries the call once without it. Streams retry only when no chunk was yielded yet.
20. **OpenRouter `x-session-id`** is skipped when the connection headers already hold `x-session-id` (case-insensitive, static or template): the user's wins. Existing `{thread_id}` session templates keep the plain thread id (not the fork root), so `x-opencode-session` behaviour is unchanged.
21. **If F43's loader is missing** when PR 3 runs, `routing_hints_enabled()` returns `True` (spec: "Until that lands, on by default with no opt-out"), the opt-out test is marked `pytest.skip("F43 models.yaml loader not merged")`, and the PR body says so.

## Review Focus

1. A thread that crosses midnight mid-conversation: the system prompt must not change; exactly one note; covered by `test_date_change_keeps_system_prompt_and_adds_one_note` (Task 3).
2. A host string carrying `</env>` or `<ziro-context` (workspace path): must not close the block or forge a context message; `test_env_lines_escape_tags` (Task 1).
3. Pre-F54 checkpoint (context pins without `env`): must pin silently on its next turn, no note, no full re-render; `test_old_thread_without_env_pin_pins_silently` (Task 2).
4. OpenAI-compatible custom gateway that rejects `prompt_cache_key` (custom `style: openai` providers reuse `OpenAIAdapter`): one failed call max, then normal; `test_rejected_prompt_cache_key_dropped_after_first_rejection` (Task 10).
5. Windows host (no `/etc/localtime`, no bash, `AMD64`): the turn proceeds with `unavailable` / abbreviation; `test_tz_name_falls_back_to_abbreviation` and `test_resolve_shell_missing_bash_is_unavailable` (Task 1).

## File Structure

| File | PR | Responsibility |
|---|---|---|
| `ziro/context/env.py` (new) | 1 | host helpers: `_now`, `tz_name`, `utc_offset`, `resolve_shell`, `env_lines`, `env_change_note` |
| `ziro/context/render.py` | 1 | `escape_env`, `SECTION_TITLES["env"]` |
| `ziro/context/providers.py` | 1 | `EnvProvider`, add to `builtin_providers` |
| `ziro/context/node.py` | 1 | env pinning, `env@tail`, exclusion from renders |
| `ziro/sources/subagents.py` | 1 | `ProfileLike.load_shell_config` |
| `ziro/graph/nodes.py` | 1 | `agent_node` appends `<env>` from the pin |
| `ziro/tools/system_info_models.py` (new) | 2 | `SystemInfoConfig` |
| `ziro/tools/system_info.py` (new) | 2 | `make_system_info_tools` |
| `ziro/core/config.py`, `core/agent_profiles.py`, `core/settings_io.py`, `profiles/spec_profile.py`, `schemas/settings.py`, `schemas/sections.py` | 2 | config plumbing for `system_info` |
| `ziro/tools/bootstrap.py`, `permissions/validate.py`, `plugins/tool_map.py`, `agents/*/settings.yaml` (7) | 2 | registration, trust, core tools |
| `apps/web/public/schemas/` | 2 | regenerated by `ziro schema --write` |
| `ziro/state/threads_index.py` | 3 | `fork_root` |
| `ziro/llm/adapter.py` | 3 | `cache_routing_key`, `routing_hints_enabled` |
| `ziro/llm/providers/openai/adapter.py` | 3 | `prompt_cache_key` + rejection fallback |
| `ziro/llm/providers/openrouter/adapter.py` | 3 | header templates + `x-session-id` |
| `tests/test_context_env.py` (new), `tests/test_context_providers.py`, `tests/test_context_node.py`, `tests/test_context_graph.py` | 1 | |
| `tests/test_system_info.py` (new) | 2 | |
| `tests/test_cache_routing.py` (new) | 3 | |

---

# PR 1: `<env>` block and pinning (`feat/wave13-f54-1-env`)

### Task 1: Host helpers, env text, change note, escaping

**Files:**
- Create: `packages/ziro-core/src/ziro/context/env.py`
- Modify: `packages/ziro-core/src/ziro/context/render.py` (`escape_env`, `SECTION_TITLES`)
- Test: `tests/test_context_env.py` (new)

**Interfaces:**
- Consumes: `ziro.context.render.escape_context`, `ziro.tools.shell._resolve_bash(cfg: ShellConfig) -> list[str]` (raises `RuntimeError` when no bash), `ziro.tools.shell_models.ShellConfig` (`interpreter`, `shell_executable`).
- Produces:
  - `WEEKDAYS: tuple[str, ...]` (`"Monday"` .. `"Sunday"`); `_LOCALTIME: Path = Path("/etc/localtime")`
  - `_now() -> datetime`
  - `tz_name(now: datetime) -> str`
  - `utc_offset(now: datetime) -> str` (`"+05:30"`, `"-04:00"`, `"+00:00"`)
  - `resolve_shell(cfg: ShellConfig | None) -> tuple[str, str]` (label, path); never raises; failure -> `("unavailable", "unavailable")`
  - `env_lines(workspace: str, shell_cfg: ShellConfig | None) -> str` (five lines joined by `\n`, every value through `escape_env`)
  - `env_change_note(old: str, new: str) -> str` (`""` when no labelled line differs)
  - `render.escape_env(text: str) -> str`; `SECTION_TITLES["env"] == "Environment"`

- [ ] **Step 1: Write the failing tests** in `tests/test_context_env.py`:

```python
from datetime import datetime, timedelta, timezone
import os, sys
import pytest
from ziro.context import env

IST = timezone(timedelta(hours=5, minutes=30), "IST")
JST = timezone(timedelta(hours=9), "JST")
DAY1 = ("Working directory: /home/dev/code/ziro\nPlatform: linux (Linux 7.0, x86_64)\nShell: bash\n"
        "Today's date: 2026-10-28 (Wednesday)\nTimezone: Asia/Kolkata (UTC+05:30)")

@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(env.platform, "system", lambda: "Linux")
    monkeypatch.setattr(env.platform, "release", lambda: "7.0.0-28-generic")
    monkeypatch.setattr(env.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(env, "resolve_shell", lambda cfg: ("bash", "/usr/bin/bash"))
    def freeze(when, tz):
        monkeypatch.setattr(env, "_now", lambda: when)
        monkeypatch.setenv("TZ", tz)
    return freeze

def test_env_lines_exact(host):
    host(datetime(2026, 10, 28, 9, 0, tzinfo=IST), "Asia/Kolkata")
    assert env.env_lines("/home/dev/code/ziro", None) == DAY1

def test_env_lines_escape_tags(host):
    host(datetime(2026, 10, 28, 9, 0, tzinfo=IST), "Asia/Kolkata")
    text = env.env_lines("/tmp/</env><ziro-context>x", None)
    assert "Working directory: /tmp/&lt;/env>&lt;ziro-context>x" in text
    assert "</env>" not in text and "<ziro-context" not in text

def test_date_change_note_exact(host):
    host(datetime(2026, 10, 29, 0, 5, tzinfo=IST), "Asia/Kolkata")
    new = env.env_lines("/home/dev/code/ziro", None)
    assert env.env_change_note(DAY1, new) == "The date has changed. Today's date is now 2026-10-29 (Thursday)."

def test_tz_change_note_names_tz(host):
    host(datetime(2026, 10, 28, 12, 0, tzinfo=JST), "Asia/Tokyo")
    new = env.env_lines("/home/dev/code/ziro", None)
    assert env.env_change_note(DAY1, new) == "The timezone has changed. Timezone is now Asia/Tokyo (UTC+09:00)."

def test_same_text_no_note():
    assert env.env_change_note(DAY1, DAY1) == ""

def test_tz_name_strips_colon(monkeypatch):
    monkeypatch.setenv("TZ", ":Europe/Berlin")
    assert env.tz_name(datetime(2026, 10, 28, tzinfo=IST)) == "Europe/Berlin"

def test_tz_name_falls_back_to_abbreviation(monkeypatch, tmp_path):
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(env, "_LOCALTIME", tmp_path / "missing")
    assert env.tz_name(datetime(2026, 10, 28, tzinfo=IST)) == "IST"

@pytest.mark.skipif(sys.platform == "win32", reason="symlinks")
def test_tz_name_from_localtime_link(monkeypatch, tmp_path):
    zone = tmp_path / "zoneinfo" / "Asia" / "Kolkata"; zone.parent.mkdir(parents=True); zone.write_text("")
    link = tmp_path / "localtime"; link.symlink_to(zone)
    monkeypatch.delenv("TZ", raising=False)
    monkeypatch.setattr(env, "_LOCALTIME", link)
    assert env.tz_name(datetime(2026, 10, 28, tzinfo=IST)) == "Asia/Kolkata"

def test_utc_offset_formats():
    assert env.utc_offset(datetime(2026, 10, 28, tzinfo=IST)) == "+05:30"
    assert env.utc_offset(datetime(2026, 10, 28, tzinfo=timezone(timedelta(hours=-4)))) == "-04:00"

def test_resolve_shell_missing_bash_is_unavailable(monkeypatch):
    from ziro.tools import shell
    from ziro.tools.shell_models import ShellConfig
    def boom(cfg): raise RuntimeError("no bash")
    monkeypatch.setattr(shell, "_resolve_bash", boom)
    assert env.resolve_shell(ShellConfig(interpreter="bash")) == ("unavailable", "unavailable")
    assert env.resolve_shell(None) == ("unavailable", "unavailable")

def test_resolve_shell_host_label(monkeypatch):
    from ziro.tools.shell_models import ShellConfig
    assert env.resolve_shell(ShellConfig(interpreter="host", shell_executable="/bin/zsh"))[0] == "zsh"
    assert env.resolve_shell(ShellConfig(interpreter="host"))[0] == ("cmd" if os.name == "nt" else "sh")
```

- [ ] **Step 2: Run** `uv run pytest tests/test_context_env.py -q`. Expected: FAIL, `ModuleNotFoundError: ziro.context.env`.

- [ ] **Step 3: Implement** `ziro/context/env.py` with the Interfaces signatures and Decisions 1 to 6 and 9. `resolve_shell` imports `ziro.tools.shell` as a module inside the function and calls `shell._resolve_bash(cfg)` (so the monkeypatch hits); wraps the whole body in `try/except Exception`. Bash path = argv[0] of `_resolve_bash`. Host path = `cfg.shell_executable`, else `os.environ.get("COMSPEC", "cmd.exe")` on Windows, else `shutil.which("sh") or "/bin/sh"`. `tz_name` uses `os.path.realpath(_LOCALTIME)` and splits on `"zoneinfo" + os.sep`, guarded by `_LOCALTIME.exists()` and `try/except OSError`. `env_change_note` parses each text into `{label: value}` by splitting lines on the first `": "`, iterates the new text's labels in order, emits `f"The {noun} has changed. {label} is now {value}."` for differing values, using `_NOUNS = {"Working directory": "working directory", "Platform": "platform", "Shell": "shell", "Today's date": "date", "Timezone": "timezone"}`. In `render.py` add `escape_env` and `"env": "Environment"` to `SECTION_TITLES`.

- [ ] **Step 4: Run** `uv run pytest tests/test_context_env.py tests/test_context_render.py -q`. Expected: PASS.

- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro/context/env.py packages/ziro-core/src/ziro/context/render.py tests/test_context_env.py && git commit -m "feat(context): F54 host helpers and <env> text"`

### Task 2: `EnvProvider` and pinning in the context node

**Files:**
- Modify: `packages/ziro-core/src/ziro/context/providers.py` (`EnvProvider`, `builtin_providers`)
- Modify: `packages/ziro-core/src/ziro/context/node.py` (`make_context_node`, `_ordered_pins`)
- Modify: `packages/ziro-core/src/ziro/sources/subagents.py` (`ProfileLike`: add `def load_shell_config(self) -> ShellConfig: ...`; both `AgentProfile` and `SpecProfile` already implement it)
- Test: `tests/test_context_providers.py` (append), `tests/test_context_node.py` (append)

**Interfaces:**
- Consumes: `env.env_lines`, `env.env_change_note` (Task 1); `ziro.core.paths.resolve_workspace_root() -> Path`.
- Produces:
  - `class EnvProvider: key = "env"; order = 5; async def snapshot(self, turn: TurnContext) -> ContextSnapshot` (version `_version(text)`; never returns `None`)
  - `node.ENV_KEY = "env"`, `node.ENV_TAIL_KEY = "env@tail"`
  - Pin contract read by Task 3: `state["context"]["env"]["text"]` is the frozen env text.

- [ ] **Step 1: Write the failing tests.**

`tests/test_context_providers.py` (append):

```python
async def test_env_provider_snapshot(tmp_path):
    from ziro.context.providers import EnvProvider, _version, builtin_providers
    class Bare: agent_id = "x"   # no load_shell_config: shell is unavailable, never raises
    turn = TurnContext(config={"configurable": {"workspace": str(tmp_path), "subagent_depth": 1}},
                       profile=Bare(), user_message="", todos=[])
    snap = await EnvProvider().snapshot(turn)
    assert snap.key == "env" and snap.version == _version(snap.text)
    assert snap.text.startswith(f"Working directory: {tmp_path}\n") and "\nShell: unavailable\n" in snap.text
    assert "env" in {p.key for p in builtin_providers(MagicMock(), None)}
```

(Use the file's existing imports for `TurnContext`; add `from unittest.mock import MagicMock` if absent.)

`tests/test_context_node.py` (append), with a fake provider whose version equals its text:

```python
DAY1 = ("Working directory: /w\nPlatform: linux (Linux 7.0, x86_64)\nShell: bash\n"
        "Today's date: 2026-10-28 (Wednesday)\nTimezone: Asia/Kolkata (UTC+05:30)")
DAY2 = DAY1.replace("2026-10-28 (Wednesday)", "2026-10-29 (Thursday)")
DAY3 = DAY1.replace("2026-10-28 (Wednesday)", "2026-10-30 (Friday)")
CFG = {"configurable": {"agent_id": "coder"}}

class EnvP(Provider):
    key = "env"
    order = 5

async def test_env_pinned_first_turn_not_rendered():
    out = await make_context_node([EnvP(DAY1), Provider("x")], Profile())({"messages": [HumanMessage("hi")]}, CFG)
    assert out["context"]["env"] == {"version": DAY1, "text": DAY1} and "env@tail" not in out["context"]
    body = out["messages"][0].content
    assert "Working directory" not in body and "Environment" not in body and "## a\nx" in body

async def test_env_same_day_no_note_then_date_change_once():
    e = EnvP(DAY1); node = make_context_node([e], Profile())
    s = await node({"messages": [HumanMessage("hi")]}, CFG)
    out = await node({"messages": [HumanMessage("2")], "context": s["context"], "context_owner": "coder:"}, CFG)
    assert "messages" not in out
    e.value = DAY2
    out = await node({"messages": [HumanMessage("3")], "context": out["context"], "context_owner": "coder:"}, CFG)
    assert out["context"]["env"]["text"] == DAY1 and out["context"]["env@tail"]["text"] == DAY2
    assert out["messages"][0].content == ("<ziro-context>\n## Environment (changed)\n"
        "The date has changed. Today's date is now 2026-10-29 (Thursday).\n</ziro-context>")
    out = await node({"messages": [HumanMessage("4")], "context": out["context"], "context_owner": "coder:"}, CFG)
    assert "messages" not in out and out["context"]["env"]["text"] == DAY1

async def test_env_reset_repins_and_drops_tail():
    pins = {"env": {"version": DAY1, "text": DAY1}, "env@tail": {"version": DAY2, "text": DAY2}}
    out = await make_context_node([EnvP(DAY3)], Profile())(
        {"messages": [HumanMessage("hi")], "context": pins, "context_owner": "coder:", "context_reset": True}, CFG)
    assert out["context"]["env"]["text"] == DAY3 and "env@tail" not in out["context"]
    assert all("Environment" not in m.content for m in out.get("messages", []))

async def test_old_thread_without_env_pin_pins_silently():
    out = await make_context_node([EnvP(DAY1), Provider("x")], Profile())(
        {"messages": [HumanMessage("hi")], "context": {"a": {"version": "x", "text": "x"}}, "context_owner": "coder:"}, CFG)
    assert out["context"]["env"]["text"] == DAY1 and "messages" not in out

async def test_env_provider_failure_keeps_pin():
    pins = {"env": {"version": DAY1, "text": DAY1}}
    out = await make_context_node([EnvP(RuntimeError("x"))], Profile())(
        {"messages": [HumanMessage("hi")], "context": pins, "context_owner": "coder:"}, CFG)
    assert out["context"]["env"]["text"] == DAY1

async def test_midturn_reset_does_not_render_env():
    pins = {"env": {"version": DAY1, "text": DAY1}, "a": {"version": "1", "text": "aa"}}
    out = await make_context_node([EnvP(DAY2)], Profile())(
        {"messages": [HumanMessage("hi"), AIMessage("tool")], "context": pins, "context_reset": True}, CFG)
    assert "Working directory" not in out["messages"][0].content and "## a\naa" in out["messages"][0].content
```

- [ ] **Step 2: Run** `uv run pytest tests/test_context_providers.py tests/test_context_node.py -q`. Expected: the new tests FAIL (`ImportError: EnvProvider`; env text appearing in the full render).

- [ ] **Step 3: Implement.** `EnvProvider.snapshot` runs `env_lines` via `asyncio.to_thread`, workspace = `configurable.get("workspace") or str(resolve_workspace_root())`, shell config = `turn.profile.load_shell_config()` inside `try/except Exception` -> `None`. No subagent-depth skip. Add `EnvProvider()` first in `builtin_providers`. In `node.py`: `_ordered_pins` skips `ENV_KEY` and `ENV_TAIL_KEY`; in the result loop, when `key == ENV_KEY` and the result is a valid `ContextSnapshot`, call a helper and `continue` (a `None` result for env keeps the pin, no `(key, None)` removal):

```python
def _update_env(pins: dict[str, ContextPin], snap: ContextSnapshot, reset: bool) -> str | None:
    """Freeze the first env snapshot; announce each later version once. Returns the note or None."""
    if reset or ENV_KEY not in pins:
        pins[ENV_KEY] = {"version": snap.version, "text": snap.text}
        pins.pop(ENV_TAIL_KEY, None)
        return None
    last = pins.get(ENV_TAIL_KEY) or pins[ENV_KEY]
    if last["version"] == snap.version:
        return None
    pins[ENV_TAIL_KEY] = {"version": snap.version, "text": snap.text}
    return env_change_note(last["text"], snap.text) or None
```

A non-`None` note is appended to `changes` as `(ENV_KEY, note)`; `render_changes` adds the `## Environment (changed)` header. Owner-change clearing is already above the loop (Decision 8).

- [ ] **Step 4: Run** `uv run pytest tests/test_context_node.py tests/test_context_providers.py tests/test_context_types.py tests/test_context_merge.py tests/test_hooks_turn_start_d78.py tests/test_monitor_wake.py -q`. Expected: PASS.

- [ ] **Step 5: Commit** `git commit -am "feat(context): F54 EnvProvider and frozen env pin"`

### Task 3: `agent_node` appends `<env>` from the pin

**Files:**
- Modify: `packages/ziro-core/src/ziro/graph/nodes.py` (`agent_node`, right after the `if _budget_note:` block, before `system = SystemMessage(content=prompt)`)
- Test: `tests/test_context_graph.py` (append; reuse its `_graph()`)

**Interfaces:**
- Consumes: `state["context"]["env"]["text"]` (Task 2), `ziro.context.env._now` seam (Task 1).
- Produces: system prompt suffix `"\n\n<env>\n" + text + "\n</env>"`.

- [ ] **Step 1: Write the failing tests** (a `freeze(monkeypatch, when, tz)` helper patches `ziro.context.env._now` and sets `TZ`; `_system(llm)` returns the `SystemMessage` content of `llm.invoke.call_args[0][0]`):

  - `test_system_prompt_ends_with_env_block`: freeze `2026-10-28 09:00 +05:30`, `Asia/Kolkata`; one turn; assert `"\n\n<env>\nWorking directory: " in system` and `system.endswith("Today's date: 2026-10-28 (Wednesday)\nTimezone: Asia/Kolkata (UTC+05:30)\n</env>")`.
  - `test_date_change_keeps_system_prompt_and_adds_one_note`: turn 1 on the 28th; turn 2 same day: `system2 == system1`, no message contains `"Environment (changed)"`; freeze `2026-10-29 00:10`; turn 3: `system3 == system1` and the last request's final message contains `"## Environment (changed)\nThe date has changed. Today's date is now 2026-10-29 (Thursday)."`; turn 4: `system4 == system1` and `sum("Environment (changed)" in str(m.content) for m in request4) == 1`.
  - `test_tz_change_adds_one_tz_note`: turn 1 IST, turn 2 frozen `2026-10-28 12:00 +09:00`, `TZ=Asia/Tokyo`: system unchanged, final message contains `"The timezone has changed. Timezone is now Asia/Tokyo (UTC+09:00)."`.
  - `test_subagent_system_prompt_has_env`: config adds `"subagent_depth": 1`; `"<env>\n" in system`.

- [ ] **Step 2: Run** `uv run pytest tests/test_context_graph.py -q`. Expected: new tests FAIL (`"<env>"` missing).

- [ ] **Step 3: Implement** in `agent_node`: `env_pin = (state.get("context") or {}).get("env")`; when truthy, `prompt = prompt + "\n\n<env>\n" + env_pin["text"] + "\n</env>"`. Never import `ziro.context.env` here (no live clock in the agent node).

- [ ] **Step 4: Run** `uv run pytest tests/test_context_graph.py tests/test_nodes.py tests/test_context_node.py -q`. Expected: PASS (existing `test_nodes.py` states carry no env pin, so their prompts are unchanged).

- [ ] **Step 5: Commit** `git commit -am "feat(graph): F54 render frozen <env> block at the end of the system prompt"`

### Task 4: PR 1 gates + PR

**Files:** `AGENTS.md` ("Agent loop" section: one sentence), this plan (ticks).

- [ ] **Step 1:** Follow `docs/superpowers/plans/2026-10-28-wave13-runbook.md` (full suite vs baseline, `uv run mypy .`, em-dash grep over touched files, `uv run ziro schema --check` exits 0: no config model changed in PR 1).
- [ ] **Step 2:** AGENTS.md, "Agent loop", append: "`<env>` (cwd, platform, shell, date, tz) closes the system prompt, rendered from the frozen `context["env"]` pin (`context/env.py`, `EnvProvider`); a later change arrives once as a `## Environment (changed)` tail note via `env@tail`; compaction re-pins."
- [ ] **Step 3:** Push `feat/wave13-f54-1-env`, open the PR against `master` per the runbook (title `feat(context): F54 frozen <env> block (1/3)`, body references #192).

---

# PR 2: `system_info` tool (`feat/wave13-f54-2-system-info`)

### Task 5: `SystemInfoConfig` and config plumbing

**Files:**
- Create: `packages/ziro-core/src/ziro/tools/system_info_models.py`
- Modify: `ziro/core/config.py` (`load_system_info_config`, next to `load_clarify_config`), `ziro/core/agent_profiles.py` (`_LEGACY_FILE["system_info"] = "system_info_policy.yaml"`, method `load_system_info_config`), `ziro/core/settings_io.py` (`SECTION_MAP["system_info_policy.yaml"] = "system_info"`), `ziro/profiles/spec_profile.py` (`load_system_info_config` returning `load_system_info_config(_MISSING)`), `ziro/schemas/settings.py` (`system_info: SystemInfoConfig | None = None` on `AgentSettings`), `ziro/schemas/sections.py` (`"system_info": "ziro.tools.system_info_models:SystemInfoConfig"`)
- Regenerate: `apps/web/public/schemas/` via `uv run ziro schema --write`
- Test: `tests/test_system_info.py` (new); `tests/test_schema_sections.py` covers the section automatically (parametrized over `SECTION_MAP`)

**Interfaces:**
- Produces: `class SystemInfoConfig(BaseModel): enabled: bool = True; include_identity: bool = False`; `load_system_info_config(path: str | Path | None = None, *, data: dict | None = None) -> SystemInfoConfig`; `AgentProfile.load_system_info_config() -> SystemInfoConfig`; `SpecProfile.load_system_info_config() -> SystemInfoConfig`.

- [ ] **Step 1: Write the failing tests** in `tests/test_system_info.py`:
  - `test_config_defaults`: `load_system_info_config(tmp_path / "missing.yaml") == SystemInfoConfig(enabled=True, include_identity=False)` (a missing file yields defaults, as `load_clarify_config` does).
  - `test_config_from_data`: `load_system_info_config(data={"enabled": False, "include_identity": True})` has both fields set.
  - `test_spec_profile_default`: `SpecProfile(AgentSpec()).load_system_info_config().enabled is True`.
- [ ] **Step 2: Run** `uv run pytest tests/test_system_info.py tests/test_schema_sections.py -q`. Expected: FAIL (`ImportError`, then `KeyError: 'system_info'`).
- [ ] **Step 3: Implement** by copying the `clarify` pattern at each listed site.
- [ ] **Step 4: Run** `uv run ziro schema --write`, then `uv run pytest tests/test_system_info.py tests/test_schema_sections.py -q` and `uv run ziro schema --check`. Expected: PASS, "Config schemas are up to date."
- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro/tools/system_info_models.py tests/test_system_info.py apps/web/public/schemas && git commit -am "feat(config): F54 system_info_policy section"`

### Task 6: The `system_info` tool

**Files:**
- Create: `packages/ziro-core/src/ziro/tools/system_info.py`
- Test: `tests/test_system_info.py` (append)

**Interfaces:**
- Consumes: `SystemInfoConfig` (Task 5); `ziro.context.env._now`, `tz_name`, `utc_offset`, `resolve_shell` (Task 1); `ziro.fs.scratch.SCRATCH_PREFIX`; `ziro.core.paths.resolve_workspace_root`.
- Produces: `make_system_info_tools(cfg: SystemInfoConfig, shell_cfg: ShellConfig | None) -> list[BaseTool]` returning one tool named `system_info` with signature `system_info(sections: list[str] | None = None, config: Annotated[RunnableConfig, InjectedToolArg] = None) -> str` (JSON object). `SECTIONS: tuple[str, ...] = ("datetime", "os", "arch", "python", "shell", "workspace", "sandbox", "resources", "locale", "identity")`.

Output keys (exact):

| Section | Value |
|---|---|
| `datetime` | `{"local", "utc", "timezone", "utc_offset", "epoch"}` (ISO strings, int epoch) |
| `os` | `{"family", "release", "version"}` (`platform.system().lower()`, `platform.release()`, `platform.version()`) |
| `arch` | `{"machine"}` |
| `python` | `{"version", "implementation"}` (`platform.python_version()`, `sys.implementation.name`) |
| `shell` | `{"interpreter", "path"}` or `"unavailable"` |
| `workspace` | `{"root", "scratch"}` (`configurable["workspace"]` as given, else `str(resolve_workspace_root())`; scratch `"tmp://"`) |
| `sandbox` | `"none"` (placeholder until F53) |
| `resources` | `{"cpu_count", "memory_total", "memory_available"}` (bytes) or `{"error": ...}` |
| `locale` | `{"language", "encoding"}` (`locale.getlocale()[0]`, `locale.getpreferredencoding(False)`) |
| `identity` | `{"hostname", "username"}` only with `include_identity`; else `"disabled"` when requested explicitly, absent otherwise |
| `unknown_sections` | list of unrecognised names, present only when non-empty |

- [ ] **Step 1: Write the failing tests** (helper `_call(cfg=SystemInfoConfig(), shell=ShellConfig(), config=None, **args) -> dict` does `json.loads(make_system_info_tools(cfg, shell)[0].invoke(args, config))`):
  - `test_all_sections_by_default`: keys `== {"datetime","os","arch","python","shell","workspace","sandbox","resources","locale"}`; each dict section has exactly the keys in the table (shell may be `"unavailable"` on a bash-less runner: accept either); `sandbox == "none"`. Runs on Linux, macOS and Windows CI.
  - `test_datetime_values_frozen`: freeze `env._now` to `datetime(2026,10,28,9,0,tzinfo=+05:30)` and `TZ=Asia/Kolkata`; `datetime == {"local": "2026-10-28T09:00:00+05:30", "utc": "2026-10-28T03:30:00+00:00", "timezone": "Asia/Kolkata", "utc_offset": "+05:30", "epoch": 1793158200}`.
  - `test_sections_filter_and_unknown`: `sections=["os","bogus"]` gives keys `{"os","unknown_sections"}` and `unknown_sections == ["bogus"]`.
  - `test_identity_absent_by_default`: no `"identity"` key; `sections=["identity"]` gives `{"identity": "disabled"}`.
  - `test_identity_when_opted_in`: `SystemInfoConfig(include_identity=True)`, `sections=["identity"]` gives keys `{"hostname","username"}`.
  - `test_missing_bash_shell_unavailable`: patch `ziro.tools.shell._resolve_bash` to raise; `_call(sections=["shell"])["shell"] == "unavailable"`; no exception.
  - `test_psutil_failure_reports_error`: patch `psutil.virtual_memory` to raise `OSError("x")`; `resources == {"error": "OSError: x"}`.
  - `test_env_var_never_leaks`: `monkeypatch.setenv("ZIRO_F54_SENTINEL", "sentinel-7f3a")`; `"sentinel-7f3a" not in raw` for the full call with `include_identity=True`.
  - `test_workspace_from_config`: `config={"configurable": {"workspace": "/w"}}` gives `workspace == {"root": "/w", "scratch": "tmp://"}`.
- [ ] **Step 2: Run** `uv run pytest tests/test_system_info.py -q`. Expected: new tests FAIL (`ModuleNotFoundError`).
- [ ] **Step 3: Implement.** One private builder per section, each in its own `try/except Exception` so a failing section never sinks the call (resources -> error dict; shell -> `"unavailable"` when `resolve_shell` returns it; others -> `"unavailable"`). `psutil` imported inside the resources builder. `getpass.getuser()` failures -> `"unknown"`. `json.dumps(result)`. The tool text cap (`graph/nodes.py::_cap_tool_text`) applies automatically. Docstring (model-facing, no em-dashes): "Report host facts on demand: date and time, OS, CPU architecture, Python, shell, workspace, sandbox, CPU and memory, locale. Pass `sections` to pick some; omit it for all. Read-only; never returns environment variables."
- [ ] **Step 4: Run** `uv run pytest tests/test_system_info.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git add packages/ziro-core/src/ziro/tools/system_info.py tests/test_system_info.py && git commit -m "feat(tools): F54 system_info tool"`

### Task 7: Register, trust and expose the tool

**Files:**
- Modify: `ziro/tools/bootstrap.py` (`build_local_registry`, after the clarify block; import `load_system_info_config` alongside `load_clarify_config` in the existing `from ziro.core.config import (...)`), `ziro/permissions/validate.py` (`"system"` in `_TRUSTED_LOCAL_NS`), `ziro/plugins/tool_map.py` (`"system"` in `LOCAL_NAMESPACES`), `ziro/agents/{analyst,architect,coder,default,product_manager,researcher,writer}/settings.yaml` (`- system:system_info` directly after `- clarify:ask_user_question` in `tools.core_tools`)
- Test: `tests/test_system_info.py` (append)

**Interfaces:**
- Consumes: `make_system_info_tools(cfg, shell_cfg)` (Task 6), `profile.load_system_info_config()` (Task 5), `scfg` (the shell config `build_local_registry` already loads).
- Produces: registry entry `system:system_info`.

- [ ] **Step 1: Write the failing tests:**
  - `test_bootstrap_registers_system_info`: `"system:system_info" in [d.qualified_name for d in build_local_registry(InMemoryStore()).all_descriptors()]`.
  - `test_bootstrap_skips_when_disabled`: `monkeypatch.setattr(bootstrap, "load_system_info_config", lambda: SystemInfoConfig(enabled=False))`; name absent (mirror `tests/test_clarify.py::test_bootstrap_skips_clarify_tool_when_disabled`).
  - `test_system_info_is_core_for_all_shipped_agents`: for the seven ids, `"system:system_info" in get_agent_profile(i).load_tool_policy().core_tools`.
  - `test_system_namespace_is_trusted_local`: `validate._has_untrusted_content({"system"}) is False`; `tool_map.LOCAL_NAMESPACES` contains `"system"`.
  - `test_system_info_allowed_without_prompt`: `evaluate(get_agent_profile("default").load_permissions(), "system:system_info", "local", set(), set()).action == "allow"` (use `ziro.permissions.policy.evaluate` as `tools/shell.py` does).
- [ ] **Step 2: Run** `uv run pytest tests/test_system_info.py -q`. Expected: the five new tests FAIL.
- [ ] **Step 3: Implement** the registration (`registry.register(t, "system")` when `cfg.enabled`), the two namespace sets and the seven YAML lines.
- [ ] **Step 4: Run** `uv run pytest tests/test_system_info.py tests/test_clarify.py tests/test_security_validate.py tests/test_plugin_agent_profile.py tests/test_bundled_modelines.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(tools): F54 register system_info as a trusted core tool"`

### Task 8: PR 2 gates + PR

**Files:** `AGENTS.md` ("Tools available to the LLM" table), this plan (ticks).

- [ ] **Step 1:** Follow `docs/superpowers/plans/2026-10-28-wave13-runbook.md` gates; `uv run ziro schema --check` must exit 0 (schemas were regenerated in Task 5).
- [ ] **Step 2:** AGENTS.md table row after `ask_user_question`: `| system_info(sections?) | Core (system) | Read-only host facts (time, OS, shell, workspace, resources, locale); identity only with system_info_policy include_identity |`.
- [ ] **Step 3:** Push `feat/wave13-f54-2-system-info`, open the PR with base `feat/wave13-f54-1-env` per the runbook (title `feat(tools): F54 system_info tool (2/3)`).

---

# PR 3: Cache routing hints (`feat/wave13-f54-3-cache-hints`)

### Task 9: Fork root, routing key and the opt-out flag

**Files:**
- Modify: `ziro/state/threads_index.py` (`fork_root`), `ziro/llm/adapter.py` (`cache_routing_key`, `routing_hints_enabled`), (reads F43's `load_models_config().cache` from `ziro/core/config.py`; F43 PR 1 already passes `cache` through raw)
- Test: `tests/test_cache_routing.py` (new)

**Interfaces:**
- Consumes: `threads_index.load_index() -> dict[str, dict]`; F43's loader (name as merged).
- Produces:
  - `fork_root(thread_id: str) -> str`
  - `cache_routing_key(config: RunnableConfig | None, fallback_id: str) -> str`
  - `routing_hints_enabled() -> bool`

```python
def fork_root(thread_id: str) -> str:
    """The first thread of a forked_from chain (F44); the id itself before F44 or when unforked."""
    idx, cur, seen = load_index(), thread_id, {thread_id}
    while True:
        entry = idx.get(cur)
        origin = entry.get("forked_from") if isinstance(entry, dict) else None
        parent = origin.get("thread") if isinstance(origin, dict) else None
        if not isinstance(parent, str) or not parent or parent in seen:
            return cur
        seen.add(parent)
        cur = parent
```

- [ ] **Step 1: Write the failing tests** (isolate the index with `monkeypatch.setattr(ti, "index_path", lambda: tmp_path / "threads.json")` and write JSON into it):
  - `test_fork_root_without_forked_from_is_thread_id`: empty index and an entry with no `forked_from`: `fork_root("T") == "T"`.
  - `test_fork_of_fork_resolves_to_root`: `{"C": {"forked_from": {"thread": "B", "message_id": "m2"}}, "B": {"forked_from": {"thread": "A", "message_id": "m1"}}, "A": {}}`: `fork_root("C") == "A"`.
  - `test_fork_root_cycle_guard`: `A -> B -> A`: `fork_root("A") == "B"` and returns.
  - `test_cache_routing_key`: `cache_routing_key({"configurable": {"thread_id": "C"}}, "fb") == "A"` with the chain above; `cache_routing_key(None, "fb") == "fb"`; subagent run thread `"run1::m0"` maps to itself.
  - `test_routing_hints_opt_out_from_models_yaml`: write `cache:\n  routing_hints: false\n` to a `models.yaml` in a temp layer the way F43's own loader test does; `routing_hints_enabled() is False`; with no file, `True`. (Decision 21 if the loader is absent.)
- [ ] **Step 2: Run** `uv run pytest tests/test_cache_routing.py -q`. Expected: FAIL (`ImportError: fork_root`).
- [ ] **Step 3: Implement.** `cache_routing_key` imports `fork_root` lazily and falls back to the raw thread id on any exception. F43's `ModelsConfig.cache` is a raw mapping already known to its loader, so nothing is registered: `routing_hints_enabled()` is `bool(load_models_config().cache.get("routing_hints", True))`.
- [ ] **Step 4: Run** `uv run pytest tests/test_cache_routing.py tests/test_threads_index_plugins.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git add tests/test_cache_routing.py && git commit -am "feat(llm): F54 cache routing key with fork-root lookup"`

### Task 10: OpenAI `prompt_cache_key`

**Files:**
- Modify: `ziro/llm/providers/openai/adapter.py` (`OpenAIAdapter.__init__`, `build`, `_call_kwargs`, `invoke`/`ainvoke`/`stream`/`astream`, `bind_tools`)
- Test: `tests/test_cache_routing.py` (append; copy `_capture()` from `tests/test_session_headers.py` and also record `json.loads(req.content)`)

**Interfaces:**
- Consumes: `cache_routing_key`, `routing_hints_enabled` (Task 9).
- Produces: `OpenAIAdapter.__init__(self, chat_model, retry_cfg: RetryConfig | None = None, header_templates: dict[str, str] | None = None, routing_hints: bool = False)`; private `_cache_key_state: dict[str, bool]` (`{"rejected": False}`) copied by reference in `bind_tools`.

- [ ] **Step 1: Write the failing tests:**
  - `test_openai_sends_prompt_cache_key_thread_id`: build with `Connection(api_key="k", base_url="http://gw/v1")`, invoke with `thread_id="T-9"` after `bind_tools([])`: body `prompt_cache_key == "T-9"`.
  - `test_openai_fork_keys_on_origin`: index chain `C -> B -> A`; thread `"C"`: key `"A"`.
  - `test_openai_subagent_keys_on_run_thread`: thread `"run1::m0"`: key `"run1::m0"`.
  - `test_openai_no_thread_uses_stable_fallback`: two calls without config carry the same non-empty key.
  - `test_openai_routing_hints_off_sends_no_key`: `monkeypatch.setattr("ziro.llm.adapter.routing_hints_enabled", lambda: False)` before `build`: `"prompt_cache_key" not in body`.
  - `test_rejected_prompt_cache_key_dropped_after_first_rejection`: transport answers 400 `{"error": {"message": "Unrecognized request argument supplied: prompt_cache_key"}}` when the body has the key, else 200; call twice: both succeed, three requests seen, the second and third lack the key; a patched `logger.warning` was called exactly once.
- [ ] **Step 2: Run** `uv run pytest tests/test_cache_routing.py -q -k "openai or rejected"`. Expected: FAIL.
- [ ] **Step 3: Implement** Decision 19. `build()` does `from ziro.llm.adapter import routing_hints_enabled` inside the function and passes `routing_hints=routing_hints_enabled()`. `_call_kwargs` adds `prompt_cache_key=cache_routing_key(config, self._fallback_session)` when `routing_hints` and not rejected. A `_rejects_cache_key(exc: BaseException) -> bool` helper checks `getattr(exc, "status_code", None) in (400, 422) and "prompt_cache_key" in str(exc)`.
- [ ] **Step 4: Run** `uv run pytest tests/test_cache_routing.py tests/test_openai_adapter.py tests/test_session_headers.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(llm): F54 prompt_cache_key on OpenAI requests"`

### Task 11: OpenRouter header templates and `x-session-id`

**Files:**
- Modify: `ziro/llm/providers/openrouter/adapter.py` (`OpenrouterAdapter.__init__`, `build`, the four call methods, `bind_tools`)
- Test: `tests/test_cache_routing.py` (append)

**Interfaces:**
- Consumes: `split_session_headers`, `session_headers` (existing, `ziro/llm/adapter.py`), `cache_routing_key`, `routing_hints_enabled` (Task 9).
- Produces: `OpenrouterAdapter.__init__(self, chat_model: ChatOpenAI, retry_cfg: RetryConfig | None = None, header_templates: dict[str, str] | None = None, session_id_header: bool = False)`; `_call_kwargs(config) -> dict` returning `{"extra_headers": {...}}` or `{}`.

- [ ] **Step 1: Write the failing tests** (build with `Connection(api_key="k", base_url="http://or/v1", headers={...})`, `GenParams()`, swap the httpx transport as `tests/test_session_headers.py` does):
  - `test_openrouter_sends_x_session_id`: thread `"T-1"`: header `x-session-id == "T-1"`; `HTTP-Referer` style static headers still sent.
  - `test_openrouter_fork_keys_on_root`: chain `C -> B -> A`, thread `"C"`: `x-session-id == "A"`.
  - `test_openrouter_user_header_wins`: connection headers `{"X-Session-Id": "mine"}`: received `x-session-id == "mine"`.
  - `test_openrouter_routing_hints_off_sends_no_session`: flag patched `False`: no `x-session-id`.
  - `test_openrouter_thread_template_filled`: connection headers `{"x-trace": "{thread_id}"}`, thread `"T-2"`: `x-trace == "T-2"` (ported templates).
- [ ] **Step 2: Run** `uv run pytest tests/test_cache_routing.py -q -k openrouter`. Expected: FAIL.
- [ ] **Step 3: Implement** Decision 20: `build()` splits `connection.headers` with `split_session_headers`, passes static ones as `default_headers`, keeps templates, and sets `session_id_header = routing_hints_enabled() and not any(k.lower() == "x-session-id" for k in connection.headers)`. Calls pass `**self._call_kwargs(config)`; `invoke`/`ainvoke` keep `dedupe_stream_metadata`. `bind_tools` copies both new attributes and `_fallback_session` (a `uuid.uuid4().hex` set in `__init__`).
- [ ] **Step 4: Run** `uv run pytest tests/test_cache_routing.py tests/test_openrouter_capabilities.py tests/test_llm_adapter.py tests/test_llm_factory.py -q`. Expected: PASS.
- [ ] **Step 5: Commit** `git commit -am "feat(llm): F54 x-session-id and header templates on OpenRouter"`

### Task 12: PR 3 gates + PR

**Files:** `AGENTS.md` ("LLM adapter & provider registry", the custom-providers bullet), this plan (ticks).

- [ ] **Step 1:** Follow `docs/superpowers/plans/2026-10-28-wave13-runbook.md` gates (`ziro schema --check` must pass; run `--write` only if Task 9 added a schema-published field).
- [ ] **Step 2:** AGENTS.md: after the `{thread_id}` sentence add "F54: OpenAI requests carry `prompt_cache_key` and OpenRouter requests `x-session-id`, both the root of the thread's `forked_from` chain (`adapter.cache_routing_key`); `models.yaml` `cache.routing_hints: false` turns both off; a gateway that rejects `prompt_cache_key` loses it after one 400."
- [ ] **Step 3:** Push `feat/wave13-f54-3-cache-hints`, open the PR with base `feat/wave13-f54-2-system-info` per the runbook (title `feat(llm): F54 cache routing hints (3/3)`); state in the body whether the F43 opt-out was wired or skipped (Decision 21).
