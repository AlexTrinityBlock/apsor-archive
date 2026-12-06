"""Argon2 work on a small dedicated thread pool.

Each Argon2 hash or verify holds about 64 MiB and a CPU core for its duration.
Running them on the event loop blocks every request; running them on the
shared default executor lets a burst of sign-ins (each unknown username has
its own throttle window) multiply that memory and starve every other
``to_thread`` caller. Two dedicated workers bound both: further password work
waits its turn in this pool's queue.
"""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor

from app.module.auth.protocol.security_protocol import PasswordHasherProtocol

PASSWORD_WORKERS = 2
_EXECUTOR = ThreadPoolExecutor(max_workers=PASSWORD_WORKERS, thread_name_prefix="argon2")


async def run_password_work[T](work: Callable[[], T]) -> T:
    """Run one hash or verify on the password pool."""
    return await asyncio.get_running_loop().run_in_executor(_EXECUTOR, work)


async def hash_password(hasher: PasswordHasherProtocol, password: str) -> str:
    return await run_password_work(lambda: hasher.hash(password))


async def verify_password(
    hasher: PasswordHasherProtocol, password_hash: str | None, password: str
) -> bool:
    """Verify against ``password_hash``, or against the dummy hash when it is None.

    The dummy keeps an unknown username at the cost of one real verify.
    """

    def run() -> bool:
        stored = hasher.dummy_hash() if password_hash is None else password_hash
        return hasher.verify(stored, password)

    return await run_password_work(run)
