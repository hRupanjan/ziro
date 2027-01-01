"""What the Harbor adapter runs inside a task container, as pure functions.

Kept free of any ``harbor`` import so the unit tests run in the repo venv.
"""

from __future__ import annotations

import os
import shlex
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urlsplit

# Inside the container. /logs/agent is synced back to the host trial dir, so the
# whole ziro home (checkpoints of the parent and every child thread) comes back
# with the trial and report.py can read it.
LOGS = "/logs/agent"
ZIRO_HOME = f"{LOGS}/ziro-home"
WHEELS = "/installed-agent/wheels"
# ziro's local models (embeddings and the search reranker, see ziro._hf_bootstrap). The
# agent phase cannot reach huggingface.co, so they are copied in from the host's cache;
# with both present ziro runs them offline and memory search works.
HF_HOME = "/installed-agent/hf"
HF_MODELS = ("sentence-transformers/all-MiniLM-L6-v2", "cross-encoder/ms-marco-MiniLM-L-6-v2")
HF_FILES = ("tokenizer.json", "onnx/model.onnx")
TIERS = ("PLANNING", "EXECUTION", "FAST_EXECUTION")
# Providers whose key and model env vars follow <STEM>_API_KEY / <STEM>_MODEL, and the
# one host each needs during the agent phase (restrict_network.py allows only that).
API_HOSTS = {"anthropic": "api.anthropic.com", "openai": "api.openai.com", "openrouter": "openrouter.ai"}
PROVIDERS = tuple(API_HOSTS)
# Tracing: ziro uploads to Langfuse only when both keys are set; the host defaults as in
# ziro.core.config. Passed through so trials trace, and allowlisted by restrict_network.py.
LANGFUSE_VARS = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST")
LANGFUSE_DEFAULT_HOST = "https://cloud.langfuse.com"


def langfuse_host(host_env: Mapping[str, str]) -> str | None:
    """Hostname ziro would send traces to, or None when tracing is off."""
    if not (host_env.get("LANGFUSE_PUBLIC_KEY") and host_env.get("LANGFUSE_SECRET_KEY")):
        return None
    return urlsplit(host_env.get("LANGFUSE_HOST") or LANGFUSE_DEFAULT_HOST).hostname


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
        "HF_HOME": HF_HOME,  # the models install() copied in
        "ZIRO_LLM_PROVIDER": provider,
        key: host_env[key],
        f"{stem}_MODEL": model,
    }
    env.update({f"{stem}_{tier}_MODEL": model for tier in TIERS})
    if provider == "openrouter" and host_env.get("OPENROUTER_PROVIDER"):
        env["OPENROUTER_PROVIDER"] = host_env["OPENROUTER_PROVIDER"]  # host routing, see the README
    if langfuse_host(host_env):
        env.update({k: host_env[k] for k in LANGFUSE_VARS if host_env.get(k)})
    return env


def host_hub_cache(host_env: Mapping[str, str]) -> Path:
    """The host's Hugging Face hub cache, with the standard env overrides."""
    if host_env.get("HUGGINGFACE_HUB_CACHE"):
        return Path(host_env["HUGGINGFACE_HUB_CACHE"])
    return Path(host_env.get("HF_HOME") or Path.home() / ".cache" / "huggingface") / "hub"


def model_uploads(hub: Path) -> list[tuple[Path, str]]:
    """(host file, container path) for every file ziro loads from each model.

    Snapshot files are symlinks into blobs/, so each is resolved and copied as a plain
    file under the same hub layout (refs/main plus snapshots/<rev>/...).
    """
    out: list[tuple[Path, str]] = []
    for model in HF_MODELS:
        folder = "models--" + model.replace("/", "--")
        ref = hub / folder / "refs" / "main"
        if not ref.is_file():
            raise FileNotFoundError(
                f"{model} is not in the host's Hugging Face cache ({hub}). Run ziro once on "
                "this machine (it downloads it), then retry."
            )
        rev = ref.read_text().strip()
        dest = f"{HF_HOME}/hub/{folder}"
        out.append((ref, f"{dest}/refs/main"))
        for name in HF_FILES:
            src = hub / folder / "snapshots" / rev / name
            if not src.exists():
                raise FileNotFoundError(f"{src} is missing; run ziro once on this machine, then retry.")
            out.append((Path(os.path.realpath(src)), f"{dest}/snapshots/{rev}/{name}"))
    return out


