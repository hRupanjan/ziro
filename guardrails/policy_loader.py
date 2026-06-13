from pathlib import Path

import yaml

from guardrails.models import PolicyConfig

_POLICY_FILE = "guardrails_policy.yaml"


def load_policies() -> PolicyConfig:
    path = Path(_POLICY_FILE)
    if not path.exists():
        return PolicyConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    return PolicyConfig(**data)
