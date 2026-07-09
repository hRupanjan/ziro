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
