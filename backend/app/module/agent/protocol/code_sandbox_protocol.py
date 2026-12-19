"""The sandbox ``run_code`` programs run in, and the host they call back.

The adapter (``app.infrastructure.sandbox.monty_sandbox``) drives the
interpreter; the agent service is the host. For each host function call the
sandbox makes, the adapter asks :meth:`SandboxHost.prepare` what to do: answer
at once (a value or an exception), run a coroutine concurrently with the
program's other calls (``asyncio.gather`` in the sandbox), or defer the call
for the person's approval. When every task of the program waits on deferred
calls, the adapter dumps the interpreter and returns a ``suspended`` outcome.
"""

from collections.abc import Callable, Coroutine, Mapping, Sequence
from typing import Any, Protocol

from app.module.agent.domain.run_code_domain import (
    CodeLimits,
    HostAnswer,
    HostDefer,
    SandboxCall,
    SandboxOutcome,
)

# What a host makes of one call: an answer now, a coroutine to run, or a deferral.
PreparedCall = HostAnswer | HostDefer | Callable[[], Coroutine[Any, Any, HostAnswer]]


class SandboxHost(Protocol):
    """The host functions a program reaches."""

    async def prepare(self, call: SandboxCall) -> PreparedCall:
        """Decide one call; never raises (failures are ``HostError`` answers)."""
        ...


class CodeSandboxProtocol(Protocol):
    """Run and resume programs in fresh, isolated interpreters."""

    async def run(self, code: str, host: SandboxHost, limits: CodeLimits) -> SandboxOutcome:
        """Run ``code`` until it ends, fails, or waits on deferred calls."""
        ...

    async def resume(
        self,
        snapshot: bytes,
        answers: Mapping[int, HostAnswer],
        deferred: Sequence[SandboxCall],
        *,
        output: str,
        output_truncated: bool,
        host: SandboxHost,
        limits: CodeLimits,
    ) -> SandboxOutcome:
        """Restore a suspended program in a fresh interpreter and continue it.

        ``answers`` settle deferred calls by sandbox call id; ``deferred`` are
        the calls still waiting. ``output`` is what the program printed before
        it was suspended.
        """
        ...


__all__ = ["CodeSandboxProtocol", "PreparedCall", "SandboxHost"]
