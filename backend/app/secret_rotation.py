"""Re-encrypt stored secrets that still use the legacy passphrase key.

Only the passphrase path of ``APSOR_SECRET_KEY`` has a legacy key (see
``app.infrastructure.security.secret_cipher``); a Fernet key and the generated
key file never rotate. The API and the worker both call
:func:`rotate_stored_secrets` from ``open_process_state`` after migrations.
A ciphertext that already uses the current key is left alone, so once every
row is rotated a later start only reads the encrypted columns.

RLS is respected as everywhere else:

* the four provider tables are global configuration, rotated in one
  ``system_session`` (root role, root-write policies);
* ``mcp_server`` rows are owner-only: a ``maintenance_session`` only lists
  the owners that have encrypted headers, and each owner's rows are then
  rotated in that owner's ``user_session``.

Every update is a compare-and-set on the old ciphertext, so a value the owner
changes meanwhile, or that the other process already rotated, is never
overwritten. Logs carry counts only, never a ciphertext or a plaintext.

Rows that no known key decrypts are logged at ERROR. When this process has just
created the salt file, such rows mean the original salt (or the passphrase) is
wrong, so :class:`SecretKeyMismatchError` stops the start instead.
"""

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute

from app.infrastructure.database.session import Database
from app.infrastructure.security.secret_cipher import SecretCipher, SecretCipherError
from app.module.auth.model.auth_model import AppUserModel
from app.module.knowledge.model.provider_config_model import PROVIDER_CONFIG_MODELS
from app.module.mcp.model.mcp_model import McpServerModel

logger = logging.getLogger(__name__)


class SecretKeyMismatchError(RuntimeError):
    """A new salt file cannot decrypt the stored secrets; startup must stop."""


@dataclass
class RotationReport:
    """How many stored ciphertexts one pass rewrote or could not decrypt."""

    rotated: int = 0
    undecryptable: int = 0


async def rotate_stored_secrets(database: Database, cipher: SecretCipher) -> RotationReport:
    """Rewrite every legacy-key ciphertext under the cipher's current key."""
    report = RotationReport()
    if not cipher.has_legacy_keys:
        return report
    async with database.system_session() as session:
        for model in PROVIDER_CONFIG_MODELS:
            table: Any = model
            await _rotate_column(session, cipher, table.id, table.api_key_ciphertext, report)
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
            await _rotate_column(
                session,
                cipher,
                McpServerModel.id,
                McpServerModel.headers_encrypted,
                report,
            )
    if report.rotated:
        logger.info("secret key rotation rotated=%d", report.rotated)
    if report.undecryptable:
        if cipher.created_salt:
            raise SecretKeyMismatchError(
                "APSOR_SECRET_KEY and the newly created data/.secret_key_salt cannot "
                f"decrypt {report.undecryptable} stored secret(s) "
                f"(rotated={report.rotated}). Restore the original "
                "data/.secret_key_salt or check the passphrase, then restart."
            )
        logger.error(
            "secret key rotation undecryptable=%d rotated=%d",
            report.undecryptable,
            report.rotated,
        )
    return report


async def _rotate_column(
    session: AsyncSession,
    cipher: SecretCipher,
    id_column: InstrumentedAttribute[int],
    value_column: InstrumentedAttribute[str | None],
    report: RotationReport,
) -> None:
    rows = (
        await session.execute(select(id_column, value_column).where(value_column.is_not(None)))
    ).all()
    for row_id, ciphertext in rows:
        try:
            rotated = cipher.rotate(str(ciphertext))
        except SecretCipherError:
            report.undecryptable += 1
            continue
        if rotated is None:
            continue
        result = await session.execute(
            update(id_column.class_)
            .where(id_column == row_id, value_column == ciphertext)
            .values({value_column.key: rotated})
            .execution_options(synchronize_session=False)
        )
        report.rotated += int(getattr(result, "rowcount", 0) or 0)
