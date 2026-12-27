"""The `configuring-ziro-agents` skill must stay true: its examples load, its field tables match the
config models, and a Ziro agent can read each of its files in one call."""
from __future__ import annotations

import ast
import importlib
import inspect
import re
from pathlib import Path

import pytest
import yaml
from pydantic import TypeAdapter
from pydantic_core import to_jsonable_python

import ziro.skills
from ziro.config_doctor import run_doctor
from ziro.config_doctor.discover import discover
from ziro.hooks.models import HONORED_VERBS
from ziro.schemas.build import build_schemas
from ziro.schemas.sections import _MODELS, section_model
from ziro.schemas.settings import LayerSettings
from ziro_cli.cli.config import check_themes

SKILL = Path(ziro.skills.__file__).parent / "configuring-ziro-agents"
FILES = {p.name: p.read_text(encoding="utf-8") for p in sorted(SKILL.glob("*.md"))}
ALL_TEXT = "\n".join(FILES.values())
SECTIONS = dict(re.findall(r"^## `(\w+)`[^\n]*\n(.*?)(?=^## |\Z)", ALL_TEXT, re.M | re.S))


def _blocks(lang: str) -> list[tuple[str, str]]:
    return [(f"{name}-{i}", m) for name, text in FILES.items()
            for i, m in enumerate(re.findall(rf"^```{lang}\n(.*?)^```", text, re.M | re.S))]


def _examples() -> list[tuple[str, str]]:
    """``(path under the home, content)`` of each example file. Its first line names the path."""
    out = []
    for ident, body in _blocks("yaml") + _blocks("markdown"):
        first, _, rest = body.partition("\n")
        where = re.search(r"~/\.ziro/(\S+)", first)
        assert where, f"{ident}: the first line must name the file, such as `# ~/.ziro/settings.yaml`"
        out.append((where[1], rest))
    return out


def test_examples_have_no_doctor_problem(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Two examples for the same file go to different homes: a few doctor runs instead of one per example.
    homes: list[dict[str, str]] = []
    for path, content in _examples():
        home = next((h for h in homes if path not in h), None)
        if home is None:
            homes.append(home := {})
        home[path] = content
    (tmp_path / "work").mkdir()
    monkeypatch.setenv("ZIRO_WORKSPACE", str(tmp_path / "work"))
    monkeypatch.chdir(tmp_path / "work")
    problems = []
    for n, files in enumerate(homes):
        root = tmp_path / f"home{n}"
        for path, content in files.items():
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(content, encoding="utf-8")
        monkeypatch.setenv("ZIRO_HOME", str(root))
        read = {f.path.resolve() for f in discover()[0]}
        problems += [f"{p}: Ziro does not read this path" for p in files
                     if not p.startswith(("skills/", "themes/")) and (root / p).resolve() not in read]
        # Whether this machine can start a sandbox is not the example's problem.
        problems += [f"{i.file}: {i.path}: {i.message}" for i in run_doctor(extra_checks=[check_themes]).issues
                     if not i.message.startswith(("sandbox backend:", "sandbox unavailable", "srt "))]
    assert problems == []


def test_every_section_has_every_field() -> None:
    missing = [f"{name}.{field}" for name in _MODELS
               for field in TypeAdapter(section_model(name)).json_schema()["properties"]
               if f"`{field}`" not in SECTIONS.get(name, "")]
    missing += [name for name in LayerSettings.model_fields if f"| `{name}` |" not in FILES["sections-2.md"]]
    assert missing == []


def test_every_nested_field_is_mentioned() -> None:
    schemas = build_schemas()
    fields = {field for name in ("agent-settings", "layer-settings", "flavour", "registry")
              for model in [schemas[name], *schemas[name].get("$defs", {}).values()]
              for field in model.get("properties", {})}
    assert sorted(f for f in fields if not re.search(rf"\b{f}\b", ALL_TEXT)) == []


def test_documented_defaults() -> None:
    wrong = []
    for name in _MODELS:
        defaults = to_jsonable_python(section_model(name)())
        for row in re.findall(r"^\| (`.*?) \| (`.*?`) \| ", SECTIONS.get(name, ""), re.M):
            fields, values = (re.findall(r"`([^`]*)`", cell) for cell in row)
            if len(values) == 1:
                values *= len(fields)
            for field, value in zip(fields, values, strict=True):
                if field in defaults and yaml.safe_load(value) != defaults[field]:
                    wrong.append(f"{name}.{field}: skill says {value}, the model {defaults[field]!r}")
    assert wrong == []


def test_hook_events_and_answers() -> None:
    table = re.findall(r"^\| (`[a-z_`, ]+) \| ([a-z, ]+) \|$", FILES["hooks-and-plugins.md"], re.M)
    said = {event: set(answers.split(", ")) for events, answers in table for event in re.findall(r"`(\w+)`", events)}
    assert said == {event.value: {str(v) for v in verbs if v != "allow"} or {"nothing", "they only inform"}
                    for event, verbs in HONORED_VERBS.items()}


@pytest.mark.parametrize("code", [b for _, b in _blocks("python")], ids=[i for i, _ in _blocks("python")])
def test_python_example_uses_real_names(code: str) -> None:
    from ziro import create_agent

    known = inspect.signature(create_agent).parameters
    for node in ast.walk(ast.parse(code)):
        if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("ziro"):
            module = importlib.import_module(node.module)
            assert all(hasattr(module, alias.name) for alias in node.names)
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "create_agent":
            assert {kw.arg for kw in node.keywords} <= set(known)


def test_sdk_arguments_are_listed() -> None:
    from ziro import create_agent

    table = FILES["python-sdk.md"]
    assert [p for p in inspect.signature(create_agent).parameters if f"`{p}`" not in table] == []


def test_each_file_fits_one_tool_result() -> None:
    """A tool result is cut at `compaction.max_tool_message_tokens` (4000 tokens, about 16,000 characters)."""
    assert {name: len(text) for name, text in FILES.items() if len(text) >= 15_500} == {}


def test_skill_md_is_short_and_links_every_file() -> None:
    main = FILES["SKILL.md"]
    assert len(main.split()) <= 1800
    assert [name for name in FILES if f"`{name}`" not in main and name != "SKILL.md"] == []
    assert "\u2014" not in ALL_TEXT and "\u2013" not in ALL_TEXT


@pytest.mark.parametrize("query", [
    "add an MCP server that needs a token",
    "make a new agent on another model",
    "let my agent run npm test without asking",
])
def test_a_ziro_agent_finds_and_reads_it(query: str) -> None:
    from ziro.rag.retriever import make_skill_tools

    tools = {t.name: getattr(t, "func") for t in make_skill_tools()}
    found, _ = tools["search_skills"](query, state={}, config=None)
    assert "configuring-ziro-agents" in found and "permissions.md" in found
    # `search_skills` gives pieces and does not list SKILL.md: the skill tells the agent to load it like this.
    text, _ = tools["load_skill_ref"](SKILL.name, "SKILL.md", state={}, config=None)
    assert text == FILES["SKILL.md"]
