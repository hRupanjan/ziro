"""The ``web_fetch`` deferred tool — fetch a URL and return cleaned plain text.

Registered like the F09 subagent tools (``app/tools/bootstrap.py``) under the
``webfetch`` namespace, gated by ``webfetch_policy.yaml`` ``enabled``. It is a
deferred tool: discoverable via ``search_tools`` and activated with
``load_tools(["webfetch:web_fetch"])`` — never bound until then, keeping the core
token budget lean.

Safety: an SSRF guard resolves the hostname and refuses loopback / private /
link-local targets (``block_private_hosts``) plus an explicit ``denylist_hosts``;
only ``allowed_schemes`` (http/https by default) are permitted. HTML is reduced to
text with the stdlib parser (no extra dependency) and truncated to
``max_content_chars``.

Response cache (F-cache): successful payloads are memoized in an in-memory
:class:`CacheService` keyed by the *final* URL (the post-redirect URL the
server actually served). Refusals, transport errors, and empty responses
bypass the cache so transient failures are not pinned. The cache is opt-out
via ``WebFetchConfig.cache_enabled=False`` and is shared between every tool
built by ``make_webfetch_tools(cfg)`` — one process, one cache per config.
"""

from __future__ import annotations

import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse

from langchain_core.tools import tool

from app.core.cache import CacheConfig, CacheService
from app.webfetch.models import WebFetchConfig

# Tags whose textual content is noise, not page content.
_SKIP_TAGS = {"script", "style", "noscript", "head", "template", "svg"}


