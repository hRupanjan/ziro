from langchain_core.messages import AIMessage, RemoveMessage

from agent.state import AgentState
from guardrails.evaluator import GuardrailEvaluator
from guardrails.models import PolicyRule


def _refusal_for_rule(rules: list[PolicyRule], category: str) -> str:
    for rule in rules:
        if rule.name == category:
            return rule.refusal_message.strip()
    return "I'm unable to process that request."


def make_input_guard_node(evaluator: GuardrailEvaluator):
    def input_guard(state: AgentState) -> dict:
        last = state["messages"][-1]
        text = last.content if isinstance(last.content, str) else str(last.content)
        blocked, reason, category = evaluator.evaluate_input(text)
        if blocked:
            refusal = _refusal_for_rule(evaluator._policies.input_rules, category)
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
            refusal = _refusal_for_rule(evaluator._policies.output_rules, category)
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
