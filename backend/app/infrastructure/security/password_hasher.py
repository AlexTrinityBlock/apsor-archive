"""Argon2 password hashing."""

import functools
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

# One hasher for the process: every hash, verify, and the dummy hash below share
# argon2-cffi's default parameters.
_HASHER = PasswordHasher()


@functools.cache
def _dummy_hash() -> str:
    """Hash a random throwaway secret once, with the same parameters as real hashes."""
    return _HASHER.hash(secrets.token_urlsafe(32))


class Argon2PasswordHasher:
    """The only place that knows Argon2."""

    def __init__(self) -> None:
        self._hasher = _HASHER

    def hash(self, password: str) -> str:
        return self._hasher.hash(password)

    def verify(self, password_hash: str, password: str) -> bool:
        try:
            return bool(self._hasher.verify(password_hash, password))
        except (VerificationError, InvalidHashError, ValueError, TypeError):
            return False

    def dummy_hash(self) -> str:
        return _dummy_hash()
