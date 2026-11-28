"""Shared world knowledge for every librarian: a lore kind, era, and years.

Revision ID: c4e8a2f6d1b9
Revises: d2a6f4c8b1e3
Create Date: 2026-11-28 18:00:00.000000

The shipped ``lore/shared/*.json`` files are the world knowledge every built-in
librarian carries. The seeder writes them as lore items of every preset with
``kind = 'world'`` (personal lore is ``kind = 'personal'``), and each fragment's
``era`` slug and ``years`` (Archive years counted from the first lamp in the
Reading Hall, free text such as ``-900-0`` or ``about -460``), which the seed
parser used to read and drop, are now stored.

``companion_lore_item`` is a global, read-all/root-write table; its policies and
grants are unchanged. ``companion_lore_fragment`` is private (owner-only RLS):
an account's copy-on-write copy of a preset story keeps the same three values
for each copied fragment, so a copied world fragment stays world knowledge and
resets with the rest of the copy. The new columns inherit the table grants and
policies; no policy, grant, or role changes.

Lock impact: each ``ADD COLUMN`` with a constant default is a catalog-only
change, but it takes an ACCESS EXCLUSIVE lock on its table until the migration
commits. The two ``CHECK`` constraints scan their table once under that lock
(every existing row is ``'personal'``). Both tables are small (hundreds of
seeded items; one row per copied fragment per customized story), and
migrations run at startup behind the advisory lock before requests are served.

The seed state's hash is cleared so the next start re-applies the bundle and
inserts the world knowledge. The downgrade drops the columns; the world items
the seeder inserted stay as ordinary lore items until the seeder of the older
version retires them.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c4e8a2f6d1b9"
down_revision: str | None = "d2a6f4c8b1e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("companion_lore_item", "companion_lore_fragment")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "kind",
                sa.String(length=16),
                nullable=False,
                server_default=sa.text("'personal'"),
            ),
        )
        op.add_column(table, sa.Column("era", sa.String(length=64), nullable=True))
        op.add_column(table, sa.Column("years", sa.String(length=32), nullable=True))
        op.create_check_constraint(
            op.f(f"ck_{table}_kind_valid"),
            table,
            "kind IN ('personal', 'world')",
        )
    # Force the seeder to re-apply the bundle (it now carries the world lore).
    op.execute("UPDATE companion_seed_state SET content_hash = ''")


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_constraint(op.f(f"ck_{table}_kind_valid"), table, type_="check")
        op.drop_column(table, "years")
        op.drop_column(table, "era")
        op.drop_column(table, "kind")
    op.execute("UPDATE companion_seed_state SET content_hash = ''")
