"""The ``run_code`` sandbox: Monty, Pydantic's Rust Python interpreter.

Programs run in ``monty`` worker subprocesses from the official
``pydantic-monty`` package (an ``AsyncMonty`` pool), used through its
documented ``feed_start`` / snapshot / ``resume`` interface:

* every host function call surfaces as a function snapshot and is answered
  with a pending future, so the program's ``await`` and ``asyncio.gather``
  work and independent calls run concurrently on the host;
* a future snapshot (every sandbox task blocked on host calls) is resumed
  with the calls that have settled;
* when every blocked call waits for the person's approval, the worker is
  dumped (``snapshot.dump()``) and the run returns ``suspended``; the dump is
  restored later with ``session.load_snapshot`` in a fresh worker.

Nothing is mounted and no ``os`` handler is given, so the program has no file
system, network, or environment: an OS call gets Monty's default refusal.
Every session gets a fresh worker process (``max_checkouts_per_worker=1``),
so no state, and no heap left behind by a limit error, outlives one run. A
crashed or killed worker raises ``MontyCrashedError`` and the pool replaces
it; the run reports it as an error. Dumps are not authenticated: the caller
stores them only in owner-only rows and restores only its own.
"""

import asyncio
import logging
from collections.abc import Mapping, Sequence
from typing import Any

from pydantic_monty import (
    AsyncFunctionSnapshot,
    AsyncFutureSnapshot,
    AsyncMonty,
    AsyncMontySession,
    AsyncNameLookupSnapshot,
    ExcType,
    ExternalSettledResult,
    MontyComplete,
    MontyCrashedError,
    MontyError,
    MontyRuntimeError,
    MontySyntaxError,
    MontyTypingError,
)

from app.infrastructure.config.settings import Settings
from app.module.agent.domain.run_code_domain import (
    HOST_FUNCTIONS,
    CodeLimits,
    ErrorKind,
    HostAnswer,
    HostDefer,
    HostError,
    HostValue,
    SandboxCall,
    SandboxOutcome,
)
from app.module.agent.protocol.code_sandbox_protocol import SandboxHost

logger = logging.getLogger(__name__)

SCRIPT_NAME = "run_code.py"
# The host-side watchdog beyond the execution limit: a worker that does not
# answer within it is killed (MontyCrashedError with timed_out).
_REQUEST_GRACE_SECONDS = 15.0
# Suspensions Monty allows per checkout: each host call costs one and each
# future resolution another, plus headroom for imports and name lookups.
_SUSPENSIONS_PER_CALL = 3
_SUSPENSIONS_HEADROOM = 64
_MAX_RECURSION_DEPTH = 200
_TRACEBACK_CHARS = 8_000
_LOST_CALL = (
    "This call's result was lost while the program waited for the person's approval; call it again."
)
_SNAPSHOT_TOO_LARGE = (
    "This call needs the person's approval, but the program's memory is too large to "
    "keep while it waits ({size} MiB, at most {limit} MiB). Free large values before "
    "the call, or make it in a new run_code."
)


class _Output:
    """Printed output, kept up to the run's limit; the rest is dropped."""

    def __init__(self, text: str, truncated: bool, limit: int) -> None:
        self.parts = [text] if text else []
        self.size = len(text)
        self.truncated = truncated
        self.limit = limit

    def __call__(self, _stream: str, text: str) -> None:
        room = self.limit - self.size
        if room <= 0:
            if text:
                self.truncated = True
            return
        kept = text[:room]
        self.parts.append(kept)
        self.size += len(kept)
        if len(kept) < len(text):
            self.truncated = True

    @property
    def text(self) -> str:
        return "".join(self.parts)


class _Drive:
    """The state of one drive: calls deferred, running, and settled."""

    def __init__(self, deferred: Sequence[SandboxCall] = ()) -> None:
        self.deferred: dict[int, SandboxCall] = {call.call_id: call for call in deferred}
        self.running: dict[int, asyncio.Task[HostAnswer]] = {}
        self.ready: dict[int, HostAnswer] = {}

    def cancel(self) -> None:
        for task in self.running.values():
            task.cancel()
        self.running.clear()


# The exception types a host answer may raise in the sandbox.
_EXCEPTION_TYPES: dict[str, ExcType] = {
    "LookupError": "LookupError",
    "NameError": "NameError",
    "PermissionError": "PermissionError",
    "RuntimeError": "RuntimeError",
    "TimeoutError": "TimeoutError",
    "TypeError": "TypeError",
    "ValueError": "ValueError",
}


def _external(answer: HostAnswer) -> ExternalSettledResult:
    if isinstance(answer, HostValue):
        return {"return_value": answer.value}
    exc_type = _EXCEPTION_TYPES.get(answer.exc_type, "RuntimeError")
    return {"exc_type": exc_type, "message": answer.message}


def _task_answer(task: asyncio.Task[HostAnswer]) -> HostAnswer:
    if task.cancelled():
        return HostError("RuntimeError", "The call was cancelled.")
    error = task.exception()
    if error is not None:
        logger.warning("run_code host call failed: %s", type(error).__name__)
        return HostError("RuntimeError", "The call failed inside the archive.")
    return task.result()


