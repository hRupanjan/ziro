"""build_schemas: the published config schema set (rollout PR 1)."""
from __future__ import annotations

from pathlib import Path

import jsonschema
import pytest
import yaml
from referencing import Registry, Resource

from ziro.core.settings_io import SECTION_MAP
from ziro.schemas.build import build_schemas
from ziro.schemas.finalize import schema_url
from ziro.schemas.settings import AgentSettings, LayerSettings

ZIRO = Path(__file__).resolve().parents[1] / "packages" / "ziro-core" / "src" / "ziro"


@pytest.fixture(scope="module")
def schemas() -> dict[str, dict]:
    return build_schemas()


def _validator(schemas: dict[str, dict], name: str) -> jsonschema.Draft202012Validator:
    registry = Registry().with_resources(
        (s["$id"], Resource.from_contents(s)) for s in schemas.values()
    )
    return jsonschema.Draft202012Validator(schemas[name], registry=registry)


def test_agent_settings_has_every_section() -> None:
    assert set(AgentSettings.model_fields) == set(SECTION_MAP.values())


def test_layer_settings_sections() -> None:
    assert set(LayerSettings.model_fields) == {"resources", "security", "skills", "mcp", "data"}


def test_schema_set(schemas: dict[str, dict]) -> None:
    expected = {"agent-settings", "layer-settings", "flavour", "registry"}
    expected |= {f"sections/{s}" for s in SECTION_MAP.values()}
    assert set(schemas) == expected
    for name, s in schemas.items():
        assert s["$id"] == schema_url(name)


def test_no_section_required(schemas: dict[str, dict]) -> None:
    assert "required" not in schemas["agent-settings"]
    assert "required" not in schemas["layer-settings"]
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({})


@pytest.mark.parametrize(
    "path", sorted((ZIRO / "agents").glob("*/settings.yaml")), ids=lambda p: p.parent.name
)
def test_bundled_agent_settings_validate(schemas: dict[str, dict], path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    errors = [f"{list(e.absolute_path)}: {e.message}" for e in _validator(schemas, "agent-settings").iter_errors(doc)]
    assert errors == []


def test_typo_in_typed_section_rejected(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"shell": {"enabled": True}})
    assert not v.is_valid({"shell": {"enabeld": True}})
    assert not v.is_valid({"shel": {}})


def test_null_section_validates(schemas: dict[str, dict]) -> None:
    assert _validator(schemas, "agent-settings").is_valid({"shell": None, "meta": None})


def test_layer_resources_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "layer-settings")
    assert v.is_valid({"resources": {}})
    assert not v.is_valid({"resources": {"subagnts": {}}})


def test_guardrail_backend_without_type(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"guardrails": {"backends": {"judge": {"model": "m"}}}})


def test_wrapper_validates_split_file(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "sections/permissions")
    assert v.is_valid({"enabled": True})
    assert not v.is_valid({"enabeld": True})


def test_wrapper_accepts_empty_file(schemas: dict[str, dict]) -> None:
    assert _validator(schemas, "sections/shell").is_valid(None)


def test_bundled_split_file_validates(schemas: dict[str, dict]) -> None:
    path = Path(__file__).resolve().parents[1] / ".ziro" / "agents" / "default" / "agents_md_policy.yaml"
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert list(_validator(schemas, "sections/agents_md").iter_errors(doc)) == []


def test_meta_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"meta": {"name": "A", "enabled": True, "model": None, "retry": {"max_attempts": 2}}})
    assert not v.is_valid({"meta": {"nmae": "A"}})
    assert not v.is_valid({"meta": {"enabled": "yes"}})
    assert not v.is_valid({"meta": {"retry": {"max_atempts": 2}}})


def test_persona_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"persona": {"intro": "i", "fallback_messages": ["a"]}})
    assert v.is_valid({"persona": {"fallback_messages": "one"}})
    assert not v.is_valid({"persona": {"sytem_prompt": "x"}})
    assert not v.is_valid({"persona": {"fallback_messages": [1]}})


