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
        enabled = [r for r in rules if r.enabled]
        if not enabled:
            return False, "", ""

        # Each backend can override how inputs are prepared.
        # LocalClassifierRunnable.prepare_input() passes raw text.
        # Fallback _build_prompt() wraps text in rule-evaluation context for LLMs.
        inputs = [
            self._backend.prepare_input(r, text)  # type: ignore[attr-defined]
            if hasattr(self._backend, "prepare_input")
            else _build_prompt(r, text)
            for r in enabled
        ]

        try:
            decisions: list[GuardrailDecision] = self._backend.batch(inputs)
        except Exception as exc:
            # Fail-closed: backend error blocks the request rather than passing it through.
            return True, f"Guardrail backend error: {exc}", "backend_error"

        for rule, decision in zip(enabled, decisions):
            if rule.severity == "block" and not decision.allowed:
                return True, decision.reason, rule.name
        return False, "", ""
