from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Literal, Mapping

from langgraph.store.base import BaseStore

from ziro.sources.base import Diagnostic, SKIP_DIRS, UnsafePathError, check_rel_path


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
        if prefix:
            check_rel_path(prefix.rstrip("/"))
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
        return sorted(path for path in found if path.startswith(prefix))

    def read(self, path: str) -> str:
        target = self._path(path)
        parts = path.split("/")
        boundary = target.parents[len(parts) - 3] if parts[0] == "skills" and len(parts) >= 3 else self.root
        try:
            target.resolve(strict=True).relative_to(boundary.resolve())
        except ValueError as exc:
            raise UnsafePathError(f"path escapes source: {path}") from exc
        return target.read_text(encoding="utf-8")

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


class StoreSource:
    def __init__(self, store: BaseStore, namespace: tuple[str, ...], ttl: float = 5.0, *, id: str | None = None) -> None:
        self.store = store
        self.namespace = namespace
        self.ttl = ttl
        self.id = id or "store:" + "/".join(namespace)
        self._lock = threading.RLock()
        self._expires = 0.0
        self._version = ""
        self._namespaces: dict[str, tuple[str, ...]] = {}
        self._diagnostics: list[Diagnostic] = []

    @staticmethod
    def put(store: BaseStore, namespace: tuple[str, ...], path: str, text: str) -> None:
        store.put(namespace, check_rel_path(path), {"text": text})

    def _list(self) -> list[tuple[str, tuple[str, ...], object, object]]:
        items: list[tuple[str, tuple[str, ...], object, object]] = []
        offset = 0
        while True:
            page = self.store.search(self.namespace, limit=100, offset=offset)
            for item in page:
                items.append((item.key, item.namespace, item.value, item.updated_at))
            if len(page) < 100:
                break
            offset += len(page)
        return items

    def _refresh(self) -> None:
        if time.monotonic() < self._expires:
            return
        with self._lock:
            if time.monotonic() < self._expires:
                return
            items = self._list()
            items.sort(key=lambda item: (item[0], item[1]))
            self._namespaces = {}
            self._diagnostics = []
            versions: list[tuple[str, str]] = []
            for key, item_ns, value, updated in items:
                try:
                    check_rel_path(key)
                except UnsafePathError:
                    continue
                if key not in self._namespaces:
                    self._namespaces[key] = item_ns
                if not isinstance(value, dict) or not isinstance(value.get("text"), str):
                    self._diagnostics.append(Diagnostic(self.id, key, "value has no str 'text'"))
                    continue
                versions.append((key, updated.isoformat() if hasattr(updated, "isoformat") else str(updated)))
            self._version = hashlib.sha256(json.dumps(sorted(versions)).encode()).hexdigest()
            self._expires = time.monotonic() + self.ttl

    def files(self, prefix: str) -> list[str]:
        self._refresh()
        return sorted(key for key in self._namespaces if key.startswith(prefix) and key not in {d.path for d in self._diagnostics})

    def read(self, path: str) -> str:
        check_rel_path(path)
        self._refresh()
        namespace = self._namespaces.get(path)
        if namespace is None:
            raise FileNotFoundError(path)
        item = self.store.get(namespace, path)
        value = item.value if item is not None else None
        if not isinstance(value, dict) or not isinstance(value.get("text"), str):
            raise FileNotFoundError(path)
        return value["text"]

    def version(self) -> str:
        self._refresh()
        return self._version

    def diagnostics(self) -> list[Diagnostic]:
        self._refresh()
        return list(self._diagnostics)
