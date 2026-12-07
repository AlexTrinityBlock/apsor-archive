"""Run pure-CPU work off the event loop on a bounded pool.

The API and the worker each build one ``ThreadPoolExecutor`` in
``bootstrap.open_process_state`` (``APSOR_CPU_WORKERS`` threads) and expose it
as ``state.cpu_runner``; services receive it as a ``CpuRunner`` and call
``await cpu_runner(func, *args)`` for a pure function whose cost grows with
the data (the in-memory BM25 rerank of a search pool, the agent context
projection and its count plan). The event loop keeps serving requests while
the function runs.

Only pure functions on plain values go to the pool: never a database
session, an ORM instance that could lazy-load, or an object another coroutine
mutates meanwhile. A pure-Python function still holds the GIL while it runs,
so a thread does not make it faster; it lets the interpreter switch back to
the event loop every switch interval (5 ms by default) instead of blocking it
for the function's whole run.
"""

import asyncio
from collections.abc import Awaitable, Callable
from concurrent.futures import Executor
from functools import partial
from typing import Any

# ``await runner(func, *args, **kwargs)`` returns ``func(*args, **kwargs)``.
CpuRunner = Callable[..., Awaitable[Any]]


def executor_cpu_runner(pool: Executor) -> CpuRunner:
    """Adapt a bounded executor to the async ``CpuRunner`` call shape."""

    async def run_cpu(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(pool, partial(func, *args, **kwargs))

    return run_cpu


async def run_inline(func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run ``func`` on the calling thread: the runner of a caller with no pool."""
    return func(*args, **kwargs)


def state_cpu_runner(state: object) -> CpuRunner:
    """The process's runner from ``app.state``; a state without one runs inline."""
    runner = getattr(state, "cpu_runner", None)
    return runner if callable(runner) else run_inline


__all__ = ["CpuRunner", "executor_cpu_runner", "run_inline", "state_cpu_runner"]