class MontyCodeSandbox:
    """A process-wide pool of Monty workers for ``run_code``.

    The pool starts with no worker; each run checks out a fresh one, at most
    ``max_workers`` at a time, waiting up to ``checkout_timeout`` seconds for
    a free one (``busy`` after that).
    """

    def __init__(
        self,
        *,
        max_workers: int,
        max_duration_seconds: float,
        checkout_timeout: float = 30.0,
    ) -> None:
        self.max_workers = max_workers
        self.max_duration_seconds = max_duration_seconds
        self.checkout_timeout = checkout_timeout
        self._pool: AsyncMonty | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        """Start the pool on the running loop (it spawns no worker yet)."""
        await self._ensure_pool()

    async def close(self) -> None:
        pool, self._pool, self._loop = self._pool, None, None
        if pool is not None:
            try:
                await pool.__aexit__(None, None, None)
            except Exception:  # pragma: no cover - shutdown is best effort
                logger.warning("run_code sandbox pool did not close cleanly")

    async def _ensure_pool(self) -> AsyncMonty:
        loop = asyncio.get_running_loop()
        if self._pool is not None and self._loop is loop:
            return self._pool
        async with self._lock:
            if self._pool is not None and self._loop is loop:
                return self._pool
            pool = AsyncMonty(
                min_processes=0,
                max_processes=self.max_workers,
                checkout_timeout=self.checkout_timeout,
                request_timeout=self.max_duration_seconds + _REQUEST_GRACE_SECONDS,
                max_checkouts_per_worker=1,
            )
            await pool.__aenter__()
            # A pool made on another loop (a test client's) is left to that loop.
            self._pool, self._loop = pool, loop
            return pool

    def _checkout(self, pool: AsyncMonty, limits: CodeLimits) -> AsyncMontySession:
        return pool.checkout(
            script_name=SCRIPT_NAME,
            limits={
                "max_memory": limits.max_memory_bytes,
                "max_feed_duration_secs": limits.max_duration_seconds,
                "max_recursion_depth": _MAX_RECURSION_DEPTH,
                "max_suspensions": limits.max_tool_calls * _SUSPENSIONS_PER_CALL
                + _SUSPENSIONS_HEADROOM,
            },
            # Sleeping in the sandbox only holds a worker; it returns at once.
            os_policy={"sleep": "zero"},
        )

    async def run(self, code: str, host: SandboxHost, limits: CodeLimits) -> SandboxOutcome:
        output = _Output("", False, limits.max_output_chars)
        drive = _Drive()
        try:
            pool = await self._ensure_pool()
            async with self._checkout(pool, limits) as session:
                snapshot = await session.feed_start(
                    code,
                    external_lookup=_lookup(),
                    print_callback=output,
                )
                return await self._drive(snapshot, host, limits, output, drive)
        except Exception as error:
            return _failure(error, output)
        finally:
            drive.cancel()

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
        printed = _Output(output, output_truncated, limits.max_output_chars)
        drive = _Drive(deferred)
        drive.ready.update(answers)
        try:
            pool = await self._ensure_pool()
            async with self._checkout(pool, limits) as session:
                restored = await session.load_snapshot(
                    snapshot,
                    external_lookup=_lookup(),
                    print_callback=printed,
                )
                return await self._drive(restored, host, limits, printed, drive)
        except Exception as error:
            return _failure(error, printed)
        finally:
            drive.cancel()

    async def _drive(
        self,
        snapshot: Any,
        host: SandboxHost,
        limits: CodeLimits,
        output: _Output,
        drive: _Drive,
    ) -> SandboxOutcome:
        while True:
            if isinstance(snapshot, MontyComplete):
                value = snapshot.output
                return SandboxOutcome(
                    status="complete",
                    output=output.text,
                    output_truncated=output.truncated,
                    result=value,
                    has_result=value is not None,
                )
            if isinstance(snapshot, AsyncNameLookupSnapshot):
                # Only the host functions are defined by the host.
                snapshot = await snapshot.resume()
            elif isinstance(snapshot, AsyncFunctionSnapshot):
                snapshot = await self._call(snapshot, host, drive)
            elif isinstance(snapshot, AsyncFutureSnapshot):
                settled = await self._settle(snapshot.pending_call_ids, drive)
                if settled is None:
                    suspended = await self._suspend(snapshot, limits, output, drive)
                    if isinstance(suspended, SandboxOutcome):
                        return suspended
                    settled = suspended
                snapshot = await snapshot.resume(settled)
            else:  # pragma: no cover - every snapshot type is handled above
                raise RuntimeError(f"unexpected sandbox state {type(snapshot).__name__}")

    async def _call(
        self,
        snapshot: AsyncFunctionSnapshot,
        host: SandboxHost,
        drive: _Drive,
    ) -> Any:
        if snapshot.is_os_function:
            # Nothing is mounted and no os handler exists: Monty's refusal.
            return await snapshot.resume_not_handled()
        name = str(snapshot.function_name)
        if name not in HOST_FUNCTIONS:
            return await snapshot.resume(
                {"exc_type": "NameError", "message": f"name {name!r} is not defined"}
            )
        call = SandboxCall(
            call_id=snapshot.call_id,
            function=name,
            args=tuple(snapshot.args),
            kwargs=dict(snapshot.kwargs),
        )
        prepared = await host.prepare(call)
        if isinstance(prepared, HostDefer):
            drive.deferred[call.call_id] = call
        elif isinstance(prepared, HostValue | HostError):
            drive.ready[call.call_id] = prepared
        else:
            drive.running[call.call_id] = asyncio.create_task(prepared())
        # Every host function is async: the call returns a future the
        # program awaits (or gathers), settled at a future snapshot.
        return await snapshot.resume({"future": ...})

    async def _settle(
        self,
        pending: Sequence[int],
        drive: _Drive,
    ) -> dict[int, ExternalSettledResult] | None:
        """The pending calls that can be answered now, waiting for one if needed.

        ``None`` when every pending call waits for the person.
        """
        while True:
            for call_id in [call_id for call_id in pending if call_id in drive.running]:
                task = drive.running[call_id]
                if task.done():
                    drive.ready[call_id] = _task_answer(task)
                    del drive.running[call_id]
            settled = {
                call_id: _external(drive.ready.pop(call_id))
                for call_id in pending
                if call_id in drive.ready
            }
            unknown = [
                call_id
                for call_id in pending
                if call_id not in drive.running
                and call_id not in drive.deferred
                and call_id not in settled
            ]
            for call_id in unknown:
                settled[call_id] = _external(HostError("RuntimeError", _LOST_CALL))
            if settled:
                return settled
            running = [drive.running[call_id] for call_id in pending if call_id in drive.running]
            if not running:
                return None
            await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)

    async def _suspend(
        self,
        snapshot: AsyncFutureSnapshot,
        limits: CodeLimits,
        output: _Output,
        drive: _Drive,
    ) -> SandboxOutcome | dict[int, ExternalSettledResult]:
        """Dump the program while it waits on deferred calls.

        Calls still running that nothing awaits yet finish first, so no host
        work is in flight across the pause. A dump over the limit cannot be
        kept: the waiting calls fail instead and the program goes on.
        """
        if drive.running:
            await asyncio.wait(list(drive.running.values()))
        blob = snapshot.dump()
        if len(blob) > limits.max_snapshot_bytes:
            message = _SNAPSHOT_TOO_LARGE.format(
                size=round(len(blob) / (1024 * 1024), 1),
                limit=limits.max_snapshot_bytes // (1024 * 1024),
            )
            waiting = [
                call_id for call_id in snapshot.pending_call_ids if call_id in drive.deferred
            ]
            for call_id in waiting:
                del drive.deferred[call_id]
            return {call_id: _external(HostError("RuntimeError", message)) for call_id in waiting}
        return SandboxOutcome(
            status="suspended",
            output=output.text,
            output_truncated=output.truncated,
            snapshot=blob,
            deferred=tuple(drive.deferred[key] for key in sorted(drive.deferred)),
        )


