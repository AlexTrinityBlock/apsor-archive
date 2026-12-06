"""Re-encrypt stored secrets that still use the legacy passphrase key.

Only the passphrase path of ``APSOR_SECRET_KEY`` has a legacy key (see
``app.infrastructure.security.secret_cipher``); a Fernet key and the generated
key file never rotate. The API and the worker both call
:func:`rotate_stored_secrets` from ``open_process_state`` after migrations,
inside :func:`secret_key_lock`, which also covers building the cipher, so the
two processes never create or judge a salt file at the same time.

A pass first counts every stored ciphertext by the key that decrypts it, and
writes nothing. Only then does it decide:

* **Lost salt.** This process just created the salt file, at least one row is
  stored, and no row decrypts under any key. The new salt file is removed and
  :class:`SecretKeyMismatchError` stops the start, so every restart stops the
  same way until the operator restores the original salt file. Nothing was
  encrypted under the removed salt, so no row is stranded.
* **Otherwise** legacy-key rows are rotated with ``MultiFernet.rotate`` and
  rows no key decrypts (for example ones saved under an earlier
  ``APSOR_SECRET_KEY``) are left untouched and logged at ERROR.

RLS is respected as everywhere else:

* the four provider tables are global configuration, read and rotated in a
  ``system_session`` (root role, root-write policies);
* ``mcp_server`` rows are owner-only: a ``maintenance_session`` only lists
  the owners that have encrypted headers, and each owner's rows are then read
  and rotated in that owner's ``user_session``.

Every update is a compare-and-set on the old ciphertext, so a value the owner
changes meanwhile is never overwritten. Logs carry counts only, never a
ciphertext or a plaintext.
"""

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.infrastructure.database.session import Database
from app.infrastructure.security.secret_cipher import SecretCipher, SecretCipherError, TokenKey
from app.module.auth.model.auth_model import AppUserModel
from app.module.knowledge.model.provider_config_model import PROVIDER_CONFIG_MODELS
from app.module.mcp.model.mcp_model import McpServerModel

logger = logging.getLogger(__name__)

# A fixed 64-bit key for the transaction-level advisory lock around building the
# cipher and rotating ("APSRKEY1" in ASCII).
SECRET_KEY_LOCK_KEY = 0x415053524B455931
SECRET_KEY_LOCK_TIMEOUT_SECONDS = 60
# PostgreSQL's lock_not_available, raised when lock_timeout expires.
_LOCK_NOT_AVAILABLE = "55P03"
LOST_SALT_DOC = "docs/security.md#provider-key-encryption"

_IdColumn = InstrumentedAttribute[int]
_ValueColumn = InstrumentedAttribute[str | None]
_Visitor = Callable[[AsyncSession, _IdColumn, _ValueColumn], Awaitable[None]]


class SecretKeyMismatchError(RuntimeError):
    """A new salt file cannot decrypt any stored secret; startup must stop."""


class SecretKeyLockTimeoutError(RuntimeError):
    """Another start held the secret-key lock too long; startup must stop."""


@dataclass
class RotationReport:
    """Counts of stored ciphertexts by key, and how many one pass rotated."""

    current: int = 0
    legacy: int = 0
    undecryptable: int = 0
    rotated: int = 0


@asynccontextmanager
async def secret_key_lock(
    database: Database,
    *,
    timeout_seconds: int = SECRET_KEY_LOCK_TIMEOUT_SECONDS,
) -> AsyncIterator[None]:
    """Serialize salt creation and rotation between the API and the worker.

    A transaction-level advisory lock on a connection of its own: the wait is
    bounded by ``lock_timeout`` and the lock is released when the transaction
    ends, whether the body returns or raises. A timeout stops the start with
    :class:`SecretKeyLockTimeoutError`.
    """
    async with database.engine.connect() as connection, connection.begin():
        await connection.execute(
            text("SELECT set_config('lock_timeout', :timeout, true)"),
            {"timeout": f"{int(timeout_seconds)}s"},
        )
        try:
            await connection.execute(
                text("SELECT pg_advisory_xact_lock(:key)"), {"key": SECRET_KEY_LOCK_KEY}
            )
        except DBAPIError as exc:
            if getattr(exc.orig, "sqlstate", None) != _LOCK_NOT_AVAILABLE:
                raise
            raise SecretKeyLockTimeoutError(
                f"Timed out after {int(timeout_seconds)}s waiting for the secret-key "
                "startup lock, which another API or worker start still holds. Check "
                "that process, then restart."
            ) from None
        yield


async def rotate_stored_secrets(database: Database, cipher: SecretCipher) -> RotationReport:
    """Count stored ciphertexts, stop on a lost salt, else rotate legacy rows."""
    report = RotationReport()
    if not cipher.has_legacy_keys:
        return report

    async def count(session: AsyncSession, id_column: _IdColumn, column: _ValueColumn) -> None:
        for _, ciphertext in await _encrypted_rows(session, id_column, column):
            key = cipher.key_for(str(ciphertext))
            if key is TokenKey.CURRENT:
                report.current += 1
            elif key is TokenKey.LEGACY:
                report.legacy += 1
            else:
                report.undecryptable += 1

    await _visit_encrypted_columns(database, count)

    if cipher.created_salt and report.undecryptable and not (report.current or report.legacy):
        cipher.discard_created_salt()
        raise SecretKeyMismatchError(
            f"APSOR_SECRET_KEY cannot decrypt any of the {report.undecryptable} stored "
            "secret(s) with a newly created data/.secret_key_salt, which was removed "
            "again. Restore the original data/.secret_key_salt or check the "
            "passphrase, then restart. If the salt is lost for good, clear the "
            f"stored keys and re-enter them; see {LOST_SALT_DOC}."
        )

    if report.legacy:

        async def rotate(session: AsyncSession, id_column: _IdColumn, column: _ValueColumn) -> None:
            for row_id, ciphertext in await _encrypted_rows(session, id_column, column):
                try:
                    rotated = cipher.rotate(str(ciphertext))
                except SecretCipherError:
                    continue
                if rotated is None:
                    continue
                result = await session.execute(
                    update(id_column.class_)
                    .where(id_column == row_id, column == ciphertext)
                    .values({column.key: rotated})
                    .execution_options(synchronize_session=False)
                )
                report.rotated += int(getattr(result, "rowcount", 0) or 0)

        await _visit_encrypted_columns(database, rotate)
        logger.info("secret key rotation rotated=%d", report.rotated)

    if report.undecryptable:
        logger.error(
            "secret key rotation undecryptable=%d current=%d legacy=%d rotated=%d",
            report.undecryptable,
            report.current,
            report.legacy,
            report.rotated,
        )
    return report


async def _visit_encrypted_columns(database: Database, visit: _Visitor) -> None:
    async with database.system_session() as session:
        for model in PROVIDER_CONFIG_MODELS:
            table: Any = model
            await visit(session, table.id, table.api_key_ciphertext)
    async with database.maintenance_session() as session:
        owners = (
            await session.execute(
                select(McpServerModel.user_id, AppUserModel.role)
                .join(AppUserModel, AppUserModel.id == McpServerModel.user_id)
                .where(McpServerModel.headers_encrypted.is_not(None))
                .distinct()
            )
        ).all()
    for user_id, role in owners:
        async with database.user_session(int(user_id), str(role)) as session:
            await visit(session, McpServerModel.id, McpServerModel.headers_encrypted)


async def _encrypted_rows(
    session: AsyncSession, id_column: _IdColumn, column: _ValueColumn
) -> list[Any]:
    result = await session.execute(select(id_column, column).where(column.is_not(None)))
    return list(result.all())
