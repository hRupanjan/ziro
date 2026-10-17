#!/usr/bin/env python3
"""Sync OpenRouter model prices into Langfuse as custom model definitions.

Langfuse prices a generation only when a model definition matches its model name;
without one every trace costs $0. This reads OpenRouter's public models API (USD per
token), builds one definition per unique model and creates the missing or changed
ones in the Langfuse project named by LANGFUSE_HOST and the public/secret keys.

    uv run python scripts/langfuse_prices.py --dry-run    # print the plan, change nothing
    uv run python scripts/langfuse_prices.py              # apply it

Safe to re-run: unchanged definitions are skipped; a changed price is replaced
(Langfuse has no update call, so delete then create). Only custom definitions are
touched, never Langfuse's built-in ones. Definitions this script no longer
produces are reported, not deleted. Prices apply to generations recorded after
the definition exists; older traces keep their cost.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from typing import Any

import httpx

OPENROUTER_MODELS = "https://openrouter.ai/api/v1/models"
_TIER = {"name": "Standard", "isDefault": True, "priority": 0, "conditions": []}

Definition = dict[str, Any]


def _price(raw: object) -> float | None:
    """A per-token price, or None when absent or variable (OpenRouter uses -1)."""
    try:
        value = float(str(raw))
    except (TypeError, ValueError):
        return None
    return value if value >= 0 else None


def build_prices(pricing: Mapping[str, object]) -> dict[str, float] | None:
    """Langfuse usage-key prices for one OpenRouter ``pricing`` block, or None to skip.

    Langfuse reports ``input`` net of cached tokens and ``output`` net of reasoning
    tokens, each under its own key, so every key needs a price or those tokens cost $0.
    OpenRouter bills cached reads, cache writes and reasoning at the prompt or
    completion rate unless it lists a specific rate.
    """
    prompt, completion = _price(pricing.get("prompt")), _price(pricing.get("completion"))
    if prompt is None or completion is None:
        return None
    reasoning = _price(pricing.get("internal_reasoning"))
    cache_read = _price(pricing.get("input_cache_read"))
    cache_write = _price(pricing.get("input_cache_write"))
    return {
        "input": prompt,
        "output": completion,
        "output_reasoning": completion if reasoning is None else reasoning,
        "input_cache_read": prompt if cache_read is None else cache_read,
        "input_cache_creation": prompt if cache_write is None else cache_write,
    }


def build_definitions(models: Sequence[Mapping[str, Any]]) -> tuple[list[Definition], list[str]]:
    """One definition per unique OpenRouter model id, plus the ids skipped (variable price).

    A model also matches its dated ``canonical_slug`` unless that string is another
    model's own id or is claimed by more than one model (the id always wins).
    """
    unique = {str(m["id"]): m for m in models}
    slug_owners: dict[str, list[str]] = {}
    for mid, m in unique.items():
        slug = m.get("canonical_slug")
        if slug and slug != mid:
            slug_owners.setdefault(str(slug), []).append(mid)
    definitions: list[Definition] = []
    skipped: list[str] = []
    for mid, m in sorted(unique.items()):
        prices = build_prices(m.get("pricing") or {})
        if prices is None:
            skipped.append(mid)
            continue
        names = [mid]
        slug = m.get("canonical_slug")
        if slug and slug != mid and slug not in unique and slug_owners.get(str(slug)) == [mid]:
            names.append(str(slug))
        pattern = "(?i)^(" + "|".join(re.escape(n) for n in names) + ")$"
        definitions.append(
            {
                "modelName": mid,
                "matchPattern": pattern,
                "unit": "TOKENS",
                "pricingTiers": [{**_TIER, "prices": prices}],
            }
        )
    return definitions, skipped


def _signature(d: Mapping[str, Any]) -> tuple[str, tuple[tuple[str, float], ...]]:
    tiers = d.get("pricingTiers") or []
    prices = tiers[0]["prices"] if tiers else {}
    return str(d["matchPattern"]), tuple(sorted((k, float(v)) for k, v in prices.items()))


def plan(
    wanted: Sequence[Definition], existing_custom: Sequence[Mapping[str, Any]]
) -> tuple[list[Definition], list[tuple[str, Definition]], int, list[str]]:
    """(to create, [(old id, new definition)] to replace, unchanged count, stale names)."""
    have = {str(m["modelName"]): m for m in existing_custom}
    create: list[Definition] = []
    replace: list[tuple[str, Definition]] = []
    unchanged = 0
    for d in wanted:
        old = have.get(d["modelName"])
        if old is None:
            create.append(d)
        elif _signature(old) == _signature(d):
            unchanged += 1
        else:
            replace.append((str(old["id"]), d))
    stale = sorted(set(have) - {d["modelName"] for d in wanted})
    return create, replace, unchanged, stale


class Langfuse:
    """The few Langfuse public-API calls needed. Raw REST: the SDK's typed list() rejects newer fields."""

    def __init__(self) -> None:
        try:
            host = os.environ["LANGFUSE_HOST"].rstrip("/")
            auth = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"])
        except KeyError as exc:
            sys.exit(f"error: {exc.args[0]} is not set (load .env or export it)")
        self._http = httpx.Client(base_url=f"{host}/api/public", auth=auth, timeout=30)

    def _send(self, method: str, path: str, **kw: Any) -> httpx.Response:
        for attempt in range(6):
            resp = self._http.request(method, path, **kw)
            if resp.status_code != 429:
                resp.raise_for_status()
                return resp
            time.sleep(float(resp.headers.get("retry-after", 2 ** attempt)))
        resp.raise_for_status()
        return resp

    def custom_models(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        page = 1
        while True:
            body = self._send("GET", "/models", params={"page": page, "limit": 100}).json()
            out += [m for m in body["data"] if not m.get("isLangfuseManaged")]
            if page >= body["meta"]["totalPages"]:
                return out
            page += 1

    def create(self, definition: Definition) -> None:
        self._send("POST", "/models", json=definition)

    def delete(self, model_id: str) -> None:
        self._send("DELETE", f"/models/{model_id}")


def fetch_openrouter() -> list[dict[str, Any]]:
    resp = httpx.get(OPENROUTER_MODELS, timeout=60)
    resp.raise_for_status()
    return list(resp.json()["data"])


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true", help="print the plan and change nothing")
    args = ap.parse_args(argv)

    try:
        from ziro.state.env_store import load_env_layers

        load_env_layers()
    except ImportError:  # outside the ziro venv: rely on the process environment
        pass

    wanted, skipped = build_definitions(fetch_openrouter())
    lf = Langfuse()
    create, replace, unchanged, stale = plan(wanted, lf.custom_models())
    print(
        f"openrouter: {len(wanted)} priced models ({len(skipped)} skipped, variable price)\n"
        f"langfuse:   {len(create)} to create, {len(replace)} to replace, {unchanged} unchanged"
    )
    if stale:
        print(f"not produced by this run (left as is): {len(stale)}, e.g. {', '.join(stale[:5])}")
    if args.dry_run:
        for d in create[:5]:
            print(f"  + {d['modelName']}  {d['pricingTiers'][0]['prices']}")
        return 0
    for old_id, d in replace:
        lf.delete(old_id)
        lf.create(d)
    for d in create:
        lf.create(d)
    print(f"done: {len(create)} created, {len(replace)} replaced")
    return 0


if __name__ == "__main__":
    sys.exit(main())
