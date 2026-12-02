"""isomorphic memory: the person's, the agent's, and the story memories in one table

Revision ID: c6e2a9f4b8d1
Revises: b7d3f9a2c5e8
Create Date: 2026-12-02 12:00:00.000000

Migration decisions:
- ``memory.subject`` ('user' | 'agent' | 'story', default 'user') splits the
  one memory table into three pools:
  - ``user``: the person's archive memories (owner rows, unchanged);
  - ``agent``: the agent's own memories, private to the account (owner rows,
    shared by every librarian and the plain assistant of that account);
  - ``story``: the librarians' central story, GLOBAL rows with
    ``user_id IS NULL`` and a ``locale`` ('en' | 'zh-TW' | 'zh-CN'), one row
    per preset fragment per locale. Every account reads the rows of its
    ``app_user.story_locale``; only root writes them.
- Story chunks live in the same ``chunk`` / ``chunk_ngram`` tables with
  ``source_kind = 'story_memory'`` and ``user_id IS NULL``; the agent's own
  memories use ``source_kind = 'agent_memory'``. Archive search lists its
  kinds and filters ``user_id``, so neither ever reaches it.
- RLS: the owner policies are unchanged. New ``{memory,chunk,chunk_ngram}_story_read``
  (SELECT only, any authenticated account, story rows with a NULL owner) and
  ``*_story_root_write`` (root only) are the one shared-read exception; no
  owner row becomes visible to another account.
- ``chunk_ngram`` gains ``fk_chunk_ngram_chunk_id`` (chunk_id → chunk.id,
  cascade), because the composite owner FK does not apply to a NULL owner.
- ``app_user.story_locale`` selects the story rows an account sees; existing
  accounts take the locale of their most recently updated ``companion_story``
  row, else 'en'.
- The preset lore (``companion_lore_item`` / ``_text``) is imported once as
  story memories (a missing locale falls back to the English text so every
  locale has the full set), in reading order. Where an account's effective
  lore differed from the preset (a customized copy, or root's per-account
  replace/add) in any locale, that text becomes one of the account's own
  ``agent`` memories (identical texts once), so nothing it had is lost.
- Story titles (``"<librarian> — <first words>"``) are unique per locale:
  ``ux_memory_story_locale_title`` backs the fresh-install seed, which also
  takes its own advisory lock, against a duplicate import.
- The per-account lore tables, the told progress, ``companion_story.lore_customized``, and the preset lore tables
  are then dropped: the memory table is the only source of story text.
- Downgrade recreates the dropped tables empty with their exact DDL,
  policies, and grants (the previous seeder refills the preset lore on the
  next start), and deletes every agent and story memory and their chunks.
"""

import re
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import sqlalchemy as sa

from alembic import op
from app.shared.text.ngram import term_frequencies

revision: str = "c6e2a9f4b8d1"
down_revision: str | None = "b7d3f9a2c5e8"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
_OWNER = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"
_ROOT = "current_setting('app.user_role', true) = 'root'"
_SIGNED_IN = "nullif(current_setting('app.user_id', true), '') IS NOT NULL"
_ADMIN = (
    "(current_setting('app.user_role', true) = 'root' "
    "AND current_setting('app.admin_scope', true) = 'companion')"
)
_LOCALES = ("en", "zh-TW", "zh-CN")
_WEIGHT_RANK = {"everyday": 0, "past": 1, "heart": 2}
_YEAR = re.compile(r"-?\d+")
TITLE_LIMIT = 120
_STORY_FILTER = {
    "memory": "subject = 'story' AND user_id IS NULL",
    "chunk": "source_kind = 'story_memory' AND user_id IS NULL",
    "chunk_ngram": "user_id IS NULL",
}


# --- frozen copies of the runtime helpers (migrations must not drift) -------


def _title(name: str, text: str) -> str:
    compact = " ".join(text.split())
    prefix = f"{name} — " if name else ""
    room = max(1, TITLE_LIMIT - len(prefix))
    snippet = compact
    if len(compact) > room:
        snippet = compact[: max(1, room - 1)].rstrip() + "…"
    return (prefix + snippet)[:TITLE_LIMIT] or "Untitled memory"


