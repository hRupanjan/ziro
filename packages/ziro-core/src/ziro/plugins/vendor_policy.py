"""D102: the vendor-specific plugin and marketplace lists.

The lists are DATA, shipped inside the package: ``ziro/plugins/data/vendor_policy.yaml``.
This module holds no vendor name of its own; it reads that file and applies it. The
bundled values are the vendor's defaults; a Ziro official list (D92) adds entries to
the same file later.

The bundled file is read-only data, never user input. A missing or malformed file is a
packaging bug, so the loader never raises: it logs a debug line and returns the
fail-closed policy, which can only refuse, never widen access. Callers that must see
the packaging bug use :func:`load_vendor_policy_strict`.
"""

from __future__ import annotations

import functools
import importlib.resources
import re
from importlib.resources.abc import Traversable
from typing import Literal

import yaml
from loguru import logger
from pydantic import BaseModel, ConfigDict, ValidationError

MAX_POLICY_BYTES = 64 * 1024  # the bundled file is about 1 KB; more is not the bundled file


class ReservedPluginNames(BaseModel):
    """The plugin-name rules (the validator applies them to the normalized name)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    error_prefixes: tuple[str, ...]
    error_exact: frozenset[str]
    official_with: frozenset[str]
    warning_words: frozenset[str]

    @property
    def fail_closed(self) -> bool:
        """The empty prefix matches every name: the rules of the fail-closed policy."""
        return "" in self.error_prefixes


class ReservedMarketplaceNames(BaseModel):
    """The reserved marketplace names and the one org allowed to carry them."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    names: frozenset[str]
    official_with: frozenset[str]
    allowed_github_org: str

    def is_reserved(self, name: str) -> bool:
        """Is this marketplace name reserved for the vendor?

        A rule set with no names and no ``official_with`` word is the fail-closed
        policy (the bundled file could not be read): every name is reserved then.
        """
        n = name.lower()
        if not self.names and not self.official_with:
            return True
        return n in self.names or ("official" in n and any(w in n for w in self.official_with))

    def source_allowed(self, source: str) -> bool:
        """May this source carry a reserved name? Only a repo of the allowed org."""
        s = source.strip().lower()
        org = self.allowed_github_org.strip().lower()
        if not org:
            return False
        for prefix in (
            f"{org}/",
            f"https://github.com/{org}/",
            f"git@github.com:{org}/",
            f"ssh://git@github.com:{org}/",
        ):
            if s.startswith(prefix):
                rest = s[len(prefix):]
                return bool(rest) and "/" not in rest
        return False


class OfficialMarketplace(BaseModel):
    """One entry of the vendor's official marketplace list."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    source: str | None = None
    auto_update: bool = False


class VendorPolicy(BaseModel):
    """The whole bundled policy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reserved_plugin_names: ReservedPluginNames
    reserved_marketplace_names: ReservedMarketplaceNames
    official_marketplaces: tuple[OfficialMarketplace, ...]

    def official_auto_update(self, name: str) -> bool:
        """Does this marketplace auto-update by default?"""
        return any(o.name == name and o.auto_update for o in self.official_marketplaces)

    @classmethod
    def fail_closed(cls) -> "VendorPolicy":
        """The policy used when the bundled file cannot be read: every marketplace name
        is reserved, no source is allowed and no marketplace auto-updates. The plugin
        rules refuse every name too (the empty prefix matches every name)."""
        return cls(
            reserved_plugin_names=ReservedPluginNames(
                error_prefixes=("",),
                error_exact=frozenset(),
                official_with=frozenset(),
                warning_words=frozenset(),
            ),
            reserved_marketplace_names=ReservedMarketplaceNames(
                names=frozenset(),
                official_with=frozenset(),
                allowed_github_org="",
            ),
            official_marketplaces=(),
        )


def _policy_resource() -> Traversable:
    """The bundled policy file (read-only data inside the package)."""
    return importlib.resources.files("ziro.plugins") / "data" / "vendor_policy.yaml"


def _invalid(reason: str) -> ValidationError:
    """A validation error for a bundled file that cannot be used (never carries content)."""
    return ValidationError.from_exception_data(
        "VendorPolicy",
        [{"type": "value_error", "loc": (), "input": None, "ctx": {"error": reason}}],
    )


def _read_policy() -> VendorPolicy:
    """Read and validate the bundled file.

    Raises FileNotFoundError (missing or unreadable) or ValidationError (unusable
    content): a packaging bug, never user input.
    """
    res = _policy_resource()
    try:
        with res.open("rb") as fh:
            raw: bytes = fh.read(MAX_POLICY_BYTES + 1)
    except (OSError, ValueError, RuntimeError) as exc:
        raise FileNotFoundError("the bundled vendor policy is missing") from exc
    if len(raw) > MAX_POLICY_BYTES:
        raise _invalid("the bundled vendor policy is larger than the read limit")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise _invalid("the bundled vendor policy is not valid UTF-8") from exc
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise _invalid("the bundled vendor policy is not valid YAML") from exc
    return VendorPolicy.model_validate(data)


@functools.cache
def load_vendor_policy() -> VendorPolicy:
    """D102: the bundled vendor policy. Never raises.

    A missing or malformed bundled file is a packaging bug: the loader logs a debug
    line and returns the fail-closed policy, which refuses where a broken policy
    could otherwise widen access.
    """
    try:
        return _read_policy()
    except Exception as exc:  # noqa: BLE001, a broken policy must never crash a caller
        logger.debug("bundled vendor policy unusable: {}", type(exc).__name__)
        return VendorPolicy.fail_closed()


@functools.cache
def load_vendor_policy_strict() -> VendorPolicy:
    """The strict form of the loader: a missing or malformed bundled file raises
    (FileNotFoundError / pydantic.ValidationError) instead of degrading to the
    fail-closed policy. For a caller that must see the packaging bug."""
    return _read_policy()


_SEP_RUN = re.compile(r"[\s_.\-]+")


def plugin_name_verdict(name: str) -> Literal["error", "warning"] | None:
    """The ONE plugin-name rule (D102), used by the installer and by ``ziro plugin validate``.

    ``error``: the name is reserved (exact, a prefix, or ``official`` together with a vendor
    word, whether as a substring of the name or as a whole word after splitting on ``-_.`` and
    spaces, so ``claudeofficial`` and ``unofficial-claude`` and ``claude_official`` all count).
    ``warning``: the name holds a brand word elsewhere. The rules are the bundled data only."""
    rules = load_vendor_policy().reserved_plugin_names
    raw = name.lower()
    norm = _SEP_RUN.sub("-", name.strip().lower()).strip("-")
    words = set(norm.split("-"))
    for n in (raw, norm):
        if n in rules.error_exact or n.startswith(rules.error_prefixes):
            return "error"
    if ("official" in raw and any(w in raw for w in rules.official_with)) or (
        "official" in words and words & rules.official_with
    ):
        return "error"
    return "warning" if words & rules.warning_words else None
