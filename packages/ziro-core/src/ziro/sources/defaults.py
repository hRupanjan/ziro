from __future__ import annotations

import hashlib
import os
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path

from ziro.core import paths
from ziro.core.paths import BUNDLED_SKILLS_DIR
from ziro.sources.base import SKIP_DIRS, Origin, UnsafePathError, check_rel_path


def _untrusted(skill_dir: Path) -> bool:
    """A skill of a project the user has not trusted: any other skill of the same id wins."""
    from ziro.core.agent_profiles import _is_within, _untrusted_project_ziro

    return _is_within(skill_dir, _untrusted_project_ziro())


class ZiroDefaults:
    id = "ziro-defaults"

    def __init__(self, plugins: bool = True) -> None:
        self.plugins = plugins

    def skill_roots(self) -> list[Path]:
        if self.plugins:
            try:
                from ziro.plugins import discovery

                # Keep plugin enumeration inert until the host has built the registry.
                return discovery.with_plugin_skill_roots(paths.skill_roots())
            except Exception:
                pass
        return list(paths.skill_roots())

    def scan_pass(self) -> AbstractContextManager[None]:
        """Held by ``SkillLibrary.refresh`` so its per-skill lookups share one plugin scan."""
        if not self.plugins:
            return nullcontext()
        from ziro.plugins import discovery

        return discovery.skill_scan_pass()

    def _skill_dirs(self) -> dict[str, Path]:
        if not self.plugins:
            return {}
        try:
            from ziro.plugins import discovery
            from ziro.skills.frontmatter import split_frontmatter

            return discovery.enabled_plugin_skill_dirs()
        except Exception:
            return {}

    def _skill_dir(self, skill_id: str) -> Path | None:
        found = next((root / skill_id for root in self.skill_roots() if (root / skill_id / "SKILL.md").is_file()), None)
        if found is not None and not _untrusted(found):
            return found
        single = self._skill_dirs().get(skill_id)
        return single if single is not None and (single / "SKILL.md").is_file() else found

    def _skill_root(self, skill_id: str) -> Path | None:
        d = self._skill_dir(skill_id)
        return d.parent if d is not None else None

    def skill_origin(self, skill_id: str) -> tuple[Origin, str | None]:
        d = self._skill_dir(skill_id)
        if d is None:
            return "workspace", None
        if d.parent == BUNDLED_SKILLS_DIR:
            return "bundled", None
        if self.plugins:
            try:
                from ziro.plugins import discovery

                if d.parent in discovery.enabled_plugin_skill_roots() or self._skill_dirs().get(skill_id) == d:
                    owner = discovery.plugin_skill_owners().get(skill_id)
                    return "plugin", owner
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
                        selected[skill_id] = skill_dir
            for skill_id, skill_dir in self._skill_dirs().items():
                if (skill_id not in selected or _untrusted(selected[skill_id])) and (skill_dir / "SKILL.md").is_file():
                    selected[skill_id] = skill_dir
            prefix_parts = prefix.split("/")
            skill_ids = [prefix_parts[1]] if prefix.startswith("skills/") and len(prefix_parts) > 1 and prefix_parts[1] else selected
            for skill_id in skill_ids:
                found = selected.get(skill_id) or self._skill_dir(skill_id)
                if found is None:
                    continue
                for current, dirs, names in os.walk(found):
                    dirs[:] = sorted(name for name in dirs if not name.startswith(".") and name not in SKIP_DIRS)
                    for name in names:
                        if not name.startswith("."):
                            result.append(f"skills/{skill_id}/" + (Path(current) / name).relative_to(found).as_posix())
        if prefix.startswith("agents/") or not prefix:
            result.extend(f"agents/{agent_id}.agent.md" for agent_id, _, _, _ in self.subagent_entries())
        return sorted(set(path for path in result if path.startswith(prefix)))

    def local_path(self, path: str) -> Path | None:
        try:
            check_rel_path(path)
            parts = path.split("/")
            if parts[0] == "skills" and len(parts) >= 3:
                skill_dir = self._skill_dir(parts[1])
                if skill_dir is None:
                    return None
                candidate = skill_dir.joinpath(*parts[2:])
                if not candidate.is_file():
                    return None
                try:
                    candidate.resolve(strict=True).relative_to(skill_dir.resolve(strict=True))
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
        text = candidate.read_text(encoding="utf-8")
        parts = path.split("/")
        if parts[0] == "skills" and len(parts) == 3 and parts[2] == "SKILL.md":
            text = self._expand_plugin_skill(parts[1], text)
            if "${CLAUDE_SKILL_DIR}" in text and self.skill_origin(parts[1])[0] == "plugin":
                text = self._expand_skill_dir(parts[1], text)
        return text

    def _expand_skill_dir(self, skill_id: str, text: str) -> str:
        # Body only, like the other plugin variables: the frontmatter stays literal.
        from ziro.skills.frontmatter import split_frontmatter

        skill_dir = self._skill_dir(skill_id)
        _, body = split_frontmatter(text)
        at = text.rfind(body) if body else -1
        if skill_dir is None or at < 0:
            return text
        try:
            resolved = skill_dir.resolve().as_posix()
        except (OSError, RuntimeError):  # unresolvable dir (symlink loop): leave the variable literal
            return text
        return text[:at] + body.replace("${CLAUDE_SKILL_DIR}", resolved) + text[at + len(body):]

    def _expand_plugin_skill(self, skill_id: str, text: str) -> str:
        # Only plugin-origin SKILL.md bodies expand; native skills never do.
        if not self.plugins or "${" not in text or self.skill_origin(skill_id)[0] != "plugin":
            return text
        try:
            from ziro.plugins import discovery
            from ziro.skills.frontmatter import split_frontmatter

            owner = discovery.plugin_skill_owners().get(skill_id)
            _, body = split_frontmatter(text)
            at = text.rfind(body) if body else -1  # the body is the stripped tail of the file
            if not owner or at < 0:
                return text
            # Spec section 4: the body only; frontmatter (name, description) stays literal.
            return text[:at] + discovery.expand_for_plugin(body, owner) + text[at + len(body):]
        except Exception:
            return text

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
        for sid, d in sorted(self._skill_dirs().items()):
            try:
                st = (d / "SKILL.md").stat()
                h.update(f"{sid}\0{d}\0{st.st_size}\0{st.st_mtime_ns}\0".encode())
            except OSError:
                continue
        return h.hexdigest()
