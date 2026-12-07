"""life stories move into memory (subject 'life_story'); g-N refs are rewritten once

Revision ID: a7d3e9c1f5b2
Revises: b4e8d2a6c9f3
Create Date: 2026-12-07 12:00:00.000000

A life story's text now lives in one place: a ``memory`` row with
``subject = 'life_story'``, owned by its account (never ownerless) and carrying
the story's ``locale``. ``companion_generated_story`` keeps the metadata
(companion, locale, title, weight, themes, status, job) and points at its text
through ``memory_id`` with an owner-safe composite foreign key. Drafts move as
well, so there is one place for text.

* ``memory``: ``ck_memory_subject_valid`` admits ``life_story``;
  ``ck_memory_story_locale`` requires a locale on ``story`` and ``life_story``
  rows and forbids it elsewhere. ``ck_memory_story_global`` is unchanged: only
  a ``story`` row is ownerless.
* ``chunk``: ``ck_chunk_source_kind_valid`` admits ``life_story`` (owner rows
  under ``chunk_owner``; no new chunk policy).
* ``companion_story_job``: ``trigger`` admits ``sync``, the worker's re-index
  of one companion's life stories in the owner's session.
* The owner-approved companion admin exception, the only new policies:
  ``memory_life_story_admin_read`` (SELECT) and
  ``memory_life_story_admin_update`` (UPDATE), both requiring root,
  ``app.admin_scope = 'companion'`` and ``subject = 'life_story'``. No DELETE
  (root's delete is a soft delete that sets ``deleted_at``),
  no INSERT, and no policy on ``chunk``: the admin scope still sees no chunk
  row and no ``user``, ``agent`` or ``story`` memory.
* Two row triggers on ``memory`` (they hold in every session, the migration
  role's included):

  - ``memory_identity_fixed`` (BEFORE UPDATE) refuses any change of
    ``user_id`` or ``subject``, so no row moves to another owner or subject.
  - ``memory_life_story_guard`` (BEFORE INSERT, UPDATE, DELETE) makes a life
    story read-only at the database level. Only the companion pipeline's
    writer, which sets the transaction-local ``app.life_story_writer =
    'worker'`` in the owner's session, may insert, change, or delete one. Root
    under ``app.admin_scope = 'companion'`` may update only ``title``,
    ``content``, ``updated_at`` and ``deleted_at`` (the admin edit and soft
    delete). Every other session is refused (``life_story_read_only``).
* ``life_story_ref_map`` (old ``g-N`` → memory id) and
  ``life_story_ref_rewrite`` (before-images of rewritten values) are
  owner-only ledgers for downgrade and audit; runtime never reads them.

The batch rewrite touches structural refs only, in ``agent_entry`` rows of
kind ``pi.tool-result`` and ``pi.user`` (R1-R4) and tool calls of
``pi.assistant`` rows (R5):

* R1 ``<life_story id="g-N"``, R2 ``<librarian_memory id="g-N"``, and the
  older ``<memory kind="story" id="g-N"`` inside any string;
* R3 ``companion_context_ids`` items equal to ``g-N`` (they stay strings, as
  every id in that list is);
* R4 the ``id`` of an object in a ``life_stories`` list (an integer, as every
  memory id in tool data is) or a ``lore`` list (a string, as every id there
  is);
* R5 ``memory_id`` / ``message_id`` inside the JSON arguments string of a
  ``scope = "self"`` tool call (``tool_calls[].function.arguments``).

Free text (prose such as "`g-12`", model names, URLs, frozen tool
descriptions in ``pi.system``) never matches. Every changed value is set with
``jsonb_set`` at its path, so the rest of the document keeps its bytes; the
column's before-image is recorded first. A second pass finds nothing (every
rule needs the ``g-`` prefix its output lacks); the upgrade checks that and
aborts otherwise.

Downgrade copies each life story's text back, restores every rewritten column
from its before-image, deletes the life-story chunks, memories and sync jobs,
and restores the constraints; it drops the two triggers first. The re-added
``text`` column comes last in the column order, so the downgraded data is
identical though column order and sequence values may differ.
"""

import json
import logging
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "a7d3e9c1f5b2"
down_revision: str | Sequence[str] | None = "b4e8d2a6c9f3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

