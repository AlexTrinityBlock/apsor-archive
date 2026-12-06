"""Password-attempt throttle on the ``limits`` library's moving window.

The window lives in Valkey through ``limits``' async Redis storage, so every
API process shares it and every key carries a Redis expiry. Each attempt is
counted with ``hit``, which ``limits`` performs atomically (one Lua script on
Redis, a lock in memory), before any password work happens.

If Valkey cannot be reached, the throttle degrades to ``limits``' in-process
memory storage, the same choice ``ResilientCache`` makes: Valkey is a
disposable cache, so its outage must neither lock every account out (fail
closed) nor drop throttling altogether (fail open). The memory window still
throttles, per process. After a Valkey failure the primary is skipped for a
short pause, so a stalled Valkey costs at most one short timeout per pause
rather than one per sign-in; each outage and each recovery is logged once.

References: https://limits.readthedocs.io/en/stable/storage.html and
https://limits.readthedocs.io/en/stable/strategies.html#moving-window
"""

import logging
import time
from collections.abc import Awaitable, Callable

from limits import RateLimitItemPerMinute
from limits.aio.storage import MemoryStorage, RedisStorage
from limits.aio.strategies import MovingWindowRateLimiter
from limits.errors import StorageError

logger = logging.getLogger(__name__)

# A dead or stalled Valkey must not hold a sign-in open.
VALKEY_TIMEOUT_SECONDS = 0.5
# How long the memory window serves alone after a Valkey failure.
VALKEY_RETRY_PAUSE_SECONDS = 15.0
_KEY_PREFIX = "apsor:login-throttle"


class LimitsLoginThrottle:
    """At most ``limit`` attempts per ``window_minutes`` for one identifier tuple."""

    def __init__(
        self,
        *,
        limit: int,
        window_minutes: int,
        primary: MovingWindowRateLimiter | None,
        retry_pause_seconds: float = VALKEY_RETRY_PAUSE_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limit = limit
        self._window_minutes = window_minutes
        self._items: dict[int, RateLimitItemPerMinute] = {}
        self._primary = primary
        self._fallback = MovingWindowRateLimiter(MemoryStorage())
        self._retry_pause = retry_pause_seconds
        self._clock = clock
        self._degraded = False
        self._retry_at = 0.0

    async def _on_primary[T](
        self,
        operation: str,
        call: Callable[[MovingWindowRateLimiter], Awaitable[T]],
    ) -> tuple[bool, T | None]:
        """Run ``call`` on Valkey unless it is paused; report whether it ran."""
        started = self._clock()
        if self._primary is None or (self._degraded and started < self._retry_at):
            return False, None
        try:
            result = await call(self._primary)
        except StorageError as exc:
            if not self._degraded:
                logger.warning(
                    "Login throttle %s failed on Valkey; using the in-process window: %s",
                    operation,
                    exc.storage_error,
                )
            self._degraded = True
            self._retry_at = self._clock() + self._retry_pause
            return False, None
        # Only a call that began after the pause proves Valkey is back. One that
        # was already in flight when another call failed must not end the pause.
        if self._degraded and started >= self._retry_at:
            logger.info("Login throttle reached Valkey again; using the shared window")
            self._degraded = False
        return True, result

    def _item(self, scale: int) -> RateLimitItemPerMinute:
        """``scale`` times the configured limit over the same window.

        The limit is part of the ``limits`` key, so each scale is its own window.
        """
        item = self._items.get(scale)
        if item is None:
            item = RateLimitItemPerMinute(self._limit * scale, self._window_minutes)
            self._items[scale] = item
        return item

    async def acquire(self, *identifiers: str, scale: int = 1) -> bool:
        item = self._item(scale)
        ran, allowed = await self._on_primary(
            "hit", lambda limiter: limiter.hit(item, *identifiers)
        )
        if ran:
            return bool(allowed)
        return await self._fallback.hit(item, *identifiers)

    async def clear(self, *identifiers: str, scale: int = 1) -> None:
        # Clear both windows so an attempt counted during an outage cannot
        # outlive a later correct password.
        item = self._item(scale)
        await self._fallback.clear(item, *identifiers)
        await self._on_primary("clear", lambda limiter: limiter.clear(item, *identifiers))


def build_login_throttle(cache_url: str, *, limit: int, window_minutes: int) -> LimitsLoginThrottle:
    """Use Valkey when a cache URL is configured, otherwise memory only."""
    normalized = cache_url.strip().lower()
    primary: MovingWindowRateLimiter | None = None
    if normalized and normalized not in {"memory://", "none"}:
        storage = RedisStorage(
            f"async+{cache_url.strip()}",
            wrap_exceptions=True,
            implementation="redispy",
            key_prefix=_KEY_PREFIX,
            socket_connect_timeout=VALKEY_TIMEOUT_SECONDS,
            socket_timeout=VALKEY_TIMEOUT_SECONDS,
        )
        primary = MovingWindowRateLimiter(storage)
    return LimitsLoginThrottle(limit=limit, window_minutes=window_minutes, primary=primary)
