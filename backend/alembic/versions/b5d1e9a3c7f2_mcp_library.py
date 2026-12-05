"""MCP Library: per-account remote MCP servers, their tools, and the LAN allowlist

Revision ID: b5d1e9a3c7f2
Revises: d5e1a7c3f9b2
Create Date: 2026-12-05 12:00:00.000000

Each account connects its own remote Streamable HTTP MCP servers.

* ``mcp_server`` (private) stores one server: a per-account ``slug`` the agent
  names it by, the URL, the encrypted header map (only header names and a key
  hint are ever returned), the negotiated protocol, and the last test result.
* ``mcp_server_tool`` (private) stores each tool the server listed, its
  definition hash, the hash the account approved, and the account's
  permission (allow, ask, off). It references its server through the
  owner-safe composite ``(server_id, user_id)`` foreign key.
* ``mcp_lan_host`` (global, read-all/root-write) is the root-managed list of
  local-network hosts a server may use over plain http and private addresses.
  It starts empty.

Both private tables get the four DML grants for ``apsor_app`` and a forced
owner-only RLS policy. Downgrade drops the three tables.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "b5d1e9a3c7f2"
down_revision: str | None = "d5e1a7c3f9b2"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "apsor_app"
OWNER_CHECK = "user_id = nullif(current_setting('app.user_id', true), '')::bigint"
ROOT_CHECK = "current_setting('app.user_role', true) = 'root'"


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
    ]


def _private(table: str) -> None:
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE {table}_id_seq TO {APP_ROLE}")
    op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
    op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY {table}_owner ON {table} FOR ALL TO {APP_ROLE} "
        f"USING ({OWNER_CHECK}) WITH CHECK ({OWNER_CHECK})"
    )


def upgrade() -> None:
    op.create_table(
        "mcp_server",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("slug", sa.String(length=32), nullable=False),
        sa.Column("display_name", sa.String(length=80), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column(
            "transport",
            sa.String(length=24),
            server_default=sa.text("'streamable_http'"),
            nullable=False,
        ),
        sa.Column("auth_kind", sa.String(length=16), nullable=False),
        sa.Column("headers_encrypted", sa.Text(), nullable=True),
        sa.Column(
            "header_names",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("key_hint", sa.String(length=16), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "ask_before_changes", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column("protocol_era", sa.String(length=8), nullable=False),
        sa.Column("protocol_version", sa.String(length=16), nullable=False),
        sa.Column(
            "server_info",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_status", sa.String(length=8), nullable=True),
        sa.Column("last_error_code", sa.String(length=48), nullable=True),
        sa.Column("tools_refreshed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ttl_seconds", sa.Integer(), nullable=True),
        *_timestamps(),
        sa.CheckConstraint("slug ~ '^[a-z0-9_-]{1,32}$'", name=op.f("ck_mcp_server_slug_format")),
        sa.CheckConstraint(
            "char_length(display_name) BETWEEN 1 AND 80",
            name=op.f("ck_mcp_server_display_name_length"),
        ),
        sa.CheckConstraint(
            "char_length(url) BETWEEN 1 AND 2048", name=op.f("ck_mcp_server_url_length")
        ),
        sa.CheckConstraint(
            "transport = 'streamable_http'", name=op.f("ck_mcp_server_transport_valid")
        ),
        sa.CheckConstraint(
            "auth_kind IN ('none', 'bearer', 'api_key_header', 'custom')",
            name=op.f("ck_mcp_server_auth_kind_valid"),
        ),
        sa.CheckConstraint(
            "protocol_era IN ('modern', 'legacy')",
            name=op.f("ck_mcp_server_protocol_era_valid"),
        ),
        sa.CheckConstraint(
            "last_test_status IS NULL OR last_test_status IN ('ok', 'error')",
            name=op.f("ck_mcp_server_last_test_status_valid"),
        ),
        sa.CheckConstraint(
            "instructions IS NULL OR char_length(instructions) <= 4000",
            name=op.f("ck_mcp_server_instructions_length"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_mcp_server_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mcp_server")),
        sa.UniqueConstraint("id", "user_id", name="uq_mcp_server_id_user"),
        sa.UniqueConstraint("user_id", "slug", name="uq_mcp_server_user_slug"),
    )
    op.create_index("ix_mcp_server_user_enabled", "mcp_server", ["user_id", "enabled"])
    _private("mcp_server")

    op.create_table(
        "mcp_server_tool",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("server_id", sa.BigInteger(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("input_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("output_schema", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "annotations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("definition_hash", sa.String(length=64), nullable=False),
        sa.Column("approved_hash", sa.String(length=64), nullable=True),
        sa.Column("permission", sa.String(length=8), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        *_timestamps(),
        sa.CheckConstraint(
            "name ~ '^[A-Za-z0-9_.-]{1,128}$'", name=op.f("ck_mcp_server_tool_name_format")
        ),
        sa.CheckConstraint(
            "char_length(description) <= 2000",
            name=op.f("ck_mcp_server_tool_description_length"),
        ),
        sa.CheckConstraint(
            "permission IN ('allow', 'ask', 'off')",
            name=op.f("ck_mcp_server_tool_permission_valid"),
        ),
        sa.CheckConstraint(
            "state IN ('active', 'pending')", name=op.f("ck_mcp_server_tool_state_valid")
        ),
        sa.CheckConstraint(
            "char_length(definition_hash) = 64",
            name=op.f("ck_mcp_server_tool_definition_hash_length"),
        ),
        sa.ForeignKeyConstraint(
            ["server_id", "user_id"],
            ["mcp_server.id", "mcp_server.user_id"],
            name="fk_mcp_server_tool_server_user",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["app_user.id"],
            name=op.f("fk_mcp_server_tool_user_id_app_user"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mcp_server_tool")),
        sa.UniqueConstraint("server_id", "name", name="uq_mcp_server_tool_server_name"),
    )
    op.create_index("ix_mcp_server_tool_user_server", "mcp_server_tool", ["user_id", "server_id"])
    _private("mcp_server_tool")

    op.create_table(
        "mcp_lan_host",
        sa.Column("id", sa.BigInteger(), sa.Identity(), nullable=False),
        sa.Column("pattern", sa.String(length=253), nullable=False),
        sa.Column("note", sa.String(length=200), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(pattern) BETWEEN 1 AND 253",
            name=op.f("ck_mcp_lan_host_pattern_length"),
        ),
        sa.CheckConstraint("char_length(note) <= 200", name=op.f("ck_mcp_lan_host_note_length")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mcp_lan_host")),
        sa.UniqueConstraint("pattern", name="uq_mcp_lan_host_pattern"),
    )
    op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON mcp_lan_host TO {APP_ROLE}")
    op.execute(f"GRANT USAGE, SELECT ON SEQUENCE mcp_lan_host_id_seq TO {APP_ROLE}")
    op.execute("ALTER TABLE mcp_lan_host ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE mcp_lan_host FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY mcp_lan_host_read ON mcp_lan_host FOR SELECT TO {APP_ROLE} USING (true)"
    )
    op.execute(
        f"CREATE POLICY mcp_lan_host_root_write ON mcp_lan_host FOR ALL TO {APP_ROLE} "
        f"USING ({ROOT_CHECK}) WITH CHECK ({ROOT_CHECK})"
    )


def downgrade() -> None:
    op.drop_table("mcp_lan_host")
    op.drop_index("ix_mcp_server_tool_user_server", table_name="mcp_server_tool")
    op.drop_table("mcp_server_tool")
    op.drop_index("ix_mcp_server_user_enabled", table_name="mcp_server")
    op.drop_table("mcp_server")
