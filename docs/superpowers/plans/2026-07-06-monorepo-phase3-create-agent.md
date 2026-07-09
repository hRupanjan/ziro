# Monorepo Phase 3: `create_agent` (code-first SDK) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship `ziro.create_agent(...)` — a code-first SDK entry point that accepts pluggable objects (`LLMAdapter`, `GuardrailBackend`s, `BaseTool`s, `BaseStore`, `BaseCheckpointSaver`, policy configs) with current defaults for everything omitted — plus the `AgentSpec` frozen dataclass tree and the YAML→spec loader `ziro.profiles.load()`.

**Architecture:** Spec = `docs/superpowers/specs/2026-07-06-monorepo-sdk-split-design.md` §2 (phase 3 of §4). The engine already consumes agents through the `AgentProfile` duck-type (`agent_id`/`model`/`provider`/`enabled` attributes + 18 `load_*()` methods) — so the core move is a **`SpecProfile` adapter** that satisfies that duck-type from an `AgentSpec` object instead of YAML files. Three small engine seams carry the object injections the duck-type can't: extra `BaseTool` objects into `build_local_registry`, injected `GuardrailBackend` objects into `GuardrailEvaluator`, and injected `profile`/`llm`/`store`/`checkpointer` into `TurnRunner`. The current `Ziro` facade class becomes `Agent` (spec-driven, user bindable at chat time); a deprecated `Ziro` alias survives one release. The one-loop rule, lazy torch imports, and interrupt-renderer plumbing carry over unchanged.

**Tech Stack:** Python 3.11.9+, dataclasses (frozen), pydantic v2 (existing config models), LangGraph (`InMemoryStore`/`MemorySaver` in tests), pytest (conftest runs bare `async def` tests via `asyncio.run`), mypy.

## Global Constraints

- Python `>=3.11.9`; repo runs on Windows — Bash tool (Git Bash) for git steps.
- Full `pytest` suite green at the end of every task. `mypy .` green at the end of Tasks 3, 4, 5, 7.
- `import ziro` stays torch-free AND graph-stack-free (`tests/test_sdk_surface.py` subprocess guards). New rule this plan adds: `ziro.create_agent(...)` **construction** is also torch-free — only the first turn/open pulls the graph stack.
- No behavior change on the YAML path: `Ziro(user=...)`, TUI, `-p`, `chat_once` byte-identical (except a `DeprecationWarning` from `Ziro`).
- `SpecProfile` must NEVER read project YAML/config layers — spec fields or **library defaults** only (a spec-driven agent is deterministic regardless of cwd).
- No flavour interaction: spec-driven agents run outside flavours (`flavour=None` always clears the process-global).
- Strong typing, no declared `Any` where a concrete type is known (user convention; keep `mypy .` green).
- Commit at the end of every task (messages given per task).

## Known limitations (documented, intentional — do NOT fix in this plan)

