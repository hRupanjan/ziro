"""Process-local host job bindings (embeddable sources 3.2).

A host-built agent (``create_agent`` with ``sources``/``skills``/``agents``) has no
config identity a restart could resolve, so its background queue jobs are HOST
jobs: ``Agent.submit`` registers the agent's libraries, profile and llm here under
a ``host-<uuid>`` handle and the job record carries it. The map holds a STRONG
reference until the job reaches a terminal status (``JobRegistry.mark`` drops it),
so a queued job can never lose its agent mid-flight; a recovered job whose handle
is gone (process restart) fails explicitly instead of falling back to config
resolution (``"host sources unavailable after restart"``).
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langchain_core.language_models.chat_models import BaseChatModel

    from ziro.secrets import SecretStore
    from ziro.usage import UsageListener
    from ziro.sources import ProfileLike, SkillLibrary, SubagentLibrary


@dataclass(frozen=True)
class HostJobBinding:
    """What a host job runs on: the agent's skill and subagent libraries (the
    skill tools read ``configurable["skill_library"]`` from this), its profile and
    its already-resolved llm (one provider/model pair)."""

    skill_library: "SkillLibrary"
    subagent_library: "SubagentLibrary"
    profile: "ProfileLike"
    llm: "BaseChatModel"
    secret_store: "SecretStore | None" = None  # F57: the agent's store, for the job's other key reads
    on_usage: "UsageListener | None" = None


_HOST_JOBS: dict[str, HostJobBinding] = {}
_HOST_LOCK = threading.Lock()


def register_host_job(binding: HostJobBinding) -> str:
    """Register one binding and return its ``host-<uuid>`` handle."""
    handle = f"host-{uuid.uuid4().hex}"
    with _HOST_LOCK:
        _HOST_JOBS[handle] = binding
    return handle


def get_host_job(handle: str) -> HostJobBinding | None:
    """The binding for ``handle``, or ``None`` when it is gone (finished, or the
    process restarted)."""
    with _HOST_LOCK:
        return _HOST_JOBS.get(handle)


def drop_host_job(handle: str) -> None:
    """Forget a binding. Idempotent: dropping an unknown handle is a no-op."""
    with _HOST_LOCK:
        _HOST_JOBS.pop(handle, None)
