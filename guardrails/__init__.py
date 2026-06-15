from guardrails.backends import make_backend
from guardrails.evaluator import GuardrailEvaluator
from guardrails.models import (
    AnyBackendConfig,
    BackendConfig,
    GuardrailDecision,
    LocalClassifierConfig,
    PolicyConfig,
    PolicyRule,
)
from guardrails.nodes import make_input_guard_node, make_output_guard_node
from guardrails.policy_loader import load_policies


def route_after_input_guard(state) -> str:
    if state.get("guardrail_blocked"):
        return "__guardrail_blocked__"
    return "agent"


__all__ = [
    "make_backend",
    "GuardrailEvaluator",
    "AnyBackendConfig",
    "BackendConfig",
    "LocalClassifierConfig",
    "GuardrailDecision",
    "PolicyConfig",
    "PolicyRule",
    "make_input_guard_node",
    "make_output_guard_node",
    "load_policies",
    "route_after_input_guard",
]
