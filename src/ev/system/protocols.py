"""Structural protocols for substituting fakes in place of EvSystem."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, List, Optional, Protocol

if TYPE_CHECKING:
    from ev.core.config import EvConfig
    from ev.core.events import EventBus
    from ev.engine._stubs import InferenceEngine
    from ev.security.capabilities import CapabilityPolicy
    from ev.sessions.session import SessionStore
    from ev.tools._stubs import BaseTool
    from ev.tools.storage._stubs import MemoryBackend
    from ev.traces.collector import TraceCollector
    from ev.traces.store import TraceStore


class OrchestratorDeps(Protocol):
    """Minimum surface of EvSystem that QueryOrchestrator depends on.

    Tests can satisfy this with a lightweight class — no need to construct
    the full EvSystem dataclass or materialize every subsystem.
    """

    config: EvConfig
    bus: EventBus
    engine: InferenceEngine
    engine_key: str
    model: str
    agent_name: str
    tools: List[BaseTool]
    memory_backend: Optional[MemoryBackend]
    capability_policy: Optional[CapabilityPolicy]
    rate_limiter: Optional[Any]
    session_store: Optional[SessionStore]
    trace_store: Optional[TraceStore]
    trace_collector: Optional[TraceCollector]  # written by _run_agent

    # Optional attribute (getattr with default) — declared for type clarity.
    _skill_few_shot_examples: Any
