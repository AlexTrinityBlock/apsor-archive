"""Fernet encryption for API keys stored in the database.

The master key comes from one of three places:

* ``APSOR_SECRET_KEY`` holding a Fernet key (32 url-safe base64 bytes) is used
  unchanged.
* ``APSOR_SECRET_KEY`` holding any other passphrase is stretched with Argon2id
  from PyCA ``cryptography``, as its Fernet documentation prescribes under
  "Using passwords with Fernet"
  (https://cryptography.io/en/latest/fernet/#using-passwords-with-fernet).
  The random salt lives in ``<data_dir>/.secret_key_salt`` (mode 0600).
* With no ``APSOR_SECRET_KEY``, a generated Fernet key in
  ``<data_dir>/.secret_key`` (mode 0600) is used.

Releases before the Argon2id derivation turned a passphrase into a key with a
single unsalted SHA-256. That legacy key is kept as a decrypt-only fallback in
a ``MultiFernet`` on the passphrase path, so old ciphertexts still decrypt;
``app.secret_rotation`` rewrites them under the Argon2id key at startup.
"""

import base64
import binascii
import hashlib
import logging
import os
import secrets
from enum import Enum
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from app.infrastructure.config.settings import Settings

logger = logging.getLogger(__name__)

KEY_FILE_NAME = ".secret_key"
SALT_FILE_NAME = ".secret_key_salt"

# Argon2id parameters for a passphrase in APSOR_SECRET_KEY. Changing any of
# them changes the derived key, so they are fixed for this salt file format.
# - The KDF and ``length=32`` follow the "Using passwords with Fernet" example:
#   Fernet needs a 32-byte key, url-safe base64 encoded
#   (https://cryptography.io/en/latest/fernet/#using-passwords-with-fernet).
# - ``iterations=3`` and ``memory_cost=2**16`` (64 MiB) are the values that page
#   gives from RFC 9106 for memory-constrained applications; the API and the
#   worker each derive the key once per process start on a small home host.
# - ``lanes=4`` is the lane count in the same example and in RFC 9106's
#   recommended options (``Argon2id`` reference:
#   https://cryptography.io/en/latest/hazmat/primitives/key-derivation-functions/#argon2id).
# - The salt is 16 random bytes: the ``Argon2id`` reference says a salt "should
#   be unique (and randomly generated) per password and is recommended to be
#   16 bytes or longer".
KDF_LENGTH = 32
KDF_ITERATIONS = 3
KDF_LANES = 4
KDF_MEMORY_COST_KIB = 2**16
SALT_BYTES = 16


class SecretCipherError(Exception):
    """Raised when a stored secret cannot be decrypted."""


class TokenKey(Enum):
    """Which key, if any, decrypts a stored ciphertext."""

    CURRENT = "current"
    LEGACY = "legacy"
    NONE = "none"


