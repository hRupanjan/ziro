import pytest

from ziro.memory.models import MemoryConfig
from ziro.memory.provider import Scope
from ziro.memory.scopes import agent_scope, resolve_scopes


class Profile:
    agent_id = "coder"


def config(**values):
    return {"configurable": {"user_id": "u1", "agent_id": "coder", **values}}


def test_flavour_wins_over_agent_id():
    assert agent_scope(config(flavour="engineering")["configurable"]).id == "engineering"


def test_full_set_order_and_ids(tmp_path):
    from ziro.core.paths import workspace_key

    workspace = str(tmp_path)
    scopes = resolve_scopes(config(workspace=workspace), Profile(), MemoryConfig())
    assert [scope.kind for scope in scopes] == ["user", "project", "agent"]
    assert scopes == [
        Scope("user", "u1", "u1", None),
        Scope("project", workspace_key(tmp_path), "u1", workspace),
        Scope("agent", "coder", "u1", workspace),
    ]


def test_no_workspace_is_unkeyed_even_in_a_project_cwd(tmp_path, monkeypatch):
    (tmp_path / ".ziro").mkdir()
    monkeypatch.chdir(tmp_path)
    scopes = resolve_scopes(config(), Profile(), MemoryConfig())
    assert [scope.kind for scope in scopes] == ["user", "agent"]
    assert scopes[1].workspace is None


def test_child_gets_project_scope_for_reads(tmp_path):
    from ziro.core.paths import workspace_key

    scopes = resolve_scopes(config(workspace=str(tmp_path), subagent_depth=1, agent_id="scout"), Profile(), MemoryConfig())
    assert [(scope.kind, scope.id) for scope in scopes] == [
        ("user", "u1"),
        ("project", workspace_key(tmp_path)),
        ("agent", "scout"),
    ]


def test_cfg_scopes_narrows(tmp_path):
    scopes = resolve_scopes(config(workspace=str(tmp_path)), Profile(), MemoryConfig(scopes=["agent"]))
    assert [scope.kind for scope in scopes] == ["agent"]


@pytest.mark.parametrize("name", ["_user", "_ws"])
def test_reserved_ids_rejected(name):
    from ziro.core.agent_profiles import AgentProfile
    from ziro.profiles.spec_profile import SpecProfile
    from ziro.spec import AgentSpec

    with pytest.raises(ValueError, match="reserved"):
        AgentProfile(agent_id=name, name=name, description="", config_dir=None)
    with pytest.raises(ValueError, match="reserved"):
        SpecProfile(AgentSpec(name=name))
    with pytest.raises(ValueError, match="reserved"):
        agent_scope({"user_id": "u", "flavour": name})


def test_worktree_layer_keys(tmp_path):
    from ziro.core.paths import workspace_key, workspace_layer_keys

    main = tmp_path / "main"
    (main / ".git" / "worktrees" / "wt").mkdir(parents=True)
    worktree = tmp_path / "wt"
    worktree.mkdir()
    (worktree / ".git").write_text(f"gitdir: {main / '.git' / 'worktrees' / 'wt'}\n", encoding="utf-8")
    assert workspace_layer_keys(worktree) == [workspace_key(worktree), workspace_key(main)]
    assert workspace_layer_keys(main) == [workspace_key(main)]