def _year_start(years: str | None) -> int | None:
    if not years:
        return None
    match = _YEAR.search(years)
    if match is None:
        return None
    start = int(match.group(0))
    if years.strip().lower().startswith("before"):
        start -= 1
    return start


def _order_key(item: dict[str, Any]) -> tuple[int, int, int, str]:
    start = _year_start(item.get("years"))
    if start is not None:
        return (0, start, 0, item["key"])
    return (1, 0, _WEIGHT_RANK.get(item.get("weight") or "", 3), item["key"])


_MEMORY = sa.table(
    "memory",
    sa.column("id", sa.BigInteger),
    sa.column("user_id", sa.BigInteger),
    sa.column("title", sa.String),
    sa.column("content", sa.Text),
    sa.column("status", sa.String),
    sa.column("memory_time", sa.DateTime(timezone=True)),
    sa.column("source", sa.String),
    sa.column("subject", sa.String),
    sa.column("locale", sa.String),
    sa.column("created_at", sa.DateTime(timezone=True)),
    sa.column("updated_at", sa.DateTime(timezone=True)),
)


def _insert_memory(
    bind: sa.Connection,
    *,
    user_id: int | None,
    subject: str,
    locale: str | None,
    title: str,
    content: str,
    when: datetime,
    now: datetime,
) -> None:
    memory_id = bind.execute(
        sa.insert(_MEMORY)
        .values(
            user_id=user_id,
            title=title,
            content=content,
            status="active",
            memory_time=when,
            source="import",
            subject=subject,
            locale=locale,
            created_at=now,
            updated_at=now,
        )
        .returning(_MEMORY.c.id)
    ).scalar_one()
    frequencies = term_frequencies(content)
    chunk_id = bind.execute(
        sa.text(
            "INSERT INTO chunk (user_id, source_kind, source_id, chunk_index, content, "
            "char_count, token_count, is_current, embedding_failures, created_at, "
            "updated_at) VALUES (:user_id, :kind, :source_id, 1, :content, "
            ":chars, :tokens, true, 0, :now, :now) RETURNING id"
        ),
        {
            "user_id": user_id,
            "kind": "story_memory" if subject == "story" else "agent_memory",
            "source_id": memory_id,
            "content": content,
            "chars": len(content),
            "tokens": sum(frequencies.values()),
            "now": now,
        },
    ).scalar_one()
    if frequencies:
        bind.execute(
            sa.text(
                "INSERT INTO chunk_ngram (chunk_id, user_id, gram, term_frequency) "
                "VALUES (:chunk_id, :user_id, :gram, :tf)"
            ),
            [
                {"chunk_id": chunk_id, "user_id": user_id, "gram": gram, "tf": tf}
                for gram, tf in frequencies.items()
            ],
        )


