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

from app.core.paths import BUNDLED_AGENTS_DIR, CONFIG_DIRNAME


def _write_meta(path: Path, agent_id: str) -> None:
    meta = {
        "name": agent_id.replace("-", " ").replace("_", " ").title(),
        "description": f"Project starter agent ({agent_id}).",
        "enabled": True,
        "model": None,
    }
    path.write_text(yaml.safe_dump(meta, sort_keys=False), encoding="utf-8")


def _write_registry(path: Path, agent_id: str) -> None:
    path.write_text(yaml.safe_dump({"default": agent_id}, sort_keys=False), encoding="utf-8")


def init_project(target: Path, *, agent_id: str = "assistant", force: bool = False) -> Path:
    """Scaffold ``target/.ziro/`` and return its path. Raises ``FileExistsError``
    if it exists and ``force`` is False."""
    root = target / CONFIG_DIRNAME
    if root.exists() and not force:
        raise FileExistsError(f"{root} already exists (use --force to overwrite).")
    agent_dir = root / "agents" / agent_id
    agent_dir.mkdir(parents=True, exist_ok=True)
    (root / ".subagents").mkdir(parents=True, exist_ok=True)
    (root / "skills").mkdir(parents=True, exist_ok=True)
    (root / "data").mkdir(parents=True, exist_ok=True)

    # Seed the starter agent from the bundled default (persona + split policy files).
    src = BUNDLED_AGENTS_DIR / "default"
    if src.is_dir():
        for f in src.glob("*.yaml"):
            if f.name == "meta.yaml":
                continue  # meta is (re)written below with the new id/name
            shutil.copy(f, agent_dir / f.name)
    _write_meta(agent_dir / "meta.yaml", agent_id)
    _write_registry(root / "agents" / "registry.yaml", agent_id)
    (root / ".gitignore").write_text("data/\n", encoding="utf-8")

    # Trust the directory you just created so its policies load right away.
    try:
        from app.core import trust

        trust.record_trust(target)
    except Exception:  # noqa: BLE001 — trust recording is best-effort
        pass
    return root


def main() -> None:
    p = argparse.ArgumentParser(prog="ziro init", description="Scaffold a project-local .ziro/")
    p.add_argument("--agent", default="assistant", help="Starter agent id (default: assistant).")
    p.add_argument("--force", action="store_true", help="Overwrite an existing .ziro/.")
    args = p.parse_args()
    try:
        root = init_project(Path.cwd(), agent_id=args.agent, force=args.force)
    except FileExistsError as exc:
        print(str(exc))
        raise SystemExit(1)
    print(f"Initialized {root}. Run `ziro --user you` in this directory.")


if __name__ == "__main__":
    main()
