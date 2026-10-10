"""F28 — first-run onboarding & session pickers.

Torch-free, config-free foundations: the user env layer (~/.ziro/.env), the
users registry, the threads index, and the pure launch-flow decision function.
Nothing in this package may import ``ziro.core.config`` (it freezes env vars
into module constants at import — the wizard must run first)."""