def _import_lore(bind: sa.Connection) -> None:
    """Import the preset lore as story memories and keep each account's edits."""
    presets = (
        bind.execute(sa.text("SELECT id FROM companion_preset ORDER BY position, id"))
        .scalars()
        .all()
    )
    names = {
        (row.preset_id, row.locale): row.name
        for row in bind.execute(
            sa.text("SELECT preset_id, locale, name FROM companion_preset_text")
        )
    }
    items: dict[str, list[dict[str, Any]]] = {}
    for row in bind.execute(
        sa.text(
            "SELECT id, preset_id, fragment_key, weight, years "
            "FROM companion_lore_item WHERE retired_at IS NULL ORDER BY position, id"
        )
    ):
        items.setdefault(row.preset_id, []).append(
            {"id": row.id, "key": row.fragment_key, "weight": row.weight, "years": row.years}
        )
    texts = {
        (row.item_id, row.locale): row.text
        for row in bind.execute(
            sa.text("SELECT item_id, locale, text FROM companion_lore_item_text")
        )
    }
    now = datetime.now(UTC)

    def name_of(preset_id: str, locale: str) -> str:
        return names.get((preset_id, locale)) or names.get((preset_id, "en")) or preset_id

    def preset_text(item: dict[str, Any], locale: str) -> str | None:
        return texts.get((item["id"], locale)) or texts.get((item["id"], "en"))

    # 1. The central story, one row per fragment per locale.
    for locale in _LOCALES:
        planned = []
        for preset_id in presets:
            for item in items.get(preset_id, []):
                text = preset_text(item, locale)
                if text:
                    planned.append({**item, "name": name_of(preset_id, locale), "text": text})
        planned.sort(key=_order_key)
        titles: set[str] = set()
        for index, entry in enumerate(planned):
            title = _title(entry["name"], entry["text"])
            suffix = 2
            while title in titles:
                tail = f" ({suffix})"
                title = _title(entry["name"], entry["text"])[: TITLE_LIMIT - len(tail)] + tail
                suffix += 1
            titles.add(title)
            _insert_memory(
                bind,
                user_id=None,
                subject="story",
                locale=locale,
                title=title,
                content=entry["text"],
                when=now + timedelta(milliseconds=index),
                now=now,
            )

    # 2. Each account's own lore edits become its own agent memories.
    users = bind.execute(sa.text("SELECT id FROM app_user ORDER BY id")).all()
    stories = bind.execute(
        sa.text(
            "SELECT id, user_id, preset_id, companion_id, locale, lore_customized "
            "FROM companion_story"
        )
    ).all()
    fragments: dict[int, list[Any]] = {}
    for row in bind.execute(
        sa.text(
            "SELECT story_id, fragment_key, text, weight, years "
            "FROM companion_lore_fragment ORDER BY position, id"
        )
    ):
        fragments.setdefault(row.story_id, []).append(row)
    overrides: dict[tuple[int, str, str], list[Any]] = {}
    for row in bind.execute(
        sa.text(
            "SELECT user_id, companion_ref, locale, fragment_key, action, text, weight "
            "FROM companion_admin_lore_override"
        )
    ):
        overrides.setdefault((row.user_id, row.companion_ref, row.locale), []).append(row)
    custom_names = {
        (row.user_id, row.id): row.name
        for row in bind.execute(sa.text("SELECT id, user_id, name FROM companion"))
    }
    preset_of_ref = {f"preset:{preset_id}": preset_id for preset_id in presets}
    for user in users:
        # Every locale the account customized counts, not only its story
        # language; identical texts are kept once.
        own: list[dict[str, Any]] = []
        seen_texts: set[str] = set()

        for story in stories:
            if story.user_id != user.id or not story.lore_customized:
                continue
            if story.preset_id is not None:
                name = name_of(story.preset_id, story.locale)
                central = {
                    item["key"]: preset_text(item, story.locale)
                    for item in items.get(story.preset_id, [])
                }
            else:
                name = custom_names.get((user.id, story.companion_id), "")
                central = {}
            for row in fragments.get(story.id, []):
                if central.get(row.fragment_key) == row.text:
                    continue
                _keep(
                    own,
                    seen_texts,
                    {
                        "key": row.fragment_key,
                        "weight": row.weight,
                        "years": row.years,
                        "name": name,
                        "text": row.text,
                    },
                )
        # Root's per-account layer was in effect only where the account had no
        # customized copy of that preset and locale (the copy replaced it).
        customized = {
            (story.preset_id, story.locale)
            for story in stories
            if story.user_id == user.id and story.lore_customized and story.preset_id
        }
        for (owner_id, ref, override_locale), changes in overrides.items():
            preset_id = preset_of_ref.get(ref)
            if owner_id != user.id or preset_id is None:
                continue
            if (preset_id, override_locale) in customized:
                continue
            name = name_of(preset_id, override_locale)
            central = {
                item["key"]: preset_text(item, override_locale) for item in items.get(preset_id, [])
            }
            for change in changes:
                if change.action == "hide" or not change.text:
                    continue
                if central.get(change.fragment_key) == change.text:
                    continue
                _keep(
                    own,
                    seen_texts,
                    {
                        "key": change.fragment_key,
                        "weight": change.weight,
                        "years": None,
                        "name": name,
                        "text": change.text,
                    },
                )
        own.sort(key=_order_key)
        for index, entry in enumerate(own):
            _insert_memory(
                bind,
                user_id=user.id,
                subject="agent",
                locale=None,
                title=_title(entry["name"], entry["text"]),
                content=entry["text"][:8000],
                when=now + timedelta(milliseconds=index),
                now=now,
            )


