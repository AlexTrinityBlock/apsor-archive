"""Companion lore without categories: world knowledge becomes each librarian's own.

Revision ID: a9d3f1c7e5b2
Revises: c4e8a2f6d1b9
Create Date: 2026-11-29 12:00:00.000000

The shared world knowledge (``kind = 'world'``, keys ``world-001`` to
``world-088``, seeded into every preset) is now an ordinary part of each
librarian's own lore, shipped in her own file with keys in her own numbering
(``world-031`` becomes ``vellum-131`` for Vellum, ``atlas-131`` for Atlas, and
so on: ``<preset>-<100 + n>``). Memories have no category any more, so the
``kind`` column and its ``CHECK`` constraint are dropped from
``companion_lore_item`` (global, read-all/root-write) and
``companion_lore_fragment`` (private, owner-only RLS). ``era`` and ``years``
stay.

Data, in order, so no told history, root override, or account edit is lost:

1. A customized preset copy (``companion_story.lore_customized``) taken before
   world knowledge shipped holds no world rows; the old read path layered the
   preset's world items after it. Those items are materialized into the copy
   (locale text with English fallback, root's per-account ``replace`` text and
   weight applied, ``hide`` respected) so the account keeps exactly what it
   saw, now as ordinary rows it can edit and that reset drops.
2. Every ``world-NNN`` key is renamed to the preset's own key in
   ``companion_lore_item``, ``companion_lore_fragment`` (through its story's
   preset), ``companion_lore_told`` and ``companion_admin_lore_override``
   (through ``companion_ref = 'preset:<id>'``). Ids, text, weights, and
   timestamps are unchanged; ``companion_lore_item_text`` follows its item id.
3. The two ``kind`` columns and constraints are dropped.

Stored conversations are never rewritten: ``world-NNN`` ids already rendered
into old tool results or ``data.companion_context_ids`` stay as they are (the
ids only dedupe offers within one run).

The migration runs as the owning login, like the earlier companion purges, so
it reads and writes every account's companion rows; no policy, grant, or role
changes. Lock cost: each UPDATE/INSERT takes row locks on small tables (528
seeded items, one told row per offered fragment per account, one fragment row
per copied fragment per customized story); each ``DROP CONSTRAINT`` /
``DROP COLUMN`` is a catalog-only change that holds an ACCESS EXCLUSIVE lock on
its table until commit, with no table rewrite. Migrations run at startup
behind the advisory lock before requests are served.

The seed state's hash is cleared so the next start re-applies the bundle (new
personas, rules, and outfit fragments). The downgrade re-adds the columns,
renames ``<preset>-101`` .. ``<preset>-188`` back to ``world-001`` ..
``world-088`` with ``kind = 'world'``; materialized copies stay (the old code
treats them as the copy's world rows).
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "a9d3f1c7e5b2"
down_revision: str | None = "c4e8a2f6d1b9"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("companion_lore_item", "companion_lore_fragment")
_WORLD_KEY = r"'^world-[0-9]{3}$'"


def _own(preset: str, key: str) -> str:
    """SQL for ``world-NNN`` -> ``<preset>-<100 + NNN>``."""
    return f"{preset} || '-' || lpad((100 + substr({key}, 7)::int)::text, 3, '0')"


def _world(preset: str, key: str) -> str:
    """SQL for ``<preset>-1NN`` -> ``world-0NN``."""
    number = f"(substr({key}, char_length({preset}) + 2)::int - 100)"
    return f"'world-' || lpad({number}::text, 3, '0')"


def _is_own_world(preset: str, key: str) -> str:
    """SQL test that ``key`` is ``<preset>-101`` .. ``<preset>-188`` (no casts)."""
    return f"{key} ~ ('^' || {preset} || '-(10[1-9]|1[1-7][0-9]|18[0-8])$')"


_MATERIALIZE_WORLD = f"""
INSERT INTO companion_lore_fragment
    (user_id, story_id, fragment_key, text, themes, weight, refs, position,
     kind, era, years, edited, created_at, updated_at)
SELECT s.user_id, s.id, i.fragment_key,
       COALESCE(o.text, tl.text, te.text), i.themes, COALESCE(o.weight, i.weight), i.refs,
       (SELECT COALESCE(MAX(f.position), -1) FROM companion_lore_fragment f
         WHERE f.story_id = s.id AND f.user_id = s.user_id)
       + ROW_NUMBER() OVER (PARTITION BY s.id ORDER BY i.position, i.fragment_key),
       'world', i.era, i.years, false, now(), now()
