"""WebFetchConfig — policy model for the ``web_fetch`` tool.

Loaded by ``load_webfetch_config()`` (per-file root fallback via ``AgentProfile``).
A missing ``webfetch_policy.yaml`` yields these defaults (feature on).
"""

from __future__ import annotations

from pydantic import BaseModel


class WebFetchConfig(BaseModel):
    enabled: bool = True  # master flag — off → web_fetch tool not registered
    timeout_seconds: float = 15.0
    max_content_chars: int = 20000  # cap fold-back text (truncated with a marker)
    max_redirects: int = 5
    allowed_schemes: list[str] = ["http", "https"]
    # SSRF guard: block requests whose resolved host is loopback / private / link-local.
    block_private_hosts: bool = True
    # Extra host/substring denylist (matched case-insensitively against the hostname).
    denylist_hosts: list[str] = []
    user_agent: str = "deepagent-webfetch/1.0 (+https://example.invalid/bot)"
