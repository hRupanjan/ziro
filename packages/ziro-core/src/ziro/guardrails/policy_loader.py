from pathlib import Path

import yaml

from ziro.guardrails.models import PolicyConfig

_POLICY_FILE = "guardrails_policy.yaml"


def load_policies(path: str | Path | None = None, overrides: dict | None = None) -> PolicyConfig:
    """Load ``guardrails_policy.yaml`` → ``PolicyConfig``.

    ``overrides`` (flavour-core, Task A3) is merged onto the parsed dict —
    ``{**data, **overrides}`` — **including** the missing-file branch (``data``
    starts as ``{}`` there too), so a flavour can turn a guardrail feature on
    even when no file exists on disk. ``None``/``{}`` (no active flavour) leaves
    behaviour byte-identical to before this parameter.
    """
    path = Path(path) if path is not None else Path(_POLICY_FILE)
    data: dict = {}
    if path.exists():
        with path.open() as f:
            data = yaml.safe_load(f) or {}
    if overrides:
        data = {**data, **overrides}
    # Add default type discriminator to each named backend entry if missing.
    for cfg in (data.get("backends") or {}).values():
        if isinstance(cfg, dict):
            cfg.setdefault("type", "openai")
    return PolicyConfig(**data)
