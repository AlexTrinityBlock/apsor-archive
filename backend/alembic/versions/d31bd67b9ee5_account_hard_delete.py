"""a disabled account can be deleted for good

Revision ID: d31bd67b9ee5
Revises: e3c9a7d1f5b8
Create Date: 2026-12-15 12:00:00.000000

Owner decision 2026-12-15: root can delete a disabled account permanently,
so the number of accounts stays under control. Accounts were previously only
disabled, and every private table referenced ``app_user`` with
``ON DELETE RESTRICT``.

Upgrade:

- Every foreign key from an account's private rows to ``app_user`` becomes
  ``ON DELETE CASCADE``: deleting the ``app_user`` row removes the whole
  archive in one statement. The cascade is PostgreSQL's referential action,
  so it reaches every owner row regardless of row-level security; the service
  that issues the delete is the only caller and refuses an active account,
  the root account, and an account whose background work is running.
  ``file_share.recipient_user_id`` and ``companion_admin_access_log
  .target_user_id`` cascade too: a share to a deleted account and root's
  access log of a deleted account's stories go with it. Two keys stay
  ``RESTRICT``: ``app_user.created_by_user_id`` and
  ``companion_admin_access_log.actor_user_id`` name root, which is never
  deleted.
- ``agent_run.entry`` and ``file_ingest_job.file`` change from ``RESTRICT``
  to ``NO ACTION``. A ``RESTRICT`` key is checked the moment its parent row
  goes, so a cascade that reaches the parent before the child fails; ``NO
  ACTION`` is checked at the end of the statement, and refuses exactly the
  same deletes outside a cascade.
- ``memory_life_story_guard`` lets a life story be deleted once its owner's
  ``app_user`` row is gone, which only an account deletion does. Every other
  rule of the guard is unchanged.

Downgrade restores ``RESTRICT`` and the previous guard. Deleted accounts are
not restored.
"""

from collections.abc import Sequence

from alembic import op

revision: str = "d31bd67b9ee5"
down_revision: str | None = "e3c9a7d1f5b8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, column) pairs whose key to app_user(id) cascades after the upgrade.
CASCADE_KEYS: tuple[tuple[str, str], ...] = (
    ("agent_approval", "user_id"),
    ("agent_conversation", "user_id"),
    ("agent_entry", "user_id"),
    ("agent_run", "user_id"),
    ("agent_web_source", "user_id"),
    ("chat_upload_backfill", "user_id"),
    ("chunk", "user_id"),
    ("companion", "user_id"),
    ("companion_account_policy", "user_id"),
    ("companion_admin_access_log", "target_user_id"),
    ("companion_admin_story_override", "user_id"),
    ("companion_bond", "user_id"),
    ("companion_frame", "user_id"),
    ("companion_generated_story", "user_id"),
    ("companion_preference", "user_id"),
    ("companion_story", "user_id"),
    ("companion_story_job", "user_id"),
    ("companion_user_config", "user_id"),
    ("file", "user_id"),
    ("file_index_rebuild_job", "user_id"),
    ("file_ingest_job", "user_id"),
    ("file_share", "recipient_user_id"),
    ("file_share", "user_id"),
    ("file_thumbnail", "user_id"),
    ("folder", "user_id"),
    ("frequently_used_prompt", "user_id"),
    ("life_story_ref_map", "user_id"),
    ("life_story_ref_rewrite", "user_id"),
    ("mcp_server", "user_id"),
    ("mcp_server_tool", "user_id"),
    ("memory", "user_id"),
    ("memory_summary", "user_id"),
    ("saved_question", "user_id"),
    ("storage_cleanup_notice", "user_id"),
    ("storage_cleanup_tombstone", "user_id"),
    ("trash_entry", "user_id"),
)

# Keys between private tables that a cascade must be able to pass through:
# (table, constraint, definition without its ON DELETE action).
INNER_KEYS: tuple[tuple[str, str, str], ...] = (
    (
        "agent_run",
        "fk_agent_run_user_entry_user",
        "FOREIGN KEY (user_entry_id, user_id) REFERENCES agent_entry(id, user_id)",
    ),
    (
        "file_ingest_job",
        "fk_file_ingest_job_source_file_user",
        "FOREIGN KEY (source_file_id, user_id) REFERENCES file(id, user_id)",
    ),
)

_GUARD_HEAD = """
CREATE OR REPLACE FUNCTION memory_life_story_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    writer boolean := coalesce(current_setting('app.life_story_writer', true), '')
        = 'worker';
    admin boolean := coalesce(current_setting('app.user_role', true), '') = 'root'
        AND coalesce(current_setting('app.admin_scope', true), '') = 'companion';
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.subject = 'life_story' AND NOT writer THEN
            RAISE EXCEPTION 'life_story_read_only: only the life story writer adds one'
                USING ERRCODE = 'insufficient_privilege';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.subject <> 'life_story' OR writer THEN
        RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
    END IF;
"""

_ACCOUNT_GONE = """
    IF TG_OP = 'DELETE' AND NOT EXISTS (
        SELECT 1 FROM public.app_user WHERE id = OLD.user_id
    ) THEN
        RETURN OLD;
    END IF;
"""

_GUARD_TAIL = """
    IF TG_OP = 'DELETE' OR NOT admin THEN
        RAISE EXCEPTION 'life_story_read_only: a life story is read-only here'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - ARRAY['title', 'content', 'updated_at', 'deleted_at']) IS DISTINCT FROM
       (to_jsonb(OLD) - ARRAY['title', 'content', 'updated_at', 'deleted_at']) THEN
        RAISE EXCEPTION 'life_story_read_only: the admin scope changes only %',
            array_to_string(ARRAY['title', 'content', 'updated_at', 'deleted_at'], ', ')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END
$$
"""


def _constraint_name(table: str, column: str, referred: str) -> str:
    return f"fk_{table}_{column}_{referred}"


def _set_account_keys(action: str) -> None:
    for table, column in CASCADE_KEYS:
        name = _constraint_name(table, column, "app_user")
        op.drop_constraint(name, table, type_="foreignkey")
        op.create_foreign_key(name, table, "app_user", [column], ["id"], ondelete=action)


def _set_inner_keys(action: str) -> None:
    for table, name, definition in INNER_KEYS:
        op.execute(f"ALTER TABLE {table} DROP CONSTRAINT {name}")
        op.execute(f"ALTER TABLE {table} ADD CONSTRAINT {name} {definition} ON DELETE {action}")


def upgrade() -> None:
    _set_inner_keys("NO ACTION")
    _set_account_keys("CASCADE")
    op.execute(_GUARD_HEAD + _ACCOUNT_GONE + _GUARD_TAIL)


def downgrade() -> None:
    op.execute(_GUARD_HEAD + _GUARD_TAIL)
    _set_account_keys("RESTRICT")
    _set_inner_keys("RESTRICT")
