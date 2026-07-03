# Ask User Question Tool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give the deepagent LLM a Claude-Code-style `ask_user_question` core tool: 1-4 structured clarifying questions (2-4 options each, optional multi-select, free-text "Other"), pausing the turn via the existing F02 interrupt system and resuming with the user's answers folded back as a plain-text `ToolMessage`.

**Architecture:** New `app/clarify/` package (models + tool), a new `InterruptKind.ASK_USER_QUESTION` + builder in `app/graph/interrupts.py`, a new branch in `render_interactive` (REPL), a new `QuestionModal` in the TUI, and registration as a core tool on all three shipped agents. No changes to `render_non_interactive`, `TurnRunner`, or any resume-loop code — all three are already kind-agnostic.

**Tech Stack:** Python 3.12, Pydantic v2, LangChain `@tool`, LangGraph `interrupt()`/`Command(resume=...)`, Textual 8.2 (`RadioSet`, `Checkbox`), pytest (+ `pytest-textual-snapshot` conventions already in the repo).

## Global Constraints

- Spec: `docs/superpowers/specs/2026-07-03-ask-user-question-design.md` — read it before starting; this plan implements it verbatim.
- Namespace/qualified name: `clarify:ask_user_question`.
- Config file: `clarify_policy.yaml` (per-agent, root-fallback), model `ClarifyConfig`, `enabled: bool = True` is the master flag (off → tool never registered).
- Hard schema ceiling: 1-4 questions/call, 2-4 options/question (Pydantic `Field` constraints) — `ClarifyConfig.max_questions`/`max_options` may only tighten below this ceiling, never widen it.
- Core tool on `default`, `researcher`, `researcher_docker` — added to each `tool_policy.yaml` `core_tools:`.
- Subagents (`scout`, `reflector`, `solver`) get **no** access — achieved by never adding `clarify:ask_user_question` to their `.agent.md` frontmatter (no code change).
- Headless default (`chat_once`/queue, no human): auto-pick each question's first option, prefix `"No human responded — proceeding with recommended defaults:"`. Lives entirely in the tool function — `render_non_interactive` needs no change.
- Answer format returned to the agent: plain text (e.g. `"- Auth method: OAuth"`), never JSON.
- Follow existing patterns exactly: `app/handoff/` (config+tool template), `app/graph/interrupts.py` (interrupt chokepoint), `app/tui/modals.py` (`ApprovalModal`, kind-branching in one file).

---

### Task 1: `ClarifyConfig` + `Question`/`QuestionOption` models

**Files:**
- Create: `app/clarify/__init__.py` (empty)
- Create: `app/clarify/models.py`
- Test: `tests/test_clarify.py`

**Interfaces:**
- Produces: `app.clarify.models.QuestionOption(label: str, description: str = "")`, `app.clarify.models.Question(header: str, question: str, options: list[QuestionOption], multi_select: bool = False)`, `app.clarify.models.ClarifyConfig(enabled: bool = True, non_interactive_default: Literal["first_option"] = "first_option", max_questions: int = 4, max_options: int = 4)`.

- [ ] **Step 1: Write the failing test**

```python
# tests/test_clarify.py
"""Tests for the ask_user_question clarifying-question tool (app/clarify/)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.clarify.models import ClarifyConfig, Question, QuestionOption


def test_clarify_config_defaults():
    cfg = ClarifyConfig()
    assert cfg.enabled is True
    assert cfg.non_interactive_default == "first_option"
    assert cfg.max_questions == 4
    assert cfg.max_options == 4


def test_clarify_config_override():
    cfg = ClarifyConfig(enabled=False, max_questions=2, max_options=3)
    assert cfg.enabled is False
    assert cfg.max_questions == 2
    assert cfg.max_options == 3


def test_question_option_defaults_to_empty_description():
    opt = QuestionOption(label="OAuth")
    assert opt.label == "OAuth"
    assert opt.description == ""


def test_question_requires_two_to_four_options():
    with pytest.raises(ValidationError):
        Question(header="Auth", question="Which auth method?", options=[QuestionOption(label="OAuth")])
    with pytest.raises(ValidationError):
        Question(
            header="Auth",
            question="Which auth method?",
            options=[QuestionOption(label=f"opt{i}") for i in range(5)],
        )


def test_question_multi_select_defaults_false():
    q = Question(
        header="Deploy targets",
        question="Which environments?",
        options=[QuestionOption(label="staging"), QuestionOption(label="prod")],
    )
    assert q.multi_select is False
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_clarify.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.clarify'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/clarify/models.py
"""Ask-user-question models — mirrors app/webfetch/models.py / app/handoff/models.py.

Loaded by ``load_clarify_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``clarify_policy.yaml`` yields these defaults (feature on).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class QuestionOption(BaseModel):
    label: str
    description: str = ""


class Question(BaseModel):
    header: str  # short chip label shown in the UI, e.g. "Auth method"
    question: str
    options: list[QuestionOption] = Field(min_length=2, max_length=4)
    multi_select: bool = False


class ClarifyConfig(BaseModel):
    enabled: bool = True  # master flag — off → ask_user_question tool not registered
    non_interactive_default: Literal["first_option"] = "first_option"
    max_questions: int = 4  # may only tighten below the schema ceiling (4), never widen it
    max_options: int = 4
```

