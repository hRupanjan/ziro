"""The ``web_fetch`` deferred tool — fetch a URL and return cleaned plain text.

Registered like the F09 subagent tools (``ziro/tools/bootstrap.py``) under the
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
from typing import NamedTuple
from urllib.parse import urljoin, urlparse, urlunparse

from langchain_core.tools import tool

from ziro.webfetch.models import WebFetchConfig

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


def _classify(addr: str) -> bool:
    """True when ``addr`` is a non-public (private/loopback/etc.) IP."""
    try:
        ip = ipaddress.ip_address(addr.split("%", 1)[0])  # strip zone id
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        # An IPv6 form that carries an IPv4 address is as public as that address. Python unwraps mapped, 6to4
        # and Teredo; NAT64 (64:ff9b::/96) and the deprecated compatible form (::/96) are matched by prefix.
        packed = ip.packed
        if ip.ipv4_mapped or ip.sixtofour:
            ip = ip.ipv4_mapped or ip.sixtofour  # type: ignore[assignment]
        elif ip.teredo:
            ip = ip.teredo[1]
        elif packed[:12] in (bytes.fromhex("0064ff9b" + "00" * 8), bytes(12)):
            ip = ipaddress.IPv4Address(packed[12:])
    return (
        ip.is_private
        or not ip.is_global  # the shared 100.64.0.0/10 range (carrier NAT, Alibaba metadata) is not "private"
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


class _Pin(NamedTuple):
    """A vetted connection target: connect to ``ip`` but present ``host`` (Host
    header + TLS SNI). ``ip is None`` means "connect normally" (SSRF guard off)."""

    scheme: str
    host: str  # original hostname (Host header + cert/SNI identity)
    port: int
    ip: str | None  # vetted address to actually connect to
    parsed: tuple  # urlparse result of the hostname URL (path/query/fragment)


def _vet(url: str, cfg: WebFetchConfig) -> tuple[str | None, _Pin | None]:
    """Resolve+validate ``url`` ONCE and return a connection pin, closing the
    DNS-rebinding TOCTOU: the exact address we vet is the address we connect to,
    so no second lookup at connect time can swap in a private IP (advisory R5)."""
    parsed = urlparse(url)
    scheme = parsed.scheme.lower()
    if scheme not in {s.lower() for s in cfg.allowed_schemes}:
        return f"scheme '{parsed.scheme}' is not allowed (allowed: {cfg.allowed_schemes})", None
    host = parsed.hostname
    if not host:
        return "URL has no host", None
    lowered = host.lower()
    for bad in cfg.denylist_hosts:
        if bad.lower() in lowered:
            return f"host '{host}' is denylisted", None
    port = parsed.port or (443 if scheme == "https" else 80)
    if not cfg.block_private_hosts:
        # Guard disabled → no pinning, connect normally (preserves prior behavior).
        return None, _Pin(scheme, host, port, None, tuple(parsed))
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror:
        return f"host '{host}' could not be resolved", None
    vetted: list[str] = []
    for info in infos:
        addr = str(info[4][0])
        if _classify(addr):
            return f"host '{host}' resolves to a non-public address ({addr})", None
        vetted.append(addr)
    if not vetted:
        return f"host '{host}' could not be resolved", None
    return None, _Pin(scheme, host, port, vetted[0], tuple(parsed))


def pin_request(pin: _Pin) -> tuple[str, dict[str, str], dict[str, str]]:
    """``(url, headers, extensions)`` for ``pin``. When an IP is pinned, connect to the IP literal
    while presenting the original host (Host header + TLS SNI) so the second DNS
    lookup that a plain hostname request would do never happens."""
    scheme, host, port, ip, parsed = pin
    if ip is None:
        return urlunparse(parsed), {}, {}  # guard off → connect normally
    ipobj = ipaddress.ip_address(ip.split("%", 1)[0])
    netloc = f"[{ip}]:{port}" if ipobj.version == 6 else f"{ip}:{port}"
    # Rebuild the URL with the vetted IP as the authority; keep path/query/fragment.
    pinned_url = urlunparse((scheme, netloc, parsed[2], parsed[3], parsed[4], parsed[5]))
    # Host header carries the original authority (with explicit non-default port).
    default_port = 443 if scheme == "https" else 80
    host_header = host if port == default_port else f"{host}:{port}"
    # sni_hostname: TLS verifies against the hostname, not the IP
    return pinned_url, {"Host": host_header}, {"sni_hostname": host}


def _pinned_get(client, pin: _Pin):
    """Issue ``GET`` for ``pin`` (see ``pin_request``)."""
    url, headers, extensions = pin_request(pin)
    if pin.ip is None:
        return client.get(url)
    return client.get(url, headers=headers, extensions=extensions)


def make_webfetch_tools(cfg: WebFetchConfig | None = None) -> list:
    """Build the ``web_fetch`` deferred tool bound to ``cfg``."""
    wcfg = cfg or WebFetchConfig()

    @tool
    def web_fetch(url: str) -> str:
        """Fetch a web page (or text resource) by URL and return its readable text.

        Use to read documentation, articles, or any public http/https page the user
        references. Returns plain text (HTML stripped) truncated to a fixed length.
        Private, loopback, and denylisted hosts are refused for safety."""
        # Imported lazily so the dependency only loads when the tool actually runs
        # (it is deferred — most threads never activate it). Validation happens in
        # the loop's `_vet` (single resolve → pinned connect), so there is no
        # separate pre-check lookup that a rebind could slip between.
        import httpx

        # Walk redirects manually with follow_redirects=False so EVERY hop is
        # validated *before* the request fires. Auto-follow would connect to an
        # intermediate private host (the SSRF) before we could re-check the final
        # URL — validating only the last hop is too late. Each hop is resolved and
        # vetted ONCE, then the request is pinned to that vetted IP (Host header +
        # TLS SNI preserved) so no second DNS lookup at connect time can rebind to
        # a private address (advisory R5).
        try:
            with httpx.Client(
                follow_redirects=False,
                timeout=wcfg.timeout_seconds,
                headers={"User-Agent": wcfg.user_agent},
            ) as client:
                current = url
                for _ in range(wcfg.max_redirects + 1):
                    reason, pin = _vet(current, wcfg)
                    if reason or pin is None:
                        return f"web_fetch refused: {reason}."
                    resp = _pinned_get(client, pin)
                    if resp.is_redirect and (loc := resp.headers.get("location")):
                        # Resolve Location against the HOSTNAME url (not the pinned
                        # IP url) so a relative redirect keeps the right host.
                        current = urljoin(current, loc)
                        continue
                    break
                else:
                    return "web_fetch error: too many redirects."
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
        # Report the hostname URL actually fetched (``current``), not the pinned IP.
        return f"Fetched {current}:\n\n{text}"

    return [web_fetch]
