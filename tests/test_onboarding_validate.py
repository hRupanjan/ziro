"""F28 — live key validation against OpenRouter (stubbed transport)."""
from __future__ import annotations

import asyncio

import httpx


def _transport(status: int | None):
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["Authorization"].startswith("Bearer ")
        if status is None:
            raise httpx.ConnectError("offline", request=request)
        return httpx.Response(status)

    return httpx.MockTransport(handler)


def test_ok_invalid_network():
    from app.onboarding.validate import check_openrouter_key

    assert asyncio.run(check_openrouter_key("k", transport=_transport(200))) == "ok"
    assert asyncio.run(check_openrouter_key("k", transport=_transport(401))) == "invalid"
    assert asyncio.run(check_openrouter_key("k", transport=_transport(None))) == "network"