```python
# app/clarify/__init__.py
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_clarify.py -v`
Expected: PASS (6 tests)

- [ ] **Step 5: Commit**

```bash
git add app/clarify/__init__.py app/clarify/models.py tests/test_clarify.py
git commit -m "feat: add ClarifyConfig + Question models for ask_user_question"
```

---

### Task 2: Config loader + `AgentProfile.load_clarify_config`

**Files:**
- Modify: `app/core/config.py` (add `load_clarify_config`, near `load_handoff_config`/`load_webfetch_config` at line ~155-186)
- Modify: `app/core/agent_profiles.py` (add `AgentProfile.load_clarify_config`, near line 182-185; add `ClarifyConfig` to the `TYPE_CHECKING` imports block at line ~39-53)
- Test: `tests/test_clarify.py` (append)

**Interfaces:**
- Consumes: `app.clarify.models.ClarifyConfig` (Task 1).
- Produces: `app.core.config.load_clarify_config(path: str | Path | None = None) -> ClarifyConfig`, `AgentProfile.load_clarify_config(self) -> ClarifyConfig`.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_clarify.py
import os
import tempfile


def test_load_clarify_config_missing_file_yields_defaults():
    from app.core.config import load_clarify_config

    cfg = load_clarify_config("definitely_missing_clarify_policy.yaml")
    assert isinstance(cfg, ClarifyConfig)
    assert cfg.enabled is True


def test_load_clarify_config_reads_file():
    from app.core.config import load_clarify_config

    with tempfile.NamedTemporaryFile(
        "w", suffix=".yaml", delete=False, encoding="utf-8"
    ) as f:
        f.write("enabled: false\nmax_questions: 2\n")
        path = f.name
    try:
        cfg = load_clarify_config(path)
        assert cfg.enabled is False
        assert cfg.max_questions == 2
    finally:
        os.unlink(path)


def test_profile_load_clarify_config():
    from app.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("researcher")
    cfg = profile.load_clarify_config()
    assert isinstance(cfg, ClarifyConfig)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_clarify.py -k load_clarify -v`
Expected: FAIL with `ImportError: cannot import name 'load_clarify_config'`

- [ ] **Step 3: Write minimal implementation**

In `app/core/config.py`, add directly after `load_webfetch_config` (existing code ends at line 186):

```python
def load_clarify_config(path: str | Path | None = None):
    """Load ``clarify_policy.yaml`` → ``ClarifyConfig`` (ask_user_question tool).

    Mirrors ``load_webfetch_config()``: a missing file yields library defaults
    (feature on). Resolved per-agent (with project-root fallback) by
    ``AgentProfile.load_clarify_config``.
    """
    from app.clarify.models import ClarifyConfig

    path = Path(path) if path is not None else Path("clarify_policy.yaml")
    if not path.exists():
        return ClarifyConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return ClarifyConfig(**data)
```

In `app/core/agent_profiles.py`, add `ClarifyConfig` to the `TYPE_CHECKING` block (alphabetical, next to `from app.core.retry import RetryConfig`):

```python
    from app.clarify.models import ClarifyConfig
```

And add the loader method next to `load_webfetch_config` (after line 185):

```python
    def load_clarify_config(self) -> "ClarifyConfig":
        from app.core.config import load_clarify_config

        return load_clarify_config(self._resolve("clarify_policy.yaml"))
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_clarify.py -v`
Expected: PASS (9 tests)

- [ ] **Step 5: Commit**

```bash
git add app/core/config.py app/core/agent_profiles.py tests/test_clarify.py
git commit -m "feat: add load_clarify_config + AgentProfile.load_clarify_config"
```

---

### Task 3: `InterruptKind.ASK_USER_QUESTION` + `request_ask_user_question` builder

**Files:**
- Modify: `app/graph/interrupts.py` (add enum member at line 32-35, add builder after `request_handoff` at line 105)
- Test: `tests/test_interrupts.py` (append)

**Interfaces:**
- Consumes: nothing new (uses existing `InterruptRequest`/`InterruptResponse`/`raise_interrupt`).
- Produces: `InterruptKind.ASK_USER_QUESTION`, `app.graph.interrupts.request_ask_user_question(questions: list[dict], *, default: str = "__best_effort__") -> InterruptResponse`. Takes plain dicts (already-`model_dump()`-ed `Question`s) to keep `interrupts.py` free of a dependency on `app.clarify.models` (mirrors how `request_permission` takes plain `dict[str, Any]` args, not a typed model).

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_interrupts.py
def test_request_ask_user_question_builds_correct_request(monkeypatch):
    from app.graph.interrupts import request_ask_user_question

    captured = {}
    monkeypatch.setattr(
        "app.graph.interrupts.interrupt",
        lambda payload: captured.update(payload) or {"action": "answered", "payload": {"answers": {}}},
    )
    questions = [{"header": "Auth", "question": "Which?", "options": [{"label": "OAuth", "description": ""}], "multi_select": False}]
    out = request_ask_user_question(questions)
    assert captured["kind"] == "ask_user_question"
    assert captured["payload"] == {"questions": questions}
    assert captured["options"] == []
    assert captured["default_action"] == "__best_effort__"
    assert out.action == "answered"


def test_ask_user_question_kind_serializes():
    req = InterruptRequest(kind=InterruptKind.ASK_USER_QUESTION, reason="clarify", payload={"questions": []})
    dump = req.model_dump()
    assert dump["kind"] == "ask_user_question"
    assert InterruptRequest(**dump).kind == InterruptKind.ASK_USER_QUESTION
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_interrupts.py -k ask_user_question -v`
Expected: FAIL with `ImportError: cannot import name 'request_ask_user_question'` (or `AttributeError: ASK_USER_QUESTION`)

