"""FsConfig — policy model for the read_file / grep / glob_files tools.

Loaded by ``load_fs_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``fs_policy.yaml`` yields these defaults (feature on), mirroring
``WebFetchConfig`` / ``load_webfetch_config``.
"""

from __future__ import annotations

from pydantic import BaseModel


class FsConfig(BaseModel):
    enabled: bool = True  # master flag — off → fs tools not registered
    confine: bool = True  # resolve + confine every path under PROJECT_ROOT
    max_read_bytes: int = 256_000
    max_read_lines: int = 2000
    max_grep_matches: int = 200
    max_glob_results: int = 200
    # F27: mutating tools (write_file / edit_file). Registered under the separate
    # "fs_write" namespace so F06 can `ask` on writes while reads stay `allow`.
    # off → the write tools are not registered (read-only fs).
    allow_write: bool = True
    max_write_bytes: int = 512_000  # larger than reads: generated scripts/reports
    ignore_dirs: list[str] = [
        ".git",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        "dist",
        "build",
    ]