# Hosts an agent must not reach during an eval: where SWE-bench answers live (newer
# releases on PyPI, fix commits on GitHub). Any of them answering means the task's
# network is open, so the run measures search, not the harness.
LEAK_HOSTS = ("https://pypi.org", "https://files.pythonhosted.org", "https://github.com",
              "https://raw.githubusercontent.com")


def probe_command() -> str:
    """One line per leak host: ``<url> <http code>``; ``000`` means unreachable.
    curl is installed by the adapter; without it every host prints ``nocurl`` and so
    counts as reachable: the probe fails closed."""
    urls = " ".join(shlex.quote(u) for u in LEAK_HOSTS)
    return (
        f"for u in {urls}; do "
        'if command -v curl >/dev/null; then c=$(curl -s -o /dev/null -m 8 -w "%{http_code}" "$u"); '
        'else c=nocurl; fi; echo "$u ${c:-000}"; done; true'
    )


def reachable_leak_hosts(probe_output: str) -> list[str]:
    """The leak hosts that answered (any HTTP code but 000). An unparsable line
    counts as reachable: if the probe cannot prove the network is closed, refuse."""
    seen: dict[str, str] = {}
    for line in probe_output.splitlines():
        url, _, code = line.strip().rpartition(" ")
        if url in LEAK_HOSTS:
            seen[url] = code
    return [u for u in LEAK_HOSTS if seen.get(u, "?") != "000"]


# Appended to the task when the probe proved the network closed. Without it DeepSeek V4.1
# Flash spent ~30 of 50 minutes of one trial probing mirrors, proxies and caches for the
# upstream fix, which is model noise in a harness comparison. Both arms get the same text.
OFFLINE_NOTE = (
    "\n\nNote: this environment has no internet access, apart from your model API. The fix "
    "is not available anywhere on this machine or in the repository history. Write it "
    "yourself from the code in the repository."
)


# Appended with `--ak workflow=true`: plan (optional, the agent decides), code, review, fix,
# driven by the prompt alone. The planner is optional because on 16263 it cost ~3 min and
# changed nothing (it wrote down the same misreading); no A/B has shown it helps.
# In hard5 v2/v3 django__django-16263 failed twice on a wrong reading of the issue that
# the agent's own tests confirmed; this arm checks whether a planner that pins the
# expected behaviour from existing tests, and a reviewer pass, change that.
WORKFLOW_NOTE = (
    "\n\nWork in this order:\n"
    "1. If the right behaviour or approach is not clear from the task, spawn the "
    "`planner` subagent with it. It reads the code and the existing tests and returns a "
    "plan and the expected behaviour. Follow it, unless the code shows it is wrong. If "
    "the task is clear, skip this step and start on it directly.\n"
    "2. Implement the plan yourself and run the tests that cover the change.\n"
    "3. Spawn the `reviewer` subagent on the finished diff. Give it the task, and the "
    "planner's expected behaviour if you used it.\n"
    "4. If the reviewer says fix-first, fix each finding that holds, run the tests "
    "again, and finish. Do not ask for a second review."
)


def task_text(instruction: str, network_closed: bool, workflow: bool = False) -> str:
    """The instruction ziro receives: the task, plus OFFLINE_NOTE when the network is
    closed, plus WORKFLOW_NOTE for the plan-code-review arm."""
    return instruction + (OFFLINE_NOTE if network_closed else "") + (WORKFLOW_NOTE if workflow else "")


def settings_overlay(subagents: bool, code: str = "off") -> str:
    """User-layer ``agents/coder/settings.yaml``; deep-merged over the bundled one."""
    return ("" if subagents else "subagents:\n  enabled: false\n") + (
        "" if code == "off" else f"code:\n  mode: {code}\n")


def install_command(wheel_names: list[str], python: str, code: str = "off") -> str:
    # `uv tool install` takes one package: the CLI wheel (`ziro-*`), the rest via --with.
    cli = [w for w in wheel_names if w.startswith("ziro-")]
    if len(cli) != 1:
        raise ValueError(f"expected one ziro-*.whl, got {wheel_names}")
    extra = "" if code == "off" else "[code]"  # without the interpreter the setting would do nothing
    wheels = shlex.quote(f"{WHEELS}/{cli[0]}{extra}") + "".join(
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


def run_command(subagents: bool, code: str = "off") -> str:
    """Run one headless turn in the task's working directory.

    The instruction arrives in ``$ZIRO_INSTRUCTION`` (no quoting of task text).
    A non-zero exit (3 = step limit) must not stop the verifier from grading
    whatever the agent left behind, so the exit code is recorded, not raised.
    """
    overlay = settings_overlay(subagents, code)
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
