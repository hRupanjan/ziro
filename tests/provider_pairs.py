"""Model choices shared by the runner and REPL lifecycle tests."""

import pytest

model_choices = pytest.mark.parametrize(
    "active, model, explicit, expected",
    [
        ("opencode-zen", "claude-sonnet-5", None, "opencode-zen"),
        ("opencode-zen", "gpt-5", None, "opencode-zen"),
        ("opencode-zen", "vendor/slug", None, "opencode-zen"),
        ("my-proxy", "claude-x", None, "my-proxy"),
        ("opencode-zen", "claude-x", "anthropic", "anthropic"),
        ("anthropic", "claude-x", "opencode-zen", "opencode-zen"),
        ("anthropic", "gpt-4o", None, "openai"),
        ("openai", "vendor/slug", None, "openrouter"),
        ("openrouter", "claude-x", None, "anthropic"),
        ("openai", "unknown", None, "openai"),
    ],
)
