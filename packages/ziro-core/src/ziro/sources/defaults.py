from __future__ import annotations

import hashlib
import os
from pathlib import Path

from ziro.core import paths
from ziro.core.paths import BUNDLED_SKILLS_DIR
from ziro.sources.base import SKIP_DIRS, Origin, UnsafePathError, check_rel_path


class ZiroDefaults:
    id = "ziro-defaults"

    def __init__(self, plugins: bool = True) -> None:
        self.plugins = plugins

    def skill_roots(self) -> list[Path]:
        if self.plugins:
            try:
                from ziro.plugins import discovery

                # Keep plugin enumeration inert until the host has built the registry.
                return [*paths.skill_roots(), *discovery.enabled_plugin_skill_roots()]
            except Exception:
                pass
        return list(paths.skill_roots())

    def _skill_root(self, skill_id: str) -> Path | None:
        return next((root for root in self.skill_roots() if (root / skill_id / "SKILL.md").is_file()), None)

    def skill_origin(self, skill_id: str) -> tuple[Origin, str | None]:
        root = self._skill_root(skill_id)
        if root is None:
            return "workspace", None
        if root == BUNDLED_SKILLS_DIR:
            return "bundled", None
        if self.plugins:
            try:
                from ziro.plugins import discovery

                if root in discovery.enabled_plugin_skill_roots():
                    owner = discovery.plugin_skill_owners().get(skill_id)
                    return "plugin", owner.rsplit("/", 1)[-1] if owner else None
            except Exception:
                pass
        return "workspace", None

    def subagent_entries(self) -> list[tuple[str, Path, Origin, str | None]]:
        from ziro.core.agent_profiles import _subagent_md_entries

        return _subagent_md_entries(plugins=self.plugins)

    def _agent_path(self, agent_id: str) -> Path | None:
        for sid, path, _, _ in self.subagent_entries():
            if sid == agent_id:
                return path
        return None

    def files(self, prefix: str) -> list[str]:
        if prefix:
            check_rel_path(prefix.rstrip("/"))
        result: list[str] = []
        if prefix.startswith("skills/") or not prefix:
            selected: dict[str, Path] = {}
            for root in self.skill_roots():
                if not root.is_dir():
                    continue
                for skill_dir in sorted(root.iterdir()):
                    skill_id = skill_dir.name
                    if skill_id not in selected and (skill_dir / "SKILL.md").is_file():
                        selected[skill_id] = root
            prefix_parts = prefix.split("/")
            skill_ids = [prefix_parts[1]] if prefix.startswith("skills/") and len(prefix_parts) > 1 and prefix_parts[1] else selected
            for skill_id in skill_ids:
                selected_root = selected.get(skill_id) or self._skill_root(skill_id)
                if selected_root is None:
                    continue
                skill_dir = selected_root / skill_id
                for current, dirs, names in os.walk(skill_dir):
                    dirs[:] = sorted(name for name in dirs if not name.startswith(".") and name not in SKIP_DIRS)
                    for name in names:
                        if not name.startswith("."):
                            result.append("skills/" + (Path(current) / name).relative_to(selected_root).as_posix())
        if prefix.startswith("agents/") or not prefix:
            result.extend(f"agents/{agent_id}.agent.md" for agent_id, _, _, _ in self.subagent_entries())
        return sorted(set(path for path in result if path.startswith(prefix)))

    def local_path(self, path: str) -> Path | None:
        try:
            check_rel_path(path)
            parts = path.split("/")
            if parts[0] == "skills" and len(parts) >= 3:
                root = self._skill_root(parts[1])
                if root is None:
                    return None
                candidate = root.joinpath(*parts[1:])
                if not candidate.is_file():
                    return None
                try:
                    candidate.resolve(strict=True).relative_to((root / parts[1]).resolve(strict=True))
                except ValueError as exc:
                    raise UnsafePathError(f"path escapes skill: {path}") from exc
                return candidate
            if parts[0] == "agents" and len(parts) == 2 and parts[1].endswith(".agent.md"):
                return self._agent_path(parts[1][:-len(".agent.md")])
        except UnsafePathError:
            raise
        except (OSError, ValueError):
            return None
        return None

    def read(self, path: str) -> str:
        candidate = self.local_path(path)
        if candidate is None:
            raise FileNotFoundError(path)
        return candidate.read_text(encoding="utf-8")

    def version(self) -> str:
        from ziro.skills.loader import skills_fingerprint

        roots: list[str | Path] = [str(root) for root in self.skill_roots()]
        h = hashlib.sha256(("\0".join(str(root) for root in roots) + "\0" + skills_fingerprint(roots)).encode())
        for _, path, _, _ in self.subagent_entries():
            try:
                stat = path.stat()
                h.update(f"{path}\0{stat.st_size}\0{stat.st_mtime_ns}\0".encode())
            except OSError:
                continue
        return h.hexdigest()