def test_meta_and_persona_wrappers(schemas: dict[str, dict]) -> None:
    assert _validator(schemas, "sections/meta").is_valid({"name": "A"})
    assert not _validator(schemas, "sections/meta").is_valid({"nmae": "A"})
    assert not _validator(schemas, "sections/persona").is_valid({"sytem_prompt": "x"})


def test_registry_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "registry")
    assert v.is_valid({"default": "coder"})
    assert v.is_valid({})
    assert not v.is_valid({"defualt": "coder"})
    assert not v.is_valid({"default": 7})


def test_bundled_registry_validates(schemas: dict[str, dict]) -> None:
    doc = yaml.safe_load((ZIRO / "agents" / "registry.yaml").read_text(encoding="utf-8"))
    assert list(_validator(schemas, "registry").iter_errors(doc)) == []


def test_init_meta_validates(schemas: dict[str, dict]) -> None:
    # `ziro init` writes `model: null`; a scaffolded file must not be flagged.
    from ziro_cli.cli.init import _meta_dict

    assert _validator(schemas, "sections/meta").is_valid(_meta_dict("my-agent"))


def test_partial_overlay_backend_without_type(schemas: dict[str, dict]) -> None:
    # A project layer may tweak a bundled non-openai backend without repeating
    # its type; the layers are deep-merged before validation, so this loads.
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"guardrails": {"backends": {"regex_injection": {"detect_base64": False}}}})
    assert not v.is_valid({"guardrails": {"backends": {"regex_injection": {"detect_base64x": False}}}})


def test_tools_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"tools": {"core_tools": ["rag"], "denylist": "web:web_fetch"}})
    assert not v.is_valid({"tools": {"core_tool": ["rag"]}})


def test_mcp_server_entry_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    ok = {"transport": "streamable_http", "url": "https://x", "headers": {"A": "b"}}
    assert v.is_valid({"mcp": {"enable": ["gh*"], "servers": {"g": ok}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {**ok, "header": {}}}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {"transport": "grpc"}}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {"transport": "stdio", "url": "u"}}}})
    assert not v.is_valid({"mcp": {"enabel": ["x"]}})


def test_server_overlay_without_transport_validates(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"mcp": {"servers": {"github-pat": {"enabled": False}}}})
    assert v.is_valid({"mcp": {"servers": {"s": {"command": "npx", "args": ["-y", "x"]}}}})


def test_env_token_in_non_string_field(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    srv = {"transport": "sse", "url": "u", "timeout_s": "${MCP_TIMEOUT}", "enabled": "${GH_ON}"}
    assert v.is_valid({"mcp": {"servers": {"s": srv}}})
    assert not v.is_valid({"mcp": {"servers": {"s": {**srv, "timeout_s": "soon"}}}})


def test_layer_catalog_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "layer-settings")
    assert v.is_valid({"mcp": {"servers": {"g": {"transport": "sse", "url": "u"}}}})
    assert not v.is_valid({"mcp": {"servers": {"g": {"transport": "sse", "ulr": "u"}}}})
    assert not v.is_valid({"mcp": {"enable": ["x"]}})  # a selector key at the layer root


def test_wrapper_for_split_mcp_file(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "sections/mcp")
    assert v.is_valid({"servers": {"s": {"command": "c"}}})
    assert not v.is_valid({"server": {}})


def test_remote_server_overlay_without_transport_validates(schemas: dict[str, dict]) -> None:
    # The natural project overlay of the bundled github-pat server.
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"mcp": {"servers": {"github-pat": {"headers": {"Authorization": "Bearer ${T}"}}}}})
    assert v.is_valid({"mcp": {"servers": {"github-pat": {"url": "https://y"}}}})
    assert not v.is_valid({"mcp": {"servers": {"github-pat": {"heders": {}}}}})


