"""Tests for the ask_user_question clarifying-question tool (app/clarify/)."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from ziro.clarify.models import ClarifyConfig, Question, QuestionOption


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


import os
import tempfile


def test_load_clarify_config_missing_file_yields_defaults():
    from ziro.core.config import load_clarify_config

    cfg = load_clarify_config("definitely_missing_clarify_policy.yaml")
    assert isinstance(cfg, ClarifyConfig)
    assert cfg.enabled is True


def test_load_clarify_config_reads_file():
    from ziro.core.config import load_clarify_config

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
    from ziro.core.agent_profiles import get_agent_profile

    profile = get_agent_profile("researcher")
    cfg = profile.load_clarify_config()
    assert isinstance(cfg, ClarifyConfig)


# ---- ask_user_question tool tests (Task 4) ----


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
    from ziro.clarify.tools import make_clarify_tools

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

    monkeypatch.setattr("ziro.graph.interrupts.interrupt", fake_interrupt)
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert captured["kind"] == "ask_user_question"
    assert out == "- Auth method: OAuth"


def test_ask_user_question_formats_multi_select_answer(monkeypatch):
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "answered", "payload": {"answers": {"Auth method": ["OAuth", "API key"]}}},
    )
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert out == "- Auth method: OAuth, API key"


def test_ask_user_question_formats_other_freetext_answer(monkeypatch):
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "answered", "payload": {"answers": {"Auth method": "Other: SAML"}}},
    )
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert out == "- Auth method: Other: SAML"


def test_ask_user_question_headless_best_effort_default(monkeypatch):
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
        lambda payload: {"action": "__best_effort__", "source": "policy"},
    )
    tool = _get_clarify_tool()
    out = tool.invoke({"questions": _questions_payload()})
    assert out.startswith("No human responded — proceeding with recommended defaults:")
    assert "- Auth method: OAuth" in out  # first option of the question


def test_ask_user_question_headless_blank_action_treated_as_best_effort(monkeypatch):
    monkeypatch.setattr(
        "ziro.graph.interrupts.interrupt",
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


def test_ask_user_question_max_questions_config_cannot_widen_past_schema_ceiling():
    cfg = ClarifyConfig(max_questions=20)  # misconfigured — should not widen past 4
    tool = _get_clarify_tool(cfg)
    five_questions = _questions_payload() * 5
    for i, q in enumerate(five_questions):
        q["header"] = f"Q{i}"
    out = tool.invoke({"questions": five_questions})
    assert "4" in out and "question" in out.lower()


def test_ask_user_question_rejects_too_many_options_per_config(monkeypatch):
    monkeypatch.setattr("ziro.graph.interrupts.interrupt", lambda payload: {"action": "answered", "payload": {"answers": {}}})
    cfg = ClarifyConfig(max_options=2)
    tool = _get_clarify_tool(cfg)
    questions = _questions_payload()
    questions[0]["options"].append({"label": "SAML", "description": ""})
    out = tool.invoke({"questions": questions})
    assert "2" in out and "option" in out.lower()


# ---- bootstrap registration tests (Task 5) ----


def test_bootstrap_registers_clarify_tool():
    from langgraph.store.memory import InMemoryStore

    from ziro.tools.bootstrap import build_local_registry

    registry = build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "clarify:ask_user_question" in names


def test_bootstrap_skips_clarify_tool_when_disabled(monkeypatch):
    from langgraph.store.memory import InMemoryStore

    from ziro.tools import bootstrap

    monkeypatch.setattr(
        bootstrap, "load_clarify_config", lambda: ClarifyConfig(enabled=False)
    )
    registry = bootstrap.build_local_registry(InMemoryStore())
    names = [d.qualified_name for d in registry.all_descriptors()]
    assert "clarify:ask_user_question" not in names


# ---- core-tool wiring tests (Task 6) ----


def test_clarify_tool_is_core_for_all_shipped_agents():
    from ziro.core.agent_profiles import get_agent_profile

    for agent_id in ("default", "researcher", "researcher_docker"):
        policy = get_agent_profile(agent_id).load_tool_policy()
        assert "clarify:ask_user_question" in policy["core_tools"], agent_id


def test_clarify_tool_excluded_from_subagents_by_rights_intersection():
    from ziro.core.agent_profiles import get_subagent_profile
    from ziro.subagents.orchestrator import resolve_child_allowed
    from ziro.tools.bootstrap import build_local_registry
    from langgraph.store.memory import InMemoryStore

    registry = build_local_registry(InMemoryStore())
    # Even if the parent's rights include the tool, a child that never
    # requests it in its own .agent.md must not inherit it.
    parent_rights = {"clarify:ask_user_question", "rag:search_rag"}
    for subagent_id in ("scout", "reflector", "solver"):
        child_policy = get_subagent_profile(subagent_id).load_tool_policy()
        allowed = resolve_child_allowed(registry, child_policy, parent_rights)
        assert "clarify:ask_user_question" not in allowed, subagent_id
