"""Argon2 work on a small dedicated thread pool with a bounded queue.

Each Argon2 hash or verify holds about 64 MiB and a CPU core for its duration.
Running them on the event loop blocks every request; running them on the
shared default executor lets a burst of sign-ins multiply that memory and
starve every other ``to_thread`` caller. The dedicated pool bounds memory and
leaves the shared executor alone.

The pool alone does not bound the queue in front of it, and every queued
sign-in still holds a database connection from the request pool. So sign-in
style callers (``shed_when_busy=True``) are refused with ``login_throttled``
once ``MAX_PENDING_PASSWORD_WORK`` items are already queued or running, rather
than waiting and pinning a connection. Root CLI and bootstrap work is never
refused; it still counts toward the depth.
"""

import asyncio
import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from typing import Any

from app.module.auth.exception.domain_error import LoginThrottledError
from app.module.auth.protocol.security_protocol import PasswordHasherProtocol

# Two workers: each Argon2 call holds about 64 MiB, and the archive runs on a
# memory-constrained home host next to PostgreSQL, Valkey, and the worker.
# Two keeps sign-ins moving without letting a burst take that memory.
PASSWORD_WORKERS = 2
# Queued plus running password work beyond which sign-in attempts are refused.
MAX_PENDING_PASSWORD_WORK = 8

_EXECUTOR = ThreadPoolExecutor(max_workers=PASSWORD_WORKERS, thread_name_prefix="argon2")
_pending_lock = threading.Lock()
_pending = 0


def pending_password_work() -> int:
    """Password work currently queued or running on the pool."""
    with _pending_lock:
        return _pending


def password_queue_full() -> bool:
    """A cheap pre-check, so a request refused for depth spends no throttle window.

    Advisory only: the depth can change before the work is submitted, so
    ``run_password_work(..., shed_when_busy=True)`` re-checks under the lock
    and stays the authoritative gate.
    """
    return pending_password_work() >= MAX_PENDING_PASSWORD_WORK


def _release(_: Future[Any]) -> None:
    global _pending
    with _pending_lock:
        _pending -= 1


async def run_password_work[T](work: Callable[[], T], *, shed_when_busy: bool = False) -> T:
    """Run one hash or verify on the password pool.

    The depth is counted from submission until the pool future is done. A done
    callback fires exactly once whether the work finishes, raises, or is
    cancelled while still queued (cancelling the awaiting task cancels a
    queued item), so the count can never leak.
    """
    global _pending
    with _pending_lock:
        if shed_when_busy and _pending >= MAX_PENDING_PASSWORD_WORK:
            raise LoginThrottledError()
        _pending += 1
    try:
        future = _EXECUTOR.submit(work)
    except BaseException:
        with _pending_lock:
            _pending -= 1
        raise
    future.add_done_callback(_release)
    return await asyncio.wrap_future(future)


async def hash_password(hasher: PasswordHasherProtocol, password: str) -> str:
    return await run_password_work(lambda: hasher.hash(password))


async def verify_password(
    hasher: PasswordHasherProtocol,
    password_hash: str | None,
    password: str,
    *,
    shed_when_busy: bool = False,
) -> bool:
    """Verify against ``password_hash``, or against the dummy hash when it is None.

    The dummy keeps an unknown username at the cost of one real verify.
    """

    def run() -> bool:
        stored = hasher.dummy_hash() if password_hash is None else password_hash
        return hasher.verify(stored, password)

    return await run_password_work(run, shed_when_busy=shed_when_busy)
