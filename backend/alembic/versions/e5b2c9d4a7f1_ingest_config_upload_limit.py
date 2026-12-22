"""ingest config: the per-file upload limit

Revision ID: e5b2c9d4a7f1
Revises: d1a6e3b8c2f4
Create Date: 2026-12-22 00:00:00.000000

``ingest_config.max_upload_bytes`` is the per-file upload limit root edits in
Settings, between 1 MiB and 1 GiB. An existing row gets the 100 MiB default;
``APSOR_MAX_UPLOAD_BYTES`` seeds a row created later and is the fallback while
no row exists.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "e5b2c9d4a7f1"
down_revision: str | None = "d1a6e3b8c2f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_BYTES = 100 * 1024 * 1024
MIN_BYTES = 1024 * 1024
MAX_BYTES = 1024 * 1024 * 1024


def upgrade() -> None:
    op.add_column(
        "ingest_config",
        sa.Column(
            "max_upload_bytes",
            sa.BigInteger(),
            nullable=False,
            server_default=sa.text(str(DEFAULT_BYTES)),
        ),
    )
    op.create_check_constraint(
        op.f("ck_ingest_config_max_upload_bytes_range"),
        "ingest_config",
        f"max_upload_bytes BETWEEN {MIN_BYTES} AND {MAX_BYTES}",
    )


def downgrade() -> None:
    op.drop_constraint(
        op.f("ck_ingest_config_max_upload_bytes_range"), "ingest_config", type_="check"
    )
    op.drop_column("ingest_config", "max_upload_bytes")