- [ ] **Step 3: Write minimal implementation**

In `app/graph/interrupts.py`, change the enum (line 32-35):

```python
class InterruptKind(str, Enum):
    TOOL_PERMISSION = "tool_permission"  # plan 06
    HANDOFF = "handoff"                   # plan 07
    VALIDATION = "validation"             # generic re-prompt / collect-missing-data
    ASK_USER_QUESTION = "ask_user_question"  # LLM-initiated clarifying questions
```

Add the builder directly after `request_handoff` (after line 105):

```python
def request_ask_user_question(
    questions: list[dict[str, Any]], *, default: str = "__best_effort__"
) -> InterruptResponse:
    """Ask-user-question entry point. Returns the human's structured answers
    (``resp.payload["answers"]``) or the best-effort sentinel when no human
    is present (headless drivers)."""
    return raise_interrupt(
        InterruptRequest(
            kind=InterruptKind.ASK_USER_QUESTION,
            reason="Agent needs clarification",
            payload={"questions": questions},
            options=[],                 # structured per-question answers, not a flat option list
            default_action=default,
        )
    )
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_interrupts.py -v`
Expected: PASS (all existing + 2 new tests)

- [ ] **Step 5: Commit**

```bash
git add app/graph/interrupts.py tests/test_interrupts.py
git commit -m "feat: add InterruptKind.ASK_USER_QUESTION + request_ask_user_question builder"
```

---

### Task 4: `ask_user_question` tool (`app/clarify/tools.py`)

**Files:**
- Create: `app/clarify/tools.py`
- Test: `tests/test_clarify.py` (append)

**Interfaces:**
- Consumes: `app.clarify.models.ClarifyConfig`/`Question`/`QuestionOption` (Task 1), `app.graph.interrupts.request_ask_user_question` (Task 3, imported lazily inside the tool function — mirrors `app/handoff/tools.py:38`).
- Produces: `app.clarify.tools.make_clarify_tools(cfg: ClarifyConfig | None = None) -> list[BaseTool]` — one tool named `ask_user_question`.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_clarify.py
def _questions_payload():
    return [
        {
            "header": "Auth method",
            "question": "Which auth method should this use?",
            "options": [
                {"label": "OAuth", "description": "Redirect-based, no password storage"},
                {"label": "API key", "description": "Simple, stored server-side"},
            ],
            "multi_select": False,
        }
    ]


def _get_clarify_tool(cfg=None):
    from app.clarify.tools import make_clarify_tools

    tools = make_clarify_tools(cfg or ClarifyConfig())
    assert len(tools) == 1
    tool = tools[0]
    assert tool.name == "ask_user_question"
    return tool


def test_ask_user_question_raises_interrupt_and_formats_human_answer(monkeypatch):
    captured = {}

    def fake_interrupt(payload):
        captured.update(payload)
        return {"action": "answered", "payload": {"answers": {"Auth method": ["OAuth"]}}}

    monkeypatch.setattr("app.graph.interrupts.interrupt", fake_interrupt)
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert captured["kind"] == "ask_user_question"
    assert out == "- Auth method: OAuth"


def test_ask_user_question_formats_multi_select_answer(monkeypatch):
    monkeypatch.setattr(
        "app.graph.interrupts.interrupt",
        lambda payload: {"action": "answered", "payload": {"answers": {"Auth method": ["OAuth", "API key"]}}},
    )
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert out == "- Auth method: OAuth, API key"


def test_ask_user_question_formats_other_freetext_answer(monkeypatch):
    monkeypatch.setattr(
        "app.graph.interrupts.interrupt",
        lambda payload: {"action": "answered", "payload": {"answers": {"Auth method": "Other: SAML"}}},
    )
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert out == "- Auth method: Other: SAML"


def test_ask_user_question_headless_best_effort_default(monkeypatch):
    monkeypatch.setattr(
        "app.graph.interrupts.interrupt",
        lambda payload: {"action": "__best_effort__", "source": "policy"},
    )
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert out.startswith("No human responded — proceeding with recommended defaults:")
    assert "- Auth method: OAuth" in out  # first option of the question


def test_ask_user_question_headless_blank_action_treated_as_best_effort(monkeypatch):
    monkeypatch.setattr(
        "app.graph.interrupts.interrupt",
        lambda payload: {"action": "", "source": "policy"},
    )
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert out.startswith("No human responded — proceeding with recommended defaults:")


