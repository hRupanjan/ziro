"""Harbor installed agent that runs ziro headless in a task container.

    harbor run -p jobs/datasets/swebench-verified -a evals.harbor.ziro_agent:ZiroAgent \\
        -m anthropic/<model> --ak subagents=false

See evals/harbor/README.md.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

from harbor.agents.installed.base import BaseInstalledAgent, with_prompt_template
from harbor.agents.options import InstalledAgentOptions
from harbor.environments.base import BaseEnvironment
from harbor.models.agent.context import AgentContext

from evals.harbor import ziro_run

REPO = Path(__file__).resolve().parents[2]
_wheels: Path | None = None  # built once per Harbor process, shared by every trial


def _build_wheels() -> Path:
    """Wheels of this checkout, so a run measures the branch, not PyPI."""
    global _wheels
    if _wheels is None:
        out = Path(tempfile.mkdtemp(prefix="ziro-wheels-"))
        subprocess.run(
            ["uv", "build", "--all-packages", "--wheel", "-q", "-o", str(out)],
            cwd=REPO, check=True,
        )
        _wheels = out
    return _wheels


class ZiroOptions(InstalledAgentOptions):
    subagents: bool = True  # false: the coder runs with subagents disabled
    code: Literal["off", "mixed", "only"] = "off"  # the coder's `code.mode`: tools called from Python (F60)
    python: str = "3.12"  # uv-managed interpreter ziro runs on in the container
    # true: skip the closed-network check, for a benchmark whose tasks need the network
    # (some Terminal-Bench tasks install packages). Never for SWE-bench.
    open_network: bool = False
    # seconds the agent is told it has (ZIRO_TIME_BUDGET); 0 = off. Set it a few
    # minutes under the task's agent timeout so it can wrap up before the kill.
    time_budget: float = 0
    # true: tell the agent to plan with `planner` when the task is unclear, code, then review with `reviewer`
    # and fix its findings (ziro_run.WORKFLOW_NOTE). Needs subagents on.
    workflow: bool = False


class ZiroAgent(BaseInstalledAgent):
    options_model = ZiroOptions

    @staticmethod
    def name() -> str:
        return "ziro"

    @property
    def _opts(self) -> ZiroOptions:
        return self.options if isinstance(self.options, ZiroOptions) else ZiroOptions()

    def get_version_command(self) -> str | None:
        return 'export PATH="$HOME/.local/bin:$PATH"; uv tool list | grep "^ziro "'

    async def install(self, environment: BaseEnvironment) -> None:
        await self.ensure_system_dependencies(environment, ("curl",))
        wheels = _build_wheels()
        await self.exec_as_root(environment, command=f"mkdir -p {ziro_run.WHEELS}")
        names = sorted(p.name for p in wheels.glob("*.whl"))
        for name in names:
            await self._upload_agent_owned_file(environment, wheels / name, f"{ziro_run.WHEELS}/{name}")
        await self.exec_as_agent(environment, command=ziro_run.install_command(
            names, self._opts.python, self._opts.code))
        uploads = ziro_run.model_uploads(ziro_run.host_hub_cache(os.environ))
        dirs = " ".join(shlex.quote(d) for d in sorted({t.rsplit("/", 1)[0] for _, t in uploads}))
        await self.exec_as_root(environment, command=f"mkdir -p {dirs}")
        for src, target in uploads:
            await self._upload_agent_owned_file(environment, src, target)
        # fails the install if a file did not land, rather than a run without memory
        await self.exec_as_agent(environment, command=" && ".join(f"test -s {shlex.quote(t)}" for _, t in uploads))

    @with_prompt_template
    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        if not self.model_name:
            raise ValueError("pass -m <provider>/<model>")
        env = ziro_run.ziro_env(self.model_name, os.environ)
        if not self._opts.open_network:
            # Probed inside the agent phase, so it sees the policy ziro will run under.
            probe = await self.exec_as_agent(environment, command=ziro_run.probe_command())
            if leaks := ziro_run.reachable_leak_hosts(probe.stdout or ""):
                raise RuntimeError(
                    f"network is open during the agent phase ({', '.join(leaks)} reachable), so "
                    "the agent could download the answer. Run from a dataset restricted with "
                    "`python -m evals.harbor.restrict_network`, or pass --ak open_network=true "
                    "for a benchmark that needs the network."
                )
        if self._opts.workflow and not self._opts.subagents:
            raise ValueError("workflow=true needs subagents on")
        if self._opts.time_budget > 0:
            env["ZIRO_TIME_BUDGET"] = f"{self._opts.time_budget:g}"
        env["ZIRO_INSTRUCTION"] = ziro_run.task_text(
            instruction, network_closed=not self._opts.open_network, workflow=self._opts.workflow
        )
        await self.exec_as_agent(environment, command=ziro_run.run_command(
            self._opts.subagents, self._opts.code), env=env)
