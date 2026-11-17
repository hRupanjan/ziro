"""F53 task 1: the sandbox package skeleton and the ``template`` backend.

The template backend is today's ``sandbox_launcher`` code, moved out of
``ziro.tools.shell._spawn_shell`` with no change in behaviour: the launcher
prefix, the ``bash -lc`` shim and the child environment stay identical.
"""

from __future__ import annotations

import asyncio
import os
import shlex

import pytest

from ziro.sandbox.backends.template import TemplateBackend
from ziro.sandbox.models import SandboxPolicy
from ziro.sandbox.select import resolve_backend
from ziro.tools.shell_models import ShellConfig

# The launcher strings the existing launcher tests use (tests/test_shell.py,
# tests/test_shell_sandbox_scratch.py, tests/test_plugin_pr6_fb12_security.py),
# plus a template that interpolates nothing.
_LAUNCHERS = [
    "wsl -e bash -lc",
    "docker run --rm --network none -v {workdir}:/work -v {scratch}:/scratch -w /work {image}",
    "docker run --rm --network none -v {workdir}:{workdir} -w {cwd} {image}",
    "/usr/bin/python3 /tmp/stub_launcher.py",
]


@pytest.mark.parametrize("launcher", _LAUNCHERS)
def test_template_argv_identical_to_today(launcher, tmp_path):
    root = tmp_path / "workspace"
    scratch = str(tmp_path / "scratch")
    cwd = str(root / "sub")
    env = {"PATH": "/usr/bin:/bin"}
    backend = TemplateBackend(launcher, "ziro-pdf:latest")

    wrapped = backend.wrap(
        ["bash", "-lc", "echo hi"],
        SandboxPolicy(),
        root=root,
        cwd=cwd,
        scratch=scratch,
        env=env,
    )

    formatted = launcher.format(
        workdir=root, cwd=cwd, image="ziro-pdf:latest", scratch=scratch
    )
    assert wrapped.argv == [
        *shlex.split(formatted, posix=os.name != "nt"),
        "bash",
        "-lc",
        "echo hi",
    ]
    assert wrapped.env == env


def test_template_available_is_ok_and_launcher_defined():
    backend = TemplateBackend("wsl -e bash -lc", None)
    assert backend.name == "template"
    availability = backend.available()
    assert availability.ok is True
    assert availability.gaps == ("launcher-defined",)


def test_template_ready_is_ok(tmp_path):
    backend = TemplateBackend("wsl -e bash -lc", None)
    availability = asyncio.run(
        backend.ready(SandboxPolicy(), root=tmp_path, scratch="", env={})
    )
    assert availability.ok is True


def test_select_resolves_the_template_backend():
    cfg = ShellConfig(
        enabled=True,
        mode="sandbox",
        sandbox_launcher="wsl -e bash -lc",
        sandbox_image="ziro-pdf:latest",
    )
    backend = resolve_backend(cfg)
    assert isinstance(backend, TemplateBackend)
    assert backend.name == "template"
    assert backend.image == "ziro-pdf:latest"


def test_select_resolves_the_srt_backend_for_a_config_without_a_launcher():
    from ziro.sandbox.backends.srt import SrtBackend

    cfg = ShellConfig(enabled=True, mode="sandbox")
    backend = resolve_backend(cfg)
    assert isinstance(backend, SrtBackend)
    assert backend.name == "srt"


def test_policy_defaults():
    policy = SandboxPolicy()
    assert policy.write_roots == ()
    assert policy.deny_write == ()
    assert policy.deny_read == ()
    assert policy.network == "off"
    assert policy.allowed_domains == ()