def test_ask_user_question_rejects_too_many_questions_per_config():
    cfg = ClarifyConfig(max_questions=1)
    tool = _get_clarify_tool(cfg)
    two_questions = _questions_payload() * 2
    two_questions[1] = dict(two_questions[1], header="Deploy target")
    out = tool.invoke({"questions": two_questions})
    assert "1" in out and "question" in out.lower()


def test_ask_user_question_rejects_too_many_options_per_config(monkeypatch):
    monkeypatch.setattr("app.graph.interrupts.interrupt", lambda payload: {"action": "answered", "payload": {"answers": {}}})
    cfg = ClarifyConfig(max_options=2)
    tool = _get_clarify_tool(cfg)
    questions = _questions_payload()
    questions[0]["options"].append({"label": "SAML", "description": ""})
    out = tool.invoke({"questions": questions})
    assert "2" in out and "option" in out.lower()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_clarify.py -k ask_user_question -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'app.clarify.tools'`

- [ ] **Step 3: Write minimal implementation**

```python
# app/clarify/tools.py
"""The ``ask_user_question`` core tool — LLM-initiated clarifying questions.

Registered like ``request_handoff`` (``app/tools/bootstrap.py``) under the
``clarify`` namespace. It raises the shared F02 HITL interrupt
(``kind="ask_user_question"``) and, on resume, formats the human's structured
answers as a plain-text summary so the ``DynamicToolNode`` wraps it as the
``ToolMessage`` — the next agent turn already has the answers in history.

Headless drivers (chat_once / queue worker, no human present) resolve to the
``__best_effort__`` sentinel; this tool then auto-picks each question's first
option rather than blocking automation.
"""

from __future__ import annotations

from langchain_core.tools import tool

from app.clarify.models import ClarifyConfig, Question


def _format_answer(value: list[str] | str | None) -> str:
    if value is None:
        return "(no answer)"
    if isinstance(value, list):
        return ", ".join(value)
    return value


def make_clarify_tools(cfg: ClarifyConfig | None = None) -> list:
    """Build the ``ask_user_question`` core tool bound to ``cfg``."""
    ccfg = cfg or ClarifyConfig()

    @tool
    def ask_user_question(questions: list[Question]) -> str:
        """Ask the user 1-4 clarifying questions with 2-4 options each when a
        task is ambiguous or underspecified. Use this before proceeding on
        unclear requirements — not for things you can infer from context.
        Each question may allow selecting multiple options (multi_select)."""
        if not (1 <= len(questions) <= ccfg.max_questions):
            return (
                f"Invalid ask_user_question call: expected 1-{ccfg.max_questions} "
                f"questions, got {len(questions)}. Retry with a valid number of questions."
            )
        for q in questions:
            if not (2 <= len(q.options) <= ccfg.max_options):
                return (
                    f"Invalid ask_user_question call: question '{q.header}' must have "
                    f"2-{ccfg.max_options} options, got {len(q.options)}. Retry with a "
                    "valid number of options."
                )

        # Imported lazily so a stubbed ``app.graph.interrupts.interrupt`` (tests /
        # monkeypatch) and the F02 contract stay the single source of truth.
        from app.graph.interrupts import request_ask_user_question as raise_ask

        resp = raise_ask([q.model_dump() for q in questions])
        action = (resp.action or "").strip()

        if not action or action == "__best_effort__":
            lines = [f"- {q.header}: {q.options[0].label}" for q in questions]
            return "No human responded — proceeding with recommended defaults:\n" + "\n".join(lines)

        answers = resp.payload.get("answers", {})
        lines = [f"- {q.header}: {_format_answer(answers.get(q.header))}" for q in questions]
        return "\n".join(lines)

    return [ask_user_question]
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_clarify.py -v`
Expected: PASS (all tests)

- [ ] **Step 5: Commit**

```bash
git add app/clarify/tools.py tests/test_clarify.py
git commit -m "feat: implement ask_user_question tool"
```

---

### Task 5: Registration in `build_local_registry`

**Files:**
- Modify: `app/tools/bootstrap.py` (import at line 19-24, registration block after the webfetch block at line ~74)
- Test: `tests/test_clarify.py` (append)

**Interfaces:**
- Consumes: `app.clarify.tools.make_clarify_tools` (Task 4), `app.core.config.load_clarify_config` (Task 2).
- Produces: qualified tool name `"clarify:ask_user_question"` present in `ToolRegistry` when enabled.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_clarify.py
def test_bootstrap_registers_clarify_tool():
    from langgraph.store.memory import InMemoryStore

    from app.tools.bootstrap import build_local_registry

    registry = build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "clarify:ask_user_question" in names


def test_bootstrap_skips_clarify_tool_when_disabled(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from app.tools import bootstrap

    monkeypatch.setattr(
        bootstrap, "load_clarify_config", lambda: ClarifyConfig(enabled=False)
    )
    registry = bootstrap.build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "clarify:ask_user_question" not in names
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_clarify.py -k bootstrap -v`
Expected: FAIL — `assert "clarify:ask_user_question" in names` fails (empty/not present)

