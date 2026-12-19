"""Read and remove one account's archive in that account's own session.

The account's private rows live in every slice; this repository names their
tables in SQL instead of importing other slices' models. Deleting the
``app_user`` row removes them: every private table references ``app_user``
with ``ON DELETE CASCADE``. The tables listed here are the ones that hold an
object key in storage, which the cascade cannot reach;
``tests/test_account_deletion.py`` checks that no other column of the schema
holds one.
"""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

# Every (table, key column, backend column) that names a stored object; the
# statement below reads exactly these.
STORED_OBJECT_COLUMNS: tuple[tuple[str, str, str], ...] = (
    ("app_user", "avatar_storage_key", "avatar_storage_backend"),
    ("chat_upload_backfill", "storage_key", "storage_backend"),
    ("companion_frame", "storage_key", "storage_backend"),
    ("file", "storage_key", "storage_backend"),
    ("file_ingest_job", "storage_key", "storage_backend"),
    ("url_download", "storage_key", "storage_backend"),
)

_RUNNING_WORK = text(
    """
    SELECT
        EXISTS (
            SELECT 1 FROM file_ingest_job
            WHERE user_id = :user_id
              AND status IN ('parsing', 'chunking', 'embedding', 'summarizing')
              AND updated_at > now() - interval '15 minutes'
        )
        OR EXISTS (
            SELECT 1 FROM file_index_rebuild_job
            WHERE user_id = :user_id
              AND status IN ('running', 'cancelling')
              AND lease_until > now()
        )
        OR EXISTS (
            SELECT 1 FROM companion_story_job
            WHERE user_id = :user_id
              AND status IN ('running', 'cancel_requested')
              AND lease_until > now()
        )
        OR EXISTS (
            SELECT 1 FROM agent_run
            WHERE user_id = :user_id
              AND status = 'running'
              AND started_at > now() - interval '1 hour'
        )
        OR EXISTS (
            SELECT 1 FROM url_download
            WHERE user_id = :user_id
              AND status = 'downloading'
              AND lease_expires_at > now()
        )
    """
)

_STORED_OBJECTS = text(
    """
    SELECT avatar_storage_key AS key, avatar_storage_backend AS backend
    FROM app_user WHERE id = :user_id AND avatar_storage_key IS NOT NULL
    UNION
    SELECT storage_key, storage_backend
    FROM chat_upload_backfill WHERE user_id = :user_id AND storage_key IS NOT NULL
    UNION
    SELECT storage_key, storage_backend
    FROM companion_frame WHERE user_id = :user_id AND storage_key IS NOT NULL
    UNION
    SELECT storage_key, storage_backend
    FROM file WHERE user_id = :user_id AND storage_key IS NOT NULL
    UNION
    SELECT storage_key, storage_backend
    FROM file_ingest_job WHERE user_id = :user_id AND storage_key IS NOT NULL
    UNION
    SELECT storage_key, storage_backend
    FROM url_download WHERE user_id = :user_id AND storage_key IS NOT NULL
    """
)

_DELETE_ACCOUNT = text(
    """
    DELETE FROM app_user
    WHERE id = :user_id AND role = 'user' AND NOT is_active
    RETURNING id
    """
)


class AccountDeletionRepository:
    """Runs inside ``user_session(user_id, 'user')`` of the account it deletes."""

    def __init__(self, session: AsyncSession, user_id: int) -> None:
        self.session = session
        self.user_id = user_id

    async def has_running_work(self) -> bool:
        """Whether a worker is still processing a job of the account.

        A job whose lease ran out (or whose heartbeat stopped) is abandoned
        and does not block the deletion.
        """
        result = await self.session.execute(_RUNNING_WORK, {"user_id": self.user_id})
        return bool(result.scalar_one())

    async def stored_objects(self) -> set[tuple[str, str | None]]:
        """Distinct ``(key, backend)`` pairs of every object the account stored."""
        rows = (await self.session.execute(_STORED_OBJECTS, {"user_id": self.user_id})).all()
        return {(str(row.key), row.backend) for row in rows}

    async def delete_disabled_account(self) -> bool:
        """Delete the account row, and by cascade its archive; False if it is not disabled."""
        result = await self.session.execute(_DELETE_ACCOUNT, {"user_id": self.user_id})
        return result.scalar_one_or_none() is not None
