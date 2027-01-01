"""FsConfig — policy model for the read_file / grep / glob_files tools.

Loaded by ``load_fs_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``fs_policy.yaml`` yields these defaults (feature on), mirroring
``WebFetchConfig`` / ``load_webfetch_config``.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

# Shipped sensitive-path denials. Hoisted to a module constant so the security
# FLOOR (ziro.core.resources.fs_deny_floor) can reference the SAME list a code
# constant, non-removable: an agent's `deny_paths` can only ADD to it, never
# shrink below it. See the config-consolidation security floor.
SENSITIVE_DENY_DEFAULTS: list[str] = [
    ".env",           # secrets: OPENROUTER_API_KEY, DATABASE_URL, …
    ".env.*",         # .env.local, .env.production, …
    "*.pem",          # private keys / certs
    "*.key",
    "id_rsa",         # ssh keys
    "id_rsa.*",
    "id_ed25519",
    "id_ed25519.*",
    "*_policy.yaml",  # the agent's own guardrail/permission/tool policy
    "permissions.yaml",
    "hooks.yaml",     # the agent's own hook wiring (egress/audit/loop guards)
    ".git",           # git internals: hooks (RCE-on-commit), config, objects
    ".github",        # CI/CD workflows (RCE-on-trigger / supply-chain backdoor)
    ".ziro",          # ~/.ziro state (key, users, token cache)
    ".ziro-*",        # F57: every named home (ziro --home NAME is ~/.ziro-NAME)
    "secrets.enc",    # F57 encrypted secret store, in any ZIRO_HOME (not only one named .ziro)
    "ziro-home.json", # F57 home id: deleting it loses the home's keyring entries and secrets
    "secrets.salt",   # F57 passphrase key salt: changing it makes secrets.enc unreadable
    "custom_providers.json",  # F61 provider addresses and headers, in any ZIRO_HOME
]


class FsConfig(BaseModel):
    enabled: bool = True  # master flag — off → fs tools not registered
    confine: bool = True  # resolve + confine every path under PROJECT_ROOT
    # Honor .gitignore: gitignored files may be LISTED (glob_files) but never
    # READ (read_file refuses; grep skips them). Respects .gitignore at every
    # directory level in the workspace (nearest level wins, negation `!`
    # supported), matching git semantics. Set false to disable.
    respect_gitignore: bool = True
    # Sensitive-path denylist (security). A file is refused for BOTH read and
    # write — and skipped by grep / hidden from glob — when ANY component of its
    # resolved path (a parent dir name or the filename) matches one of these
    # globs. This is a hard refusal, not a HITL prompt: it stops prompt-injected
    # attempts to read secrets (`.env`, keys) and exfiltrate them, and to tamper
    # with the agent's own guardrail/permission config or git internals. Applies
    # even inside the workspace root, so it is orthogonal to `confine`. Override
    # per agent to widen or tighten; the shipped secret entries are the
    # non-removable FLOOR (see SENSITIVE_DENY_DEFAULTS) — the effective set an fs
    # tool enforces is ``resources.effective_fs_deny_paths(cfg)`` = floor ∪ this.
    deny_paths: list[str] = Field(default_factory=lambda: list(SENSITIVE_DENY_DEFAULTS))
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
    # Scratchpad (tmp:// virtual prefix → <temp>/ziro-<uid>/<key>/<thread>/).
    scratch_enabled: bool = True  # off → tmp:// refused
    ttl_days: int = 7  # gc: delete thread scratch dirs older than this
    clear_on_resume: bool = False  # wipe a thread's scratch when it is resumed
    max_scratch_bytes: int = 268_435_456  # 256 MB per thread; writes past it refused
