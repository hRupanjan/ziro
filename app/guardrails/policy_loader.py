from pathlib import Path

import yaml

from app.guardrails.models import PolicyConfig

_POLICY_FILE = "guardrails_policy.yaml"


def load_policies(path: str | Path | None = None) -> PolicyConfig:
    path = Path(path) if path is not None else Path(_POLICY_FILE)
    if not path.exists():
        return PolicyConfig()
    with path.open() as f:
        data = yaml.safe_load(f) or {}
    # Add default type discriminator to each named backend entry if missing.
    for cfg in (data.get("backends") or {}).values():
        if isinstance(cfg, dict):
            cfg.setdefault("type", "openai")
    return PolicyConfig(**data)
