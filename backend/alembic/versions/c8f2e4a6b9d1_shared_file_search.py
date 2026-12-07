"""search the chunks of files shared with an account

Revision ID: c8f2e4a6b9d1
Revises: a7d3e9c1f5b2
Create Date: 2026-12-07 12:00:00.000000

The owner asked that shared files be searchable by their recipients. This
widens the read-only share exception by exactly one SELECT policy:

- ``file_share_covers(owner, file_id, path)`` is the one share predicate: an
  active ``file_share`` row addressed to the current account (``app.user_id``)
  names this file, or a folder whose subtree contains its path. It is a plain
  ``LANGUAGE sql STABLE`` invoker function (no ``SECURITY DEFINER``; its table
  is schema-qualified and only ``apsor_app`` may execute it), so the
  ``file_share`` rows it reads stay under ``file_share_recipient_read``. In the
  chunk policy it runs once per file row of a hashed subplan, not per chunk.
- ``file_share_read`` on ``file`` is recreated on that function; its meaning
  is unchanged (recipient scope, current, not deleted or in the paper basket,
  covered by a share).
- ``chunk_share_read`` (new, SELECT only) on ``chunk``: under the same
  ``app.share_scope = 'recipient'`` marker, a recipient may read the current,
  non-staged chunks of ``source_kind = 'file'`` whose file row is current, not
  deleted, and covered by ``file_share_covers``. Embeddings live on ``chunk``
  itself, so there is no second table. Memories, summaries, history, agent and
  story memory chunks, and staged or superseded file chunks never match.

Only the shared-with-me repository sets the marker, around its own statements,
so every ordinary search and every write still sees only the caller's own rows.
Deleting a share row hides its chunks at once.

Downgrade drops ``chunk_share_read``, restores the original inline
``file_share_read`` predicate, and drops the function.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "c8f2e4a6b9d1"
down_revision: str | None = "a7d3e9c1f5b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
CURRENT_USER = "nullif(current_setting('app.user_id', true), '')::bigint"
SHARE_SCOPE = "current_setting('app.share_scope', true) = 'recipient'"

_COVERS_FUNCTION = f"""
CREATE FUNCTION public.file_share_covers(owner_id bigint, target_file_id bigint, target_path text)
RETURNS boolean
LANGUAGE sql STABLE PARALLEL SAFE
AS $$
    SELECT EXISTS (
        SELECT 1 FROM public.file_share s
        WHERE s.recipient_user_id = {CURRENT_USER}
          AND s.user_id = owner_id
          AND (
              s.file_id = target_file_id
              OR (
                  s.folder_path IS NOT NULL
                  AND starts_with(target_path, s.folder_path || '/')
              )
          )
    )
$$
"""

_COVERS_SIGNATURE = "public.file_share_covers(bigint, bigint, text)"

_FILE_SHARE_READ = f"""
CREATE POLICY file_share_read ON file FOR SELECT TO {APP_ROLE}
USING (
    {SHARE_SCOPE}
    AND file.is_current
    AND file.deleted_at IS NULL
    AND file_share_covers(file.user_id, file.id, file.raw_file_path)
)
"""

_CHUNK_SHARE_READ = f"""
CREATE POLICY chunk_share_read ON chunk FOR SELECT TO {APP_ROLE}
USING (
    {SHARE_SCOPE}
    AND chunk.source_kind = 'file'
    AND chunk.is_current
    AND chunk.rebuild_job_id IS NULL
    AND EXISTS (
        SELECT 1 FROM file f
        WHERE f.id = chunk.source_id
          AND f.user_id = chunk.user_id
          AND f.is_current
          AND f.deleted_at IS NULL
          AND file_share_covers(f.user_id, f.id, f.raw_file_path)
    )
)
"""

# The predicate of revision d7c3a9e5f1b6, restored verbatim by the downgrade.
_FILE_SHARE_READ_INLINE = f"""
CREATE POLICY file_share_read ON file FOR SELECT TO {APP_ROLE}
USING (
    {SHARE_SCOPE}
    AND file.is_current
    AND file.deleted_at IS NULL
    AND EXISTS (
        SELECT 1 FROM file_share s
        WHERE s.recipient_user_id = {CURRENT_USER}
          AND s.user_id = file.user_id
          AND (
              s.file_id = file.id
              OR (
                  s.folder_path IS NOT NULL
                  AND starts_with(file.raw_file_path, s.folder_path || '/')
              )
          )
    )
)
"""


def upgrade() -> None:
    op.execute(_COVERS_FUNCTION)
    # Only the application role evaluates the share policies.
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_COVERS_SIGNATURE} FROM PUBLIC")
    op.execute(f"GRANT EXECUTE ON FUNCTION {_COVERS_SIGNATURE} TO {APP_ROLE}")
    op.execute("DROP POLICY file_share_read ON file")
    op.execute(_FILE_SHARE_READ)
    op.execute(_CHUNK_SHARE_READ)


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS chunk_share_read ON chunk")
    op.execute("DROP POLICY IF EXISTS file_share_read ON file")
    op.execute(_FILE_SHARE_READ_INLINE)
    op.execute(f"REVOKE EXECUTE ON FUNCTION {_COVERS_SIGNATURE} FROM {APP_ROLE}")
    op.execute(f"DROP FUNCTION IF EXISTS {_COVERS_SIGNATURE}")
