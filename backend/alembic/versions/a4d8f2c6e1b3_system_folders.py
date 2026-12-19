"""system folders: canonical chat-uploads path, a downloads role, and the lock

Revision ID: a4d8f2c6e1b3
Revises: f2a7c4e9b1d3
Create Date: 2026-12-19 18:00:00.000000

Each account has at most one folder per system role, found by
``folder.system_role`` and never by name. A system folder now sits at the root
under a fixed, canonical, untranslated path and is locked by the application
(never renamed, moved, or deleted); the interface shows a localized label.

Upgrade:

- ``ck_folder_system_role_valid`` also admits ``'downloads'``.
- Every ``chat_upload`` folder moves, with its whole subtree, to
  ``/Chat uploads``. Until now it carried the localized name chosen when it was
  created and may have been renamed or moved anywhere.
- An account's ordinary root folder ``/Downloads`` (the agent's
  ``download_url`` default) gains the role ``downloads``.
- A conflict never merges or overwrites: an ordinary folder (or a file)
  already at ``/Chat uploads`` is renamed first to ``Chat uploads (1)``, then
  ``(2)`` and so on, the first name no folder or current file holds.

A move rewrites exactly what the File Library's own folder move
(``FileService._relocate_folder``) rewrites: the subtree's ``folder.path`` and
``depth`` (the moved root also its ``parent_id`` and ``name``) and the
``raw_file_path`` of its current, not deleted files. File ids, versions,
chunks, embeddings, thumbnails, and stored objects stay attached to the same
rows; older versions and paper-basket entries keep the paths they had, as
after any move; folder shares follow through ``trg_folder_share_path``. A
move refuses while an ingestion job is queued or running inside the folder;
a migration cannot refuse, so it rebases those jobs' paths, and the
destination of a URL download not handed over yet, instead.

The upgrade must run as a superuser or a role with ``BYPASSRLS``: the folder
and file tables force row-level security, which would hide every row.

Downgrade drops the ``downloads`` role (those folders become ordinary) and
restores the old check. Paths stay where the upgrade put them.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a4d8f2c6e1b3"
down_revision: str | None = "f2a7c4e9b1d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CHAT_UPLOAD_PATH = "/Chat uploads"
DOWNLOADS_PATH = "/Downloads"
# How many " (n)" names are tried for a folder in the way.
MAX_NAME_ATTEMPTS = 1000
# The statuses of an ingestion job that is queued or running, and of a URL
# download whose destination is not settled yet.
ACTIVE_JOB_STATUSES = ("queued", "parsing", "chunking", "embedding", "summarizing")
OPEN_DOWNLOAD_STATUSES = ("queued", "downloading")


def _assert_migration_role_can_bypass_rls() -> None:
    """Fail loudly if FORCE RLS would silently hide the folders to normalize."""
    privileged = (
        op.get_bind()
        .execute(
            sa.text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
        )
        .scalar_one_or_none()
    )
    if not privileged:
        raise RuntimeError(
            "Migration a4d8f2c6e1b3 must run as a superuser or a role with BYPASSRLS "
            "so the system folders of every account can be normalized."
        )


def _rebased(column: str) -> str:
    """SQL for ``column`` with the ``:old`` prefix replaced by ``:new``."""
    return f":new || substr({column}, char_length(:old) + 1)"


def _under(column: str) -> str:
    """SQL: ``column`` is ``:old`` or lies below it (an exact prefix test)."""
    return f"({column} = :old OR starts_with({column}, :old || '/'))"


def _occupied(conn: sa.Connection, user_id: int, path: str) -> bool:
    """A folder or a current file holds ``path`` or lies below it."""
    return bool(
        conn.execute(
            sa.text(
                f"""
                SELECT EXISTS (
                    SELECT 1 FROM folder WHERE user_id = :user_id AND {_under("path")}
                ) OR EXISTS (
                    SELECT 1 FROM file
                    WHERE user_id = :user_id AND is_current AND deleted_at IS NULL
                      AND {_under("raw_file_path")}
                )
                """
            ),
            {"user_id": user_id, "old": path},
        ).scalar_one()
    )


def _relocate(conn: sa.Connection, user_id: int, old: str, new: str) -> None:
    """Move the folder or file at ``old`` (and its subtree) to the free root path ``new``."""
    values = {"user_id": user_id, "old": old, "new": new}
    root_depth = conn.execute(
        sa.text("SELECT depth FROM folder WHERE user_id = :user_id AND path = :old"),
        values,
    ).scalar_one_or_none()
    if root_depth is not None:
        conn.execute(
            sa.text(
                f"""
                UPDATE folder
                SET path = {_rebased("path")},
                    depth = depth - :root_depth + 1,
                    updated_at = now()
                WHERE user_id = :user_id AND {_under("path")}
                """
            ),
            {**values, "root_depth": root_depth},
        )
        conn.execute(
            sa.text(
                "UPDATE folder SET parent_id = NULL, name = :name "
                "WHERE user_id = :user_id AND path = :new"
            ),
            {**values, "name": new[1:]},
        )
    conn.execute(
        sa.text(
            f"""
            UPDATE file
            SET raw_file_path = {_rebased("raw_file_path")},
                file_name = CASE WHEN raw_file_path = :old THEN :name ELSE file_name END,
                updated_at = now()
            WHERE user_id = :user_id AND is_current AND deleted_at IS NULL
              AND {_under("raw_file_path")}
            """
        ),
        {**values, "name": new[1:]},
    )
    conn.execute(
        sa.text(
            f"""
            UPDATE file_ingest_job
            SET path = {_rebased("path")},
                file_name = CASE WHEN path = :old THEN :name ELSE file_name END,
                updated_at = now()
            WHERE user_id = :user_id AND status IN :statuses AND {_under("path")}
            """
        ).bindparams(sa.bindparam("statuses", expanding=True)),
        {**values, "name": new[1:], "statuses": list(ACTIVE_JOB_STATUSES)},
    )
    conn.execute(
        sa.text(
            f"""
            UPDATE url_download
            SET folder_path = {_rebased("folder_path")},
                target_path = {_rebased("target_path")},
                updated_at = now()
            WHERE user_id = :user_id AND status IN :statuses AND {_under("folder_path")}
            """
        ).bindparams(sa.bindparam("statuses", expanding=True)),
        {**values, "statuses": list(OPEN_DOWNLOAD_STATUSES)},
    )


def _free_numbered_path(conn: sa.Connection, user_id: int, base: str) -> str:
    """``base (1)``, ``base (2)``, ...: the first root path nothing holds."""
    for number in range(1, MAX_NAME_ATTEMPTS + 1):
        candidate = f"{base} ({number})"
        if not _occupied(conn, user_id, candidate):
            return candidate
    raise RuntimeError(f"No free name for an ordinary folder at {base} (account {user_id}).")


def _normalize_chat_upload_folders(conn: sa.Connection) -> None:
    rows = conn.execute(
        sa.text("SELECT id, user_id FROM folder WHERE system_role = 'chat_upload' ORDER BY id")
    ).all()
    for folder_id, user_id in rows:
        path = conn.execute(
            sa.text("SELECT path FROM folder WHERE id = :id"), {"id": folder_id}
        ).scalar_one()
        if path == CHAT_UPLOAD_PATH:
            continue
        # Something else holds the canonical path (an ordinary folder, which
        # may even contain the chat-upload folder, or a file): rename it first.
        if _occupied(conn, user_id, CHAT_UPLOAD_PATH):
            in_the_way = _free_numbered_path(conn, user_id, CHAT_UPLOAD_PATH)
            _relocate(conn, user_id, CHAT_UPLOAD_PATH, in_the_way)
            path = conn.execute(
                sa.text("SELECT path FROM folder WHERE id = :id"), {"id": folder_id}
            ).scalar_one()
        _relocate(conn, user_id, path, CHAT_UPLOAD_PATH)


def upgrade() -> None:
    _assert_migration_role_can_bypass_rls()
    op.drop_constraint(op.f("ck_folder_system_role_valid"), "folder", type_="check")
    op.create_check_constraint(
        op.f("ck_folder_system_role_valid"),
        "folder",
        "system_role IS NULL OR system_role IN ('chat_upload', 'downloads')",
    )
    conn = op.get_bind()
    _normalize_chat_upload_folders(conn)
    conn.execute(
        sa.text(
            """
            UPDATE folder
            SET system_role = 'downloads', updated_at = now()
            WHERE path = :path AND parent_id IS NULL AND system_role IS NULL
            """
        ),
        {"path": DOWNLOADS_PATH},
    )


def downgrade() -> None:
    op.execute("UPDATE folder SET system_role = NULL WHERE system_role = 'downloads'")
    op.drop_constraint(op.f("ck_folder_system_role_valid"), "folder", type_="check")
    op.create_check_constraint(
        op.f("ck_folder_system_role_valid"),
        "folder",
        "system_role IS NULL OR system_role IN ('chat_upload')",
    )
