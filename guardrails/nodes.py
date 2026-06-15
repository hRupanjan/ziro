import random

from langchain_core.messages import AIMessage, RemoveMessage

from agent.state import AgentState
from guardrails.evaluator import GuardrailEvaluator
from guardrails.models import PolicyConfig


class _SafeDict(dict):
    """dict subclass that leaves unknown {key} placeholders intact."""
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _refusal_for_rule(policies: PolicyConfig, category: str, reason: str = "") -> str:
    all_rules = policies.input_rules + policies.output_rules
    pool: list[str] = []
    for rule in all_rules:
        if rule.name == category:
            pool = rule.refusal_templates if rule.refusal_templates else [rule.refusal_message]
            break
    if not pool:
        pool = policies.default_refusal_templates or ["I'm unable to process that request."]
    msg = random.choice(pool)
    return msg.format_map(_SafeDict(category=category, reason=reason))


def make_input_guard_node(evaluator: GuardrailEvaluator):
    def input_guard(state: AgentState) -> dict:
        last = state["messages"][-1]
        text = last.content if isinstance(last.content, str) else str(last.content)
        blocked, reason, category = evaluator.evaluate_input(text)
        if blocked:
            refusal = _refusal_for_rule(evaluator._policies, category, reason)
            return {
                "messages": [AIMessage(content=refusal)],
                "guardrail_blocked": True,
                "guardrail_reason": reason,
                "guardrail_category": category,
            }
        return {
            "guardrail_blocked": False,
            "guardrail_reason": "",
            "guardrail_category": "",
        }

    return input_guard


def make_output_guard_node(evaluator: GuardrailEvaluator):
    def output_guard(state: AgentState) -> dict:
        last = state["messages"][-1]
        text = last.content if isinstance(last.content, str) else str(last.content)
        blocked, reason, category = evaluator.evaluate_output(text)
        if blocked:
            refusal = _refusal_for_rule(evaluator._policies, category, reason)
            msg_id: str = last.id or ""
            return {
                "messages": [RemoveMessage(id=msg_id), AIMessage(content=refusal)],
                "guardrail_blocked": True,
                "guardrail_reason": reason,
                "guardrail_category": category,
            }
        return {
            "guardrail_blocked": False,
            "guardrail_reason": "",
            "guardrail_category": "",
        }

    return output_guard