def build_code_sandbox(settings: Settings) -> MontyCodeSandbox:
    """The process's run_code sandbox pool, sized and limited by settings."""
    return MontyCodeSandbox(
        max_workers=settings.agent_code_workers,
        max_duration_seconds=settings.agent_code_max_duration_seconds,
    )


def _lookup() -> dict[str, Any]:
    """The host function names; their calls are answered by the drive, never here."""

    async def _unreachable(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("host functions are answered by the drive")

    return dict.fromkeys(sorted(HOST_FUNCTIONS), _unreachable)


def _failure(error: Exception, output: _Output) -> SandboxOutcome:
    kind: ErrorKind
    if isinstance(error, MontySyntaxError):
        kind, detail = "syntax", error.display()
    elif isinstance(error, MontyTypingError):
        kind, detail = "syntax", error.display()
    elif isinstance(error, MontyRuntimeError):
        inner = error.exception()
        if isinstance(inner, TimeoutError):
            kind = "timeout"
        elif isinstance(inner, MemoryError):
            kind = "memory"
        else:
            kind = "runtime"
        detail = error.display()
    elif isinstance(error, MontyCrashedError):
        kind = "timeout" if error.timed_out else "crashed"
        detail = (
            "The program ran past its time limit and its sandbox was stopped."
            if error.timed_out
            else "The sandbox stopped unexpectedly; run the program again."
        )
        logger.warning("run_code sandbox worker crashed: timed_out=%s", error.timed_out)
    elif isinstance(error, MontyError):
        kind, detail = "crashed", "The sandbox failed; run the program again."
        logger.warning("run_code sandbox failed: %s", type(error).__name__)
    elif isinstance(error, TimeoutError):
        kind, detail = "busy", "Every sandbox is busy; try again in a moment."
    else:
        logger.exception("run_code sandbox failed")
        kind, detail = "crashed", "The sandbox failed; run the program again."
    return SandboxOutcome(
        status="error",
        output=output.text,
        output_truncated=output.truncated,
        error_kind=kind,
        error=detail[-_TRACEBACK_CHARS:],
    )


__all__ = ["MontyCodeSandbox", "build_code_sandbox"]
