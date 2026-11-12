"""Limit the agent phase of exported Harbor tasks to the model API host (plus Langfuse).

SWE-bench tasks leave the network public, so an agent can download the upstream fix
(newer releases on PyPI, the fix commit on GitHub) instead of writing it. This adds

    [agent]
    network_mode = "allowlist"
    allowed_hosts = ["<model API host>"]

to every task.toml under a dataset dir. When LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY
are set, the Langfuse host is allowed too, so trials keep their traces (run it with the
same env file as `harbor run`). A task this script restricted earlier is re-pointed. Only the agent phase changes: image setup and
the agent install keep their network, and the verifier phase falls back to the task's
own policy.

    harbor download swebench-verified -o jobs/datasets
    uv run --env-file .env python -m evals.harbor.restrict_network jobs/datasets/swebench-verified --provider openrouter
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from pathlib import Path

from evals.harbor.ziro_run import API_HOSTS, langfuse_host

_AGENT = re.compile(r"(?m)^\[agent\][ \t]*$")


def restrict(text: str, hosts: list[str]) -> str:
    """task.toml text with the agent phase on an allowlist of ``hosts``.

    Refuses a task that already sets an agent network policy, so a stricter policy
    the task author chose is never loosened."""
    agent = tomllib.loads(text).get("agent", {})
    if "network_mode" in agent or "allowed_hosts" in agent:
        raise ValueError("task already sets an agent network policy")
    lines = f'network_mode = "allowlist"\nallowed_hosts = {json.dumps(hosts)}\n'
    m = _AGENT.search(text)
    out = text[: m.end()] + "\n" + lines + text[m.end() + 1 :] if m else text.rstrip("\n") + "\n\n[agent]\n" + lines
    assert tomllib.loads(out)["agent"]["allowed_hosts"] == hosts  # the edit parsed as intended
    return out


def rehost(text: str, hosts: list[str]) -> str:
    """task.toml text whose agent allowlist, set earlier by this script, becomes ``hosts``.

    Refuses an allowlist naming a host this script never adds, so a task author's own
    policy is never rewritten."""
    agent = tomllib.loads(text).get("agent", {})
    ours = set(API_HOSTS.values()) | set(hosts)
    if agent.get("network_mode") != "allowlist" or not set(agent.get("allowed_hosts", ())) <= ours:
        raise ValueError("task sets an agent network policy this script did not write")
    m = _AGENT.search(text)
    assert m  # an [agent] table parsed above
    end = re.compile(r"(?m)^\[").search(text, m.end())
    stop = end.start() if end else len(text)
    body = re.sub(r"(?m)^allowed_hosts = .*$", f"allowed_hosts = {json.dumps(hosts)}", text[m.end():stop], count=1)
    out = text[: m.end()] + body + text[stop:]
    assert tomllib.loads(out)["agent"]["allowed_hosts"] == hosts  # the edit parsed as intended
    return out


def main() -> None:
    p = argparse.ArgumentParser(description="Limit the agent phase of exported Harbor tasks to the model API host.")
    p.add_argument("dataset_dir", type=Path)
    p.add_argument("--provider", required=True, choices=sorted(API_HOSTS))
    args = p.parse_args()
    hosts = [API_HOSTS[args.provider]]
    if lf := langfuse_host(os.environ):
        hosts.append(lf)
    tasks = sorted(args.dataset_dir.glob("*/task.toml"))
    if not tasks:
        sys.exit(f"no */task.toml under {args.dataset_dir}")
    done = skipped = 0
    for path in tasks:
        text = path.read_text()
        agent = tomllib.loads(text).get("agent", {})
        if agent.get("network_mode") == "allowlist" and agent.get("allowed_hosts") == hosts:
            skipped += 1  # already restricted by an earlier run of this script
            continue
        path.write_text(rehost(text, hosts) if "network_mode" in agent else restrict(text, hosts))
        done += 1
    print(f"restricted {done} task(s) to {hosts}, {skipped} already restricted")


if __name__ == "__main__":
    main()
