"""Harbor installed agent that runs ziro headless in a task container.

    harbor run -d swebench-verified -a evals.harbor.ziro_agent:ZiroAgent \\
        -m anthropic/<model> --ak subagents=false

See evals/harbor/README.md.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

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
    python: str = "3.12"  # uv-managed interpreter ziro runs on in the container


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
        await self.exec_as_agent(environment, command=ziro_run.install_command(names, self._opts.python))

    @with_prompt_template
    async def run(self, instruction: str, environment: BaseEnvironment, context: AgentContext) -> None:
        if not self.model_name:
            raise ValueError("pass -m <provider>/<model>")
        env = ziro_run.ziro_env(self.model_name, os.environ)
        env["ZIRO_INSTRUCTION"] = instruction
        await self.exec_as_agent(environment, command=ziro_run.run_command(self._opts.subagents), env=env)