logger = logging.getLogger("alembic.runtime.migration")

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"
LIFE_STORY_ADMIN_CHECK = (
    "current_setting('app.user_role', true) = 'root' "
    "AND current_setting('app.admin_scope', true) = 'companion' "
    "AND subject = 'life_story'"
)
LOCALES = "'en', 'zh-TW', 'zh-CN'"
LEDGERS = ("life_story_ref_map", "life_story_ref_rewrite")
# The transaction-local setting the companion pipeline's writer sets.
LIFE_STORY_WRITER = "worker"
# What root may change on a life story under the companion admin scope.
LIFE_STORY_ADMIN_COLUMNS = ("title", "content", "updated_at", "deleted_at")
_ADMIN_COLUMNS_SQL = "ARRAY[" + ", ".join(f"'{c}'" for c in LIFE_STORY_ADMIN_COLUMNS) + "]"
IDENTITY_FUNCTION = """
CREATE FUNCTION memory_identity_fixed() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
BEGIN
    IF NEW.user_id IS DISTINCT FROM OLD.user_id OR NEW.subject IS DISTINCT FROM OLD.subject THEN
        RAISE EXCEPTION 'memory_identity_fixed: a memory keeps its owner and subject'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END
$$
"""
GUARD_FUNCTION = f"""
CREATE FUNCTION memory_life_story_guard() RETURNS trigger LANGUAGE plpgsql
SET search_path = pg_catalog, pg_temp
AS $$
DECLARE
    writer boolean := coalesce(current_setting('app.life_story_writer', true), '')
        = '{LIFE_STORY_WRITER}';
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
    IF TG_OP = 'DELETE' OR NOT admin THEN
        RAISE EXCEPTION 'life_story_read_only: a life story is read-only here'
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    IF (to_jsonb(NEW) - {_ADMIN_COLUMNS_SQL}) IS DISTINCT FROM
       (to_jsonb(OLD) - {_ADMIN_COLUMNS_SQL}) THEN
        RAISE EXCEPTION 'life_story_read_only: the admin scope changes only %',
            array_to_string({_ADMIN_COLUMNS_SQL}, ', ')
            USING ERRCODE = 'insufficient_privilege';
    END IF;
    RETURN NEW;
END
$$
"""

# --- the structural rewrite (pure; the tests import these) ---------------------

# R1, R2 and the older story element: the id attribute right after the tag name.
_TAG_REF = re.compile(
    r'(<(?:life_story|librarian_memory) id="|<memory kind="story" id=")(g-[0-9]+)(")'
)
# List key -> whether the rewritten id is a string (else an integer).
_LIST_KEYS = {"life_stories": False, "lore": True}
# R5: a memory_id / message_id inside a tool call's JSON arguments string.
_CALL_ARG = re.compile(r'("(?:memory_id|message_id)"\s*:\s*)"(g-[0-9]+)"')
# Entry kinds whose documents carry structural refs.
_TEXT_KINDS = frozenset({"pi.tool-result", "pi.user"})
_CALL_KINDS = frozenset({"pi.assistant"})
REWRITE_KINDS = tuple(sorted(_TEXT_KINDS | _CALL_KINDS))

Change = tuple[list[str], Any]


def _rewrite_text(value: str, mapping: dict[str, int]) -> str | None:
    def replace(match: re.Match[str]) -> str:
        memory_id = mapping.get(match.group(2))
        if memory_id is None:
            return match.group(0)
        return f"{match.group(1)}{memory_id}{match.group(3)}"

    rewritten = _TAG_REF.sub(replace, value)
    return rewritten if rewritten != value else None


def _rewrite_arguments(arguments: str, mapping: dict[str, int]) -> str | None:
    """Rewrite the ids of a ``scope="self"`` call; the other bytes stay as they are."""
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return None
    if not isinstance(parsed, dict) or parsed.get("scope") != "self":
        return None

    def replace(match: re.Match[str]) -> str:
        memory_id = mapping.get(match.group(2))
        return match.group(0) if memory_id is None else f"{match.group(1)}{memory_id}"

    rewritten = _CALL_ARG.sub(replace, arguments)
    return rewritten if rewritten != arguments else None


