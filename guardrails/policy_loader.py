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
    # Backward compat: YAML written before the type discriminator was added
    if "backend" in data and isinstance(data["backend"], dict):
        data["backend"].setdefault("type", "openai")
    return PolicyConfig(**data)
