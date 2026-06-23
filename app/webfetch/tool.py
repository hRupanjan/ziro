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
"""

from __future__ import annotations

import ipaddress
import socket
from html.parser import HTMLParser
from urllib.parse import urlparse

from langchain_core.tools import tool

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

    @tool
    def web_fetch(url: str) -> str:
        """Fetch a web page (or text resource) by URL and return its readable text.

        Use to read documentation, articles, or any public http/https page the user
        references. Returns plain text (HTML stripped) truncated to a fixed length.
        Private, loopback, and denylisted hosts are refused for safety."""
        reason = _validate(url, wcfg)
        if reason:
            return f"web_fetch refused: {reason}."

        # Imported lazily so the dependency only loads when the tool actually runs
        # (it is deferred — most threads never activate it).
        import httpx

        try:
            with httpx.Client(
                follow_redirects=True,
                timeout=wcfg.timeout_seconds,
                max_redirects=wcfg.max_redirects,
                headers={"User-Agent": wcfg.user_agent},
            ) as client:
                resp = client.get(url)
            # Re-validate the FINAL host: a redirect could land on a private target.
            final_reason = _validate(str(resp.url), wcfg)
            if final_reason:
                return f"web_fetch refused after redirect: {final_reason}."
            resp.raise_for_status()
        except httpx.HTTPStatusError as e:
            return f"web_fetch error: HTTP {e.response.status_code} for {url}."
        except httpx.HTTPError as e:
            return f"web_fetch error: {type(e).__name__} fetching {url}: {e}."

        content_type = resp.headers.get("content-type", "").lower()
        body = resp.text
        text = _html_to_text(body) if "html" in content_type else body
        text = text.strip()

        if len(text) > wcfg.max_content_chars:
            text = text[: wcfg.max_content_chars] + "\n…[truncated]"
        if not text:
            return f"web_fetch: {url} returned no extractable text (content-type: {content_type})."
        return f"Fetched {resp.url}:\n\n{text}"

    return [web_fetch]