- Summary/reflection/title LLMs are built from `profile.model` (a model **id**). When `spec.llm` is an adapter **object**, `SpecProfile.model` is `None`, so those side-LLMs fall back to the env default model. Custom-adapter consumers who care should disable compaction/memory-reflection via `compaction=`/`memory=` configs.
- `AgentSpec` does not model attachment/voice/queue/shell/webfetch/fs/clarify/handoff policies — spec-driven agents get library defaults (shell OFF, fs read on + write on, clarify/handoff on). YAML agents keep their per-file configs via `profiles.load()`? No — the loader also leaves those at library defaults (they're not spec fields); the TUI keeps using `AgentProfile` directly, so nothing regresses.
- `use_agent()` on a spec-driven `Agent` switches to a **YAML** agent (that's what `TurnRunner.switch_agent` does). Acceptable; documented in the docstring.

---

### Task 1: `ziro/spec.py` — `AgentSpec` + `ToolConfig` + `Guardrails`, and the `GuardrailBackend` protocol

**Files:**
- Create: `packages/ziro-core/src/ziro/spec.py`
- Modify: `packages/ziro-core/src/ziro/guardrails/models.py` (append `GuardrailBackend` protocol at end)
- Modify: `packages/ziro-core/src/ziro/guardrails/__init__.py` (export it)
- Test: `tests/test_agent_spec.py`

**Interfaces:**
- Consumes: existing config models — `CompactionConfig` (`ziro.compaction.models`), `PermissionPolicy` (`ziro.permissions.models`), `SpawnPolicy` (`ziro.subagents.models`), `HooksConfig` (`ziro.hooks.models`), `MemoryConfig` (`ziro.memory.models`), `PolicyConfig`/`PolicyRule`/`GuardrailDecision` (`ziro.guardrails.models`) — TYPE_CHECKING only, no runtime import.
- Produces: `AgentSpec` (frozen dataclass; fields listed in code below), `ToolConfig(core, deferred, search_k, max_active, denylist)`, `Guardrails(input, output, refusal_message)`, `GuardrailBackend` protocol with `prepare_input(rule, text)` + `batch(inputs) -> list[GuardrailDecision]`. Tasks 2–6 rely on these exact names.

- [x] **Step 1: Write the failing test**

Create `tests/test_agent_spec.py`:

```python
"""Monorepo phase 3 — AgentSpec object tree (ziro/spec.py)."""
from __future__ import annotations

import dataclasses
import subprocess
import sys

import pytest


def test_agent_spec_defaults_and_frozen():
    from ziro.spec import AgentSpec, ToolConfig

    spec = AgentSpec()
    assert spec.name == "custom"
    assert spec.llm is None
    assert spec.system_prompt is None
    assert spec.tools == ToolConfig()
    assert spec.guardrails is None
    assert spec.mcp_servers is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.name = "x"  # type: ignore[misc]


def test_tool_config_defaults_mirror_tool_policy_defaults():
    from ziro.spec import ToolConfig

    t = ToolConfig()
    assert t.core == ()
    assert t.deferred == ()
    assert (t.search_k, t.max_active, t.denylist) == (5, 20, ())


def test_guardrails_container():
    from ziro.spec import Guardrails

    g = Guardrails(input=("b1",), output=())
    assert g.input == ("b1",)
    assert g.output == ()
    assert "unable to process" in g.refusal_message


def test_guardrail_backend_protocol_is_structural():
    from ziro.guardrails import GuardrailBackend
    from ziro.guardrails.models import GuardrailDecision

    class Custom:
        def prepare_input(self, rule, text):
            return text

        def batch(self, inputs):
            return [GuardrailDecision(allowed=True, reason="", category="") for _ in inputs]

    assert isinstance(Custom(), GuardrailBackend)


def test_import_ziro_spec_is_torch_free():
    code = (
        "import sys, ziro.spec; "
        "assert 'torch' not in sys.modules, 'ziro.spec pulled torch'; "
        "assert 'ziro.runtime.runner' not in sys.modules, 'ziro.spec pulled the graph stack'; "
        "print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_agent_spec.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'ziro.spec'` and `ImportError: cannot import name 'GuardrailBackend'`.

- [x] **Step 3: Write the implementation**

Create `packages/ziro-core/src/ziro/spec.py`:

```python
"""``AgentSpec`` — the frozen object tree that IS an agent (monorepo phase 3).

Code-first single source of truth: ``create_agent(**kwargs)`` builds one,
``ziro.profiles.load(<agent-id-or-path>)`` parses YAML into one, and
``SpecProfile`` (``ziro.profiles.spec_profile``) adapts one to the
``AgentProfile`` duck-type the engine already consumes. Everything optional
falls back to today's defaults (env model, sqlite store/checkpointer, library
policy defaults).

Import cost: this module is dataclasses + typing only — no torch, no graph
stack, no pydantic at import time (config-model types are TYPE_CHECKING-only).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Mapping, Union

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.store.base import BaseStore

    from ziro.compaction.models import CompactionConfig
    from ziro.guardrails.models import GuardrailBackend, PolicyConfig
    from ziro.hooks.models import HooksConfig
    from ziro.llm.adapter import LLMAdapter
    from ziro.memory.models import MemoryConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.subagents.models import SpawnPolicy

__all__ = ["AgentSpec", "ToolConfig", "Guardrails"]


@dataclass(frozen=True)
class ToolConfig:
    """Tool surface tiers. ``core`` entries are qualified names (``"rag:search_rag"``,
    ``"tasks"``, ``"fs:*"``) and/or ``BaseTool`` objects (registered under the
    ``custom`` namespace and bound every turn). ``deferred`` objects are registered
    but only activate via the ``load_tools`` discovery surface. Numeric defaults
    mirror ``load_tool_policy()``'s missing-file defaults."""

    core: tuple[Union[str, "BaseTool"], ...] = ()
    deferred: tuple["BaseTool", ...] = ()
    search_k: int = 5
    max_active: int = 20
    denylist: tuple[str, ...] = ()


@dataclass(frozen=True)
class Guardrails:
    """Injected guardrail backends. Each backend satisfies the
    ``ziro.guardrails.GuardrailBackend`` protocol; every entry becomes one
    ``block``-severity rule on its side."""

    input: tuple["GuardrailBackend", ...] = ()
    output: tuple["GuardrailBackend", ...] = ()
    refusal_message: str = "I'm unable to process that request."


@dataclass(frozen=True)
class AgentSpec:
    """The single source of truth for what an agent is.

    ``llm`` is an ``LLMAdapter`` object (used as-is), a model-id string (built via
    the normal env/provider path), or ``None`` (env default model). ``memory`` is a
    ``BaseStore`` object (injected as THE long-term store) or a ``MemoryConfig``
    (reflection policy; store stays the sqlite/postgres default) or ``None``.
    ``guardrails`` (injected backend objects) takes precedence over
    ``guardrail_policy`` (a YAML-shaped ``PolicyConfig``, produced by
    ``ziro.profiles.load``)."""

    name: str = "custom"
    description: str = ""
    llm: Union["LLMAdapter", str, None] = None
    system_prompt: str | None = None
    soul_prompt: str | None = None
    intro: str | None = None
    fallback_messages: tuple[str, ...] = ()
    tools: ToolConfig = field(default_factory=ToolConfig)
    guardrails: Guardrails | None = None
    guardrail_policy: "PolicyConfig | None" = None
    memory: Union["BaseStore", "MemoryConfig", None] = None
    checkpointer: "BaseCheckpointSaver | None" = None
    compaction: "CompactionConfig | None" = None
    permissions: "PermissionPolicy | None" = None
    subagents: "SpawnPolicy | None" = None
    mcp_servers: Mapping[str, dict] | None = None
    hooks: "HooksConfig | None" = None
    reasoning_effort: str | None = None
```

Append to `packages/ziro-core/src/ziro/guardrails/models.py` (end of file):

```python
@runtime_checkable
class GuardrailBackend(Protocol):
    """Structural contract for a guardrail backend — what ``GuardrailEvaluator``
    actually calls. Built-in backends (``make_backend``) satisfy it; SDK consumers
    implement it directly and inject instances via ``ziro.spec.Guardrails``."""

    def prepare_input(self, rule: "PolicyRule", text: str) -> object: ...

    def batch(self, inputs: list) -> "list[GuardrailDecision]": ...
```

and add to that file's imports: `from typing import Protocol, runtime_checkable` (merge with the existing `typing` import line).

In `packages/ziro-core/src/ziro/guardrails/__init__.py`, add `GuardrailBackend` to the `from ziro.guardrails.models import (...)` block and to `__all__`.

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_agent_spec.py -v`
Expected: PASS (5 tests).

- [x] **Step 5: Full suite + commit**

Run: `uv run pytest -q` — expected: green (no existing test touches these names).

```bash
git add packages/ziro-core/src/ziro/spec.py packages/ziro-core/src/ziro/guardrails/models.py packages/ziro-core/src/ziro/guardrails/__init__.py tests/test_agent_spec.py
git commit -m "feat(sdk): AgentSpec/ToolConfig/Guardrails frozen spec tree + GuardrailBackend protocol"
```

---

### Task 2: `SpecProfile` — the `AgentSpec`-backed profile duck-type

**Files:**
- Create: `packages/ziro-core/src/ziro/profiles/__init__.py` (package marker only in this task; the loader lands in Task 6)
- Create: `packages/ziro-core/src/ziro/profiles/spec_profile.py`
- Test: `tests/test_spec_profile.py`

**Interfaces:**
- Consumes: `AgentSpec`/`ToolConfig`/`Guardrails` (Task 1); library default loaders in `ziro.core.config` (`load_tool_policy`, `load_compaction_config`, `load_permissions_policy`, `load_hooks_config`, `load_subagent_policy`, `load_memory_config`, `load_attachment_config`, `load_retry_config`, `load_webfetch_config`, `load_clarify_config`, `load_fs_config`, `load_shell_config`, `load_voice_config`, `load_queue_config`, `load_handoff_config`) and `ziro.guardrails.policy_loader.load_policies` — each called with a guaranteed-missing sentinel path so they return pure library defaults.
- Produces: `SpecProfile(spec)` with attributes `agent_id: str` (slug of `spec.name`), `name`, `description`, `enabled=True`, `model: str | None` (`spec.llm` when it's a str), `provider=None`, `reasoning_effort`, `skills: list[str]` (empty), `config_dir=None`, `agent_md_path=None`; all 18 `load_*()` methods; PLUS the two injection hooks the engine seams (Task 3) consume: `extra_tool_entries() -> list[tuple[BaseTool, str]]` and `guardrail_backend_objects() -> dict[str, GuardrailBackend]`.

- [x] **Step 1: Write the failing test**

Create `tests/test_spec_profile.py`:

```python
"""Monorepo phase 3 — SpecProfile: AgentSpec → AgentProfile duck-type."""
from __future__ import annotations

from langchain_core.tools import tool

from ziro.spec import AgentSpec, Guardrails, ToolConfig


@tool
def echo(text: str) -> str:
    """Echo the input back."""
    return text


class _AllowAll:
    def prepare_input(self, rule, text):
        return text

    def batch(self, inputs):
        from ziro.guardrails.models import GuardrailDecision

        return [GuardrailDecision(allowed=True, reason="", category="") for _ in inputs]


def _sp(spec):
    from ziro.profiles.spec_profile import SpecProfile

    return SpecProfile(spec)


def test_identity_attributes():
    p = _sp(AgentSpec(name="My Bot!", description="d", llm="openai/gpt-5", reasoning_effort="low"))
    assert p.agent_id == "my-bot"
    assert p.name == "My Bot!"
    assert p.description == "d"
    assert p.enabled is True
    assert p.model == "openai/gpt-5"
    assert p.provider is None
    assert p.reasoning_effort == "low"
    assert p.skills == []
    assert p.config_dir is None
    assert p.agent_md_path is None


def test_adapter_object_llm_means_no_model_id():
    p = _sp(AgentSpec(llm=object()))
    assert p.model is None


def test_agent_config_from_spec_fields():
    p = _sp(AgentSpec(system_prompt="SP", soul_prompt="SOUL", intro="INTRO",
                      fallback_messages=("fb1",)))
    assert p.load_agent_config() == {
        "system_prompt": "SP", "soul_prompt": "SOUL", "intro": "INTRO",
        "fallback_messages": ["fb1"],
    }
    assert _sp(AgentSpec()).load_agent_config() == {}


def test_tool_policy_qualifies_tool_objects_into_core():
    p = _sp(AgentSpec(tools=ToolConfig(core=("rag:search_rag", echo), deferred=(echo,))))
    pol = p.load_tool_policy()
    assert pol["core_tools"] == ["rag:search_rag", "custom:echo"]
    assert (pol["search_k"], pol["max_active"], pol["denylist"]) == (5, 20, [])
    entries = p.extra_tool_entries()
    assert entries == [(echo, "custom"), (echo, "custom")]


def test_defaults_never_read_project_yaml(tmp_path, monkeypatch):
    # Even sitting in a dir with a root tool_policy.yaml, SpecProfile ignores it.
    (tmp_path / "tool_policy.yaml").write_text("core_tools: [shell:run_shell]\nsearch_k: 99\n")
    monkeypatch.chdir(tmp_path)
    pol = _sp(AgentSpec()).load_tool_policy()
    assert pol["core_tools"] == []
    assert pol["search_k"] == 5


def test_config_object_passthrough():
    from ziro.compaction.models import CompactionConfig
    from ziro.hooks.models import HooksConfig
    from ziro.memory.models import MemoryConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.subagents.models import SpawnPolicy

    comp = CompactionConfig(enabled=False)
    perm = PermissionPolicy(default_action="deny")
    spawn = SpawnPolicy(enabled=False)
    hooks = HooksConfig(enabled=False)
    mem = MemoryConfig(enabled=False)
    p = _sp(AgentSpec(compaction=comp, permissions=perm, subagents=spawn,
                      hooks=hooks, memory=mem, mcp_servers={"srv": {"transport": "sse"}}))
    assert p.load_compaction_config() is comp
    assert p.load_permissions() is perm
    assert p.load_subagent_policy() is spawn
    assert p.load_hooks_config() is hooks
    assert p.load_memory_config() is mem
    assert p.load_mcp_config() == {"servers": {"srv": {"transport": "sse"}}}


def test_library_defaults_when_omitted():
    p = _sp(AgentSpec())
    assert p.load_compaction_config().enabled is True
    assert p.load_permissions().default_action == "allow"
    assert p.load_shell_config().enabled is False        # shell stays default-OFF
    assert p.load_mcp_config() == {"servers": {}}
    pol = p.load_policies()
    assert pol.input_rules == [] and pol.output_rules == []


def test_injected_guardrails_synthesize_policy():
    b_in, b_out = _AllowAll(), _AllowAll()
    p = _sp(AgentSpec(guardrails=Guardrails(input=(b_in,), output=(b_out,),
                                            refusal_message="No.")))
    pol = p.load_policies()
    assert pol.enable_input_guard is True and pol.enable_output_guard is True
    assert [r.name for r in pol.input_rules] == ["custom_input_0"]
    assert [r.backend for r in pol.input_rules] == ["custom_input_0"]
    assert [r.name for r in pol.output_rules] == ["custom_output_0"]
    assert pol.input_rules[0].refusal_message == "No."
    assert p.guardrail_backend_objects() == {"custom_input_0": b_in, "custom_output_0": b_out}


def test_injected_guardrails_disable_unused_side():
    p = _sp(AgentSpec(guardrails=Guardrails(input=(_AllowAll(),))))
    pol = p.load_policies()
    assert pol.enable_input_guard is True
    assert pol.enable_output_guard is False
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_spec_profile.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'ziro.profiles'`.

- [x] **Step 3: Write the implementation**

Create `packages/ziro-core/src/ziro/profiles/__init__.py`:

```python
"""YAML profiles ↔ ``AgentSpec`` (monorepo phase 3). ``spec_profile.SpecProfile``
adapts a spec to the engine's profile duck-type; ``load()`` (Task 6) parses a
YAML agent into a spec."""
```

Create `packages/ziro-core/src/ziro/profiles/spec_profile.py`:

```python
"""``SpecProfile`` — adapt an ``AgentSpec`` to the ``AgentProfile`` duck-type.

The engine consumes agents through ``profile.load_*()`` + a handful of
attributes; this class serves those from spec objects instead of YAML files.
Invariant: a ``SpecProfile`` NEVER reads project config layers — every ``load_*``
returns the spec's object or a **library default** (loaders called with a
guaranteed-missing sentinel path), so a spec-driven agent behaves identically
regardless of cwd. Flavour overlays deliberately do not apply here.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING

from ziro.spec import AgentSpec

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool

    from ziro.clarify.models import ClarifyConfig
    from ziro.compaction.models import CompactionConfig
    from ziro.fs.models import FsConfig
    from ziro.guardrails.models import GuardrailBackend, PolicyConfig
    from ziro.handoff.models import HandoffConfig
    from ziro.hooks.models import HooksConfig
    from ziro.memory.models import MemoryConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.queue.models import QueueConfig
    from ziro.subagents.models import SpawnPolicy
    from ziro.tools.shell_models import ShellConfig
    from ziro.voice.models import VoiceConfig
    from ziro.webfetch.models import WebFetchConfig

__all__ = ["SpecProfile", "CUSTOM_NAMESPACE"]

# Injected BaseTool objects register under this namespace; their qualified
# names are ``custom:<tool.name>``.
CUSTOM_NAMESPACE = "custom"

# Never exists on disk → every ziro.core.config loader takes its missing-file
# branch and returns pure library defaults (no project-layer fallback).
_MISSING = Path("__ziro_spec_defaults__.yaml")


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-")
    return slug or "custom"


class SpecProfile:
    """Profile duck-type over an ``AgentSpec`` (see ``AgentProfile`` for the
    contract). Plus two injection hooks the engine seams consume:
    ``extra_tool_entries()`` and ``guardrail_backend_objects()``."""

    provider: str | None = None
    enabled: bool = True
    config_dir: Path | None = None
    agent_md_path: Path | None = None

    def __init__(self, spec: AgentSpec) -> None:
        self.spec = spec
        self.agent_id = _slug(spec.name)
        self.name = spec.name
        self.description = spec.description
        self.model = spec.llm if isinstance(spec.llm, str) else None
        self.reasoning_effort = spec.reasoning_effort
        self.skills: list[str] = []

    # ---- persona / tools -------------------------------------------------

    def load_agent_config(self) -> dict:
        s = self.spec
        cfg: dict = {}
        if s.system_prompt:
            cfg["system_prompt"] = s.system_prompt
        if s.soul_prompt:
            cfg["soul_prompt"] = s.soul_prompt
        if s.intro:
            cfg["intro"] = s.intro
        if s.fallback_messages:
            cfg["fallback_messages"] = list(s.fallback_messages)
        return cfg

    def load_tool_policy(self) -> dict:
        t = self.spec.tools
        core = [
            entry if isinstance(entry, str) else f"{CUSTOM_NAMESPACE}:{entry.name}"
            for entry in t.core
        ]
        return {
            "core_tools": core,
            "search_k": t.search_k,
            "max_active": t.max_active,
            "denylist": list(t.denylist),
        }

    def extra_tool_entries(self) -> "list[tuple[BaseTool, str]]":
        t = self.spec.tools
        objs = [entry for entry in t.core if not isinstance(entry, str)]
        return [(obj, CUSTOM_NAMESPACE) for obj in objs] + [
            (obj, CUSTOM_NAMESPACE) for obj in t.deferred
        ]

    # ---- guardrails --------------------------------------------------------

    def load_policies(self) -> "PolicyConfig":
        s = self.spec
        if s.guardrails is not None:
            return self._synthesized_policy()
        if s.guardrail_policy is not None:
            return s.guardrail_policy
        from ziro.guardrails.policy_loader import load_policies

        return load_policies(_MISSING)

    def _synthesized_policy(self) -> "PolicyConfig":
        from ziro.guardrails.models import PolicyConfig, PolicyRule

        g = self.spec.guardrails
        assert g is not None

        def rules(side: str, count: int) -> list[PolicyRule]:
            return [
                PolicyRule(
                    name=f"{side}_{i}",
                    description=f"injected {side} backend {i}",
                    refusal_message=g.refusal_message,
                    backend=f"{side}_{i}",
                )
                for i in range(count)
            ]

        return PolicyConfig(
            enable_input_guard=bool(g.input),
            enable_output_guard=bool(g.output),
            backends={},
            input_rules=rules("custom_input", len(g.input)),
            output_rules=rules("custom_output", len(g.output)),
        )

    def guardrail_backend_objects(self) -> "dict[str, GuardrailBackend]":
        g = self.spec.guardrails
        if g is None:
            return {}
        out: "dict[str, GuardrailBackend]" = {
            f"custom_input_{i}": b for i, b in enumerate(g.input)
        }
        out.update({f"custom_output_{i}": b for i, b in enumerate(g.output)})
        return out

    # ---- policy objects: spec override or library default ------------------

    def load_mcp_config(self) -> dict:
        return {"servers": dict(self.spec.mcp_servers or {})}

    def load_compaction_config(self) -> "CompactionConfig":
        if self.spec.compaction is not None:
            return self.spec.compaction
        from ziro.core.config import load_compaction_config

        return load_compaction_config(_MISSING)

    def load_permissions(self) -> "PermissionPolicy":
        if self.spec.permissions is not None:
            return self.spec.permissions
        from ziro.core.config import load_permissions_policy

        return load_permissions_policy(_MISSING)

    def load_hooks_config(self) -> "HooksConfig":
        if self.spec.hooks is not None:
            return self.spec.hooks
        from ziro.core.config import load_hooks_config

        return load_hooks_config(_MISSING)

    def load_subagent_policy(self) -> "SpawnPolicy":
        if self.spec.subagents is not None:
            return self.spec.subagents
        from ziro.core.config import load_subagent_policy

        return load_subagent_policy(_MISSING)

    def load_memory_config(self) -> "MemoryConfig":
        from ziro.memory.models import MemoryConfig

        if isinstance(self.spec.memory, MemoryConfig):
            return self.spec.memory
        from ziro.core.config import load_memory_config

        return load_memory_config(_MISSING)

    # ---- pure library defaults (not modeled on AgentSpec) -------------------

    def load_attachment_config(self):
        from ziro.core.config import load_attachment_config

        return load_attachment_config(_MISSING)

    def load_retry_config(self):
        from ziro.core.config import load_retry_config

        return load_retry_config(_MISSING)

    def load_webfetch_config(self) -> "WebFetchConfig":
        from ziro.core.config import load_webfetch_config

        return load_webfetch_config(_MISSING)

    def load_clarify_config(self) -> "ClarifyConfig":
        from ziro.core.config import load_clarify_config

        return load_clarify_config(_MISSING)

    def load_fs_config(self) -> "FsConfig":
        from ziro.core.config import load_fs_config

        return load_fs_config(_MISSING)

    def load_shell_config(self) -> "ShellConfig":
        from ziro.core.config import load_shell_config

        return load_shell_config(_MISSING)

    def load_voice_config(self) -> "VoiceConfig":
        from ziro.core.config import load_voice_config

        return load_voice_config(_MISSING)

    def load_queue_config(self) -> "QueueConfig":
        from ziro.core.config import load_queue_config

        return load_queue_config(_MISSING)

    def load_handoff_config(self) -> "HandoffConfig":
        from ziro.core.config import load_handoff_config

        return load_handoff_config(_MISSING)
```

Note for the implementer: verify each `ziro.core.config` loader name used above exists (`load_permissions_policy` vs `load_permissions` etc.) with `grep -n "^def load_" packages/ziro-core/src/ziro/core/config.py` and adjust the function-local imports to the real names — the ones shown were confirmed for `load_permissions_policy`, `load_compaction_config`, `load_hooks_config`, `load_subagent_policy`, `load_memory_config`, `load_attachment_config`, `load_retry_config`, `load_webfetch_config`, `load_clarify_config`, `load_fs_config`, `load_shell_config`, `load_voice_config`, `load_queue_config`, `load_handoff_config` at planning time.

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_spec_profile.py -v`
Expected: PASS (9 tests).

- [x] **Step 5: Full suite + commit**

Run: `uv run pytest -q` — expected: green.

```bash
git add packages/ziro-core/src/ziro/profiles tests/test_spec_profile.py
git commit -m "feat(sdk): SpecProfile — AgentSpec-backed AgentProfile duck-type"
```

---

### Task 3: Engine seams — extra tool objects + injected guardrail backends

**Files:**
- Modify: `packages/ziro-core/src/ziro/tools/bootstrap.py` (end of `build_local_registry`, currently returns at line ~125)
- Modify: `packages/ziro-core/src/ziro/guardrails/evaluator.py` (`from_policies`, lines 15–19; type annotations)
- Modify: `packages/ziro-core/src/ziro/graph/graph.py` (evaluator construction, lines 310–311)
- Test: `tests/test_spec_injection.py`

**Interfaces:**
- Consumes: `SpecProfile.extra_tool_entries()` / `.guardrail_backend_objects()` (Task 2) — discovered via `getattr` duck-typing so plain `AgentProfile`s (which lack them) are untouched.
- Produces: `GuardrailEvaluator.from_policies(policies, extra_backends: Mapping[str, GuardrailBackend] | None = None)`; `build_local_registry` registers a profile's extra tool objects. Task 4's runner tests and Task 5's facade rely on both.

- [x] **Step 1: Write the failing test**

Create `tests/test_spec_injection.py`:

```python
"""Monorepo phase 3 — object-injection seams: a SpecProfile's BaseTool objects
reach the registry + LLM binding, and injected GuardrailBackend objects actually
gate the real compiled graph (no silent fallback to defaults)."""
from __future__ import annotations

from unittest.mock import MagicMock

from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.guardrails.models import GuardrailDecision
from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec, Guardrails, ToolConfig


@tool
def echo(text: str) -> str:
    """Echo the input back."""
    return text


class _Verdict:
    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed
        self.calls = 0

    def prepare_input(self, rule, text):
        return text

    def batch(self, inputs):
        self.calls += len(inputs)
        return [
            GuardrailDecision(allowed=self.allowed, reason="nope", category="custom")
            for _ in inputs
        ]


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


CFG = {"configurable": {"thread_id": "t1", "user_id": "u1", "agent_id": "custom"}}


def _build(spec, llm, monkeypatch):
    import ziro.graph.graph as graph_mod
    from ziro.tools.bootstrap import build_local_registry

    monkeypatch.setattr(graph_mod, "_schedule_tool_index", lambda registry: None)
    store = InMemoryStore()
    profile = SpecProfile(spec)
    registry = build_local_registry(store, profile=profile)
    graph = graph_mod.build_graph(llm, store, MemorySaver(), registry=registry, profile=profile)
    return graph, registry


async def test_custom_tool_object_registered_and_bound(monkeypatch):
    llm = _fake_llm()
    spec = AgentSpec(name="tooling", tools=ToolConfig(core=(echo,)))
    graph, registry = _build(spec, llm, monkeypatch)

    assert "custom" in registry.namespaces()
    res = await graph.ainvoke({"messages": [HumanMessage(content="hi")]}, CFG)
    assert res["messages"][-1].content == "pong"
    bound = llm.bind_tools.call_args[0][0]
    assert any(getattr(t, "name", "") == "echo" for t in bound)


async def test_injected_input_backend_blocks_before_llm(monkeypatch):
    llm = _fake_llm()
    backend = _Verdict(allowed=False)
    spec = AgentSpec(name="guarded", guardrails=Guardrails(input=(backend,)))
    graph, _ = _build(spec, llm, monkeypatch)

    res = await graph.ainvoke({"messages": [HumanMessage(content="hello")]}, CFG)
    assert res["guardrail_blocked"] is True
    assert backend.calls == 1
    llm.invoke.assert_not_called()


async def test_injected_input_backend_allows_through(monkeypatch):
    llm = _fake_llm()
    backend = _Verdict(allowed=True)
    spec = AgentSpec(name="guarded", guardrails=Guardrails(input=(backend,)))
    graph, _ = _build(spec, llm, monkeypatch)

    res = await graph.ainvoke({"messages": [HumanMessage(content="hello")]}, CFG)
    assert res["guardrail_blocked"] is False
    assert backend.calls == 1
    assert res["messages"][-1].content == "pong"


def test_plain_profiles_unaffected():
    """AgentProfile has no extra_tool_entries/guardrail_backend_objects — the
    seams must no-op for it (getattr duck-typing, not isinstance)."""
    from ziro.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("default")
    assert not hasattr(profile, "extra_tool_entries")
    assert not hasattr(profile, "guardrail_backend_objects")
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_spec_injection.py -v`
Expected: `test_plain_profiles_unaffected` PASSES; the three injection tests FAIL — `custom` namespace absent (`assert "custom" in registry.namespaces()`) and the guardrail test fails with `guardrail_blocked` reason `config_error` / `Unknown backend 'custom_input_0'` (rules reference a backend name that was never built).

- [x] **Step 3: Write the implementation**

`packages/ziro-core/src/ziro/tools/bootstrap.py` — in `build_local_registry`, immediately before the final `return registry`:

```python
    # Monorepo phase 3 (create_agent): a SpecProfile carries consumer-supplied
    # BaseTool objects; register them under their declared namespaces. Plain
    # AgentProfiles don't have the hook — duck-typed, zero cost for YAML agents.
    extra = getattr(profile, "extra_tool_entries", None)
    if callable(extra):
        for tool_obj, namespace in extra():
            registry.register(tool_obj, namespace)
    return registry
```

`packages/ziro-core/src/ziro/guardrails/evaluator.py` — replace the imports and `from_policies` / annotations:

```python
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Mapping, cast

from ziro.guardrails.models import GuardrailDecision, PolicyConfig, PolicyRule

if TYPE_CHECKING:
    from ziro.guardrails.models import GuardrailBackend


class GuardrailEvaluator:
    def __init__(self, policies: PolicyConfig, backends: "dict[str, GuardrailBackend]") -> None:
        self._policies = policies
        self._backends = backends

    @classmethod
    def from_policies(
        cls,
        policies: PolicyConfig,
        extra_backends: "Mapping[str, GuardrailBackend] | None" = None,
    ) -> GuardrailEvaluator:
        """``extra_backends`` (monorepo phase 3) are consumer-supplied backend
        OBJECTS keyed by rule-backend name — merged over the config-built ones so
        an injected object wins a name clash."""
        from ziro.guardrails.backends import make_backend

        built: "dict[str, GuardrailBackend]" = {
            name: cast("GuardrailBackend", make_backend(cfg))
            for name, cfg in policies.backends.items()
        }
        if extra_backends:
            built.update(extra_backends)
        return cls(policies, built)
```

and retype the two helpers' `backend` parameters from `Runnable` to `"GuardrailBackend"` (`_run_one_group(self, text: str, backend: "GuardrailBackend", group: list[PolicyRule])`), dropping the now-unneeded `# type: ignore[attr-defined]` on `prepare_input` and the `from langchain_core.runnables import Runnable` import (the `backend_groups` dict value type becomes `tuple["GuardrailBackend", list[PolicyRule]]`).

`packages/ziro-core/src/ziro/graph/graph.py` — replace the evaluator construction (lines 310–311):

```python
    policies = profile.load_policies()
    # Monorepo phase 3: a SpecProfile can inject GuardrailBackend OBJECTS
    # (ziro.spec.Guardrails); plain AgentProfiles lack the hook.
    _backend_objs = getattr(profile, "guardrail_backend_objects", None)
    evaluator = GuardrailEvaluator.from_policies(
        policies, extra_backends=_backend_objs() if callable(_backend_objs) else None
    )
```

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_spec_injection.py -v`
Expected: PASS (4 tests).

- [x] **Step 5: mypy + full suite + commit**

Run: `uv run mypy .` — expected: green (fix any annotation fallout in evaluator.py).
Run: `uv run pytest -q` — expected: green (guardrail tests elsewhere still pass — `from_policies` gained only an optional kwarg).

```bash
git add packages/ziro-core/src/ziro/tools/bootstrap.py packages/ziro-core/src/ziro/guardrails/evaluator.py packages/ziro-core/src/ziro/graph/graph.py tests/test_spec_injection.py
git commit -m "feat(engine): injection seams — extra BaseTool objects + injected GuardrailBackends"
```

---

### Task 4: `TurnRunner` accepts injected `profile` / `llm` / `store` / `checkpointer`

**Files:**
- Modify: `packages/ziro-core/src/ziro/runtime/runner.py` (`TurnRunner.__init__` lines 149–203, `_build_llm` lines 233–244, `session` lines 360–374)
- Test: `tests/test_runner_injection.py`

**Interfaces:**
- Consumes: `SpecProfile` (Task 2), seams (Task 3).
- Produces: `TurnRunner(user_id, *, agent, thread_id, interactive, model=None, reasoning_effort=None, flavour=None, profile=None, llm=None, store=None, checkpointer=None)`. Rules: `profile` bypasses `select_profile` + the flavour-safety correction (mutually exclusive with `agent`); `llm` short-circuits `_build_llm`; `store`/`checkpointer` are used as-is in `session()` (consumer owns their lifecycle — the runner does not open/close them). Task 5's `Agent._ensure_runner` passes these kwargs **only when a spec is present**, so the YAML path signature stays byte-identical (existing `_FakeRunner` doubles keep working).

- [x] **Step 1: Write the failing test**

Create `tests/test_runner_injection.py`:

```python
"""Monorepo phase 3 — TurnRunner object injection: a spec-driven runner uses the
injected profile/llm/store/checkpointer, end to end through a real session."""
from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore

from ziro.profiles.spec_profile import SpecProfile
from ziro.spec import AgentSpec


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    """run_turn records into the threads index; keep it off the dev checkout."""
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    """Keep the embeddings model + tool index off the test path."""
    import ziro.graph.graph as graph_mod
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(graph_mod, "_schedule_tool_index", lambda registry: None)
    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


async def test_injected_objects_drive_a_real_turn():
    from ziro.graph.interrupts import render_non_interactive
    from ziro.runtime.runner import TurnRunner

    llm = _fake_llm()
    store = InMemoryStore()
    saver = MemorySaver()
    profile = SpecProfile(AgentSpec(name="inject", system_prompt="You are Echo."))
    runner = TurnRunner(
        "alice", agent=None, thread_id=None, interactive=False,
        profile=profile, llm=llm, store=store, checkpointer=saver,
    )
    assert runner.profile is profile

    async with runner.session():
        assert runner._store is store
        assert runner._checkpointer is saver
        human, _ = runner.make_human("hi", None)
        result = await runner.run_turn(human, renderer=render_non_interactive)

    assert result.reply == "pong"
    assert result.agent_id == "inject"
    sys_msg = next(m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage))
    assert "You are Echo." in sys_msg.content


async def test_profile_and_agent_are_mutually_exclusive():
    from ziro.runtime.runner import TurnRunner

    profile = SpecProfile(AgentSpec(name="x"))
    with pytest.raises(ValueError, match="agent=.*profile="):
        TurnRunner("alice", agent="researcher", thread_id=None, interactive=False,
                   profile=profile)


def test_yaml_path_signature_unchanged():
    """The YAML path must not require the new kwargs (back-compat with every
    existing caller and the _FakeRunner test doubles)."""
    import inspect

    from ziro.runtime.runner import TurnRunner

    sig = inspect.signature(TurnRunner.__init__)
    for name in ("profile", "llm", "store", "checkpointer"):
        assert sig.parameters[name].default is None
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_runner_injection.py -v`
Expected: FAIL — `TypeError: TurnRunner.__init__() got an unexpected keyword argument 'profile'`.

- [x] **Step 3: Write the implementation**

`packages/ziro-core/src/ziro/runtime/runner.py`:

(a) `__init__` — new signature and profile resolution (replacing lines 149–177's signature + `select_profile` block; everything after `self.thread_id = ...` stays as-is except the two attribute additions shown):

```python
    def __init__(
        self,
        user_id: str,
        *,
        agent: str | None,
        thread_id: str | None,
        interactive: bool,
        model: str | None = None,
        reasoning_effort: str | None = None,
        flavour: str | None = None,
        profile=None,
        llm: "BaseChatModel | None" = None,
        store: "BaseStore | None" = None,
        checkpointer: "BaseCheckpointSaver | None" = None,
    ):
        self.user_id = user_id
        self.interactive = interactive
        self.flavour = flavour
        _activate_flavour(flavour)
        # Monorepo phase 3 (create_agent): an injected profile (SpecProfile or any
        # duck-type) bypasses select_profile AND the flavour-safety correction —
        # spec-driven agents live outside the YAML registry and outside flavours.
        if profile is not None:
            if agent is not None:
                raise ValueError("pass either agent= (YAML registry) or profile= (injected), not both")
            self.profile = profile
        else:
            self.profile = select_profile(agent, interactive=interactive)
            safe_id = _flavour_safe_agent_id(flavour, self.profile.agent_id)
            if safe_id != self.profile.agent_id:
                from ziro.core.agent_profiles import get_agent_profile

                self.profile = get_agent_profile(safe_id)
        # Injected engine objects (create_agent). None ⇒ today's defaults.
        self._injected_llm = llm
        self._injected_store = store
        self._injected_checkpointer = checkpointer
        self.thread_id = (
            thread_id or f"{user_id}_{self.profile.agent_id}_{uuid.uuid4().hex[:8]}"
        )
```

(b) `_build_llm` — first line short-circuit:

```python
    def _build_llm(self) -> "BaseChatModel":
        """Injected adapter (create_agent), or agent llm, or an override-model llm."""
        if self._injected_llm is not None:
            return self._injected_llm
        if self.model_override:
            ...  # unchanged
```

(c) `session()` — injected store/checkpointer are used as-is (consumer-owned lifecycle); defaults keep today's open/close:

```python
    @asynccontextmanager
    async def session(self) -> AsyncIterator["TurnRunner"]:
        """Open checkpointer + store, build registry + graph. Injected objects
        (create_agent) are used as-is — the consumer owns their lifecycle."""
        from contextlib import AsyncExitStack

        async with AsyncExitStack() as stack:
            if self._injected_checkpointer is not None:
                checkpointer = self._injected_checkpointer
            else:
                checkpointer = await stack.enter_async_context(get_checkpointer())
            if self._injected_store is not None:
                store = self._injected_store
            else:
                store = stack.enter_context(get_store())
            self._store = store
            self._checkpointer = checkpointer
            await self._rebuild()
            try:
                yield self
            finally:
                await self._cancel_mcp_task()
                if self.mcp_manager is not None:
                    await self.mcp_manager.aclose()
```

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_runner_injection.py -v`
Expected: PASS (3 tests).

- [x] **Step 5: mypy + full suite + commit**

Run: `uv run mypy .` — expected: green.
Run: `uv run pytest -q` — expected: green (`tests/test_runner.py`'s `_FakeProfile` path and the TUI/queue fakes never pass the new kwargs; defaults keep them intact).

```bash
git add packages/ziro-core/src/ziro/runtime/runner.py tests/test_runner_injection.py
git commit -m "feat(engine): TurnRunner accepts injected profile/llm/store/checkpointer"
```

---

### Task 5: `create_agent` + `Agent` (spec-driven facade) + deprecated `Ziro` alias + public exports

**Files:**
- Modify: `packages/ziro-core/src/ziro/agent.py` (rename `Ziro`→`Agent`, lazy runner, `user=` at chat time, spec wiring, `create_agent`, `Ziro` alias)
- Modify: `packages/ziro-core/src/ziro/__init__.py` (exports)
- Modify: `tests/test_sdk_surface.py` (pinned `__all__`, new torch-free guard)
- Test: `tests/test_create_agent.py`

**Interfaces:**
- Consumes: `AgentSpec`/`ToolConfig`/`Guardrails` (Task 1), `SpecProfile` (Task 2), `TurnRunner` injection kwargs (Task 4).
- Produces:
  - `create_agent(*, spec=None, llm=None, system_prompt=None, soul_prompt=None, tools=None, guardrails=None, memory=None, checkpointer=None, compaction=None, permissions=None, subagents=None, mcp_servers=None, hooks=None, reasoning_effort=None, name="custom", description="", user=None, thread=None, on_interrupt=None) -> Agent`. Normalizations: `tools` accepts `ToolConfig` or a sequence of `str | BaseTool` (→ `ToolConfig(core=tuple(seq))`); `subagents` accepts `SpawnPolicy` or a sequence of child ids (→ `SpawnPolicy(allowed_children=list(seq))`); `hooks` accepts `HooksConfig` or a sequence of `HookSpec` (→ `HooksConfig(hooks=list(seq))`). `spec=` is mutually exclusive with the per-field kwargs.
  - `Agent(spec=None, *, user=None, agent=None, flavour=None, thread=None, model=None, provider=None, reasoning_effort=None, on_interrupt=None)` — full current `Ziro` surface (`chat`/`achat`/`turn`/`aturn`/`stream`/`astream`/`open`/`close`/context managers/`thread_id`/`agent_id`/`use_agent`/`use_model`/`use_thread`/`use_flavour`/`capabilities`/`graph`/`as_runnable`), with `user=` also accepted by `chat`/`achat`/`turn`/`aturn`/`stream`/`astream` (binds on first use; a second, different user raises `RuntimeError`).
  - `Ziro(user=..., ...)` — deprecated subclass emitting `DeprecationWarning`, otherwise byte-identical behavior.
  - `ziro.__all__ == ["Ziro", "CapabilitiesHandle", "TurnResult", "StreamEvent", "create_agent", "Agent", "AgentSpec", "ToolConfig", "Guardrails"]`.

- [x] **Step 1: Write the failing test**

Create `tests/test_create_agent.py`:

```python
"""Monorepo phase 3 — create_agent/Agent facade: object-injection end to end,
user-at-chat-time binding, spec/kwargs exclusivity, deprecated Ziro alias."""
from __future__ import annotations

import subprocess
import sys
from unittest.mock import MagicMock

import pytest
from langchain_core.messages import AIMessage, SystemMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.store.memory import InMemoryStore


@pytest.fixture(autouse=True)
def _sandbox_state_files(tmp_path, monkeypatch):
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "ws"))
    monkeypatch.setenv("ZIRO_HOME", str(tmp_path / "home"))
    (tmp_path / "ws").mkdir()


@pytest.fixture(autouse=True)
def _no_heavy_warmup(monkeypatch):
    import ziro.graph.graph as graph_mod
    from ziro.core.embeddings import EmbeddingsProvider

    monkeypatch.setattr(graph_mod, "_schedule_tool_index", lambda registry: None)
    monkeypatch.setattr(EmbeddingsProvider, "start_warming", lambda self: None)


def _fake_llm():
    llm = MagicMock()
    llm.bind_tools.return_value = llm
    llm.with_retry.return_value = llm
    llm.invoke.return_value = AIMessage(content="pong")
    return llm


def test_create_agent_chat_roundtrip_with_injected_objects():
    from ziro import create_agent

    llm = _fake_llm()
    agent = create_agent(
        llm=llm, system_prompt="You are Echo.",
        memory=InMemoryStore(), checkpointer=MemorySaver(),
    )
    try:
        assert agent.chat("hi", user="alice") == "pong"
        sys_msg = next(
            m for m in llm.invoke.call_args[0][0] if isinstance(m, SystemMessage)
        )
        assert "You are Echo." in sys_msg.content
        assert agent.agent_id == "custom"
    finally:
        agent.close()


def test_user_binds_once():
    from ziro import create_agent

    agent = create_agent(llm=_fake_llm(), memory=InMemoryStore(),
                         checkpointer=MemorySaver())
    try:
        agent.chat("hi", user="alice")
        with pytest.raises(RuntimeError, match="alice"):
            agent.chat("hi", user="bob")
    finally:
        agent.close()


def test_no_user_anywhere_raises():
    from ziro import create_agent

    agent = create_agent(llm=_fake_llm())
    try:
        with pytest.raises(RuntimeError, match="user"):
            agent.chat("hi")
    finally:
        agent.close()


def test_spec_kwarg_accepted_directly():
    from ziro import Agent, AgentSpec, create_agent

    spec = AgentSpec(name="direct")
    agent = create_agent(spec=spec)
    try:
        assert isinstance(agent, Agent)
        assert agent._spec is spec
    finally:
        agent.close()


def test_spec_exclusive_with_field_kwargs():
    from ziro import AgentSpec, create_agent

    with pytest.raises(ValueError, match="spec="):
        create_agent(spec=AgentSpec(), system_prompt="x")


def test_normalizations():
    from langchain_core.tools import tool

    from ziro import ToolConfig, create_agent

    @tool
    def echo(text: str) -> str:
        """Echo."""
        return text

    agent = create_agent(tools=["rag:search_rag", echo], subagents=["scout"])
    try:
        spec = agent._spec
        assert spec.tools == ToolConfig(core=("rag:search_rag", echo))
        assert spec.subagents.allowed_children == ["scout"]
    finally:
        agent.close()


def test_ziro_alias_deprecated_but_working(monkeypatch):
    import ziro.runtime.runner as runner_mod

    class _FakeRunner:
        def __init__(self, user, *, agent=None, thread_id=None, interactive=False,
                     model=None, reasoning_effort=None):
            self.user_id = user
            self.thread_id = "t-fake"
            self.profile = type("P", (), {"agent_id": "fake"})()

    monkeypatch.setattr(runner_mod, "TurnRunner", _FakeRunner)
    from ziro import Ziro

    with pytest.warns(DeprecationWarning, match="create_agent"):
        z = Ziro(user="t")
    assert z.agent_id == "fake"


def test_create_agent_construction_is_torch_free():
    code = (
        "import sys, ziro; a = ziro.create_agent(system_prompt='x'); "
        "assert 'torch' not in sys.modules, 'create_agent pulled torch'; "
        "assert 'ziro.runtime.runner' not in sys.modules, 'create_agent pulled the graph stack'; "
        "print('ok')"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert "ok" in out.stdout
```

Also update `tests/test_sdk_surface.py::test_all_is_pinned` to the new pinned list:

```python
def test_all_is_pinned() -> None:
    assert ziro.__all__ == [
        "Ziro", "CapabilitiesHandle", "TurnResult", "StreamEvent",
        "create_agent", "Agent", "AgentSpec", "ToolConfig", "Guardrails",
    ]
    for name in ziro.__all__:
        assert getattr(ziro, name) is not None
    assert isinstance(ziro.__version__, str)
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_create_agent.py tests/test_sdk_surface.py -v`
Expected: FAIL — `ImportError: cannot import name 'create_agent' from 'ziro'` etc.

- [x] **Step 3: Write the implementation**

Rewrite `packages/ziro-core/src/ziro/agent.py`. Keep the module docstring's one-loop-rule/torch-free content, renaming the subject to `Agent`. The full new structure (unchanged method bodies from today's `Ziro` are marked `# unchanged`):

```python
from __future__ import annotations

import asyncio
import threading
import warnings
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any, AsyncIterator, Callable, Iterator, Optional, Sequence, Union

from ziro.capabilities.handle import CapabilitiesHandle
from ziro.spec import AgentSpec, Guardrails, ToolConfig
from ziro.types import StreamEvent

if TYPE_CHECKING:
    from langchain_core.tools import BaseTool
    from langgraph.checkpoint.base import BaseCheckpointSaver
    from langgraph.store.base import BaseStore

    from ziro.compaction.models import CompactionConfig
    from ziro.hooks.models import HooksConfig, HookSpec
    from ziro.llm.adapter import LLMAdapter
    from ziro.memory.models import MemoryConfig
    from ziro.permissions.models import PermissionPolicy
    from ziro.runtime.runner import TurnResult, TurnRunner
    from ziro.graph.interrupts import InterruptRequest, InterruptResponse
    from ziro.subagents.models import SpawnPolicy

    InterruptHandler = Callable[[InterruptRequest], InterruptResponse]


class Agent:
    """A reusable agent session over an ``AgentSpec`` (code-first) or a YAML
    agent id. ``user`` binds at construction OR on the first turn
    (``agent.chat("hi", user="alice")``); one instance = one user.

    ``use_agent()`` switches to a YAML-registry agent even on a spec-driven
    instance (that is what the underlying switch does)."""

    def __init__(
        self,
        spec: AgentSpec | None = None,
        *,
        user: Optional[str] = None,
        agent: Optional[str] = None,
        flavour: Optional[str] = None,
        thread: Optional[str] = None,
        model: Optional[str] = None,
        provider: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        on_interrupt: "Optional[InterruptHandler]" = None,
    ) -> None:
        if flavour is not None:
            raise NotImplementedError("flavour selection lands in F22; pass agent=… for now")
        if provider is not None:
            raise NotImplementedError(
                "per-instance provider override is not wired yet — set `provider:` in "
                "the agent's meta.yaml (or build a custom LLMAdapter and pass llm=)"
            )
        if spec is not None and (agent is not None or model is not None):
            raise ValueError("pass either spec= (code-first) or agent=/model= (YAML), not both")
        self._spec = spec
        self._agent_arg = agent
        self._model_arg = model
        self._effort_arg = reasoning_effort
        self._thread_arg = thread
        self._user = user
        self._runner: "TurnRunner | None" = None
        self._on_interrupt = on_interrupt
        self._stack: Optional[AsyncExitStack] = None
        self._opened = False
        self._loop = asyncio.new_event_loop()
        self._loop_thread = threading.Thread(
            target=self._loop.run_forever, name="ziro-sdk", daemon=True
        )
        self._loop_thread.start()
        self._session_loop: Optional[asyncio.AbstractEventLoop] = None
        if user is not None:
            self._ensure_runner()

    # ---- runner construction (lazy — this is where torch loads) -----------

    def _ensure_runner(self) -> "TurnRunner":
        if self._runner is not None:
            return self._runner
        if self._user is None:
            raise RuntimeError(
                "no user bound — pass user= to the constructor or to the first "
                "chat/turn/stream call"
            )
        from ziro.runtime.runner import TurnRunner  # lazy: pulls the graph stack (torch)

        extra: dict = {}
        effort = self._effort_arg
        if self._spec is not None:
            from ziro.memory.models import MemoryConfig
            from ziro.profiles.spec_profile import SpecProfile

            spec = self._spec
            extra["profile"] = SpecProfile(spec)
            if spec.llm is not None and not isinstance(spec.llm, str):
                extra["llm"] = spec.llm
            if spec.memory is not None and not isinstance(spec.memory, MemoryConfig):
                extra["store"] = spec.memory
            if spec.checkpointer is not None:
                extra["checkpointer"] = spec.checkpointer
            effort = effort or spec.reasoning_effort
        self._runner = TurnRunner(
            self._user,
            agent=self._agent_arg,
            thread_id=self._thread_arg,
            interactive=False,
            model=self._model_arg,
            reasoning_effort=effort,
            **extra,
        )
        return self._runner

    def _bind_user(self, user: Optional[str]) -> None:
        if user is not None:
            if self._user is None:
                self._user = user
            elif user != self._user:
                raise RuntimeError(
                    f"this Agent instance is bound to user '{self._user}'; "
                    "create another instance (or a gateway session) for a second user"
                )
        self._ensure_runner()
```

Then the rest of the current file carries over with these mechanical changes:

1. `_renderer`, `_submit`, `_check_loop` — unchanged.
2. `_aopen` — first line becomes `runner = self._ensure_runner()` and the body uses `runner.session()`; `_aclose`, `open`, `close`, `__enter__`/`__exit__`/`__aenter__`/`__aexit__` — unchanged (`close()` must not call `_ensure_runner`; it already guards on `self._opened`).
3. Turn API — each of `achat`/`chat`/`aturn`/`turn`/`astream`/`stream` gains `user: Optional[str] = None` (keyword-only) and threads it through; `aturn`/`astream` start with `self._bind_user(user)` before `await self._aopen()`; the sync wrappers just forward `user=user`. Inside `aturn`/`astream`, `self._runner` accesses become the local `runner = self._ensure_runner()`.
4. Session control (`thread_id`/`agent_id` properties, `use_agent`/`use_model`/`use_thread`/`use_flavour`, `capabilities`, `graph`, `as_runnable`) — replace `self._runner` with `self._ensure_runner()` (assign to a local where used twice).

Append `create_agent` and the deprecated alias at the end of `agent.py`:

```python
def create_agent(
    *,
    spec: AgentSpec | None = None,
    llm: "Union[LLMAdapter, str, None]" = None,
    system_prompt: Optional[str] = None,
    soul_prompt: Optional[str] = None,
    tools: "Union[ToolConfig, Sequence[Union[str, BaseTool]], None]" = None,
    guardrails: Optional[Guardrails] = None,
    memory: "Union[BaseStore, MemoryConfig, None]" = None,
    checkpointer: "Optional[BaseCheckpointSaver]" = None,
    compaction: "Optional[CompactionConfig]" = None,
    permissions: "Optional[PermissionPolicy]" = None,
    subagents: "Union[SpawnPolicy, Sequence[str], None]" = None,
    mcp_servers: Optional[dict] = None,
    hooks: "Union[HooksConfig, Sequence[HookSpec], None]" = None,
    reasoning_effort: Optional[str] = None,
    name: str = "custom",
    description: str = "",
    user: Optional[str] = None,
    thread: Optional[str] = None,
    on_interrupt: "Optional[InterruptHandler]" = None,
) -> Agent:
    """Build an :class:`Agent` from pluggable objects. Everything omitted keeps
    today's defaults (env model, sqlite store/checkpointer, library policies).
    ``create_agent(spec=spec)`` accepts a prebuilt :class:`AgentSpec` directly
    (mutually exclusive with the per-field kwargs)."""
    field_kwargs = (
        llm, system_prompt, soul_prompt, tools, guardrails, memory, checkpointer,
        compaction, permissions, subagents, mcp_servers, hooks, reasoning_effort,
    )
    if spec is not None:
        if any(v is not None for v in field_kwargs) or name != "custom" or description:
            raise ValueError("pass either spec= or per-field kwargs, not both")
    else:
        if tools is None:
            tool_cfg = ToolConfig()
        elif isinstance(tools, ToolConfig):
            tool_cfg = tools
        else:
            tool_cfg = ToolConfig(core=tuple(tools))
        spawn = subagents
        if spawn is not None and not hasattr(spawn, "allowed_children"):
            from ziro.subagents.models import SpawnPolicy

            spawn = SpawnPolicy(allowed_children=list(spawn))
        hooks_cfg = hooks
        if hooks_cfg is not None and not hasattr(hooks_cfg, "hooks"):
            from ziro.hooks.models import HooksConfig

            hooks_cfg = HooksConfig(hooks=list(hooks_cfg))
        spec = AgentSpec(
            name=name, description=description, llm=llm,
            system_prompt=system_prompt, soul_prompt=soul_prompt,
            tools=tool_cfg, guardrails=guardrails, memory=memory,
            checkpointer=checkpointer, compaction=compaction,
            permissions=permissions, subagents=spawn,
            mcp_servers=mcp_servers, hooks=hooks_cfg,
            reasoning_effort=reasoning_effort,
        )
    return Agent(spec, user=user, thread=thread, on_interrupt=on_interrupt)


class Ziro(Agent):
    """Deprecated F20 facade name — use :func:`create_agent` / :class:`Agent`.
    Survives one release."""

    def __init__(
        self,
        *,
        user: str,
        agent: Optional[str] = None,
        flavour: Optional[str] = None,
        thread: Optional[str] = None,
        model: Optional[str] = None,
        provider: Optional[str] = None,
        reasoning_effort: Optional[str] = None,
        on_interrupt: "Optional[InterruptHandler]" = None,
    ) -> None:
        warnings.warn(
            "ziro.Ziro is deprecated; use ziro.create_agent(...) / ziro.Agent",
            DeprecationWarning,
            stacklevel=2,
        )
        super().__init__(
            user=user, agent=agent, flavour=flavour, thread=thread, model=model,
            provider=provider, reasoning_effort=reasoning_effort,
            on_interrupt=on_interrupt,
        )
```

Update `packages/ziro-core/src/ziro/__init__.py`:

```python
__all__ = [
    "Ziro",
    "CapabilitiesHandle",
    "TurnResult",
    "StreamEvent",
    "create_agent",
    "Agent",
    "AgentSpec",
    "ToolConfig",
    "Guardrails",
]
```

extend the TYPE_CHECKING block with `from ziro.agent import Agent, Ziro, create_agent` and `from ziro.spec import AgentSpec, Guardrails, ToolConfig`, and extend `__getattr__`:

```python
def __getattr__(name: str):
    if name in ("Ziro", "Agent", "create_agent"):
        from ziro import agent

        return getattr(agent, name)
    if name in ("AgentSpec", "ToolConfig", "Guardrails"):
        from ziro import spec

        return getattr(spec, name)
    if name == "CapabilitiesHandle":
        from ziro.capabilities.handle import CapabilitiesHandle

        return CapabilitiesHandle
    if name in ("TurnResult", "StreamEvent"):
        from ziro import types

        return getattr(types, name)
    raise AttributeError(f"module 'ziro' has no attribute {name!r}")
```

Note: `ziro.agent` imports `ziro.spec` eagerly — that is fine (dataclasses only); the graph stack still loads only inside `_ensure_runner`.

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_create_agent.py tests/test_sdk_surface.py tests/test_sdk_smoke.py -v`
Expected: PASS. `test_sdk_smoke.py` needs zero changes: its `_FakeRunner.__init__` is only ever called with the YAML-path kwargs, and its `Ziro(user=...)` constructions now emit a `DeprecationWarning`, which is fine — the repo does not run pytest with `-W error`.

- [x] **Step 5: mypy + full suite + commit**

Run: `uv run mypy .` — expected: green.
Run: `uv run pytest -q` — expected: green.

```bash
git add packages/ziro-core/src/ziro/agent.py packages/ziro-core/src/ziro/__init__.py tests/test_create_agent.py tests/test_sdk_surface.py
git commit -m "feat(sdk): create_agent + Agent spec-driven facade; Ziro deprecated alias"
```

---

### Task 6: `ziro.profiles.load()` — YAML profile → `AgentSpec`

**Files:**
- Modify: `packages/ziro-core/src/ziro/profiles/__init__.py` (add `load` + `from_profile`)
- Test: `tests/test_profiles_loader.py`

**Interfaces:**
- Consumes: `AgentProfile` accessors (`load_agent_config`, `load_tool_policy`, `load_policies`, `load_compaction_config`, `load_permissions`, `load_subagent_policy`, `load_mcp_config`, `load_hooks_config`), `get_agent_profile` (`ziro.core.agent_profiles`), `AgentSpec`/`ToolConfig` (Task 1).
- Produces: `load(agent_id_or_path: str | Path) -> AgentSpec` and `from_profile(profile: AgentProfile) -> AgentSpec`. Equivalence guarantee: `SpecProfile(load(X)).load_*()` matches `get_agent_profile(X).load_*()` for the config surfaces `AgentSpec` models.

- [x] **Step 1: Write the failing test**

Create `tests/test_profiles_loader.py`:

```python
"""Monorepo phase 3 — ziro.profiles.load: YAML agents parse into AgentSpec, and a
SpecProfile over the loaded spec matches the real AgentProfile (spec §5's
YAML-loader equivalence for the shipped agents)."""
from __future__ import annotations

import pytest


SHIPPED = ["default", "researcher", "researcher_docker"]


@pytest.mark.parametrize("agent_id", SHIPPED)
def test_loader_equivalence_shipped_agents(agent_id):
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles import load
    from ziro.profiles.spec_profile import SpecProfile

    real = get_agent_profile(agent_id)
    sp = SpecProfile(load(agent_id))

    real_pol = real.load_tool_policy()
    spec_pol = sp.load_tool_policy()
    for key in ("core_tools", "search_k", "max_active", "denylist"):
        assert spec_pol[key] == real_pol[key], key

    assert sp.load_policies() == real.load_policies()
    assert sp.load_compaction_config() == real.load_compaction_config()
    assert sp.load_permissions() == real.load_permissions()
    assert sp.load_subagent_policy() == real.load_subagent_policy()
    assert sp.load_hooks_config() == real.load_hooks_config()
    assert sp.load_mcp_config()["servers"] == real.load_mcp_config()["servers"]

    real_cfg = real.load_agent_config()
    spec_cfg = sp.load_agent_config()
    for key in ("system_prompt", "soul_prompt", "intro"):
        assert spec_cfg.get(key) == real_cfg.get(key) or (
            not spec_cfg.get(key) and not real_cfg.get(key)
        ), key
    assert list(spec_cfg.get("fallback_messages", [])) == list(
        real_cfg.get("fallback_messages", []) or []
    )


def test_loader_carries_identity_and_model():
    from ziro.core.agent_profiles import get_agent_profile
    from ziro.profiles import load

    real = get_agent_profile("default")
    spec = load("default")
    assert spec.name == "default"
    assert spec.llm == real.model  # model id string or None → env default
    assert spec.reasoning_effort == real.reasoning_effort


def test_loader_accepts_a_folder_path(tmp_path):
    from ziro.profiles import load

    agent_dir = tmp_path / "myagent"
    agent_dir.mkdir()
    (agent_dir / "meta.yaml").write_text("name: My Agent\ndescription: d\nmodel: m/x\n")
    (agent_dir / "agent_config.yaml").write_text("system_prompt: FROM_FOLDER\n")
    spec = load(agent_dir)
    assert spec.name == "myagent"
    assert spec.llm == "m/x"
    assert spec.system_prompt == "FROM_FOLDER"


def test_loaded_spec_round_trips_through_create_agent():
    from ziro import create_agent
    from ziro.profiles import load

    agent = create_agent(spec=load("default"))
    try:
        assert agent._spec.name == "default"
    finally:
        agent.close()
```

- [x] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_profiles_loader.py -v`
Expected: FAIL — `ImportError: cannot import name 'load' from 'ziro.profiles'`.

- [x] **Step 3: Write the implementation**

Replace `packages/ziro-core/src/ziro/profiles/__init__.py` with:

```python
"""YAML profiles → ``AgentSpec`` (monorepo phase 3).

``load("researcher")`` resolves an agent id through the layered registry;
``load(Path(".../my-agent-folder"))`` reads a self-contained agent folder
(``meta.yaml`` + config YAMLs). Either way the result is a plain
:class:`~ziro.spec.AgentSpec` — "parse YAML → construct spec objects", so the
code-first and YAML config paths bottom out in the same object tree.
"""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Union

if TYPE_CHECKING:
    from ziro.core.agent_profiles import AgentProfile
    from ziro.spec import AgentSpec

__all__ = ["load", "from_profile"]


def _profile_for(target: Union[str, Path]) -> "AgentProfile":
    from ziro.core.agent_profiles import AgentProfile, get_agent_profile

    p = Path(target)
    if p.is_dir():
        import yaml

        meta: dict = {}
        meta_path = p / "meta.yaml"
        if meta_path.exists():
            with meta_path.open() as f:
                meta = yaml.safe_load(f) or {}
        return AgentProfile(
            agent_id=p.name,
            name=str(meta.get("name", p.name)),
            description=str(meta.get("description", "")),
            config_dir=p,
            enabled=bool(meta.get("enabled", True)),
            model=meta.get("model") or None,
            provider=meta.get("provider") or None,
            reasoning_effort=meta.get("reasoning_effort") or None,
        )
    return get_agent_profile(str(target))


def from_profile(profile: "AgentProfile") -> "AgentSpec":
    """Parse an ``AgentProfile``'s YAML surfaces into a spec. Surfaces AgentSpec
    does not model (attachments, voice, shell, ...) stay library defaults —
    ``SpecProfile`` serves those; the TUI keeps reading them from the profile."""
    from ziro.spec import AgentSpec, ToolConfig

    cfg = profile.load_agent_config()
    pol = profile.load_tool_policy()
    return AgentSpec(
        name=profile.agent_id,
        description=profile.description,
        llm=profile.model,
        system_prompt=cfg.get("system_prompt"),
        soul_prompt=cfg.get("soul_prompt"),
        intro=cfg.get("intro"),
        fallback_messages=tuple(cfg.get("fallback_messages", []) or []),
        tools=ToolConfig(
            core=tuple(pol.get("core_tools", [])),
            search_k=int(pol.get("search_k", 5)),
            max_active=int(pol.get("max_active", 20)),
            denylist=tuple(pol.get("denylist", []) or []),
        ),
        guardrail_policy=profile.load_policies(),
        compaction=profile.load_compaction_config(),
        permissions=profile.load_permissions(),
        subagents=profile.load_subagent_policy(),
        mcp_servers=dict(profile.load_mcp_config().get("servers", {})),
        hooks=profile.load_hooks_config(),
        reasoning_effort=profile.reasoning_effort,
    )


def load(agent_id_or_path: Union[str, Path]) -> "AgentSpec":
    return from_profile(_profile_for(agent_id_or_path))
```

Equivalence-gap watch: if `test_loader_equivalence_shipped_agents` fails on a key the shipped YAML sets but `load_agent_config`/`from_profile` doesn't carry (e.g. a persona key beyond `system_prompt`/`soul_prompt`/`intro`/`fallback_messages`), add that field to `AgentSpec` + `SpecProfile.load_agent_config` + `from_profile` rather than weakening the test.

- [x] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_profiles_loader.py -v`
Expected: PASS (6 tests: 3 parametrized + 3).

- [x] **Step 5: Full suite + commit**

Run: `uv run pytest -q` — expected: green.

```bash
git add packages/ziro-core/src/ziro/profiles/__init__.py tests/test_profiles_loader.py
git commit -m "feat(sdk): ziro.profiles.load — YAML profile -> AgentSpec (loader equivalence tested)"
```

---

### Task 7: Docs + final verification

**Files:**
- Modify: `CLAUDE.md` (Monorepo layout paragraph + Key Modules table)
- Modify: `docs/superpowers/specs/2026-07-06-monorepo-sdk-split-design.md` (status line)

**Interfaces:** none (documentation).

- [x] **Step 1: Update `CLAUDE.md`**

In the **Monorepo layout** paragraph, after the sentence about importing `ziro.*` directly, add:

```markdown
Phase 3 (`create_agent`) has shipped: `ziro.create_agent(...)` builds a
code-first agent from pluggable objects (`LLMAdapter`, `GuardrailBackend`s,
`BaseTool`s, `BaseStore`, `BaseCheckpointSaver`, policy configs) via the frozen
`AgentSpec` tree (`ziro/spec.py`); `SpecProfile`
(`ziro/profiles/spec_profile.py`) adapts a spec to the `AgentProfile` duck-type
the engine consumes, and `ziro.profiles.load(<agent-id-or-path>)` parses a YAML
agent into an `AgentSpec` (loader-equivalence tested against the shipped
agents). The old `Ziro` class is a deprecated alias for the spec-driven
`Agent`; `user` may now bind at chat time (`agent.chat("hi", user="alice")`).
Spec-driven agents never read project config layers (spec fields or library
defaults only) and run outside flavours.
```

Add to the **Key Modules** table (after the `app/core/flavour_runtime.py` row):

```markdown
| `ziro/spec.py` | Phase 3: `AgentSpec`/`ToolConfig`/`Guardrails` — the frozen object tree `create_agent` builds and `ziro.profiles.load` parses YAML into |
| `ziro/profiles/` | Phase 3: `load(agent_id_or_path) -> AgentSpec` (YAML→spec) + `SpecProfile` (spec → `AgentProfile` duck-type; carries `extra_tool_entries()` / `guardrail_backend_objects()` injection hooks) |
```

- [x] **Step 2: Update the design doc status**

In `docs/superpowers/specs/2026-07-06-monorepo-sdk-split-design.md` line 4, change:

`**Status:** Approved (design); implementation plan to follow`

to:

`**Status:** Phases 1–3 shipped (workspace + engine move: `2026-07-06-monorepo-phase1-2-workspace-and-engine-move.md`; create_agent: `2026-07-06-monorepo-phase3-create-agent.md`). Phases 4–5 (frontend move, gateway) to follow.`

- [x] **Step 3: Final verification**

Run: `uv run pytest -q` — expected: green, no skips introduced by this plan.
Run: `uv run mypy .` — expected: green.
Run: `uv run python -c "import sys, ziro; assert 'torch' not in sys.modules; print('torch-free ok')"` — expected: `torch-free ok`.

- [x] **Step 4: Commit**

```bash
git add CLAUDE.md docs/superpowers/specs/2026-07-06-monorepo-sdk-split-design.md
git commit -m "docs: create_agent (monorepo phase 3) — CLAUDE.md + design-doc status"
```
