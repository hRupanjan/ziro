"""Best-effort "a newer version is on PyPI" check.

Fully optional, fail-silent, and cached. It NEVER blocks a launch and NEVER
raises: opt-out (``ZIRO_NO_UPDATE_CHECK``), a source checkout (no installed
dist), or being offline all resolve to ``None`` — no notification. Reuses the
disk-cache-with-TTL shape from the OpenRouter model catalog.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version

import httpx
from loguru import logger
from packaging.version import InvalidVersion
from packaging.version import parse as _parse

from ziro.core.paths import resolve_user_data_dir

DIST = "ziro"
# The release index host. test.pypi while we ship there; set ZIRO_PYPI_HOST=pypi.org
# (or flip this default) for the prod release. Shared with ``ziro upgrade`` so the
# check and the upgrade always target the same index.
PYPI_HOST = os.environ.get("ZIRO_PYPI_HOST", "test.pypi.org")
_PYPI_JSON = "https://" + PYPI_HOST + "/pypi/{dist}/json"
_CACHE_PATH = resolve_user_data_dir() / "update_check.json"
_CACHE_TTL_S = 24 * 3600
_OPT_OUT_ENV = "ZIRO_NO_UPDATE_CHECK"


@dataclass(frozen=True)
class UpdateInfo:
    """A newer release exists. ``current``/``latest`` are raw PEP 440 strings."""

    current: str
    latest: str

    @property
    def short_latest(self) -> str:
        """``vMAJOR.MINOR.PATCH`` for the badge — mirrors widgets._ziro_version."""
        return "v" + ".".join(self.latest.split("+")[0].split(".")[:3])


def _installed() -> str | None:
    for dist in (DIST, "ziro-core"):
        # ziro-core is the fallback: a half-finished pip uninstall (Windows can't
        # replace a running ziro.exe) removes the `ziro` dist-info but leaves the
        # engine's, and without this the check would silently stop notifying.
        try:
            return _dist_version(dist)
        except PackageNotFoundError:
            continue
    return None  # source checkout / not pip-installed → nothing to update


def _read_cache() -> str | None:
    """The cached latest version if present and younger than the TTL, else None."""
    try:
        mtime = os.path.getmtime(_CACHE_PATH)
    except OSError:
        return None
    if (time.time() - mtime) > _CACHE_TTL_S:
        return None  # stale → refetch
    try:
        return json.loads(_CACHE_PATH.read_text(encoding="utf-8")).get("latest")
    except Exception as exc:  # noqa: BLE001 — corrupt/partial cache → refetch
        logger.debug("update-check cache unreadable; refetching: {}", exc)
        return None


def _write_cache(latest: str) -> None:
    """Best-effort persist; a write failure never breaks a launch."""
    try:
        _CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        _CACHE_PATH.write_text(json.dumps({"latest": latest}), encoding="utf-8")
    except Exception as exc:  # noqa: BLE001
        logger.debug("update-check cache write failed: {}", exc)


def _fetch_latest() -> str | None:
    try:
        r = httpx.get(_PYPI_JSON.format(dist=DIST), timeout=5.0)
        r.raise_for_status()
        return r.json()["info"]["version"]
    except Exception as exc:  # noqa: BLE001 — offline/404/malformed → skip
        logger.debug("update-check fetch failed: {}", exc)
        return None


def fetch_latest_version() -> str | None:
    """The newest release on the index, fetched fresh. ``ziro upgrade`` uses this
    rather than :func:`check_for_update` so it never acts on a day-old cache."""
    return _fetch_latest()


def check_for_update() -> UpdateInfo | None:
    """Blocking. Returns :class:`UpdateInfo` when PyPI has a newer release than the
    installed dist, else ``None``. Safe on any thread; never raises."""
    if os.environ.get(_OPT_OUT_ENV):
        return None
    current = _installed()
    if current is None:
        return None
    latest = _read_cache()
    if latest is None:
        latest = _fetch_latest()
        if latest:  # only cache a real fetch (never persist an outage)
            _write_cache(latest)
    if not latest:
        return None
    try:
        if _parse(latest) > _parse(current):
            return UpdateInfo(current=current, latest=latest)
    except InvalidVersion:
        return None
    return None
