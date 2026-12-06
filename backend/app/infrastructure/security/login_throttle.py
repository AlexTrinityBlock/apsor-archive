"""Failed-password throttle on the ``limits`` library's moving window.

The window lives in Valkey through ``limits``' async Redis storage, so every
API process shares it and every key carries a Redis expiry. If Valkey cannot be
reached, the throttle degrades to ``limits``' in-process memory storage, the
same choice ``ResilientCache`` makes: Valkey is a disposable cache, so its
outage must neither lock every account out (fail closed) nor drop throttling
altogether (fail open). The memory window still throttles, per process.

References: https://limits.readthedocs.io/en/stable/storage.html and
https://limits.readthedocs.io/en/stable/strategies.html#moving-window
"""

import logging

from limits import RateLimitItemPerMinute
from limits.aio.storage import MemoryStorage, RedisStorage
from limits.aio.strategies import MovingWindowRateLimiter
from limits.errors import StorageError

logger = logging.getLogger(__name__)

# A dead or stalled Valkey must not hold a sign-in open.
_VALKEY_TIMEOUT_SECONDS = 2.0
_KEY_PREFIX = "apsor:login-throttle"


class LimitsLoginThrottle:
    """At most ``limit`` failures per ``window_minutes`` for one identifier tuple."""

    def __init__(
        self,
        *,
        limit: int,
        window_minutes: int,
        primary: MovingWindowRateLimiter | None,
    ) -> None:
        self._item = RateLimitItemPerMinute(limit, window_minutes)
        self._primary = primary
        self._fallback = MovingWindowRateLimiter(MemoryStorage())
        self._warned = False

    def _degrade(self, operation: str, exc: StorageError) -> None:
        if not self._warned:
            logger.warning(
                "Login throttle %s failed on Valkey; using the in-process window: %s",
                operation,
                exc.storage_error,
            )
            self._warned = True

    async def is_blocked(self, *identifiers: str) -> bool:
        if self._primary is not None:
            try:
                return not await self._primary.test(self._item, *identifiers)
            except StorageError as exc:
                self._degrade("test", exc)
        return not await self._fallback.test(self._item, *identifiers)

    async def record_failure(self, *identifiers: str) -> None:
        if self._primary is not None:
            try:
                await self._primary.hit(self._item, *identifiers)
                return
            except StorageError as exc:
                self._degrade("hit", exc)
        await self._fallback.hit(self._item, *identifiers)

    async def clear(self, *identifiers: str) -> None:
        # Clear both windows so a failure counted during an outage cannot
        # outlive a later successful sign-in.
        await self._fallback.clear(self._item, *identifiers)
        if self._primary is not None:
            try:
                await self._primary.clear(self._item, *identifiers)
            except StorageError as exc:
                self._degrade("clear", exc)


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
            socket_connect_timeout=_VALKEY_TIMEOUT_SECONDS,
            socket_timeout=_VALKEY_TIMEOUT_SECONDS,
        )
        primary = MovingWindowRateLimiter(storage)
    return LimitsLoginThrottle(limit=limit, window_minutes=window_minutes, primary=primary)
