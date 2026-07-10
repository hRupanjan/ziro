"""Config-load security invariants (advisory R1/R2/R4) — validate.py."""

import pytest

from ziro.fs.models import FsConfig
from ziro.permissions.models import PermissionPolicy
from ziro.permissions.validate import InsecureAgentConfig, validate_agent_security


class _Prof:
    def __init__(self, perm, fs, agent_id="t"):
        self._perm, self._fs, self.agent_id = perm, fs, agent_id

    def load_permissions(self):
        return self._perm

    def load_fs_config(self):
        return self._fs


class _Reg:
    def __init__(self, ns):
        self._ns = list(ns)

    def namespaces(self):
        return self._ns


# --- R1: shell allow-not-ask ---


def test_r1_shell_allow_only_warns_not_raises():
    perm = PermissionPolicy(default_action="allow", allow=["shell:run_shell"], ask=[])
    v = validate_agent_security(_Prof(perm, FsConfig()), _Reg(["shell", "rag"]))
    assert any("R1" in m for m in v)  # warned


def test_r1_shell_allow_only_raises_in_strict():
    perm = PermissionPolicy(default_action="allow", allow=["shell:run_shell"], ask=[])
    with pytest.raises(InsecureAgentConfig):
        validate_agent_security(_Prof(perm, FsConfig()), _Reg(["shell", "rag"]), strict=True)


def test_r1_shell_ask_is_clean():
    perm = PermissionPolicy(
        default_action="allow", allow=["shell:run_shell"], ask=["shell:run_shell"]
    )
    v = validate_agent_security(_Prof(perm, FsConfig()), _Reg(["shell", "rag"]), strict=True)
    assert not any("R1" in m for m in v)


def test_r1_shell_not_registered_no_violation():
    perm = PermissionPolicy(default_action="allow", allow=["shell:run_shell"], ask=[])
    v = validate_agent_security(_Prof(perm, FsConfig()), _Reg(["rag", "fs"]), strict=True)
    assert not any("R1" in m for m in v)


def test_r1_env_strict(monkeypatch):
    monkeypatch.setenv("ZIRO_STRICT_SECURITY", "1")
    perm = PermissionPolicy(default_action="allow", allow=["shell:run_shell"], ask=[])
    with pytest.raises(InsecureAgentConfig):
        validate_agent_security(_Prof(perm, FsConfig()), _Reg(["shell"]))


# --- R2/R4: confine off + untrusted content ---


def test_r2_confine_off_with_untrusted_warns():
    perm = PermissionPolicy()
    v = validate_agent_security(_Prof(perm, FsConfig(confine=False)), _Reg(["rag"]))
    assert any("R2/R4" in m and "confine" in m for m in v)


def test_r2_confine_off_raises_in_strict():
    perm = PermissionPolicy()
    with pytest.raises(InsecureAgentConfig):
        validate_agent_security(
            _Prof(perm, FsConfig(confine=False)), _Reg(["webfetch"]), strict=True
        )


def test_r2_confine_on_is_clean():
    perm = PermissionPolicy()
    v = validate_agent_security(_Prof(perm, FsConfig(confine=True)), _Reg(["rag"]), strict=True)
    assert not any("confine" in m for m in v)


def test_r2_mcp_namespace_counts_as_untrusted():
    """A namespace outside the trusted-local set = an MCP server = untrusted."""
    perm = PermissionPolicy()
    v = validate_agent_security(
        _Prof(perm, FsConfig(confine=False)), _Reg(["some_mcp_server"])
    )
    assert any("R2/R4" in m for m in v)


# --- R2/R4: writes resolve allow (warn-only, never raises) ---


def test_r4_writes_allow_warns_but_not_raises_in_strict():
    perm = PermissionPolicy(default_action="allow", ask=[])  # fs_write falls to allow
    v = validate_agent_security(
        _Prof(perm, FsConfig()), _Reg(["fs_write", "rag"]), strict=True
    )  # strict must NOT raise on a warn-only violation
    assert any("R2/R4" in m and "write" in m for m in v)


def test_r4_writes_ask_is_clean():
    perm = PermissionPolicy(default_action="allow", ask=["fs_write:*"])
    v = validate_agent_security(_Prof(perm, FsConfig()), _Reg(["fs_write", "rag"]))
    assert not any("write" in m for m in v)


# --- the shipped default posture is clean ---


def test_default_like_posture_clean():
    perm = PermissionPolicy(
        default_action="allow",
        allow=["shell:run_shell", "rag:*"],
        ask=["fs_write:*", "shell:run_shell"],
    )
    v = validate_agent_security(
        _Prof(perm, FsConfig()), _Reg(["fs", "fs_write", "rag", "shell"]), strict=True
    )
    assert v == []
