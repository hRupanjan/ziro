"""Things a new install tells or runs that have to exist."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import ziro
import ziro_cli
from ziro.capabilities.manager import _hf_download_cmd
from ziro.capabilities.models import ModelArtifact
from ziro.core.agent_profiles import AGENTS_DIR
from ziro.webfetch.models import WebFetchConfig


def test_the_model_download_command_runs(tmp_path: Path) -> None:
    cmd = _hf_download_cmd(ModelArtifact(kind="hf", ref="org/model", dest="m.gguf", include="m.gguf"), tmp_path)
    split = cmd.index("download") + 1
    assert cmd[split:] == ["org/model", "--include", "m.gguf", "--local-dir", str(tmp_path)]
    done = subprocess.run([*cmd[:split], "--help"], capture_output=True, text=True, check=False, timeout=60)
    assert done.returncode == 0 and "--local-dir" in done.stdout


def test_no_message_names_a_command_that_does_not_exist() -> None:
    for package in (ziro, ziro_cli):
        for f in Path(package.__path__[0]).rglob("*.py"):
            assert not re.search(r"ziro capability add|\"huggingface-cli\"", f.read_text(encoding="utf-8")), f


def test_shipped_prompts_do_not_assume_an_operating_system() -> None:
    for f in AGENTS_DIR.glob("*/settings.yaml"):
        assert "cmd.exe" not in f.read_text(encoding="utf-8"), f


def test_web_fetch_names_ziro() -> None:
    assert "https://ziro-agent.com" in WebFetchConfig().user_agent