- [ ] **Step 3: Write minimal implementation**

In `app/tools/bootstrap.py`, add to the import block (line 19-24):

```python
from app.core.config import (
    load_clarify_config,
    load_fs_config,
    load_handoff_config,
    load_shell_config,
    load_webfetch_config,
)
```

Add the registration block directly after the webfetch block (after line 74, before the shell block):

```python
    # ask_user_question: register under "clarify" (core tool), gated by the
    # per-agent clarify_policy.yaml `enabled` flag (off → tool unregistered).
    ccfg = profile.load_clarify_config() if profile is not None else load_clarify_config()
    if ccfg.enabled:
        from app.clarify.tools import make_clarify_tools

        for t in make_clarify_tools(ccfg):
            registry.register(t, "clarify")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_clarify.py -v`
Expected: PASS (all tests)

- [ ] **Step 5: Commit**

```bash
git add app/tools/bootstrap.py tests/test_clarify.py
git commit -m "feat: register ask_user_question tool in build_local_registry"
```

---

### Task 6: Core-tool wiring on shipped agents + subagent-exclusion regression test

**Files:**
- Modify: `app/agents/default/tool_policy.yaml`
- Modify: `app/agents/researcher/tool_policy.yaml`
- Modify: `app/agents/researcher_docker/tool_policy.yaml`
- Test: `tests/test_clarify.py` (append)

**Interfaces:**
- Consumes: `app.subagents.orchestrator.resolve_child_allowed` (existing), `app.core.agent_profiles.get_agent_profile`/`get_subagent_profile` (existing).
- Produces: nothing new — config-only task plus a regression test.

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_clarify.py
def test_clarify_tool_is_core_for_all_shipped_agents():
    from app.core.agent_profiles import get_agent_profile

    for agent_id in ("default", "researcher", "researcher_docker"):
        policy = get_agent_profile(agent_id).load_tool_policy()
        assert "clarify:ask_user_question" in policy["core_tools"], agent_id


def test_clarify_tool_excluded_from_subagents_by_rights_intersection():
    from app.core.agent_profiles import get_subagent_profile
    from app.subagents.orchestrator import resolve_child_allowed
    from app.tools.bootstrap import build_local_registry
    from langgraph.store.memory import InMemoryStore

    registry = build_local_registry(InMemoryStore())
    # Even if the parent's rights include the tool, a child that never
    # requests it in its own .agent.md must not inherit it.
    parent_rights = {"clarify:ask_user_question", "rag:search_rag"}
    for subagent_id in ("scout", "reflector", "solver"):
        child_policy = get_subagent_profile(subagent_id).load_tool_policy()
        allowed = resolve_child_allowed(registry, child_policy, parent_rights)
        assert "clarify:ask_user_question" not in allowed, subagent_id
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_clarify.py -k "core_for_all_shipped or excluded_from_subagents" -v`
Expected: FAIL on `test_clarify_tool_is_core_for_all_shipped_agents` (`AssertionError: default` — not yet in `core_tools`). The exclusion test should already PASS (nothing requests it yet) — confirms the omission-based exclusion works before any wiring happens.

- [ ] **Step 3: Write minimal implementation**

Add `"clarify:ask_user_question"` to `core_tools:` in each of the three files. E.g. `app/agents/default/tool_policy.yaml`:

```yaml
core_tools:
  - "rag:search_rag"
  - "rag:search_skills"
  - "rag:load_skill_ref"
  - "memory:save_memory"
  - "tasks:write_todos"
  - "tasks:update_todo"
  - "handoff:request_handoff"
  - "webfetch:web_fetch"
  - "clarify:ask_user_question"
  - "subagent:spawn_subagent"
  - "subagent:dispatch_subagents"
  - "fs:read_file"
  - "fs:grep"
  - "fs:glob_files"
```

Same addition (after `"handoff:request_handoff"`, before `"fs:read_file"`) in `app/agents/researcher/tool_policy.yaml` and `app/agents/researcher_docker/tool_policy.yaml` (neither has a `webfetch:web_fetch`/`subagent:*` line, so it lands directly after `"handoff:request_handoff"`).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_clarify.py -v`
Expected: PASS (all tests)

- [ ] **Step 5: Commit**

```bash
git add app/agents/default/tool_policy.yaml app/agents/researcher/tool_policy.yaml app/agents/researcher_docker/tool_policy.yaml tests/test_clarify.py
git commit -m "feat: make ask_user_question a core tool on all shipped agents"
```

---

### Task 7: REPL rendering — `render_interactive` branch for `ASK_USER_QUESTION`

**Files:**
- Modify: `app/graph/interrupts.py` (new branch in `render_interactive`, line 110-131; new helper function)
- Test: `tests/test_interrupts.py` (append)