class _TextExtractor(HTMLParser):
    """Collapse HTML into readable text, dropping script/style/markup."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._chunks: list[str] = []
        self._skip_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in _SKIP_TAGS:
            self._skip_depth += 1

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth:
            return
        text = data.strip()
        if text:
            self._chunks.append(text)

    def get_text(self) -> str:
        return "\n".join(self._chunks)


def _html_to_text(html: str) -> str:
    parser = _TextExtractor()
    try:
        parser.feed(html)
    except Exception:
        # Malformed markup → best-effort partial text rather than a hard failure.
        pass
    return parser.get_text()


def _host_is_blocked(host: str, cfg: WebFetchConfig) -> str | None:
    """Return a refusal reason if ``host`` must not be fetched, else ``None``."""
    lowered = host.lower()
    for bad in cfg.denylist_hosts:
        if bad.lower() in lowered:
            return f"host '{host}' is denylisted"
    if not cfg.block_private_hosts:
        return None
    # Resolve every address the host maps to; refuse if ANY is non-public
    # (defends against DNS rebinding to a private IP).
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror:
        return f"host '{host}' could not be resolved"
    for info in infos:
        addr = str(info[4][0])
        try:
            ip = ipaddress.ip_address(addr.split("%", 1)[0])  # strip zone id
        except ValueError:
            continue
        # Unwrap IPv4-mapped IPv6 (e.g. ::ffff:127.0.0.1) so the classification
        # below sees the real v4 address — IPv6Address.is_loopback is False for it.
        mapped = getattr(ip, "ipv4_mapped", None)
        if mapped is not None:
            ip = mapped
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_reserved
            or ip.is_multicast
            or ip.is_unspecified
        ):
            return f"host '{host}' resolves to a non-public address ({addr})"
    return None


def _validate(url: str, cfg: WebFetchConfig) -> str | None:
    """Return a refusal reason if ``url`` is not fetchable under ``cfg``, else ``None``."""
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {s.lower() for s in cfg.allowed_schemes}:
        return f"scheme '{parsed.scheme}' is not allowed (allowed: {cfg.allowed_schemes})"
    if not parsed.hostname:
        return "URL has no host"
    return _host_is_blocked(parsed.hostname, cfg)


def make_webfetch_tools(cfg: WebFetchConfig | None = None) -> list:
    """Build the ``web_fetch`` deferred tool bound to ``cfg``."""
    wcfg = cfg or WebFetchConfig()
    # One cache per tool factory call. Shared across invocations of the tool
    # itself, but isolated from any other tool built elsewhere with a
    # different config — process-local and bounded by ``cache_max_size``.
    cache = CacheService(
        CacheConfig(
            enabled=wcfg.cache_enabled,
            max_size=wcfg.cache_max_size,
            default_ttl_seconds=wcfg.cache_ttl_seconds,
            key_prefix="webfetch:",
        )
    )

    @tool
    def web_fetch(url: str) -> str:
        """Fetch a web page (or text resource) by URL and return its readable text.

        Use to read documentation, articles, or any public http/https page the user
        references. Returns plain text (HTML stripped) truncated to a fixed length.
        Private, loopback, and denylisted hosts are refused for safety. Successful
        responses are cached in-memory for ``cache_ttl_seconds`` (default 5 min) so
        repeated reads of the same URL do not re-hit the network; set
        ``cache_enabled=False`` on the policy to disable."""
        reason = _validate(url, wcfg)
        if reason:
            return f"web_fetch refused: {reason}."

        # Imported lazily so the dependency only loads when the tool actually runs
        # (it is deferred — most threads never activate it).
        import httpx

        # Fast path: a previous call to this exact URL already produced a
        # success payload — return it without touching the network. We do this
        # BEFORE the redirect walk because most calls are direct (no redirect)
        # and a hit here is the cheapest possible outcome.
        if cache.enabled:
            hit = cache.get(url)
            if hit is not None:
                return hit

        # Walk redirects manually with follow_redirects=False so EVERY hop is
        # validated *before* the request fires. Auto-follow would connect to an
        # intermediate private host (the SSRF) before we could re-check the final
        # URL — validating only the last hop is too late.
        try:
            with httpx.Client(
                follow_redirects=False,
                timeout=wcfg.timeout_seconds,
                headers={"User-Agent": wcfg.user_agent},
            ) as client:
                current = url
                for _ in range(wcfg.max_redirects + 1):
                    reason = _validate(current, wcfg)
                    if reason:
                        return f"web_fetch refused: {reason}."
                    resp = client.get(current)
                    if resp.is_redirect and resp.next_request is not None:
                        current = str(resp.next_request.url)  # resolves Location vs current
                        continue
                    break
                else:
                    return "web_fetch error: too many redirects."
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            return f"web_fetch error: HTTP {e.response.status_code} for {url}."
        except httpx.HTTPError as e:
            return f"web_fetch error: {type(e).__name__} fetching {url}: {e}."

        final_url = str(resp.url)
        # Slow-path cache check: if a *previous* call to a redirector landed on
        # this same final URL, we can short-circuit. (We still incurred one
        # redirect-hop's network cost to discover that — that's the trade-off
        # for keying under the final URL: a redirector can map to many final
        # URLs and the user wants each final response cached independently.)
        if cache.enabled and final_url != url:
            hit = cache.get(final_url)
            if hit is not None:
                return hit

        content_type = resp.headers.get("content-type", "").lower()
        body = resp.text
        text = _html_to_text(body) if "html" in content_type else body
        text = text.strip()

        if len(text) > wcfg.max_content_chars:
            text = text[: wcfg.max_content_chars] + "\n…[truncated]"
        if not text:
            return f"web_fetch: {url} returned no extractable text (content-type: {content_type})."
        result = f"Fetched {resp.url}:\n\n{text}"

        # Only cache successful, non-empty payloads. Errors and empty responses
        # are deliberately NOT cached so a transient 503 or a page that loads
        # later stays reachable. We store under BOTH the final URL (the
        # post-redirect URL the server actually served) AND the user-supplied
        # URL so a repeat call to a redirector short-circuits before even
        # touching httpx. Both entries share the same TTL, so a redirector
        # that changes its destination invalidates both at the same time.
        if cache.enabled:
            cache.set(final_url, result)
            if final_url != url:
                cache.set(url, result)

        return result

    return [web_fetch]
