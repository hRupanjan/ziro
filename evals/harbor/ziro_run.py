"""What the Harbor adapter runs inside a task container, as pure functions.

Kept free of any ``harbor`` import so the unit tests run in the repo venv.
"""

from __future__ import annotations

import shlex
from collections.abc import Mapping

# Inside the container. /logs/agent is synced back to the host trial dir, so the
# whole ziro home (checkpoints of the parent and every child thread) comes back
# with the trial and report.py can read it.
LOGS = "/logs/agent"
ZIRO_HOME = f"{LOGS}/ziro-home"
WHEELS = "/installed-agent/wheels"
TIERS = ("PLANNING", "EXECUTION", "FAST_EXECUTION")
# Providers whose key and model env vars follow <STEM>_API_KEY / <STEM>_MODEL, and the
# one host each needs during the agent phase (restrict_network.py allows only that).
API_HOSTS = {"anthropic": "api.anthropic.com", "openai": "api.openai.com", "openrouter": "openrouter.ai"}
PROVIDERS = tuple(API_HOSTS)


def split_model(model_name: str) -> tuple[str, str]:
    """Harbor's ``-m provider/model`` into ziro's (provider, model) pair.

    The provider is everything before the first slash, so
    ``openrouter/anthropic/claude-x`` keeps ``anthropic/claude-x`` as the model.
    """
    provider, sep, model = model_name.partition("/")
    if not sep or not model or provider not in PROVIDERS:
        raise ValueError(
            f"model must be <provider>/<model> with provider in {PROVIDERS}, got {model_name!r}"
        )
    return provider, model


def ziro_env(model_name: str, host_env: Mapping[str, str]) -> dict[str, str]:
    """Env that pins ONE model for the parent and every subagent tier.

    Every bundled subagent's ``model:`` is a tier token, so pinning the provider
    default plus all three tiers leaves no other model to resolve to.
    """
    provider, model = split_model(model_name)
    stem = provider.upper()
    key = f"{stem}_API_KEY"
    if not host_env.get(key):
        raise ValueError(f"{key} is not set on the host")
    env = {
        "ZIRO_HOME": ZIRO_HOME,
        "ZIRO_LLM_PROVIDER": provider,
        key: host_env[key],
        f"{stem}_MODEL": model,
    }
    env.update({f"{stem}_{tier}_MODEL": model for tier in TIERS})
    return env


def settings_overlay(subagents: bool) -> str:
    """User-layer ``agents/coder/settings.yaml``; deep-merged over the bundled one."""
    return "" if subagents else "subagents:\n  enabled: false\n"


def install_command(wheel_names: list[str], python: str) -> str:
    # `uv tool install` takes one package: the CLI wheel (`ziro-*`), the rest via --with.
    cli = [w for w in wheel_names if w.startswith("ziro-")]
    if len(cli) != 1:
        raise ValueError(f"expected one ziro-*.whl, got {wheel_names}")
    wheels = shlex.quote(f"{WHEELS}/{cli[0]}") + "".join(
        f" --with {shlex.quote(f'{WHEELS}/{w}')}" for w in wheel_names if w != cli[0]
    )
    return (
        "set -euo pipefail; "
        'export PATH="$HOME/.local/bin:$PATH"; '
        "command -v uv >/dev/null || curl -LsSf https://astral.sh/uv/install.sh | sh; "
        # uv-managed Python, isolated from the task's own interpreter and packages.
        f"uv tool install --force --python {shlex.quote(python)} {wheels}; "
        "ziro --help >/dev/null"
    )


def run_command(subagents: bool) -> str:
    """Run one headless turn in the task's working directory.

    The instruction arrives in ``$ZIRO_INSTRUCTION`` (no quoting of task text).
    A non-zero exit (3 = step limit) must not stop the verifier from grading
    whatever the agent left behind, so the exit code is recorded, not raised.
    """
    overlay = settings_overlay(subagents)
    write_overlay = (
        f'mkdir -p "$ZIRO_HOME/agents/coder" && printf %s {shlex.quote(overlay)} '
        '> "$ZIRO_HOME/agents/coder/settings.yaml"; '
        if overlay
        else ""
    )
    return (
        'export PATH="$HOME/.local/bin:$PATH"; '
        f'mkdir -p "$ZIRO_HOME"; {write_overlay}'
        'ziro --user eval --flavour development --mode auto -p "$ZIRO_INSTRUCTION" --json '
        f"> {LOGS}/ziro.json 2> {LOGS}/ziro.stderr.txt; "
        f"echo $? > {LOGS}/exit_code; true"
    )
