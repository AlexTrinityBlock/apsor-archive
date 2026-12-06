"""Password hashing, session token, and login throttle contracts."""

from typing import Protocol


class PasswordHasherProtocol(Protocol):
    def hash(self, password: str) -> str: ...

    def verify(self, password_hash: str, password: str) -> bool: ...

    def dummy_hash(self) -> str:
        """A fixed hash, built once with the same parameters, that matches no password.

        Verifying against it for an unknown username makes that path cost the
        same Argon2 work as a wrong password for a real account.
        """
        ...


class SessionTokenProtocol(Protocol):
    def generate(self) -> str: ...

    def hash(self, token: str) -> str: ...


class LoginThrottleProtocol(Protocol):
    """A shared password-attempt window keyed by a tuple of identifiers.

    The service chooses the identifiers (purpose, client address, account); the
    adapter owns the storage, the limit, and the window length.
    """

    async def acquire(self, *identifiers: str, scale: int = 1) -> bool:
        """Atomically count one attempt; False when the window is already full.

        Callers acquire before any lookup or password check, so concurrent
        attempts can never verify more passwords than the limit allows.
        ``scale`` multiplies the configured limit for a wider bucket.
        """
        ...

    async def clear(self, *identifiers: str, scale: int = 1) -> None:
        """Forget the window after a correct password."""
        ...