def plan_rewrite(document: Any, mapping: dict[str, int], *, kind: str) -> list[Change]:
    """Return ``(path, new value)`` for every structural ``g-N`` ref in ``document``.

    ``mapping`` holds this owner's refs only. Unmapped refs and free text are
    left alone. The paths are ``jsonb_set`` paths (object keys, list indexes).
    """
    changes: list[Change] = []
    text_rules = kind in _TEXT_KINDS
    call_rules = kind in _CALL_KINDS

    def mapped(value: Any) -> int | None:
        return mapping.get(value) if isinstance(value, str) else None

    def walk(node: Any, path: list[str], key: str | None) -> None:
        if isinstance(node, dict):
            function = node.get("function")
            if call_rules and isinstance(function, dict):
                arguments = function.get("arguments")
                if isinstance(arguments, str):
                    rewritten = _rewrite_arguments(arguments, mapping)
                    if rewritten is not None:
                        changes.append(([*path, "function", "arguments"], rewritten))
            for name, child in node.items():
                walk(child, [*path, name], name)
            return
        if isinstance(node, list):
            for index, child in enumerate(node):
                child_path = [*path, str(index)]
                if text_rules and key == "companion_context_ids":
                    memory_id = mapped(child)
                    if memory_id is not None:
                        changes.append((child_path, str(memory_id)))
                        continue
                if text_rules and key in _LIST_KEYS and isinstance(child, dict):
                    memory_id = mapped(child.get("id"))
                    if memory_id is not None:
                        value: int | str = str(memory_id) if _LIST_KEYS[key] else memory_id
                        changes.append(([*child_path, "id"], value))
                walk(child, child_path, key)
            return
        if text_rules and isinstance(node, str):
            rewritten = _rewrite_text(node, mapping)
            if rewritten is not None:
                changes.append((path, rewritten))

    walk(document, [], None)
    return changes


def _parse(text: str | None) -> Any:
    # Parsed only to find paths; values are written back with jsonb_set, so
    # numbers never round-trip through Python floats.
    return None if text is None else json.loads(text, parse_float=Decimal)


def _mappings(bind: sa.Connection) -> dict[int, dict[str, int]]:
    mappings: dict[int, dict[str, int]] = {}
    for user_id, old_ref, memory_id in bind.execute(
        sa.text("SELECT user_id, old_ref, memory_id FROM life_story_ref_map")
    ):
        mappings.setdefault(int(user_id), {})[str(old_ref)] = int(memory_id)
    return mappings


def rewrite_refs(bind: sa.Connection) -> int:
    """Rewrite every mapped structural ref once; return the values changed."""
    mappings = _mappings(bind)
    if not mappings:
        return 0
    changed = 0
    rows = bind.execute(
        sa.text(
            "SELECT id, user_id, kind, model::text AS model, data::text AS data "
            "FROM agent_entry WHERE kind = ANY(:kinds) "
            "AND (model::text ~ 'g-[0-9]' OR data::text ~ 'g-[0-9]') ORDER BY id"
        ),
        {"kinds": list(REWRITE_KINDS)},
    ).all()
    for row in rows:
        mapping = mappings.get(int(row.user_id))
        if not mapping:
            continue
        for column in ("model", "data"):
            changes = plan_rewrite(_parse(getattr(row, column)), mapping, kind=row.kind)
            if not changes:
                continue
            bind.execute(
                sa.text(
                    "INSERT INTO life_story_ref_rewrite "
                    "(user_id, table_name, row_id, column_name, before_value) "
                    f"SELECT user_id, 'agent_entry', id, :column, {column} "
                    "FROM agent_entry WHERE id = :id "
                    "ON CONFLICT (table_name, row_id, column_name) DO NOTHING"
                ),
                {"column": column, "id": row.id},
            )
            for path, value in changes:
                bind.execute(
                    sa.text(
                        f"UPDATE agent_entry SET {column} = jsonb_set({column}, "
                        "CAST(:path AS text[]), CAST(:value AS jsonb), false) WHERE id = :id"
                    ),
                    {
                        "path": path,
                        "value": json.dumps(value, ensure_ascii=False),
                        "id": row.id,
                    },
                )
                changed += 1
    return changed


# --- schema helpers ------------------------------------------------------------


def _replace_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, condition)


def _owner_table(table: str) -> None:
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_owner ON {table} FOR ALL TO {APP_ROLE} "
        f"USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )


def _require(bind: sa.Connection, sql: str, message: str) -> None:
    count = bind.execute(sa.text(sql)).scalar_one()
    if count:
        raise RuntimeError(f"life story move self-check failed: {message} ({count})")


