"""user avatar: object key, backend, and content hash on app_user

Revision ID: c5e9a3f7d1b4
Revises: c6e2a9f4b8d1
Create Date: 2026-12-02 00:00:00.000000

Each account may keep one avatar: a square WebP re-encoded on upload and
stored through the storage router (``users/{id}/avatars/{token}.webp`` on the
local data directory or the private bucket). ``app_user`` gets four nullable
columns (``avatar_storage_backend``, ``avatar_storage_key``,
``avatar_sha256``, ``avatar_updated_at``) that are set together or all NULL,
a backend CHECK, and a lowercase-hex SHA-256 CHECK. ``app_user`` deliberately
stays outside row-level security, so no policy or grant change is required.

The downgrade drops the constraints and the columns. It does not delete the
stored objects; remove ``users/*/avatars/`` by hand if the feature is rolled
back for good.
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "c5e9a3f7d1b4"
down_revision: str | Sequence[str] | None = "c6e2a9f4b8d1"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "avatar_complete",
        "(avatar_storage_key IS NULL AND avatar_storage_backend IS NULL "
        "AND avatar_sha256 IS NULL AND avatar_updated_at IS NULL) "
        "OR (avatar_storage_key IS NOT NULL AND avatar_storage_backend IS NOT NULL "
        "AND avatar_sha256 IS NOT NULL AND avatar_updated_at IS NOT NULL)",
    ),
    (
        "avatar_backend_valid",
        "avatar_storage_backend IS NULL OR avatar_storage_backend IN ('local', 'r2', 's3')",
    ),
    (
        "avatar_sha256_format",
        "avatar_sha256 IS NULL OR avatar_sha256 ~ '^[0-9a-f]{64}$'",
    ),
)


def upgrade() -> None:
    op.add_column("app_user", sa.Column("avatar_storage_backend", sa.String(16), nullable=True))
    op.add_column("app_user", sa.Column("avatar_storage_key", sa.Text(), nullable=True))
    op.add_column("app_user", sa.Column("avatar_sha256", sa.String(64), nullable=True))
    op.add_column(
        "app_user",
        sa.Column("avatar_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    for suffix, clause in _CHECKS:
        op.create_check_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", clause)


def downgrade() -> None:
    for suffix, _clause in reversed(_CHECKS):
        op.drop_constraint(op.f(f"ck_app_user_{suffix}"), "app_user", type_="check")
    op.drop_column("app_user", "avatar_updated_at")
    op.drop_column("app_user", "avatar_sha256")
    op.drop_column("app_user", "avatar_storage_key")
    op.drop_column("app_user", "avatar_storage_backend")
