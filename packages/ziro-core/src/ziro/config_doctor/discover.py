"""Find every config file Ziro reads, across the layers, most specific first."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import yaml

from ziro.core.settings_io import SECTION_MAP

Kind = Literal["layer", "agent", "split", "registry", "flavour", "models", "subagent"]


@dataclass(frozen=True)
class ConfigFile:
    kind: Kind
    path: Path
    layer: str  # "project" | "user" | "bundled"
    section: str | None = None  # split files
    untrusted: bool = False  # in a project layer that is not trusted
    shadowed: bool = False  # split file whose section the same folder's settings.yaml defines
    agent: str | None = None  # the agent folder this file belongs to


def _sections_in(path: Path) -> set[str]:
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, ValueError, yaml.YAMLError):
        return set()
    return {k for k, v in doc.items() if isinstance(v, dict)} if isinstance(doc, dict) else set()


def discover() -> tuple[list[ConfigFile], set[str]]:
    """``(files, agent ids)``. Agent ids are every agent folder in any layer,
    the same set ``all_agent_profiles`` enumerates."""
    from ziro.core.agent_md import find_agent_mds
    from ziro.core.agent_profiles import _agents_root, _flavours_root, _subagents_root, _untrusted_project_ziro
    from ziro.core.paths import PACKAGE_ROOT, project_config_dir, resolve_config_layers

    untrusted = _untrusted_project_ziro()
    project = project_config_dir()
    files: list[ConfigFile] = []
    agents: set[str] = set()
    for layer in resolve_config_layers():
        if layer == PACKAGE_ROOT:
            name = "bundled"
        elif project is not None and layer.resolve() == project.resolve():
            name = "project"
        else:
            name = "user"
        risky = untrusted is not None and layer.resolve() == untrusted.resolve()

        def add(kind: Kind, path: Path, section: str | None = None, shadowed: bool = False,
                agent: str | None = None) -> None:
            if path.is_file():
                files.append(ConfigFile(kind, path, name, section, risky, shadowed, agent))

        add("layer", layer / "settings.yaml")
        add("models", layer / "models.yaml")
        for fname, section in sorted(SECTION_MAP.items()):
            add("split", layer / fname, section)
        for md in find_agent_mds(_subagents_root(layer)):
            add("subagent", md)
        aroot = _agents_root(layer)
        add("registry", aroot / "registry.yaml")
        if aroot.is_dir():
            for d in sorted(aroot.iterdir()):
                if not d.is_dir() or d.name.startswith((".", "_")):
                    continue
                agents.add(d.name)
                defined = _sections_in(d / "settings.yaml")
                add("agent", d / "settings.yaml", agent=d.name)
                for fname, section in sorted(SECTION_MAP.items()):
                    # meta.yaml is always read; settings.yaml's meta only overlays it.
                    shadowed = section in defined and section != "meta"
                    add("split", d / fname, section, shadowed=shadowed, agent=d.name)
        froot = _flavours_root(layer)
        if froot.is_dir():
            for d in sorted(froot.iterdir()):
                add("flavour", d / "flavour.yaml")
    return files, agents
