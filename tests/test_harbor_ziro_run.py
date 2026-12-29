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


def test_only_a_fully_closed_probe_passes():
    closed = "\n".join(f"{u} 000" for u in zr.LEAK_HOSTS)
    assert zr.reachable_leak_hosts(closed) == []
    one_open = closed.replace(f"{zr.LEAK_HOSTS[2]} 000", f"{zr.LEAK_HOSTS[2]} 200")
    assert zr.reachable_leak_hosts(one_open) == [zr.LEAK_HOSTS[2]]


@pytest.mark.parametrize("output", ["", "garbage", "\n".join(f"{u} nocurl" for u in zr.LEAK_HOSTS)])
def test_a_probe_that_proves_nothing_counts_as_open(output):
    assert zr.reachable_leak_hosts(output) == list(zr.LEAK_HOSTS)


def test_probe_command_reports_every_host(tmp_path):
    """Run the real command with a stub curl that cannot connect (exit 7, prints 000)."""
    (tmp_path / "curl").write_text('#!/bin/sh\nprintf 000; exit 7\n')
    (tmp_path / "curl").chmod(0o755)
    out = subprocess.run(["bash", "-c", zr.probe_command()], capture_output=True, text=True,
                         env={"PATH": f"{tmp_path}:/usr/bin:/bin"}, check=True).stdout
    assert zr.reachable_leak_hosts(out) == []


def test_langfuse_keys_go_in_only_when_tracing_is_on():
    on = {"OPENROUTER_API_KEY": "k", "LANGFUSE_PUBLIC_KEY": "pk", "LANGFUSE_SECRET_KEY": "sk"}
    env = zr.ziro_env("openrouter/x/y", on)
    assert (env["LANGFUSE_PUBLIC_KEY"], env["LANGFUSE_SECRET_KEY"]) == ("pk", "sk")
    assert zr.langfuse_host(on) == "cloud.langfuse.com"  # ziro's default host
    assert zr.langfuse_host({**on, "LANGFUSE_HOST": "https://lf.example:3000/"}) == "lf.example"
    half = {"OPENROUTER_API_KEY": "k", "LANGFUSE_PUBLIC_KEY": "pk"}
    assert "LANGFUSE_PUBLIC_KEY" not in zr.ziro_env("openrouter/x/y", half)
    assert zr.langfuse_host(half) is None


def test_openrouter_host_routing_goes_in_only_for_openrouter():
    host = {"OPENROUTER_API_KEY": "k", "ANTHROPIC_API_KEY": "k", "OPENROUTER_PROVIDER": '{"ignore": ["Cohere"]}'}
    assert zr.ziro_env("openrouter/x/y", host)["OPENROUTER_PROVIDER"] == '{"ignore": ["Cohere"]}'
    assert "OPENROUTER_PROVIDER" not in zr.ziro_env("anthropic/claude-x", host)


def test_the_task_says_the_network_is_closed_only_when_it_is():
    assert zr.task_text("Fix it.", network_closed=True) == "Fix it." + zr.OFFLINE_NOTE
    assert "no internet access" in zr.OFFLINE_NOTE
    assert zr.task_text("Fix it.", network_closed=False) == "Fix it."


def test_workflow_note_follows_the_offline_note_only_when_asked():
    assert zr.task_text("Fix it.", network_closed=True, workflow=True) == (
        "Fix it." + zr.OFFLINE_NOTE + zr.WORKFLOW_NOTE
    )
    assert zr.task_text("Fix it.", network_closed=False, workflow=True) == "Fix it." + zr.WORKFLOW_NOTE
    assert "`planner`" in zr.WORKFLOW_NOTE and "`reviewer`" in zr.WORKFLOW_NOTE
    assert "skip this step" in zr.WORKFLOW_NOTE  # the planner is the agent's call


def _fake_model(hub, model, rev="abc123"):
    folder = hub / ("models--" + model.replace("/", "--"))
    (folder / "refs").mkdir(parents=True)
    (folder / "refs" / "main").write_text(rev)
    for name in zr.HF_FILES:
        blob = folder / "blobs" / name.replace("/", "_")
        blob.parent.mkdir(parents=True, exist_ok=True)
        blob.write_text(name)
        link = folder / "snapshots" / rev / name
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(blob)


def test_model_uploads_copy_resolved_files_in_hub_layout(tmp_path):
    for model in zr.HF_MODELS:
        _fake_model(tmp_path, model)
    uploads = zr.model_uploads(tmp_path)
    assert len(uploads) == len(zr.HF_MODELS) * (1 + len(zr.HF_FILES))
    assert all(not src.is_symlink() for src, _ in uploads)
    targets = {t for _, t in uploads}
    assert f"{zr.HF_HOME}/hub/models--sentence-transformers--all-MiniLM-L6-v2/snapshots/abc123/onnx/model.onnx" in targets
    assert f"{zr.HF_HOME}/hub/models--cross-encoder--ms-marco-MiniLM-L-6-v2/refs/main" in targets


def test_a_missing_model_is_refused_before_the_container_runs(tmp_path):
    _fake_model(tmp_path, zr.HF_MODELS[0])
    with pytest.raises(FileNotFoundError, match="ms-marco"):
        zr.model_uploads(tmp_path)


def test_container_points_ziro_at_the_copied_models():
    assert zr.ziro_env("openrouter/x/y", {"OPENROUTER_API_KEY": "k"})["HF_HOME"] == zr.HF_HOME


@pytest.mark.parametrize("code", ["mixed", "only"])
def test_the_code_arm_sets_the_mode_and_installs_the_interpreter(code):
    import yaml

    assert yaml.safe_load(zr.settings_overlay(True, code)) == {"code": {"mode": code}}
    assert yaml.safe_load(zr.settings_overlay(False, code)) == {"subagents": {"enabled": False}, "code": {"mode": code}}
    assert f"mode: {code}" in zr.run_command(True, code)
    wheels = ["ziro-1.0-py3-none-any.whl", "ziro_core-1.0-py3-none-any.whl"]
    assert f"'{zr.WHEELS}/ziro-1.0-py3-none-any.whl[code]' --with " in zr.install_command(wheels, "3.12", code)


def test_without_the_code_arm_nothing_about_code_is_sent():
    wheels = ["ziro-1.0-py3-none-any.whl", "ziro_core-1.0-py3-none-any.whl"]
    assert zr.settings_overlay(True, "off") == ""
    assert "[code]" not in zr.install_command(wheels, "3.12", "off")
    assert zr.run_command(True, "off") == zr.run_command(True)