def _keep(own: list[dict[str, Any]], seen: set[str], entry: dict[str, Any]) -> None:
    """Keep one account text once (identical texts from several locales merge)."""
    text = entry["text"]
    if text and text not in seen:
        seen.add(text)
        own.append(entry)


def _story_policies(table: str) -> None:
    story = _STORY_FILTER[table]
    op.execute(
        f"CREATE POLICY {table}_story_read ON {table} FOR SELECT TO {APP_ROLE} "
        f"USING ({story} AND {_SIGNED_IN})"
    )
    op.execute(
        f"CREATE POLICY {table}_story_root_write ON {table} FOR ALL TO {APP_ROLE} "
        f"USING ({story} AND {_ROOT}) WITH CHECK ({story} AND {_ROOT})"
    )


def upgrade() -> None:
    bind = op.get_bind()
    # 1. memory: subject, story locale, and global story rows.
    op.add_column(
        "memory",
        sa.Column("subject", sa.String(length=16), server_default="user", nullable=False),
    )
    op.add_column("memory", sa.Column("locale", sa.String(length=8), nullable=True))
    op.alter_column("memory", "user_id", existing_type=sa.BigInteger(), nullable=True)
    op.create_check_constraint(
        op.f("ck_memory_subject_valid"), "memory", "subject IN ('user', 'agent', 'story')"
    )
    op.create_check_constraint(
        op.f("ck_memory_story_locale"),
        "memory",
        "(subject = 'story') = (locale IS NOT NULL) "
        "AND (locale IS NULL OR locale IN ('en', 'zh-TW', 'zh-CN'))",
    )
    op.create_check_constraint(
        op.f("ck_memory_story_global"), "memory", "(subject = 'story') = (user_id IS NULL)"
    )
    op.create_index(
        "ix_memory_user_subject_time_active",
        "memory",
        ["user_id", "subject", "memory_time"],
        postgresql_where=sa.text("deleted_at IS NULL"),
    )
    # One live story memory per title and locale: the natural key of the
    # story, and the backstop against a doubled fresh-install seed.
    op.create_index(
        "ux_memory_story_locale_title",
        "memory",
        ["locale", "title"],
        unique=True,
        postgresql_where=sa.text("subject = 'story' AND deleted_at IS NULL"),
    )
    op.create_index(
        "ix_memory_story_locale_time",
        "memory",
        ["locale", "memory_time"],
        postgresql_where=sa.text("subject = 'story' AND deleted_at IS NULL"),
    )

    # 2. chunk / chunk_ngram: agent and story kinds, global story chunks.
    op.drop_constraint(op.f("ck_chunk_source_kind_valid"), "chunk", type_="check")
    op.create_check_constraint(
        op.f("ck_chunk_source_kind_valid"),
        "chunk",
        "source_kind IN ('file', 'memory', 'summary', 'history', 'agent_memory', 'story_memory')",
    )
    op.alter_column("chunk", "user_id", existing_type=sa.BigInteger(), nullable=True)
    op.create_check_constraint(
        op.f("ck_chunk_story_global"),
        "chunk",
        "(source_kind = 'story_memory') = (user_id IS NULL)",
    )
    op.alter_column("chunk_ngram", "user_id", existing_type=sa.BigInteger(), nullable=True)
    op.create_foreign_key(
        "fk_chunk_ngram_chunk_id",
        "chunk_ngram",
        "chunk",
        ["chunk_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_chunk_story_current",
        "chunk",
        ["id"],
        postgresql_where=sa.text("source_kind = 'story_memory' AND is_current"),
    )
    for table in ("memory", "chunk", "chunk_ngram"):
        _story_policies(table)

    # 3. The account's story language.
    op.add_column(
        "app_user",
        sa.Column("story_locale", sa.String(length=8), server_default="en", nullable=False),
    )
    op.create_check_constraint(
        op.f("ck_app_user_story_locale_valid"),
        "app_user",
        "story_locale IN ('en', 'zh-TW', 'zh-CN')",
    )
    op.execute(
        """
        UPDATE app_user u SET story_locale = latest.locale
        FROM (
            SELECT DISTINCT ON (user_id) user_id, locale
            FROM companion_story
            ORDER BY user_id, updated_at DESC, id DESC
        ) latest
        WHERE latest.user_id = u.id AND latest.locale IN ('en', 'zh-TW', 'zh-CN')
        """
    )

    # 4. The preset lore becomes story memories; account edits become agent memories.
    _import_lore(bind)

    # 5. Retire the old lore tables.
    op.drop_table("companion_lore_told")
    op.drop_table("companion_admin_lore_override")
    op.drop_table("companion_lore_fragment")
    op.drop_column("companion_story", "lore_customized")
    op.drop_table("companion_lore_item_text")
    op.drop_table("companion_lore_item")


_RECREATE = """
CREATE TABLE companion_lore_item (
    id bigint GENERATED BY DEFAULT AS IDENTITY NOT NULL,
    preset_id character varying(48) NOT NULL,
    fragment_key character varying(64) NOT NULL,
    weight character varying(16) NOT NULL,
    themes jsonb DEFAULT '[]'::jsonb NOT NULL,
    refs jsonb DEFAULT '[]'::jsonb NOT NULL,
    "position" integer DEFAULT 0 NOT NULL,
    retired_at timestamp with time zone,
    seed_hash character varying(64),
    upstream_seed_hash character varying(64),
    admin_modified boolean DEFAULT false NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by_user_id bigint,
    era character varying(64),
    years character varying(32),
    CONSTRAINT ck_companion_lore_item_fragment_key_format CHECK (((fragment_key)::text ~ '^[a-z0-9][a-z0-9-]{0,63}$'::text)),
    CONSTRAINT ck_companion_lore_item_position_non_negative CHECK (("position" >= 0)),
    CONSTRAINT ck_companion_lore_item_weight_valid CHECK (((weight)::text = ANY ((ARRAY['everyday'::character varying, 'past'::character varying, 'heart'::character varying])::text[]))),
    CONSTRAINT pk_companion_lore_item PRIMARY KEY (id),
    CONSTRAINT uq_companion_lore_item_preset_id_fragment_key UNIQUE (preset_id, fragment_key),
    CONSTRAINT fk_companion_lore_item_preset_id_companion_preset FOREIGN KEY (preset_id) REFERENCES companion_preset(id) ON DELETE CASCADE,
    CONSTRAINT fk_companion_lore_item_updated_by_user_id_app_user FOREIGN KEY (updated_by_user_id) REFERENCES app_user(id) ON DELETE SET NULL
);
CREATE INDEX ix_companion_lore_item_preset_position ON companion_lore_item USING btree (preset_id, "position");
CREATE TABLE companion_lore_item_text (
    item_id bigint NOT NULL,
    locale character varying(8) NOT NULL,
    text text NOT NULL,
    seed_hash character varying(64),
    upstream_seed_hash character varying(64),
    admin_modified boolean DEFAULT false NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_by_user_id bigint,
    CONSTRAINT ck_companion_lore_item_text_locale_valid CHECK (((locale)::text = ANY ((ARRAY['en'::character varying, 'zh-TW'::character varying, 'zh-CN'::character varying])::text[]))),
    CONSTRAINT ck_companion_lore_item_text_text_length CHECK (((char_length(text) >= 1) AND (char_length(text) <= 2000))),
    CONSTRAINT pk_companion_lore_item_text PRIMARY KEY (item_id, locale),
    CONSTRAINT fk_companion_lore_item_text_item_id_companion_lore_item FOREIGN KEY (item_id) REFERENCES companion_lore_item(id) ON DELETE CASCADE,
    CONSTRAINT fk_companion_lore_item_text_updated_by_user_id_app_user FOREIGN KEY (updated_by_user_id) REFERENCES app_user(id) ON DELETE SET NULL
);
CREATE TABLE companion_admin_lore_override (
    user_id bigint NOT NULL,
    companion_ref character varying(64) NOT NULL,
    locale character varying(8) NOT NULL,
    fragment_key character varying(64) NOT NULL,
    action character varying(16) NOT NULL,
    text text,
    weight character varying(16),
    themes jsonb DEFAULT '[]'::jsonb NOT NULL,
    refs jsonb DEFAULT '[]'::jsonb NOT NULL,
    "position" integer,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_companion_admin_lore_override_action_valid CHECK (((action)::text = ANY ((ARRAY['replace'::character varying, 'add'::character varying, 'hide'::character varying])::text[]))),
    CONSTRAINT ck_companion_admin_lore_override_fragment_key_format CHECK (((fragment_key)::text ~ '^[a-z0-9][a-z0-9-]{0,63}$'::text)),
    CONSTRAINT ck_companion_admin_lore_override_locale_valid CHECK (((locale)::text = ANY ((ARRAY['en'::character varying, 'zh-TW'::character varying, 'zh-CN'::character varying])::text[]))),
    CONSTRAINT ck_companion_admin_lore_override_position_non_negative CHECK ((("position" IS NULL) OR ("position" >= 0))),
    CONSTRAINT ck_companion_admin_lore_override_text_present CHECK ((((action)::text = 'hide'::text) OR ((text IS NOT NULL) AND ((char_length(text) >= 1) AND (char_length(text) <= 2000))))),
    CONSTRAINT ck_companion_admin_lore_override_weight_valid CHECK (((weight IS NULL) OR ((weight)::text = ANY ((ARRAY['everyday'::character varying, 'past'::character varying, 'heart'::character varying])::text[])))),
    CONSTRAINT pk_companion_admin_lore_override PRIMARY KEY (user_id, companion_ref, locale, fragment_key),
    CONSTRAINT fk_companion_admin_lore_override_user_id_app_user FOREIGN KEY (user_id) REFERENCES app_user(id) ON DELETE RESTRICT
);
CREATE TABLE companion_lore_fragment (
    id bigint GENERATED BY DEFAULT AS IDENTITY NOT NULL,
    user_id bigint NOT NULL,
    story_id bigint NOT NULL,
    fragment_key character varying(64) NOT NULL,
    text text NOT NULL,
    themes jsonb DEFAULT '[]'::jsonb NOT NULL,
    weight character varying(16) NOT NULL,
    "position" integer NOT NULL,
    edited boolean DEFAULT false NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    refs jsonb DEFAULT '[]'::jsonb NOT NULL,
    era character varying(64),
    years character varying(32),
    CONSTRAINT ck_companion_lore_fragment_fragment_key_format CHECK (((fragment_key)::text ~ '^[a-z0-9][a-z0-9-]{0,63}$'::text)),
    CONSTRAINT ck_companion_lore_fragment_position_non_negative CHECK (("position" >= 0)),
    CONSTRAINT ck_companion_lore_fragment_text_length CHECK (((char_length(text) >= 1) AND (char_length(text) <= 2000))),
    CONSTRAINT ck_companion_lore_fragment_weight_valid CHECK (((weight)::text = ANY ((ARRAY['everyday'::character varying, 'past'::character varying, 'heart'::character varying])::text[]))),
    CONSTRAINT pk_companion_lore_fragment PRIMARY KEY (id),
    CONSTRAINT uq_companion_lore_fragment_key UNIQUE (story_id, fragment_key),
    CONSTRAINT fk_companion_lore_fragment_story_user FOREIGN KEY (story_id, user_id) REFERENCES companion_story(id, user_id) ON DELETE CASCADE,
    CONSTRAINT fk_companion_lore_fragment_user_id_app_user FOREIGN KEY (user_id) REFERENCES app_user(id) ON DELETE RESTRICT
);
CREATE INDEX ix_companion_lore_fragment_story ON companion_lore_fragment USING btree (user_id, story_id, "position");
CREATE TABLE companion_lore_told (
    user_id bigint NOT NULL,
    companion_ref character varying(64) NOT NULL,
    fragment_key character varying(64) NOT NULL,
    told_count integer NOT NULL,
    source character varying(16) NOT NULL,
    offered_at timestamp with time zone DEFAULT now() NOT NULL,
    last_told_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_companion_lore_told_companion_ref_length CHECK (((char_length((companion_ref)::text) >= 1) AND (char_length((companion_ref)::text) <= 64))),
    CONSTRAINT ck_companion_lore_told_fragment_key_format CHECK (((fragment_key)::text ~ '^[a-z0-9][a-z0-9-]{0,63}$'::text)),
    CONSTRAINT ck_companion_lore_told_source_valid CHECK (((source)::text = ANY ((ARRAY['topical'::character varying, 'story_moment'::character varying, 'self_query'::character varying, 'admin'::character varying, 'recall'::character varying])::text[]))),
    CONSTRAINT ck_companion_lore_told_told_count_positive CHECK ((told_count >= 1)),
    CONSTRAINT pk_companion_lore_told PRIMARY KEY (user_id, companion_ref, fragment_key),
    CONSTRAINT fk_companion_lore_told_user_id_app_user FOREIGN KEY (user_id) REFERENCES app_user(id) ON DELETE RESTRICT
);
"""


def _rls_on(table: str) -> None:
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")


def downgrade() -> None:
    op.add_column(
        "companion_story",
        sa.Column("lore_customized", sa.Boolean(), server_default=sa.false(), nullable=False),
    )
    op.execute(_RECREATE)
    for table in ("companion_lore_item", "companion_lore_item_text"):
        _rls_on(table)
        op.execute(f"CREATE POLICY {table}_read ON {table} FOR SELECT TO {APP_ROLE} USING (true)")
        op.execute(
            f"CREATE POLICY {table}_root_write ON {table} TO {APP_ROLE} "
            f"USING ({_ROOT}) WITH CHECK ({_ROOT})"
        )
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE companion_lore_item_id_seq TO {APP_ROLE}")
    for table in (
        "companion_admin_lore_override",
        "companion_lore_fragment",
        "companion_lore_told",
    ):
        _rls_on(table)
        op.execute(
            f"CREATE POLICY {table}_companion_admin ON {table} TO {APP_ROLE} "
            f"USING {_ADMIN} WITH CHECK {_ADMIN}"
        )
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE companion_lore_fragment_id_seq TO {APP_ROLE}")
    op.execute(
        "CREATE POLICY companion_admin_lore_override_owner_read ON "
        f"companion_admin_lore_override FOR SELECT TO {APP_ROLE} USING ({_OWNER})"
    )
    for table in ("companion_lore_fragment", "companion_lore_told"):
        op.execute(
            f"CREATE POLICY {table}_owner ON {table} TO {APP_ROLE} "
            f"USING ({_OWNER}) WITH CHECK ({_OWNER})"
        )

    op.drop_constraint(op.f("ck_app_user_story_locale_valid"), "app_user", type_="check")
    op.drop_column("app_user", "story_locale")

    for table in ("memory", "chunk", "chunk_ngram"):
        op.execute(f"DROP POLICY {table}_story_read ON {table}")
        op.execute(f"DROP POLICY {table}_story_root_write ON {table}")
    op.execute("DELETE FROM chunk WHERE source_kind IN ('agent_memory', 'story_memory')")
    op.drop_index("ix_chunk_story_current", table_name="chunk")
    op.drop_constraint("fk_chunk_ngram_chunk_id", "chunk_ngram", type_="foreignkey")
    op.alter_column("chunk_ngram", "user_id", existing_type=sa.BigInteger(), nullable=False)
    op.drop_constraint(op.f("ck_chunk_story_global"), "chunk", type_="check")
    op.alter_column("chunk", "user_id", existing_type=sa.BigInteger(), nullable=False)
    op.drop_constraint(op.f("ck_chunk_source_kind_valid"), "chunk", type_="check")
    op.create_check_constraint(
        op.f("ck_chunk_source_kind_valid"),
        "chunk",
        "source_kind IN ('file', 'memory', 'summary', 'history')",
    )
    op.execute("UPDATE memory SET superseded_by_id = NULL WHERE subject <> 'user'")
    op.execute("DELETE FROM memory WHERE subject <> 'user'")
    op.drop_index("ux_memory_story_locale_title", table_name="memory")
    op.drop_index("ix_memory_story_locale_time", table_name="memory")
    op.drop_index("ix_memory_user_subject_time_active", table_name="memory")
    op.drop_constraint(op.f("ck_memory_story_global"), "memory", type_="check")
    op.drop_constraint(op.f("ck_memory_story_locale"), "memory", type_="check")
    op.drop_constraint(op.f("ck_memory_subject_valid"), "memory", type_="check")
    op.alter_column("memory", "user_id", existing_type=sa.BigInteger(), nullable=False)
    op.drop_column("memory", "locale")
    op.drop_column("memory", "subject")
