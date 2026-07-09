from ziro.guardrails.evaluator import GuardrailEvaluator
from ziro.guardrails.models import (
    AnyBackendConfig,
    BackendConfig,
    GuardrailBackend,
    GuardrailDecision,
    LocalClassifierConfig,
    PolicyConfig,
    PolicyRule,
)
from ziro.guardrails.nodes import make_input_guard_node, make_output_guard_node
from ziro.guardrails.policy_loader import load_policies


def route_after_input_guard(state) -> str:
    if state.get("guardrail_blocked"):
        return "__guardrail_blocked__"
    return "agent"


__all__ = [
    "GuardrailEvaluator",
    "AnyBackendConfig",
    "BackendConfig",
    "GuardrailBackend",
    "LocalClassifierConfig",
    "GuardrailDecision",
    "PolicyConfig",
    "PolicyRule",
    "make_input_guard_node",
    "make_output_guard_node",
    "load_policies",
    "route_after_input_guard",
]
