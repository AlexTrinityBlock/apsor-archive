"""Consumer-owned seam for the chat endpoint connection probe.

The production implementation is ``app.infrastructure.ai.probe.ProviderProbe``.
Tests inject a deterministic fake through ``app.state.provider_probe`` so no
test ever reaches a provider.
"""

from typing import Protocol

from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig


class ProbeResultProtocol(Protocol):
    """The safe fields of one probe outcome; none carries a key."""

    @property
    def ok(self) -> bool: ...

    @property
    def detail(self) -> str | None: ...

    @property
    def error_type(self) -> str | None: ...

    @property
    def status_code(self) -> int | None: ...


class ProviderProbeProtocol(Protocol):
    """Run one small generation with a resolved chat endpoint config."""

    async def probe(
        self,
        config: ProviderConfig,
        *,
        model: str,
        reasoning_effort: str | None,
        prompt: str | None = None,
    ) -> ProbeResultProtocol: ...


__all__ = ["ProbeResultProtocol", "ProviderProbeProtocol"]
