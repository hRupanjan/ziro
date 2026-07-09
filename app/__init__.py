"""Ziro legacy namespace.

Engine packages moved to ``ziro.*`` (packages/ziro-core). A meta-path finder
aliases every moved ``app.<pkg>`` import to the SAME module object under
``ziro.<pkg>`` — one identity, no double execution, lazy (``import app`` pulls
no torch). Frontend packages (main, tui, commands, onboarding, cli) still live
here for real and are untouched by the finder.

F24: configure HuggingFace offline mode first — before any submodule import can
pull in ``transformers``/``huggingface_hub`` (offline flag frozen at import).
"""
import importlib
import importlib.abc
import importlib.util
import sys

# Moved top-level engine packages/modules: the engine moved to ziro-core.
_MOVED = {
    "_hf_bootstrap", "capabilities", "clarify", "compaction", "core",
    "fs", "graph", "guardrails", "handoff", "hooks", "io", "llm",
    "memory", "permissions", "queue", "rag", "subagents", "tasks",
    "tools", "voice", "webfetch",
}


class _ZiroAliasFinder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Redirect ``app.<moved>`` (any depth) to the identical ``ziro.<moved>``."""

    @staticmethod
    def _target(fullname: str) -> str:
        return "ziro." + fullname.split(".", 1)[1]

    def find_spec(self, fullname, path=None, target=None):
        if not fullname.startswith("app."):
            return None
        head = fullname.split(".", 2)[1]
        if head not in _MOVED:
            return None
        return importlib.util.spec_from_loader(fullname, self)

    def create_module(self, spec):
        return importlib.import_module(self._target(spec.name))

    def exec_module(self, module):  # module already executed under its ziro name
        pass

    def is_package(self, fullname):
        return hasattr(importlib.import_module(self._target(fullname)), "__path__")

    def get_code(self, fullname):  # runpy (python -m) support is intentionally absent
        raise ImportError(
            f"{fullname} moved to {self._target(fullname)}; "
            f"run: python -m {self._target(fullname)}"
        )


if not any(isinstance(f, _ZiroAliasFinder) for f in sys.meta_path):
    sys.meta_path.insert(0, _ZiroAliasFinder())

# HF offline bootstrap: lives in ziro now.
from ziro._hf_bootstrap import configure_hf_offline

configure_hf_offline()
