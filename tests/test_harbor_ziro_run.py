"""evals/harbor/ziro_run.py: the commands and env the Harbor adapter sends into a task container."""

import importlib.util
import subprocess
from pathlib import Path

import pytest

_PATH = Path(__file__).resolve().parents[1] / "evals" / "harbor" / "ziro_run.py"
_spec = importlib.util.spec_from_file_location("ziro_run", _PATH)
assert _spec and _spec.loader
zr = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(zr)


def test_one_model_pins_the_parent_and_every_tier():
    env = zr.ziro_env("anthropic/claude-x", {"ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "leak"})
    assert env["ZIRO_LLM_PROVIDER"] == "anthropic"
    assert {env[k] for k in ("ANTHROPIC_MODEL", "ANTHROPIC_PLANNING_MODEL",
                             "ANTHROPIC_EXECUTION_MODEL", "ANTHROPIC_FAST_EXECUTION_MODEL")} == {"claude-x"}
    assert "OPENAI_API_KEY" not in env  # only the run's own provider key goes in
    assert env["ZIRO_HOME"].startswith(zr.LOGS)  # the home syncs back with the trial


def test_openrouter_keeps_the_vendor_prefix_in_the_model():
    env = zr.ziro_env("openrouter/anthropic/claude-x", {"OPENROUTER_API_KEY": "k"})
    assert env["OPENROUTER_EXECUTION_MODEL"] == "anthropic/claude-x"


@pytest.mark.parametrize("name", ["claude-x", "bedrock/claude-x", "anthropic/"])
def test_a_model_ziro_cannot_pin_is_refused(name):
    with pytest.raises(ValueError):
        zr.ziro_env(name, {"ANTHROPIC_API_KEY": "k"})


def test_a_missing_key_is_refused_before_the_container_runs():
    with pytest.raises(ValueError, match="ANTHROPIC_API_KEY"):
        zr.ziro_env("anthropic/claude-x", {})


@pytest.mark.parametrize("subagents", [True, False])
def test_run_command_writes_the_overlay_only_when_subagents_are_off(tmp_path, subagents):
    """Run the real command with a stub `ziro` on PATH: the overlay lands where the
    user layer is read, the exit code is recorded, and the shell still exits 0."""
    bin_dir = tmp_path / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "ziro").write_text('#!/bin/sh\necho "$@" "$ZIRO_INSTRUCTION"; exit 3\n')
    (bin_dir / "ziro").chmod(0o755)
    logs = tmp_path / "logs"
    logs.mkdir()
    cmd = zr.run_command(subagents).replace(zr.LOGS, str(logs))
    home = tmp_path / "home"
    proc = subprocess.run(["bash", "-c", cmd], env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin",
                          "ZIRO_HOME": str(home), "ZIRO_INSTRUCTION": "fix it's bug"})
    assert proc.returncode == 0
    assert (logs / "exit_code").read_text().strip() == "3"
    assert "--mode auto -p fix it's bug --json" in (logs / "ziro.json").read_text()
    overlay = home / "agents" / "coder" / "settings.yaml"
    assert overlay.exists() is (not subagents)
    if not subagents:
        assert overlay.read_text() == "subagents:\n  enabled: false\n"