def upgrade() -> None:
    bind = op.get_bind()

    _replace_check("memory", "subject_valid", "subject IN ('user', 'agent', 'story', 'life_story')")
    _replace_check(
        "memory",
        "story_locale",
        "(subject IN ('story', 'life_story')) = (locale IS NOT NULL) "
        f"AND (locale IS NULL OR locale IN ({LOCALES}))",
    )
    _replace_check(
        "chunk",
        "source_kind_valid",
        "source_kind IN ('file', 'memory', 'summary', 'history', 'agent_memory', "
        "'story_memory', 'life_story')",
    )
    _replace_check(
        "companion_story_job",
        "trigger_valid",
        "trigger IN ('cadence', 'admin', 'regenerate', 'sync')",
    )
    op.create_index(
        "ix_memory_life_story_user",
        "memory",
        ["user_id", "memory_time"],
        postgresql_where=sa.text("subject = 'life_story' AND deleted_at IS NULL"),
    )

    # The owner-approved companion admin exception: read and edit life
    # stories, nothing else. Never extend these to another subject or to chunk.
    op.execute(
        f"CREATE POLICY memory_life_story_admin_read ON memory FOR SELECT TO {APP_ROLE} "
        f"USING ({LIFE_STORY_ADMIN_CHECK})"
    )
    op.execute(
        f"CREATE POLICY memory_life_story_admin_update ON memory FOR UPDATE TO {APP_ROLE} "
        f"USING ({LIFE_STORY_ADMIN_CHECK}) WITH CHECK ({LIFE_STORY_ADMIN_CHECK})"
    )

    op.create_table(
        "life_story_ref_map",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("story_id", sa.BigInteger(), nullable=False),
        sa.Column("old_ref", sa.String(length=64), nullable=False),
        sa.Column("memory_id", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_life_story_ref_map_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("user_id", "old_ref", name=op.f("pk_life_story_ref_map")),
    )
    op.create_table(
        "life_story_ref_rewrite",
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("table_name", sa.String(length=64), nullable=False),
        sa.Column("row_id", sa.BigInteger(), nullable=False),
        sa.Column("column_name", sa.String(length=64), nullable=False),
        sa.Column("before_value", postgresql.JSONB(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_life_story_ref_rewrite_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint(
            "table_name", "row_id", "column_name", name=op.f("pk_life_story_ref_rewrite")
        ),
    )
    for table in LEDGERS:
        _owner_table(table)

    # Move every story's text (drafts too) into an owner memory row.
    op.add_column(
        "companion_generated_story",
        sa.Column("memory_id", sa.BigInteger(), nullable=True),
    )
    stories = bind.execute(
        sa.text(
            "SELECT id, user_id, locale, fragment_key, title, text, created_at, updated_at "
            "FROM companion_generated_story ORDER BY id"
        )
    ).all()
    for story in stories:
        memory_id = bind.execute(
            sa.text(
                "INSERT INTO memory (user_id, subject, locale, title, content, status, "
                "supersedes_ids, memory_time, source, created_at, updated_at) "
                "VALUES (:user_id, 'life_story', :locale, :title, :content, 'active', "
                "'{}', :created_at, 'ai', :created_at, :updated_at) RETURNING id"
            ),
            {
                "user_id": story.user_id,
                "locale": story.locale,
                "title": story.title,
                "content": story.text,
                "created_at": story.created_at,
                "updated_at": story.updated_at,
            },
        ).scalar_one()
        bind.execute(
            sa.text(
                "INSERT INTO life_story_ref_map (user_id, story_id, old_ref, memory_id) "
                "VALUES (:user_id, :story_id, :old_ref, :memory_id)"
            ),
            {
                "user_id": story.user_id,
                "story_id": story.id,
                "old_ref": story.fragment_key,
                "memory_id": memory_id,
            },
        )
        bind.execute(
            sa.text("UPDATE companion_generated_story SET memory_id = :memory_id WHERE id = :id"),
            {"memory_id": memory_id, "id": story.id},
        )
    op.alter_column("companion_generated_story", "memory_id", nullable=False)
    op.create_unique_constraint(
        op.f("uq_companion_generated_story_memory_id"),
        "companion_generated_story",
        ["memory_id"],
    )
    op.create_foreign_key(
        op.f("fk_companion_generated_story_memory_user"),
        "companion_generated_story",
        "memory",
        ["memory_id", "user_id"],
        ["id", "user_id"],
    )
    op.drop_constraint(
        op.f("ck_companion_generated_story_text_length"),
        "companion_generated_story",
        type_="check",
    )
    op.drop_column("companion_generated_story", "text")

    changed = rewrite_refs(bind)
    logger.info("life stories moved=%s ref values rewritten=%s", len(stories), changed)

    # The worker cuts and embeds the moved texts in each owner's session.
    bind.execute(
        sa.text(
            "INSERT INTO companion_story_job (user_id, companion_ref, locale, trigger, "
            "trigger_key, status, attempts, not_before) "
            "SELECT user_id, companion_ref, min(locale), 'sync', "
            "'sync:' || companion_ref || ':' || :revision, 'queued', 0, now() "
            "FROM companion_generated_story GROUP BY user_id, companion_ref"
        ),
        {"revision": revision},
    )

    if rewrite_refs(bind):
        raise RuntimeError("life story move self-check failed: a second rewrite pass changed refs")
    _require(
        bind,
        "SELECT count(*) FROM memory WHERE subject = 'life_story' AND user_id IS NULL",
        "an ownerless life story",
    )
    _require(
        bind,
        "SELECT count(*) FROM memory m WHERE m.subject = 'life_story' AND NOT EXISTS "
        "(SELECT 1 FROM companion_generated_story s "
        "WHERE s.memory_id = m.id AND s.user_id = m.user_id)",
        "a life story memory without its story row",
    )
    _require(
        bind,
        "SELECT count(*) FROM (SELECT e.user_id, (regexp_matches("
        "coalesce(e.model::text, '') || coalesce(e.data::text, ''), "
        "'<(life_story|librarian_memory) id=\\\\\"(g-[0-9]+)\\\\\"', 'g'))[2] AS ref "
        "FROM agent_entry e WHERE e.kind IN ('pi.tool-result', 'pi.user')) found "
        "JOIN life_story_ref_map r ON r.user_id = found.user_id AND r.old_ref = found.ref",
        "a structural life story ref left behind",
    )

    # Last, so the move above is not refused by its own guard.
    op.execute(IDENTITY_FUNCTION)
    op.execute(
        "CREATE TRIGGER memory_identity_fixed BEFORE UPDATE ON memory "
        "FOR EACH ROW EXECUTE FUNCTION memory_identity_fixed()"
    )
    op.execute(GUARD_FUNCTION)
    op.execute(
        "CREATE TRIGGER memory_life_story_guard BEFORE INSERT OR UPDATE OR DELETE ON memory "
        "FOR EACH ROW EXECUTE FUNCTION memory_life_story_guard()"
    )


def downgrade() -> None:
    bind = op.get_bind()
    op.execute("DROP TRIGGER memory_life_story_guard ON memory")
    op.execute("DROP FUNCTION memory_life_story_guard()")
    op.execute("DROP TRIGGER memory_identity_fixed ON memory")
    op.execute("DROP FUNCTION memory_identity_fixed()")
    op.add_column("companion_generated_story", sa.Column("text", sa.Text(), nullable=True))
    op.execute(
        "UPDATE companion_generated_story s SET text = m.content "
        "FROM memory m WHERE m.id = s.memory_id AND m.user_id = s.user_id"
    )
    _require(
        bind,
        "SELECT count(*) FROM companion_generated_story WHERE text IS NULL",
        "a story whose text could not be restored",
    )
    op.alter_column("companion_generated_story", "text", nullable=False)
    op.create_check_constraint(
        op.f("ck_companion_generated_story_text_length"),
        "companion_generated_story",
        "char_length(text) BETWEEN 1 AND 4000",
    )
    for column in ("model", "data"):
        op.execute(
            f"UPDATE agent_entry e SET {column} = r.before_value FROM life_story_ref_rewrite r "
            f"WHERE r.table_name = 'agent_entry' AND r.column_name = '{column}' AND r.row_id = e.id"
        )
    op.drop_constraint(
        op.f("fk_companion_generated_story_memory_user"),
        "companion_generated_story",
        type_="foreignkey",
    )
    op.drop_constraint(
        op.f("uq_companion_generated_story_memory_id"),
        "companion_generated_story",
        type_="unique",
    )
    op.drop_column("companion_generated_story", "memory_id")
    op.execute("DELETE FROM chunk WHERE source_kind = 'life_story'")
    op.execute("DELETE FROM memory WHERE subject = 'life_story'")
    op.execute("DELETE FROM companion_story_job WHERE trigger = 'sync'")
    for table in reversed(LEDGERS):
        op.drop_table(table)
    op.execute("DROP POLICY memory_life_story_admin_update ON memory")
    op.execute("DROP POLICY memory_life_story_admin_read ON memory")
    op.drop_index("ix_memory_life_story_user", table_name="memory")
    _replace_check(
        "companion_story_job",
        "trigger_valid",
        "trigger IN ('cadence', 'admin', 'regenerate')",
    )
    _replace_check(
        "chunk",
        "source_kind_valid",
        "source_kind IN ('file', 'memory', 'summary', 'history', 'agent_memory', 'story_memory')",
    )
    _replace_check(
        "memory",
        "story_locale",
        f"(subject = 'story') = (locale IS NOT NULL) AND (locale IS NULL OR locale IN ({LOCALES}))",
    )
    _replace_check("memory", "subject_valid", "subject IN ('user', 'agent', 'story')")
