"""Stop a refused loopback connection before the SDK retries it."""
from __future__ import annotations

import ipaddress
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit

import httpx
from openai import DefaultAsyncHttpxClient, DefaultHttpxClient, OpenAIError


def is_loopback(address: str) -> bool:
    host = urlsplit(address).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


class OllamaRefused(OpenAIError):
    """The SDK propagates OpenAIError unchanged. Ziro only retries its transient subclasses."""


def _refused(exc: BaseException | None) -> bool:
    # httpx wraps httpcore and anyio can group failures for IPv4 and IPv6.
    while exc is not None:
        if isinstance(exc, ConnectionRefusedError) or getattr(exc, "winerror", None) in (10061, 1225):
            return True
        if isinstance(exc, BaseExceptionGroup):
            return all(_refused(child) for child in exc.exceptions)
        exc = exc.__cause__ or exc.__context__
    return False


@contextmanager
def _check_refusal() -> Iterator[None]:
    try:
        yield
    except httpx.ConnectError as exc:
        if _refused(exc):
            raise OllamaRefused(str(exc)) from exc
        raise


class OllamaClient(DefaultHttpxClient):
    def send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        with _check_refusal():
            return super().send(request, **kwargs)


class AsyncOllamaClient(DefaultAsyncHttpxClient):
    async def send(self, request: httpx.Request, **kwargs) -> httpx.Response:
        with _check_refusal():
            return await super().send(request, **kwargs)
