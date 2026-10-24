"""The shared SSRF address classifier (one rule for every fetcher).

``web_fetch`` and the plugin fetchers both resolve a hostname before they
connect, and both must decide the same way whether the address is safe. The
rule lives here so the two callers cannot drift apart: an address is refused
when it is not public (private, loopback, link-local, reserved, multicast,
unspecified) or when it sits in a shared range Python does not call private
(``100.64.0.0/10`` and friends).

An IPv6 form that embeds an IPv4 address (mapped, 6to4, Teredo, NAT64 and the
deprecated compatible form) is unwrapped first, so ``::ffff:127.0.0.1`` is
classified as the loopback address it really is.

Import-light: the standard library only.
"""

from __future__ import annotations

import ipaddress
import socket

__all__ = ["classify_address"]

# Blocks Python < 3.12.4 calls global: IETF protocol assignments (192.0.0.0/24,
# Oracle Cloud's legacy metadata 192.0.0.192) and the 6to4 relay anycast.
_EXTRA_DENY = tuple(ipaddress.ip_network(n) for n in ("192.0.0.0/24", "192.88.99.0/24"))


def classify_address(addr: str) -> bool:
    """True when ``addr`` is not a public address (so it must not be connected to).

    An address that cannot be parsed is not classified (the caller refuses an
    unresolvable host separately).
    """
    text = addr.split("%", 1)[0]  # strip zone id
    try:
        ip = ipaddress.ip_address(text)
    except ValueError:
        # The legacy numeric forms every resolver and socket call still accept: ``2130706433``,
        # ``127.1``, ``0x7f000001``, ``0177.0.0.1``. They name an IPv4 address, so they are judged as one.
        try:
            ip = ipaddress.IPv4Address(socket.inet_aton(text))
        except (OSError, ValueError, UnicodeError):
            return False
    if isinstance(ip, ipaddress.IPv6Address):
        # An IPv6 form that carries an IPv4 address is as public as that address.
        # Python unwraps mapped, 6to4 and Teredo; NAT64 (64:ff9b::/96) and the
        # deprecated compatible form (::/96) are matched by prefix.
        packed = ip.packed
        if ip.ipv4_mapped or ip.sixtofour:
            ip = ip.ipv4_mapped or ip.sixtofour  # type: ignore[assignment]
        elif ip.teredo:
            ip = ip.teredo[1]
        elif packed[:12] in (bytes.fromhex("0064ff9b" + "00" * 8), bytes(12)):
            ip = ipaddress.IPv4Address(packed[12:])
    return (
        any(ip in net for net in _EXTRA_DENY if net.version == ip.version)
        or ip.is_private
        or not ip.is_global  # the shared 100.64.0.0/10 range is not "private"
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )
