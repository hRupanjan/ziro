from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Mapping, cast

from ziro.guardrails.models import GuardrailDecision, PolicyConfig, PolicyRule
from ziro.usage import background_call

if TYPE_CHECKING:
    from ziro.guardrails.models import GuardrailBackend
    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener


class GuardrailEvaluator:
    def __init__(self, policies: PolicyConfig, backends: "dict[str, GuardrailBackend]") -> None:
        self._policies = policies
        self._backends = backends

    @classmethod
    def from_policies(
        cls,
        policies: PolicyConfig,
        extra_backends: "Mapping[str, GuardrailBackend] | None" = None,
        secret_store: "SecretStore | None" = None,
        on_usage: "UsageListener | None" = None,
    ) -> GuardrailEvaluator:
        """``extra_backends`` (monorepo phase 3) are consumer-supplied backend
        OBJECTS keyed by rule-backend name — merged over the config-built ones so
        an injected object wins a name clash."""
        from ziro.guardrails.backends import make_backend

        built: "dict[str, GuardrailBackend]" = {
            name: cast("GuardrailBackend", make_backend(cfg, secret_store=secret_store, on_usage=on_usage))
            for name, cfg in policies.backends.items()
        }
        if extra_backends:
            built.update(extra_backends)
        return cls(policies, built)

    def evaluate_input(self, text: str) -> tuple[bool, str, str]:
        return self._run_rules(text, self._policies.input_rules)

    def evaluate_output(self, text: str) -> tuple[bool, str, str]:
        return self._run_rules(text, self._policies.output_rules)

    def _run_one_group(
        self, text: str, backend: "GuardrailBackend", group: list[PolicyRule], thread_id: str | None,
    ) -> tuple[bool, str, str]:
        inputs = [backend.prepare_input(r, text) for r in group]
        with background_call(thread_id):
            decisions: list[GuardrailDecision] = backend.batch(inputs)
        for rule, decision in zip(group, decisions):
            if rule.severity == "block" and not decision.allowed:
                return True, decision.reason, rule.name
        return False, "", ""

    def _run_rules(self, text: str, rules: list[PolicyRule]) -> tuple[bool, str, str]:
        enabled = [r for r in rules if r.enabled]
        if not enabled:
            return False, "", ""

        # Group rules that share a backend — same-backend rules run in one batch call.
        # Preserve declaration order: backend groups processed in first-appearance order.
        backend_groups: dict[str, tuple["GuardrailBackend", list[PolicyRule]]] = {}
        for rule in enabled:
            if rule.backend not in backend_groups:
                backend = self._backends.get(rule.backend)
                if backend is None:
                    return True, f"Unknown backend '{rule.backend}' for rule '{rule.name}'", "config_error"
                backend_groups[rule.backend] = (backend, [])
            backend_groups[rule.backend][1].append(rule)

        # Forward just the id. Copying the graph context would stream judge output into the chat.
        from ziro.llm.usage_handler import running_thread_id

        thread_id = running_thread_id()
        groups = list(backend_groups.values())

        if len(groups) == 1:
            backend, group = groups[0]
            try:
                return self._run_one_group(text, backend, group, thread_id)
            except Exception as exc:
                return True, f"Guardrail backend error: {exc}", "backend_error"

        # Multiple backends: run concurrently, report first block in declaration order.
        with ThreadPoolExecutor(max_workers=len(groups)) as executor:
            futures = [
                executor.submit(self._run_one_group, text, backend, group, thread_id)
                for backend, group in groups
            ]

        for future in futures:
            try:
                blocked, reason, rule_name = future.result()
                if blocked:
                    return True, reason, rule_name
            except Exception as exc:
                return True, f"Guardrail backend error: {exc}", "backend_error"

        return False, "", ""
