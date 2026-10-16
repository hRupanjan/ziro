from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Literal, Mapping

from ziro.sources.base import SKIP_DIRS, UnsafePathError, check_rel_path


class DirectorySource:
    def __init__(self, path: str | Path, layout: Literal["bundle", "skills", "agents"] = "bundle", *, id: str | None = None) -> None:
        self.root = Path(path)
        self.layout = layout
        self.id = id or f"dir:{self.root.resolve().as_posix()}"

    def _root_for(self, prefix: str) -> Path:
        if self.layout == "skills":
            return self.root if not prefix or prefix.startswith("skills/") else self.root / "__none__"
        if self.layout == "agents":
            return self.root if not prefix or prefix.startswith("agents/") else self.root / "__none__"
        return self.root / prefix.rstrip("/") if prefix else self.root

    def _path(self, path: str) -> Path:
        check_rel_path(path)
        first, _, rest = path.partition("/")
        if self.layout == "skills" and first == "skills":
            return self.root / rest
        if self.layout == "agents" and first == "agents":
            return self.root / rest
        if self.layout == "bundle" and first in {"skills", "agents"}:
            return self.root / first / rest
        raise FileNotFoundError(path)

    def files(self, prefix: str) -> list[str]:
        root = self._root_for(prefix)
        if not root.is_dir():
            return []
        if self.layout == "skills":
            logical_prefix = "skills/"
        elif self.layout == "agents":
            logical_prefix = "agents/"
        else:
            logical_prefix = prefix.rstrip("/") + "/" if prefix else ""
        found: list[str] = []
        for current, dirs, names in os.walk(root):
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and d not in SKIP_DIRS)
            for name in sorted(names):
                if name.startswith("."):
                    continue
                physical = Path(current) / name
                rel = physical.relative_to(root).as_posix()
                found.append(logical_prefix + rel)
        return sorted(found)

    def read(self, path: str) -> str:
        target = self._path(path)
        parts = path.split("/")
        boundary = target.parents[len(parts) - 3] if parts[0] == "skills" and len(parts) >= 3 else self.root
        try:
            target.resolve(strict=True).relative_to(boundary.resolve())
            return target.read_text(encoding="utf-8")
        except ValueError as exc:
            raise UnsafePathError(f"path escapes source: {path}") from exc

    def version(self) -> str:
        from ziro.skills.loader import skills_fingerprint

        skill_root = self.root if self.layout == "skills" else self.root / "skills"
        agent_root = self.root if self.layout == "agents" else self.root / "agents"
        h = hashlib.sha256(skills_fingerprint([skill_root]).encode())
        if agent_root.is_dir():
            for path in sorted(agent_root.glob("*.agent.md")):
                try:
                    stat = path.stat()
                    h.update(f"{path.name}\0{stat.st_size}\0{stat.st_mtime_ns}\0".encode())
                except OSError:
                    continue
        return h.hexdigest()

    def local_path(self, path: str) -> Path | None:
        try:
            candidate = self._path(path)
            if not candidate.is_file():
                return None
            parts = path.split("/")
            boundary = candidate.parents[len(parts) - 3] if parts[0] == "skills" and len(parts) >= 3 else self.root
            candidate.resolve().relative_to(boundary.resolve())
            return candidate
        except (OSError, ValueError, UnsafePathError, IndexError):
            return None


class MappingSource:
    def __init__(self, files: Mapping[str, str], *, id: str | None = None) -> None:
        copied = {check_rel_path(path): text for path, text in files.items()}
        self._files = copied
        self._version = hashlib.sha256(json.dumps(sorted(copied.items()), ensure_ascii=False).encode()).hexdigest()
        self.id = id or f"mapping:{self._version[:12]}"

    def files(self, prefix: str) -> list[str]:
        return sorted(path for path in self._files if path.startswith(prefix))

    def read(self, path: str) -> str:
        check_rel_path(path)
        try:
            return self._files[path]
        except KeyError as exc:
            raise FileNotFoundError(path) from exc

    def version(self) -> str:
        return self._version
