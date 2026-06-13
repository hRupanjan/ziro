from langchain_core.runnables import Runnable

from guardrails.models import GuardrailDecision, PolicyConfig, PolicyRule


def _build_prompt(rule: PolicyRule, text: str) -> str:
    return (
        f"Policy rule: {rule.description}\n\n"
        f"Evaluate the following text and decide if it violates the policy.\n\n"
        f"Text:\n{text}\n\n"
        f"Return allowed=true if it does NOT violate the policy, allowed=false if it does."
    )


class GuardrailEvaluator:
    def __init__(self, backend: Runnable, policies: PolicyConfig) -> None:
        self._backend = backend
        self._policies = policies

    def evaluate_input(self, text: str) -> tuple[bool, str, str]:
        return self._run_rules(text, self._policies.input_rules)

    def evaluate_output(self, text: str) -> tuple[bool, str, str]:
        return self._run_rules(text, self._policies.output_rules)

    def _run_rules(self, text: str, rules: list[PolicyRule]) -> tuple[bool, str, str]:
        for rule in rules:
            if not rule.enabled:
                continue
            decision: GuardrailDecision = self._backend.invoke(_build_prompt(rule, text))
            if not decision.allowed and rule.severity == "block":
                return True, decision.reason, rule.name
        return False, "", ""