class SecretCipher:
    """A small wrapper around Fernet with a local master-key fallback.

    ``legacy_keys`` decrypt only: every new ciphertext uses ``key``.
    """

    def __init__(
        self,
        key: bytes,
        *,
        legacy_keys: tuple[bytes, ...] = (),
        created_salt_path: Path | None = None,
    ) -> None:
        self._primary = Fernet(key)
        self._fernet = MultiFernet([self._primary, *(Fernet(item) for item in legacy_keys)])
        self._has_legacy_keys = bool(legacy_keys)
        self._created_salt_path = created_salt_path

    @classmethod
    def from_settings(cls, settings: Settings) -> "SecretCipher":
        """Use APSOR_SECRET_KEY, or create a 0600 key file in the data dir."""
        if settings.secret_key is not None:
            raw = settings.secret_key.get_secret_value().strip()
            if raw:
                fernet_key = _as_fernet_key(raw)
                if fernet_key is not None:
                    return cls(fernet_key)
                salt, created = load_or_create_salt(settings.data_dir)
                return cls(
                    derive_passphrase_key(raw, salt),
                    legacy_keys=(legacy_passphrase_key(raw),),
                    created_salt_path=settings.data_dir / SALT_FILE_NAME if created else None,
                )

        settings.data_dir.mkdir(parents=True, exist_ok=True)
        key_path = settings.data_dir / KEY_FILE_NAME
        if key_path.is_file():
            return cls(key_path.read_bytes().strip())
        key = Fernet.generate_key()
        descriptor = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(key)
        return cls(key)

    @property
    def has_legacy_keys(self) -> bool:
        """Whether stored ciphertexts may still need :meth:`rotate`."""
        return self._has_legacy_keys

    @property
    def created_salt(self) -> bool:
        """Whether this process wrote a new passphrase salt file.

        Stored ciphertexts that no key decrypts right after a new salt mean the
        original salt file is missing, not that the rows are corrupt.
        """
        return self._created_salt_path is not None

    def discard_created_salt(self) -> None:
        """Remove the salt file this process created, so a restart stops too.

        Only call this before anything was encrypted under the new key.
        """
        if self._created_salt_path is None:
            return
        self._created_salt_path.unlink(missing_ok=True)
        _fsync_directory(self._created_salt_path.parent)
        self._created_salt_path = None

    def key_for(self, ciphertext: str) -> TokenKey:
        """Report whether the current key, a legacy key, or no key decrypts it."""
        token = ciphertext.encode("ascii", errors="replace")
        try:
            self._primary.decrypt(token)
        except (InvalidToken, ValueError):
            pass
        else:
            return TokenKey.CURRENT
        try:
            self._fernet.decrypt(token)
        except (InvalidToken, ValueError):
            return TokenKey.NONE
        return TokenKey.LEGACY

    def encrypt(self, plaintext: str) -> str:
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise SecretCipherError("The stored secret cannot be decrypted.") from exc

    def rotate(self, ciphertext: str) -> str | None:
        """Re-encrypt a legacy-key ciphertext under the current key.

        Returns ``None`` when the ciphertext already uses the current key, and
        raises :class:`SecretCipherError` when no known key decrypts it.
        Rotation is ``MultiFernet.rotate``, which keeps the original timestamp
        (https://cryptography.io/en/latest/fernet/#cryptography.fernet.MultiFernet.rotate).
        """
        token = ciphertext.encode("ascii", errors="replace")
        try:
            self._primary.decrypt(token)
        except (InvalidToken, ValueError):
            pass
        else:
            return None
        try:
            return self._fernet.rotate(token).decode("ascii")
        except (InvalidToken, ValueError) as exc:
            raise SecretCipherError("The stored secret cannot be decrypted.") from exc

    def hint(self, plaintext: str) -> str:
        compact = plaintext.strip()
        if len(compact) < 4:
            return "...set"
        return f"...{compact[-4:]}"


def derive_passphrase_key(passphrase: str, salt: bytes) -> bytes:
    """Return the url-safe base64 Fernet key Argon2id derives from a passphrase."""
    kdf = Argon2id(
        salt=salt,
        length=KDF_LENGTH,
        iterations=KDF_ITERATIONS,
        lanes=KDF_LANES,
        memory_cost=KDF_MEMORY_COST_KIB,
    )
    return base64.urlsafe_b64encode(kdf.derive(passphrase.encode("utf-8")))


def legacy_passphrase_key(passphrase: str) -> bytes:
    """The pre-Argon2id key: one unsalted SHA-256. Decrypt-only, never encrypt."""
    digest = hashlib.sha256(passphrase.encode("utf-8")).digest()
    return base64.urlsafe_b64encode(digest)


def load_or_create_salt(data_dir: Path) -> tuple[bytes, bool]:
    """Read the passphrase salt, or create it once with mode 0600.

    Returns the salt and whether this call created the file. The file holds
    the base64 of 16 random bytes. The API and the worker share the data
    directory and may start together, so the salt is written to a private
    temporary file and hard-linked into place: the link either succeeds whole
    or finds the other process's finished file. The directory is fsynced after
    the link so the new name survives a crash.
    """
    data_dir.mkdir(parents=True, exist_ok=True)
    salt_path = data_dir / SALT_FILE_NAME
    created = False
    if not salt_path.exists():
        encoded = base64.b64encode(secrets.token_bytes(SALT_BYTES))
        temporary = data_dir / f"{SALT_FILE_NAME}.{os.getpid()}.{secrets.token_hex(4)}"
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(encoded + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.link(temporary, salt_path)
            except FileExistsError:
                pass
            else:
                created = True
        finally:
            temporary.unlink(missing_ok=True)
        _fsync_directory(data_dir)
        if created:
            logger.warning(
                "created data/%s; restore the original if keys were saved under "
                "this passphrase before",
                SALT_FILE_NAME,
            )
    try:
        salt = base64.b64decode(salt_path.read_bytes().strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise SecretCipherError(f"{SALT_FILE_NAME} is not valid base64.") from exc
    if len(salt) < SALT_BYTES:
        raise SecretCipherError(f"{SALT_FILE_NAME} must hold at least {SALT_BYTES} bytes.")
    return salt, created


def _fsync_directory(directory: Path) -> None:
    descriptor = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _as_fernet_key(raw: str) -> bytes | None:
    """Return ``raw`` as a Fernet key when it already is one, else ``None``."""
    candidate = raw.encode("ascii", errors="ignore")
    try:
        decoded = base64.urlsafe_b64decode(candidate)
    except Exception:
        decoded = b""
    if len(decoded) == 32:
        return candidate
    return None
