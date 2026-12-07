"""Make event-loop stalls visible in the API log.

One background task sleeps ``interval`` seconds at a time and compares when it
woke up with when it asked to. A callback that runs late means something held
the loop (synchronous CPU work, a blocking call), and every request, SSE
stream, and agent run in the process waited with it. A lag of at least the
threshold is logged as one WARNING with the measured lag; nothing else is
recorded, so the monitor costs one timer per interval.
"""

import asyncio
import logging
import time
from contextlib import suppress

logger = logging.getLogger(__name__)

# How often the loop is probed. Short enough to catch a stall of a few hundred
# milliseconds, long enough to cost nothing measurable.
DEFAULT_INTERVAL_SECONDS = 0.25


class EventLoopLagMonitor:
    """Probe the running loop and warn when a scheduled wake-up runs late."""

    def __init__(
        self,
        *,
        warn_ms: int,
        interval_seconds: float = DEFAULT_INTERVAL_SECONDS,
    ) -> None:
        self.warn_ms = warn_ms
        self.interval_seconds = interval_seconds
        self._task: asyncio.Task[None] | None = None
        # The largest lag seen since start, for tests and diagnostics.
        self.max_lag_ms = 0

    def start(self) -> None:
        """Start probing on the running loop; a threshold of 0 disables it."""
        if self.warn_ms <= 0 or self._task is not None:
            return
        self._task = asyncio.create_task(self._run(), name="event-loop-lag-monitor")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    async def _run(self) -> None:
        while True:
            expected = time.perf_counter() + self.interval_seconds
            await asyncio.sleep(self.interval_seconds)
            lag_ms = int((time.perf_counter() - expected) * 1000)
            self.max_lag_ms = max(self.max_lag_ms, lag_ms)
            if lag_ms >= self.warn_ms:
                logger.warning(
                    "event loop lag lag_ms=%d threshold_ms=%d interval_ms=%d",
                    lag_ms,
                    self.warn_ms,
                    int(self.interval_seconds * 1000),
                )


__all__ = ["DEFAULT_INTERVAL_SECONDS", "EventLoopLagMonitor"]