def test_catalog_entry_without_transport_is_stdio(schemas: dict[str, dict]) -> None:
    # Catalog entries replace per id (no deep merge), so a missing transport means stdio.
    v = _validator(schemas, "layer-settings")
    assert v.is_valid({"mcp": {"servers": {"s": {"command": "npx"}}}})
    assert not v.is_valid({"mcp": {"servers": {"s": {"url": "https://y"}}}})


def test_plugins_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"plugins": {"enabled": True, "allow": ["cc/*"], "deny": []}})
    assert not v.is_valid({"plugins": {"enabeld": True}})
    assert not v.is_valid({"plugins": {"allow": "cc/x"}})  # the loader fails closed on this
    assert not v.is_valid({"plugins": {"enabled": "yes"}})


def test_security_and_skills_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "layer-settings")
    assert v.is_valid({"security": {"fs_deny_paths": ["*.secret"]}, "skills": {"ref_extensions": [".md", ""]}})
    assert v.is_valid({"skills": {"ref_extensions": "md"}})
    assert not v.is_valid({"security": {"fs_deny_path": ["x"]}})
    assert not v.is_valid({"skills": {"ref_extension": [".md"]}})


def test_no_open_sections_left(schemas: dict[str, dict]) -> None:
    # Every settings.yaml section now has a model; only flavour/theme stay open (PR 6).
    from ziro.schemas.settings import AgentSettings, LayerSettings

    for model in (AgentSettings, LayerSettings):
        for name, field in model.model_fields.items():
            assert "Any" not in str(field.annotation), name


def test_plugins_null_list_validates(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "agent-settings")
    assert v.is_valid({"plugins": {"enabled": True, "deny": None}})


def test_fs_deny_description_is_accurate(schemas: dict[str, dict]) -> None:
    desc = schemas["layer-settings"]["$defs"]["SecurityConfig"]["properties"]["fs_deny_paths"]["description"]
    assert "never remove" not in desc


def test_flavour_typed(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "flavour")
    assert v.is_valid({"name": "x", "agents": ["a"], "shared_policies": {"shell_policy.yaml": {"enabled": True}}})
    assert v.is_valid({"policies": {"coder/webfetch_policy.yaml": {"enabled": False}}})
    assert v.is_valid({"policies": {"guardrails_policy.yaml": {"enable_input_guard": False}}})  # bare file
    assert not v.is_valid({"nmae": "x"})
    assert not v.is_valid({"shared_policies": {"shel_policy.yaml": {}}})
    assert not v.is_valid({"policies": {"coder/webfetch_polcy.yaml": {}}})
    assert not v.is_valid({"shared_policies": {"shell_policy.yaml": {"enabeld": True}}})


@pytest.mark.parametrize(
    "path", sorted((ZIRO / "flavours").glob("*/flavour.yaml")), ids=lambda p: p.parent.name
)
def test_bundled_flavours_validate(schemas: dict[str, dict], path: Path) -> None:
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert [e.message for e in _validator(schemas, "flavour").iter_errors(doc)] == []


def test_theme_typed() -> None:
    import jsonschema

    from ziro_cli.tui.theme import BUNDLED_THEMES, theme_schema

    s = theme_schema()
    for f in sorted(BUNDLED_THEMES.glob("*.yaml")):
        assert jsonschema.Draft202012Validator(s).is_valid(yaml.safe_load(f.read_text(encoding="utf-8"))), f.name
    assert not jsonschema.Draft202012Validator(s).is_valid({"name": "x", "primry": "#fff"})
    assert not jsonschema.Draft202012Validator(s).is_valid({"name": "x"})  # slots required


def test_flavour_nulls_validate(schemas: dict[str, dict]) -> None:
    v = _validator(schemas, "flavour")
    assert v.is_valid({"description": None, "policies": None, "shared_policies": None})


def test_theme_slot_not_nullable() -> None:
    import jsonschema

    from ziro_cli.tui.theme import theme_schema

    slots = {s: "#000000" for s in ("background", "surface", "panel", "foreground", "primary", "secondary", "muted", "error")}
    assert not jsonschema.Draft202012Validator(theme_schema()).is_valid({**slots, "primary": None})