**Interfaces:**
- Consumes: `InterruptKind.ASK_USER_QUESTION` (Task 3), `req.payload["questions"]` shape (list of `Question.model_dump()` dicts).
- Produces: `render_interactive` returns `InterruptResponse(action="answered", payload={"answers": {...}}, source="human")` for this kind. Answer values are `list[str]` (selected labels, 1+ entries) or `str` starting with `"Other: "` (free text).

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_interrupts.py
def _clarify_request(multi_select=False):
    return InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="clarify",
        payload={
            "questions": [
                {
                    "header": "Auth method",
                    "question": "Which auth method?",
                    "options": [
                        {"label": "OAuth", "description": ""},
                        {"label": "API key", "description": ""},
                    ],
                    "multi_select": multi_select,
                }
            ]
        },
    )


def test_render_interactive_ask_user_question_single_select(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "1")
    resp = render_interactive(_clarify_request())
    assert resp.action == "answered"
    assert resp.payload["answers"]["Auth method"] == ["OAuth"]


def test_render_interactive_ask_user_question_multi_select(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "1,2")
    resp = render_interactive(_clarify_request(multi_select=True))
    assert resp.payload["answers"]["Auth method"] == ["OAuth", "API key"]


def test_render_interactive_ask_user_question_blank_defaults_to_first_option(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "")
    resp = render_interactive(_clarify_request())
    assert resp.payload["answers"]["Auth method"] == ["OAuth"]


def test_render_interactive_ask_user_question_freetext_is_other(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *a: "SAML please")
    resp = render_interactive(_clarify_request())
    assert resp.payload["answers"]["Auth method"] == "Other: SAML please"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_interrupts.py -k render_interactive_ask_user_question -v`
Expected: FAIL — blank/`"1"` input currently falls through the generic permission branch, so `resp.payload` stays `{}` and `resp.action` is not `"answered"`.

- [ ] **Step 3: Write minimal implementation**

In `app/graph/interrupts.py`, restructure `render_interactive` (replace lines 110-131) to dispatch on kind before the generic fallback:

```python
def render_interactive(req: InterruptRequest, console: "Console | None" = None) -> InterruptResponse:
    """Render an interrupt request at an interactive terminal and collect a decision.

    ``console`` is a ``rich.Console`` (optional); falls back to builtin ``input()``.
    """
    if req.kind == InterruptKind.ASK_USER_QUESTION:
        return _render_ask_user_question(req, console)

    prompt = _format_prompt(req)
    if console is not None:
        console.print(prompt)
        raw = console.input("[bold yellow]Decision:[/bold yellow] ").strip()
    else:
        print(prompt)
        raw = input("Decision: ").strip()

    if req.kind == InterruptKind.HANDOFF:
        # Handoff: the whole line is the operator's authored reply.
        return InterruptResponse(action=raw or "", source="human")

    # Permission/validation: map the typed answer to an option, default on blank.
    choice = raw.lower() or (req.default_action or "deny")
    if req.options and choice not in req.options:
        choice = req.default_action or req.options[-1]
    return InterruptResponse(action=choice, source="human")


def _render_ask_user_question(
    req: InterruptRequest, console: "Console | None" = None
) -> InterruptResponse:
    """One question at a time: numbered options, comma-separated for multi-select,
    blank defaults to the first option, any non-numeric line is free-text "Other"."""
    say = console.print if console is not None else print
    ask = (lambda p: console.input(p)) if console is not None else input

    answers: dict[str, list[str] | str] = {}
    for q in req.payload.get("questions", []):
        header = q["header"]
        options = q["options"]
        say(f"\n[bold yellow]?[/bold yellow] {q['question']}" if console else f"\n? {q['question']}")
        for i, opt in enumerate(options, 1):
            desc = f" — {opt['description']}" if opt.get("description") else ""
            say(f"  {i}. {opt['label']}{desc}")
        raw = ask(f"{header} [1-{len(options)}, blank=1, or type free text]: ").strip()

        if not raw:
            answers[header] = [options[0]["label"]]
            continue

        tokens = [t.strip() for t in raw.split(",")]
        if all(t.isdigit() and 1 <= int(t) <= len(options) for t in tokens):
            answers[header] = [options[int(t) - 1]["label"] for t in tokens]
        else:
            answers[header] = f"Other: {raw}"

    return InterruptResponse(action="answered", payload={"answers": answers}, source="human")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_interrupts.py -v`
Expected: PASS (all existing + 4 new tests)

- [ ] **Step 5: Commit**

```bash
git add app/graph/interrupts.py tests/test_interrupts.py
git commit -m "feat: render ask_user_question interrupts in the REPL"
```

---

### Task 8: TUI `QuestionModal` + wiring in `_approve`/`_approve_cross`

**Files:**
- Modify: `app/tui/modals.py` (new `QuestionModal` class, module docstring update)
- Modify: `app/tui/app.py` (modal-class selection in `_approve`, line 1049-1070)
- Test: `tests/test_tui.py` (append)

**Interfaces:**
- Consumes: `InterruptKind.ASK_USER_QUESTION` (Task 3), same `req.payload["questions"]` shape as Task 7.
- Produces: `app.tui.modals.QuestionModal(req: InterruptRequest)` — a `ModalScreen[InterruptResponse]` that dismisses with `InterruptResponse(action="answered", payload={"answers": {...}}, source="human")`, same contract as Task 7's REPL rendering (both consumed identically by `app/clarify/tools.py`).

- [ ] **Step 1: Write the failing test**

```python
# append to tests/test_tui.py
async def test_question_modal_single_select_submit_dismisses_with_answer():
    from app.tui.modals import QuestionModal

    req = InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="clarify",
        payload={
            "questions": [
                {
                    "header": "Auth method",
                    "question": "Which auth method?",
                    "options": [
                        {"label": "OAuth", "description": ""},
                        {"label": "API key", "description": ""},
                    ],
                    "multi_select": False,
                }
            ]
        },
    )
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(QuestionModal(req))

        app.run_worker(push_and_wait())
        await pilot.pause()

        from textual.widgets import Button, RadioSet

        radio_set = app.screen.query_one(RadioSet)
        radio_set.action_toggle_button()  # select the first (focused) RadioButton
        await pilot.pause()
        submit = app.screen.query_one("#question-submit", Button)
        for _ in range(10):
            if submit.region:
                break
            await pilot.pause()
        submit.press()
        await pilot.pause()

        assert result["value"].action == "answered"
        assert result["value"].payload["answers"]["Auth method"] == ["OAuth"]


