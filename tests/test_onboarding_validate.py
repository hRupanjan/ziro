"""Provider-aware key validation."""

from __future__ import annotations

import httpx
import pytest

from ziro_cli.onboarding.validate import check_provider_key


def _transport(status: int) -> httpx.MockTransport:
    return httpx.MockTransport(lambda req: httpx.Response(status))


@pytest.mark.parametrize("provider,url_host", [
    ("openrouter", "openrouter.ai"),
    ("anthropic", "api.anthropic.com"),
])
async def test_ok_and_invalid(provider, url_host):
    assert await check_provider_key(provider, "k", transport=_transport(200)) == "ok"
    assert await check_provider_key(provider, "k", transport=_transport(401)) == "invalid"


async def test_network_failure_is_network():
    def _boom(req):
        raise httpx.ConnectError("down")
    t = httpx.MockTransport(_boom)
    assert await check_provider_key("anthropic", "k", transport=t) == "network"
