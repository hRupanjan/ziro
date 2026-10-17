import importlib.util
import re
from pathlib import Path

_spec = importlib.util.spec_from_file_location(
    "langfuse_prices", Path(__file__).parent.parent / "scripts" / "langfuse_prices.py"
)
assert _spec and _spec.loader
lp = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lp)


def _model(mid, prompt="0.000001", completion="0.000004", slug=None, **extra):
    return {"id": mid, "canonical_slug": slug or mid, "pricing": {"prompt": prompt, "completion": completion, **extra}}


def test_prices_default_cache_and_reasoning_to_the_base_rates():
    p = lp.build_prices({"prompt": "0.000001", "completion": "0.000004"})
    assert p == {
        "input": 1e-6, "output": 4e-6, "output_reasoning": 4e-6,
        "input_cache_read": 1e-6, "input_cache_creation": 1e-6,
    }


def test_prices_use_listed_cache_and_reasoning_rates():
    p = lp.build_prices({"prompt": "1e-6", "completion": "4e-6", "input_cache_read": "1e-7",
                         "input_cache_write": "1.25e-6", "internal_reasoning": "2e-6"})
    assert (p["input_cache_read"], p["input_cache_creation"], p["output_reasoning"]) == (1e-7, 1.25e-6, 2e-6)


def test_variable_and_malformed_prices_are_skipped():
    assert lp.build_prices({"prompt": "-1", "completion": "-1"}) is None
    assert lp.build_prices({"prompt": "0.1"}) is None
    assert lp.build_prices({"prompt": "x", "completion": "0.1"}) is None
    assert lp.build_prices({"prompt": "0", "completion": "0"})["input"] == 0.0  # free models are priced at zero


def test_unique_ids_one_definition_each_and_variable_ones_reported():
    models = [_model("a/x"), _model("a/x"), _model("a/y"), _model("openrouter/auto", "-1", "-1")]
    defs, skipped = lp.build_definitions(models)
    assert [d["modelName"] for d in defs] == ["a/x", "a/y"] and skipped == ["openrouter/auto"]


def test_pattern_matches_id_and_dated_slug_exactly_and_nothing_else():
    (d,), _ = lp.build_definitions([_model("a/m.1", slug="a/m.1-20260101")])
    pat = d["matchPattern"]
    assert re.search(pat, "a/m.1") and re.search(pat, "A/M.1-20260101")
    assert not re.search(pat, "a/m.1:free") and not re.search(pat, "a/mx1") and not re.search(pat, "b/a/m.1")


def test_slug_that_is_another_models_id_or_shared_goes_to_the_id_owner_only():
    defs, _ = lp.build_definitions([
        _model("a/base", slug="a/base-dated"),
        _model("a/base-dated", prompt="0.5", completion="0.5", slug="a/base-dated"),
        _model("a/p", slug="a/shared"),
        _model("a/q", slug="a/shared"),
    ])
    by = {d["modelName"]: d["matchPattern"] for d in defs}
    assert not re.search(by["a/base"], "a/base-dated") and re.search(by["a/base-dated"], "a/base-dated")
    assert not re.search(by["a/p"], "a/shared") and not re.search(by["a/q"], "a/shared")


def _existing(d, mid="id1"):
    return {"id": mid, "modelName": d["modelName"], "matchPattern": d["matchPattern"],
            "pricingTiers": d["pricingTiers"]}


def test_plan_creates_replaces_skips_and_reports_stale():
    (a,), _ = lp.build_definitions([_model("a/same")])
    (b_new,), _ = lp.build_definitions([_model("a/changed", completion="0.000009")])
    (b_old,), _ = lp.build_definitions([_model("a/changed")])
    (c,), _ = lp.build_definitions([_model("a/new")])
    (gone,), _ = lp.build_definitions([_model("a/gone")])
    create, replace, unchanged, stale = lp.plan(
        [a, b_new, c], [_existing(a, "1"), _existing(b_old, "2"), _existing(gone, "3")]
    )
    assert [d["modelName"] for d in create] == ["a/new"]
    assert [(i, d["modelName"]) for i, d in replace] == [("2", "a/changed")]
    assert unchanged == 1 and stale == ["a/gone"]