async def test_question_modal_escape_answers_with_first_options():
    from app.tui.modals import QuestionModal

    req = InterruptRequest(
        kind=InterruptKind.ASK_USER_QUESTION,
        reason="clarify",
        payload={
            "questions": [
                {
                    "header": "Auth method",
                    "question": "Which auth method?",
                    "options": [
                        {"label": "OAuth", "description": ""},
                        {"label": "API key", "description": ""},
                    ],
                    "multi_select": False,
                }
            ]
        },
    )
    app = DeepAgentTUI(_FakeRunner())
    async with app.run_test() as pilot:
        await pilot.pause()
        result: dict = {}

        async def push_and_wait():
            result["value"] = await app.push_screen_wait(QuestionModal(req))

        app.run_worker(push_and_wait())
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()

        assert result["value"].action == "answered"
        assert result["value"].payload["answers"]["Auth method"] == ["OAuth"]
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_tui.py -k question_modal -v`
Expected: FAIL with `ImportError: cannot import name 'QuestionModal'`

- [ ] **Step 3: Write minimal implementation**

In `app/tui/modals.py`, add imports (`RadioSet`, `RadioButton`, `Checkbox`) and the new class at the end of the file:

```python
from textual.widgets import Button, Checkbox, Input, RadioButton, RadioSet, Static
```

(replaces the existing `from textual.widgets import Button, Input, Static` line)

```python
class QuestionModal(ModalScreen[InterruptResponse]):
    """Render an ``ASK_USER_QUESTION`` :class:`InterruptRequest` as N questions,
    each a :class:`RadioSet` (single-select) or a set of :class:`Checkbox`es
    (multi-select), plus a free-text "Other" input. Dismisses with
    ``InterruptResponse(action="answered", payload={"answers": {...}})`` — the
    same contract ``render_interactive``'s ``_render_ask_user_question`` produces
    for the REPL, so ``app/clarify/tools.py`` handles both identically.

    Esc answers every question with its first (recommended) option rather than
    blocking — mirrors the tool's own headless best-effort fallback.
    """

    BINDINGS = [
        Binding("escape", "cancel", "Use defaults", show=False),
    ]

    def __init__(self, req: InterruptRequest) -> None:
        super().__init__()
        self.req = req
        self.questions: list[dict] = list(req.payload.get("questions", []))

    def compose(self) -> ComposeResult:
        with Vertical(id="modal"):
            yield Static("⏸  clarifying question(s)", id="title", classes="modal-title")
            for q in self.questions:
                yield Static(q["question"], classes="question-text")
                if q.get("multi_select"):
                    for opt in q["options"]:
                        yield Checkbox(opt["label"], id=f"q-{q['header']}-opt-{opt['label']}")
                else:
                    with RadioSet(id=f"radioset-{q['header']}"):
                        for opt in q["options"]:
                            yield RadioButton(opt["label"], id=f"q-{q['header']}-opt-{opt['label']}")
                yield Input(placeholder="Other (free text)…", id=f"other-{q['header']}")
            yield Static("Enter/click Submit · Esc uses recommended defaults", classes="modal-hint")
            with Horizontal(classes="modal-actions"):
                yield Button("Submit", id="question-submit", variant="primary")

    def on_mount(self) -> None:
        radio_sets = self.query(RadioSet)
        if radio_sets:
            radio_sets.first().focus()

    def _collect_answers(self) -> dict[str, list[str] | str]:
        answers: dict[str, list[str] | str] = {}
        for q in self.questions:
            header = q["header"]
            other = self.query_one(f"#other-{header}", Input).value.strip()
            if other:
                answers[header] = f"Other: {other}"
                continue
            if q.get("multi_select"):
                selected = [
                    opt["label"]
                    for opt in q["options"]
                    if self.query_one(f"#q-{header}-opt-{opt['label']}", Checkbox).value
                ]
                answers[header] = selected or [q["options"][0]["label"]]
            else:
                radio_set = self.query_one(f"#radioset-{header}", RadioSet)
                pressed = radio_set.pressed_button
                label = pressed.label.plain if pressed is not None else q["options"][0]["label"]
                answers[header] = [label]
        return answers

    def action_cancel(self) -> None:
        answers = {q["header"]: [q["options"][0]["label"]] for q in self.questions}
        self.dismiss(InterruptResponse(action="answered", payload={"answers": answers}, source="human"))

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if (event.button.id or "") == "question-submit":
            self.dismiss(
                InterruptResponse(action="answered", payload={"answers": self._collect_answers()}, source="human")
            )
