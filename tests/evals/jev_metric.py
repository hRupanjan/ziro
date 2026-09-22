"""Jev correctness metric — TypeSafe's "System One" decision model as a DeepEval
metric, via the official typesafe-sdk.

Jev does not generate prose, so it cannot back a GEval/TaskCompletion judge. It
answers typed questions about a state and returns calibrated probabilities. We
pose one Noul (yes/no) question — "does the reply answer the input consistently
with the expected output?" — and use the returned probability as the score.

Backend (ZIRO_EVAL_JEV_BACKEND):
  openrouter (default) -> OpenRouter, reuses OPENROUTER_API_KEY. The SDK's request
                          path is fixed to /v1/systemone, but OpenRouter serves the
                          model at /api/alpha/decisions, so a small transport
                          rewrites the path; base_url + api_key alone is not enough.
  typesafe             -> TypeSafe direct, needs TYPESAFE_API_KEY and
                          TYPESAFE_BASE_URL=https://api.typesafe.ai (host only; the
                          SDK appends /v1/systemone itself).
The response body ({"answers": {...}}) is identical, so scoring is backend-agnostic.
load_env_layers() surfaces keys kept in the layered ~/.ziro/.env. Opt in with
ZIRO_EVAL_JEV=1.
"""

from __future__ import annotations

import os
from typing import Any

import httpx2
from deepeval.metrics import BaseMetric
from deepeval.test_case import LLMTestCase
from typesafe_sdk import Answer, Noul, NoulAnswer, Question, TypeSafeClient

from ziro.state.env_store import load_env_layers

load_env_layers()

_BACKEND = os.getenv("ZIRO_EVAL_JEV_BACKEND", "openrouter").lower()
_OPENROUTER_BASE_URL = "https://openrouter.ai"
_SDK_PATH = "/v1/systemone"
_OPENROUTER_PATH = "/api/alpha/decisions"

# OpenRouter namespaces the model; TypeSafe direct uses the bare name.
_DEFAULT_MODEL = "~typesafe/jev-latest" if _BACKEND == "openrouter" else "jev-latest"
JEV_MODEL = os.getenv("ZIRO_EVAL_JEV_MODEL", _DEFAULT_MODEL)
# Pin a per-call cost so deepeval's cost accumulator gets a number instead of
# None (which crashes it — see judge.py). Blog quotes ~$0.00035/call.
_COST_PER_CALL = float(os.getenv("ZIRO_EVAL_JEV_COST", "0.00035"))

_CORRECTNESS_INSTRUCTIONS = (
    "The reply answers the input accurately and consistently with the expected "
    "output. It is true when the reply gives a correct answer that does not "
    "contradict the expected output; extra helpful detail or different phrasing "
    "is fine. It is false when the reply makes a claim that contradicts the "
    "expected output, or refuses to answer an answerable question."
)

class _OpenRouterTransport(httpx2.BaseTransport):
    """Rewrite the SDK's fixed /v1/systemone path to OpenRouter's decisions path.

    ponytail: pinned to the two known paths; if the SDK gains a decisions
    endpoint or OpenRouter starts serving /v1/systemone, delete this and pass
    base_url alone.
    """

    def __init__(self) -> None:
        self._inner = httpx2.HTTPTransport()

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == _SDK_PATH:
            request.url = request.url.copy_with(path=_OPENROUTER_PATH)
        return self._inner.handle_request(request)

    def close(self) -> None:
        self._inner.close()


_client: TypeSafeClient | None = None


def _get_client() -> TypeSafeClient:
    """Lazily build one long-lived client for the selected backend."""
    global _client
    if _client is None:
        if _BACKEND == "openrouter":
            key = os.getenv("OPENROUTER_API_KEY")
            if not key:
                raise RuntimeError(
                    "OPENROUTER_API_KEY is not configured — run 'ziro setup' first"
                )
            _client = TypeSafeClient(
                api_key=key,
                base_url=_OPENROUTER_BASE_URL,
                transport=_OpenRouterTransport(),
            )
        else:
            _client = TypeSafeClient()  # reads TYPESAFE_API_KEY
    return _client


def _answers(state: Any, questions: dict[str, Question]) -> dict[str, Answer]:
    """Ask Jev the given typed questions about state; return the answers map.

    Split out so the self-check can stub the SDK call without a network round.
    """
    resp = _get_client().system_one(state=state, questions=questions, model=JEV_MODEL)
    return resp.answers


class JevCorrectness(BaseMetric):
    """Score a reply's correctness with Jev's Noul probability (0.0-1.0)."""

    def __init__(self, threshold: float | None = None) -> None:
        self.threshold = (
            threshold
            if threshold is not None
            else float(os.getenv("ZIRO_EVAL_JEV_THRESHOLD", "0.5"))
        )
        # Jev answers directly; no LLM judge model, and sync so deepeval does not
        # demand a_measure via async_mode.
        self.async_mode = False
        self.model = None
        self.evaluation_cost = 0.0

    def measure(self, test_case: LLMTestCase, *args: Any, **kwargs: Any) -> float:
        answers = _answers(
            state={
                "input": test_case.input,
                "actual_output": test_case.actual_output,
                "expected_output": test_case.expected_output,
            },
            questions={"correct": Noul(instructions=_CORRECTNESS_INSTRUCTIONS)},
        )
        answer = answers["correct"]
        if not isinstance(answer, NoulAnswer):
            raise TypeError(f"expected a Noul answer, got {type(answer).__name__}")
        score = float(answer.noul)
        self.score = score
        self.reason = f"Jev p(correct)={score:.2f} (threshold {self.threshold:.2f})"
        self.evaluation_cost = _COST_PER_CALL
        self.success = self.is_successful()
        return score

    async def a_measure(self, test_case: LLMTestCase, *args: Any, **kwargs: Any) -> float:
        return self.measure(test_case, *args, **kwargs)

    @property
    def __name__(self) -> str:
        return "Jev Correctness"


def _self_check() -> None:
    """Network-free check of the scoring/threshold logic against a stubbed Jev.

    measure() reaches Jev through _answers in this module's globals, so patching
    globals() here hits the running copy whether imported or run as __main__.
    """
    g = globals()
    original = g["_answers"]
    g["_answers"] = lambda state, questions: {"correct": NoulAnswer(type="noul", noul=0.9)}
    try:
        metric = JevCorrectness(threshold=0.5)
        tc = LLMTestCase(input="2+2?", actual_output="4", expected_output="4")
        assert metric.measure(tc) == 0.9
        assert metric.is_successful() is True

        # Below threshold -> failure.
        g["_answers"] = lambda state, questions: {"correct": NoulAnswer(type="noul", noul=0.2)}
        low = JevCorrectness(threshold=0.5)
        assert low.measure(tc) == 0.2
        assert low.is_successful() is False
    finally:
        g["_answers"] = original

    # OpenRouter transport rewrites the SDK path to the decisions endpoint.
    seen: dict[str, str] = {}

    class _Rec(httpx2.BaseTransport):
        def handle_request(self, request: httpx2.Request) -> httpx2.Response:
            seen["path"] = request.url.path
            return httpx2.Response(200, json={"answers": {}})

    transport = _OpenRouterTransport()
    transport._inner = _Rec()  # type: ignore[assignment]
    transport.handle_request(httpx2.Request("POST", "https://openrouter.ai/v1/systemone"))
    assert seen["path"] == _OPENROUTER_PATH, seen
    print("jev_metric self-check OK")


if __name__ == "__main__":
    _self_check()
