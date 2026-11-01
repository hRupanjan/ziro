from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Collection, Iterable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from langchain_core.documents import Document
from loguru import logger

from ziro.sources.base import Diagnostic, SKIP_DIRS, Source, UnsafePathError, check_rel_path, next_token, safe_id
from ziro.sources.snapshot import SkillsSnapshot, build_skills_snapshot

if TYPE_CHECKING:
    from ziro.rag.lexical import BM25Index

SkillDiscovery = Literal["legacy", "auto", "catalog", "search"]
CHUNK_SIZE, CHUNK_OVERLAP = 1000, 200

from ziro.core.resources import DEFAULT_SKILL_REF_EXTENSIONS, _normalise_ext

DEFAULT_REF_EXTENSIONS = frozenset(_normalise_ext(item) for item in DEFAULT_SKILL_REF_EXTENSIONS)


@dataclass(frozen=True)
class SkillMeta:
    skill_id: str
    name: str
    description: str
    source_id: str
    origin: str
    plugin: str | None
    path: Path | None
    hidden: bool = False  # holds its id against lower-priority sources, never shown to the model


@dataclass(frozen=True)
class SkillHit:
    skill_id: str
    text: str
    score: float


class SkillLibrary:
    sources: tuple[Source, ...]
    ref_extensions_source: frozenset[str] | Callable[[], frozenset[str]]
    max_file_bytes: int
    max_entries: int
    _root: SkillLibrary
    _merged: dict[str, tuple[SkillMeta, str, Source]]
    _index: BM25Index[Document] | None

    def __init__(
        self,
        sources: Sequence[Source],
        *,
        ref_extensions: frozenset[str] | Callable[[], frozenset[str]] = DEFAULT_REF_EXTENSIONS,
        max_file_bytes: int = 262_144,
        max_entries: int = 500,
        _root: SkillLibrary | None = None,
        _scope: frozenset[str] | None = None,
    ) -> None:
        self.sources = tuple(sources) if _root is None else _root.sources
        self.ref_extensions_source = ref_extensions if _root is None else _root.ref_extensions_source
        self.max_file_bytes = max_file_bytes if _root is None else _root.max_file_bytes
        self.max_entries = max_entries if _root is None else _root.max_entries
        self.token = next_token()
        self.scope = _scope
        self._root = _root or self
        if _root is None:
            self._lock = threading.RLock()
            self._snapshots: dict[int, tuple[str, dict[str, tuple[SkillMeta, str, Source]]]] = {}
            self._diagnostics: list[Diagnostic] = []
            self._scopes: dict[frozenset[str], SkillLibrary] = {}
            self._index = None

    def _root_lib(self) -> SkillLibrary:
        return self._root

    def refresh(self, force: bool = False) -> bool:
        root = self._root_lib()
        rebuilt = False
        with root._lock, ExitStack() as passes:
            for source in root.sources:  # optional hook: share one scan across this refresh's lookups
                scan_pass = getattr(source, "scan_pass", None)
                if callable(scan_pass):
                    passes.enter_context(scan_pass())
            first_build = not hasattr(root, "_merged")
            diagnostics: list[Diagnostic] = []
            merged: dict[str, tuple[SkillMeta, str, Source]] = {}
            for idx, source in enumerate(root.sources):
                previous = root._snapshots.get(idx)
                try:
                    version = source.version()
                except Exception as exc:
                    logger.warning("skill source {} version failed: {}", source.id, exc)
                    diagnostics.append(Diagnostic(source.id, "", str(exc)))
                    entries = previous[1] if previous else {}
                else:
                    if not force and previous is not None and previous[0] == version:
                        entries = previous[1]
                    else:
                        try:
                            entries = root._read_source(source, diagnostics)
                        except Exception as exc:
                            logger.warning("skill source {} listing failed: {}", source.id, exc)
                            diagnostics.append(Diagnostic(source.id, "", str(exc)))
                            entries = previous[1] if previous else {}
                        else:
                            root._snapshots[idx] = (version, entries)
                            rebuilt = True
                for skill_id, entry in entries.items():
                    merged.setdefault(skill_id, entry)
            merged = {key: value for key, value in merged.items() if not value[0].hidden}
            if rebuilt or force or not hasattr(root, "_merged"):
                root._merged = merged
                root._index = None
            else:
                # Even when versions are stable, rebuild the merged view from source snapshots.
                root._merged = merged
            if rebuilt or force or first_build:
                root._diagnostics = diagnostics
            else:
                root._diagnostics.extend(item for item in diagnostics if item not in root._diagnostics)
        return rebuilt or force or first_build

    def _read_source(self, source: Source, diagnostics: list[Diagnostic]) -> dict[str, tuple[SkillMeta, str, Source]]:
        from ziro.skills.frontmatter import parse_skill_frontmatter, split_frontmatter

        entries: dict[str, tuple[SkillMeta, str, Source]] = {}
        seen = hidden_seen = 0
        for path in source.files("skills/"):
            parts = path.split("/")
            if len(parts) != 3 or parts[0] != "skills" or parts[2] != "SKILL.md" or not safe_id(parts[1]):
                continue
            skill_id = parts[1]
            if seen >= self.max_entries or hidden_seen >= self.max_entries * 4:  # hidden skills get a larger cap
                diagnostics.append(Diagnostic(source.id, path, f"skipped after max_entries={self.max_entries}"))
                continue
            try:
                text = source.read(path)
            except Exception as exc:
                raise RuntimeError(f"could not read {path}: {exc}") from exc
            frontmatter = split_frontmatter(text)[0]
            sfm = parse_skill_frontmatter(frontmatter)
            hidden = sfm.disable_model_invocation  # never reaches the model; still runs from `#`
            seen += not hidden
            hidden_seen += hidden
            name = sfm.name or skill_id
            description = str(frontmatter.get("description") or "").strip()  # native behavior, uncapped
            origin, plugin = ("host", None)
            skill_origin = getattr(source, "skill_origin", None)
            if callable(skill_origin):
                origin, plugin = skill_origin(skill_id)
            if sfm.when_to_use:
                # D33: a plugin skill's description + when_to_use share one 1,536 character cap
                joined = f"{description} {sfm.when_to_use if plugin else sfm.when_to_use[:1536]}".strip()
                description = joined[:1536] if plugin else joined
            local_path = getattr(source, "local_path", None)
            disk_path = local_path(path) if callable(local_path) else None
            entries[skill_id] = (SkillMeta(skill_id, name, description, source.id, origin, plugin, disk_path, hidden), text, source)
        return entries

    def _visible(self) -> dict[str, tuple[SkillMeta, str, Source]]:
        root = self._root_lib()
        if not hasattr(root, "_merged"):
            self.refresh()
        merged = root._merged
        if self.scope is None:
            return merged
        return {key: value for key, value in merged.items() if key in self.scope}

    def _check_version(self, refresh: bool) -> None:
        """The source-version check (spec 3.3): once per call for the legacy
        cadence, skipped entirely when a per-turn pin exists (the turn's snapshot
        was taken at turn start). A library that was never built is always built
        first."""
        if refresh or not hasattr(self._root_lib(), "_merged"):
            self.refresh()

    def catalog(self, *, refresh: bool = True) -> list[SkillMeta]:
        self._check_version(refresh)
        return [entry[0] for _, entry in sorted(self._visible().items())]

    def context_snapshot(
        self,
        view: Collection[str] | None,
        mode: Literal["auto", "catalog", "search"],
        limits: tuple[int, int],
        active_plugin_ids: Collection[str] | None,
    ) -> SkillsSnapshot:
        """The frozen context-channel value for this library (4.3): one snapshot
        per turn, rendered from the current catalog. ``version()`` is read once
        and mixed into the snapshot's own version."""
        return build_skills_snapshot(
            self.version(),
            self.catalog(),
            view=view,
            mode=mode,
            limits=limits,
            active_plugin_ids=active_plugin_ids,
        )

    def meta(self, skill_id: str) -> SkillMeta | None:
        entry = self._visible().get(skill_id)
        return entry[0] if entry else None

    def version(self) -> str:
        root = self._root_lib()
        parts: list[str] = []
        for source in root.sources:
            try:
                value = source.version()
            except Exception:
                snapshot = root._snapshots.get(root.sources.index(source))
                value = snapshot[0] if snapshot else ""
            parts.append(f"{source.id}={value}")
        return hashlib.sha256("\n".join(parts).encode()).hexdigest()

    def diagnostics(self) -> list[Diagnostic]:
        self.refresh()
        output = list(self._root_lib()._diagnostics)
        for source in self.sources:
            getter = getattr(source, "diagnostics", None)
            if callable(getter):
                output.extend(getter())
        return output

    def ref_files(self, skill_id: str) -> list[str]:
        entry = self._visible().get(skill_id)
        if entry is None:
            raise KeyError(skill_id)
        source = entry[2]
        prefix = f"skills/{skill_id}/"
        result: list[str] = []
        for path in source.files(prefix):
            rel = path[len(prefix):]
            if not rel or rel == "SKILL.md" or any(part.startswith(".") or part in SKIP_DIRS for part in rel.split("/")):
                continue
            if Path(rel).suffix.lower() in self.ref_extensions():
                result.append(rel)
        return sorted(result)

    def read(self, skill_id: str, rel_path: str) -> str:
        rel_path = check_rel_path(rel_path)
        entry = self._visible().get(skill_id)
        if entry is None:
            raise KeyError(skill_id)
        text = entry[2].read(f"skills/{skill_id}/{rel_path}")
        raw = text.encode("utf-8")
        if len(raw) > self.max_file_bytes:
            marker = f"\n[truncated at {self.max_file_bytes} bytes]"
            text = raw[: self.max_file_bytes].decode("utf-8", errors="ignore") + marker
        return text

    def ref_extensions(self) -> frozenset[str]:
        raw = self.ref_extensions_source() if callable(self.ref_extensions_source) else self.ref_extensions_source
        return frozenset(_normalise_ext(entry) for entry in raw)

    def scoped(self, ids: Iterable[str]) -> SkillLibrary:
        root = self._root_lib()
        requested = frozenset(ids)
        if self.scope is not None:
            requested &= self.scope
        with root._lock:
            if requested not in root._scopes:
                root._scopes[requested] = SkillLibrary(root.sources, _root=root, _scope=requested)
            return root._scopes[requested]

    def _build_index(self) -> BM25Index[Document]:
        from langchain_text_splitters import RecursiveCharacterTextSplitter
        from ziro.rag.lexical import BM25Index

        docs: list[Document] = []
        for skill_id, (meta, text, _) in sorted(self._root_lib()._merged.items()):
            docs.append(Document(page_content=text, metadata={"skill_name": skill_id, "source": str(meta.path) if meta.path else f"{meta.source_id}:skills/{skill_id}/SKILL.md", "type": "skill"}))
        chunks = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP).split_documents(docs)
        return BM25Index(chunks, [f"{doc.metadata.get('skill_name', '')} {doc.page_content}" for doc in chunks])

    def index(self, *, refresh: bool = True) -> BM25Index[Document]:
        self._check_version(refresh)
        self._visible()
        root = self._root_lib()
        if root._index is None:
            root._index = self._build_index()
        return root._index

    def search(self, query: str, k: int, *, refresh: bool = True) -> list[SkillHit]:
        scored = self.index(refresh=refresh).search_scored(query, (4 * k if self.scope is not None else k))
        hits: list[SkillHit] = []
        for doc, score in scored:
            skill_id = str(doc.metadata.get("skill_name", ""))
            if self.scope is not None and skill_id not in self.scope:
                continue
            hits.append(SkillHit(skill_id, doc.page_content, score))
            if len(hits) == k:
                break
        return hits

    def stats(self, *, refresh: bool = True) -> dict[str, int]:
        self._check_version(refresh)
        roots = 0
        for source in self.sources:
            skill_roots = getattr(source, "skill_roots", None)
            roots += len(skill_roots()) if callable(skill_roots) else 1
        return {
            "skills": len(self.catalog(refresh=False)),
            "chunks": len(self.index(refresh=False)),
            "roots": roots,
        }


_default_library: SkillLibrary | None = None
_default_lock = threading.Lock()


def default_skill_library() -> SkillLibrary:
    global _default_library
    if _default_library is None:
        with _default_lock:
            if _default_library is None:
                from ziro.core.resources import skill_ref_extensions
                from ziro.sources.defaults import ZiroDefaults

                _default_library = SkillLibrary([ZiroDefaults()], ref_extensions=skill_ref_extensions)
    return _default_library