```

In `app/tui/app.py`, update the import (line 46) and `_approve` (line 1049-1070):

```python
from app.tui.modals import ApprovalModal, QuestionModal
```

```python
    async def _approve(self, req: InterruptRequest) -> InterruptResponse:
        """The interrupt renderer: push a modal, await the human's choice, then return
        focus to the input so Up/Down + scroll work again immediately after (and
        between approvals in a multi-step turn)."""
        # Don't leave the slash-command popup open behind the modal — it would capture
        # Up/Down after the modal closes (the user-reported "popup + modal" freeze).
        self._hide_suggestions()
        modal_cls = QuestionModal if req.kind == InterruptKind.ASK_USER_QUESTION else ApprovalModal
        modal = modal_cls(req)
        # Track it so a stopped/errored turn can pop it: push_screen_wait shields the
        # modal from this turn's cancellation, so without cleanup it would orphan on the
        # stack and disable every nav/scroll binding (check_action gates on ModalScreen).
        self._approval_modal = modal
        try:
            result = await self.push_screen_wait(modal)
            # Dismissed normally (button/Esc) → already popped, nothing to clean up.
            self._approval_modal = None
            return result
        finally:
            try:
                self.query_one(ChatInput).focus()
            except Exception:  # noqa: BLE001 — input not mounted / shutting down
                pass
```

(`_approval_modal` is typed `"ApprovalModal | None"` at line 114 — widen it to `"ApprovalModal | QuestionModal | None"`.)

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_tui.py -v`
Expected: PASS (all existing + 2 new tests)

- [ ] **Step 5: Commit**

```bash
git add app/tui/modals.py app/tui/app.py tests/test_tui.py
git commit -m "feat: add QuestionModal for ask_user_question in the TUI"
```

---

### Task 9: Full-suite verification + mypy

**Files:** none (verification only)

- [ ] **Step 1: Run the full test suite**

Run: `uv run pytest -q`
Expected: All tests PASS, no regressions in `test_handoff.py`, `test_webfetch.py`, `test_interrupts.py`, `test_tui.py`, `test_tui_snapshots.py`.

- [ ] **Step 2: Run mypy**

Run: `uv run mypy .`
Expected: No new errors introduced by `app/clarify/`, `app/graph/interrupts.py`, `app/tui/modals.py`, `app/tui/app.py`, `app/core/config.py`, `app/core/agent_profiles.py`, `app/tools/bootstrap.py`.

- [ ] **Step 3: Manual smoke test — headless**

Run: `python -m app.cli.chat_once --user smoketest --agent default --message "Ask me which of A or B I prefer before doing anything else." --json`
Expected: JSON output includes a completed turn (no hang); if the model actually calls `ask_user_question`, the reply reflects the best-effort default answer, not a raw sentinel or traceback.

- [ ] **Step 4: Manual smoke test — TUI**

Run: `python -m app.main --user smoketest --agent default`
Type a message that should prompt a clarifying question (e.g. "Set up auth for my app"). Confirm the `QuestionModal` renders, a selection + Submit resumes the turn with the answer visible in the transcript, and Esc resumes with the first-option defaults without hanging.

- [ ] **Step 5: Commit** (only if smoke tests revealed fixes)

```bash
git add -A
git commit -m "fix: address issues found during ask_user_question smoke testing"
```

---

## Self-Review Notes

- **Spec coverage:** every locked decision in the spec maps to a task — models/config (Tasks 1-2), interrupt plumbing (Task 3), tool logic incl. headless default (Task 4), registration (Task 5), core-tool + subagent exclusion (Task 6), REPL (Task 7), TUI (Task 8), verification (Task 9).
- **No placeholders:** every step has complete, runnable code; no "TBD"/"similar to Task N".
- **Type consistency:** `Question`/`QuestionOption` (Task 1) flow unchanged through Task 4 (`ask_user_question(questions: list[Question])`) and Task 3 (`request_ask_user_question` takes plain `list[dict]`, produced via `q.model_dump()` in Task 4 — never passed as typed models across that boundary, keeping `interrupts.py` free of a `clarify` import, matching how `request_permission` takes plain dicts). The `payload["answers"]` shape (`dict[str, list[str] | str]`) is identical across Task 4 (consumer), Task 7 (REPL producer), and Task 8 (TUI producer).
- **Out of scope (per spec):** no changes to `render_non_interactive`, `TurnRunner`, `main.py`'s resume loop, or `queue/worker.py` — verified none of the 9 tasks touch those files.
