"""``ziro init`` — scaffold a project-local ``./.ziro/`` in the current directory.

Creates a minimal, runnable project layer: a starter agent seeded from the
bundled ``default`` agent, a ``registry.yaml`` pointing at it, empty
``.subagents/`` and ``skills/`` dirs, a project ``data/`` dir, and a
``.gitignore`` that keeps runtime data out of version control. The project is
also recorded as **trusted** (you created it), so its policies load immediately.
"""
from __future__ import annotations

import argparse
import shutil
from pathlib import Path

import yaml

from ziro.core.paths import BUNDLED_AGENTS_DIR, CONFIG_DIRNAME
from ziro.core.settings_io import dump_config, schema_for


def _meta_dict(agent_id: str) -> dict:
    return {
        "name": agent_id.replace("-", " ").replace("_", " ").title(),
        "description": f"Project starter agent ({agent_id}).",
        "enabled": True,
        "model": None,
    }


def _write_meta(path: Path, agent_id: str) -> None:
    path.write_text(
        dump_config(_meta_dict(agent_id), schema_for(path), allow_unicode=False), encoding="utf-8"
    )


def _write_registry(path: Path, agent_id: str) -> None:
    path.write_text(
        dump_config({"default": agent_id}, schema_for(path), allow_unicode=False), encoding="utf-8"
    )


def _merge_policy_yaml(path: Path, patch: dict) -> None:
    """Merge ``patch`` into an existing (or new) policy YAML, preserving other keys."""
    data: dict = {}
    if path.exists():
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    data.update(patch)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_config(data, schema_for(path), allow_unicode=False), encoding="utf-8")


def init_project(
    target: Path,
    *,
    agent_id: str = "assistant",
    flavour: str | None = None,
    force: bool = False,
) -> Path:
    """Scaffold ``target/.ziro/`` and return its path. Raises ``FileExistsError``
    if it exists and ``force`` is False. With ``flavour``, seed from the flavour's
    ``default_agent`` and write its policy overrides (F22)."""
    manifest = None
    if flavour:
        from ziro.core.agent_profiles import get_flavour

        manifest = get_flavour(flavour)  # raises on unknown
        agent_id = manifest.default_agent

    root = target / CONFIG_DIRNAME
    if root.exists() and not force:
        raise FileExistsError(f"{root} already exists (use --force to overwrite).")
    agent_dir = root / "agents" / agent_id
    agent_dir.mkdir(parents=True, exist_ok=True)
    (root / ".subagents").mkdir(parents=True, exist_ok=True)
    (root / "skills").mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)

    # Seed the starter agent from the bundled agent (the flavour's default_agent, or
    # the plain default) — bundled agents ship one consolidated settings.yaml.
    src = BUNDLED_AGENTS_DIR / agent_id
    if not src.is_dir():
        src = BUNDLED_AGENTS_DIR / "default"
    if src.is_dir():
        for f in src.glob("*.yaml"):
            shutil.copy(f, agent_dir / f.name)
    # Stamp THIS agent's identity into the seed, winning over the copied bundled
    # meta: a settings.yaml `meta` section if the seed is consolidated, else a
    # standalone meta.yaml.
    if (agent_dir / "settings.yaml").exists():
        from ziro.core.settings_io import write_section

        write_section(agent_dir, "meta", _meta_dict(agent_id))
    else:
        _write_meta(agent_dir / "meta.yaml", agent_id)
    _write_registry(root / "agents" / "registry.yaml", agent_id)
    (root / ".gitignore").write_text("data/\n", encoding="utf-8")

    # F22: write the flavour's policy overrides into the scaffolded project layer.
    # When the seeded agent has a consolidated settings.yaml, the override MUST land
    # in its matching section — a split policy file in the same dir would be shadowed
    # by the settings.yaml section (per-layer dual-read, section wins within a layer).
    if manifest is not None:
        from ziro.core.settings_io import SECTION_MAP, read_settings, write_section

        for target_key, patch in manifest.policies.items():
            a_id, _, policy_file = target_key.partition("/")
            if not policy_file:
                a_id, policy_file = manifest.default_agent, a_id
            from ziro.core.flavours import prune_overlay

            patch = prune_overlay(policy_file, patch, source=f"flavour {manifest.name} policies.{target_key}")
            if not patch:
                continue
            adir = root / "agents" / a_id
            section = SECTION_MAP.get(policy_file)
            if section is not None and (adir / "settings.yaml").exists():
                merged = {**(read_settings(adir).get(section) or {}), **patch}
                write_section(adir, section, merged)
            else:
                _merge_policy_yaml(adir / policy_file, patch)

    # Trust the directory you just created so its policies load right away.
    try:
        from ziro.core import trust

        trust.record_trust(target)
    except Exception:  # noqa: BLE001 — trust recording is best-effort
        pass
    return root


def main() -> None:
    p = argparse.ArgumentParser(prog="ziro init", description="Scaffold a project-local .ziro/")
    p.add_argument("--agent", default="assistant", help="Starter agent id (default: assistant).")
    p.add_argument("--flavour", default=None, help="Seed from a bundled/project flavour.")
    p.add_argument("--force", action="store_true", help="Overwrite an existing .ziro/.")
    args = p.parse_args()
    try:
        root = init_project(
            Path.cwd(), agent_id=args.agent, flavour=args.flavour, force=args.force
        )
    except (FileExistsError, ValueError) as exc:
        print(str(exc))
        raise SystemExit(1)

    # F22: run a managed capability add for each capability the flavour lists.
    if args.flavour:
        from ziro.capabilities.manager import build_session_manager
        from ziro.core.agent_profiles import get_agent_profile, get_flavour

        manifest = get_flavour(args.flavour)
        profile = get_agent_profile(manifest.default_agent)
        manager = build_session_manager(profile, registry=None, store=None)
        for cap_id in manifest.capabilities:
            res = manager.add(cap_id, mode="auto")
            if res.deps_pending:
                guided = [s.detail for s in res.steps if s.kind == "guided"]
                hint = f" (run: {guided[0]})" if guided else ""
                print(f"  capability '{cap_id}': pending{hint}")
            else:
                print(f"  capability '{cap_id}': ready")
    print(f"Initialized {root}. Run `ziro --user you` in this directory.")


if __name__ == "__main__":
    main()