FROM companion_story s
JOIN companion_lore_item i
  ON i.preset_id = s.preset_id AND i.kind = 'world' AND i.retired_at IS NULL
LEFT JOIN companion_lore_item_text tl ON tl.item_id = i.id AND tl.locale = s.locale
LEFT JOIN companion_lore_item_text te ON te.item_id = i.id AND te.locale = 'en'
LEFT JOIN companion_admin_lore_override o
  ON o.user_id = s.user_id AND o.companion_ref = 'preset:' || s.preset_id
 AND o.locale = s.locale AND o.fragment_key = i.fragment_key AND o.action = 'replace'
WHERE s.preset_id IS NOT NULL AND s.lore_customized
  AND i.fragment_key ~ {_WORLD_KEY}
  AND COALESCE(o.text, tl.text, te.text) IS NOT NULL
  AND NOT EXISTS (SELECT 1 FROM companion_lore_fragment f
                   WHERE f.story_id = s.id AND f.user_id = s.user_id AND f.kind = 'world')
  AND NOT EXISTS (SELECT 1 FROM companion_lore_fragment f
                   WHERE f.story_id = s.id AND f.user_id = s.user_id
                     AND f.fragment_key = i.fragment_key)
  AND NOT EXISTS (SELECT 1 FROM companion_admin_lore_override h
                   WHERE h.user_id = s.user_id AND h.companion_ref = 'preset:' || s.preset_id
                     AND h.locale = s.locale AND h.fragment_key = i.fragment_key
                     AND h.action = 'hide')
"""

_UPGRADE_RENAMES: tuple[str, ...] = (
    "UPDATE companion_lore_item SET fragment_key = "
    + _own("preset_id", "fragment_key")
    + f" WHERE fragment_key ~ {_WORLD_KEY}",
    "UPDATE companion_lore_fragment f SET fragment_key = "
    + _own("s.preset_id", "f.fragment_key")
    + " FROM companion_story s WHERE s.id = f.story_id AND s.user_id = f.user_id "
    + f"AND s.preset_id IS NOT NULL AND f.fragment_key ~ {_WORLD_KEY}",
    "UPDATE companion_lore_told SET fragment_key = "
    + _own("substr(companion_ref, 8)", "fragment_key")
    + f" WHERE companion_ref LIKE 'preset:%' AND fragment_key ~ {_WORLD_KEY}",
    "UPDATE companion_admin_lore_override SET fragment_key = "
    + _own("substr(companion_ref, 8)", "fragment_key")
    + f" WHERE companion_ref LIKE 'preset:%' AND fragment_key ~ {_WORLD_KEY}",
)

_DOWNGRADE_RENAMES: tuple[str, ...] = (
    "UPDATE companion_lore_item SET kind = 'world', fragment_key = "
    + _world("preset_id", "fragment_key")
    + " WHERE "
    + _is_own_world("preset_id", "fragment_key"),
    "UPDATE companion_lore_fragment f SET kind = 'world', fragment_key = "
    + _world("s.preset_id", "f.fragment_key")
    + " FROM companion_story s WHERE s.id = f.story_id AND s.user_id = f.user_id "
    + "AND s.preset_id IS NOT NULL AND "
    + _is_own_world("s.preset_id", "f.fragment_key"),
    "UPDATE companion_lore_told SET fragment_key = "
    + _world("substr(companion_ref, 8)", "fragment_key")
    + " WHERE companion_ref LIKE 'preset:%' AND "
    + _is_own_world("substr(companion_ref, 8)", "fragment_key"),
    "UPDATE companion_admin_lore_override SET fragment_key = "
    + _world("substr(companion_ref, 8)", "fragment_key")
    + " WHERE companion_ref LIKE 'preset:%' AND "
    + _is_own_world("substr(companion_ref, 8)", "fragment_key"),
)


def upgrade() -> None:
    op.execute(_MATERIALIZE_WORLD)
    for statement in _UPGRADE_RENAMES:
        op.execute(statement)
    for table in _TABLES:
        op.drop_constraint(op.f(f"ck_{table}_kind_valid"), table, type_="check")
        op.drop_column(table, "kind")
    op.execute("UPDATE companion_seed_state SET content_hash = ''")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.add_column(
            table,
            sa.Column(
                "kind",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'personal'"),
            ),
        )
        op.create_check_constraint(
            op.f(f"ck_{table}_kind_valid"),
            table,
            "kind IN ('personal', 'world')",
        )
    for statement in _DOWNGRADE_RENAMES:
        op.execute(statement)
    op.execute("UPDATE companion_seed_state SET content_hash = ''")
