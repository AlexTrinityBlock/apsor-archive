"""ORM models for the MCP Library.

``mcp_server`` and ``mcp_server_tool`` are private: every row carries
``user_id``, the tool rows reference their server through an owner-safe
composite foreign key, and forced row-level security keeps each account's
servers, credentials, and tool approvals to itself. ``mcp_lan_host`` is global
configuration: every account reads it and only root writes it.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.infrastructure.database.base import Base
from app.infrastructure.database.unit_half_vector import UnitHalfVector
from app.shared.time import utcnow


class McpServerModel(Base):
    """One remote Streamable HTTP MCP server an account connected.

    ``headers_encrypted`` is the whole header map encrypted with the
    deployment's secret cipher; only ``header_names`` and ``key_hint`` are ever
    returned. ``instructions`` is what the server says about itself: it is
    shown in the UI and never reaches the model.
    """

    __tablename__ = "mcp_server"
    __table_args__ = (
        UniqueConstraint("id", "user_id", name="uq_mcp_server_id_user"),
        UniqueConstraint("user_id", "slug", name="uq_mcp_server_user_slug"),
        CheckConstraint("slug ~ '^[a-z0-9_-]{1,32}$'", name="slug_format"),
        CheckConstraint("char_length(display_name) BETWEEN 1 AND 80", name="display_name_length"),
        CheckConstraint("char_length(url) BETWEEN 1 AND 2048", name="url_length"),
        CheckConstraint("transport = 'streamable_http'", name="transport_valid"),
        CheckConstraint(
            "auth_kind IN ('none', 'bearer', 'api_key_header', 'custom')",
            name="auth_kind_valid",
        ),
        CheckConstraint("protocol_era IN ('modern', 'legacy')", name="protocol_era_valid"),
        CheckConstraint(
            "last_test_status IS NULL OR last_test_status IN ('ok', 'error')",
            name="last_test_status_valid",
        ),
        CheckConstraint(
            "instructions IS NULL OR char_length(instructions) <= 4000",
            name="instructions_length",
        ),
        Index("ix_mcp_server_user_enabled", "user_id", "enabled"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    slug: Mapped[str] = mapped_column(String(32), nullable=False)
    display_name: Mapped[str] = mapped_column(String(80), nullable=False)
    url: Mapped[str] = mapped_column(Text, nullable=False)
    transport: Mapped[str] = mapped_column(
        String(24),
        nullable=False,
        default="streamable_http",
        server_default=text("'streamable_http'"),
    )
    auth_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    headers_encrypted: Mapped[str | None] = mapped_column(Text, nullable=True)
    header_names: Mapped[list[str]] = mapped_column(
        JSONB,
        nullable=False,
        default=list,
        server_default=text("'[]'::jsonb"),
    )
    key_hint: Mapped[str | None] = mapped_column(String(16), nullable=True)
    enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    ask_before_changes: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    protocol_era: Mapped[str] = mapped_column(String(8), nullable=False)
    protocol_version: Mapped[str] = mapped_column(String(16), nullable=False)
    server_info: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    instructions: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_test_status: Mapped[str | None] = mapped_column(String(8), nullable=True)
    last_error_code: Mapped[str | None] = mapped_column(String(48), nullable=True)
    tools_refreshed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ttl_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )


class McpServerToolModel(Base):
    """One tool a server listed, with the account's approval and permission.

    ``definition_hash`` is the SHA-256 of the canonical definition last seen;
    ``approved_hash`` is the one the account approved. A tool whose hashes
    differ (or that is new) is ``pending``: the model never sees it and
    ``mcp_call`` refuses it until the account approves it again.
    """

    __tablename__ = "mcp_server_tool"
    __table_args__ = (
        ForeignKeyConstraint(
            ["server_id", "user_id"],
            ["mcp_server.id", "mcp_server.user_id"],
            name="fk_mcp_server_tool_server_user",
            ondelete="CASCADE",
        ),
        UniqueConstraint("server_id", "name", name="uq_mcp_server_tool_server_name"),
        CheckConstraint("name ~ '^[A-Za-z0-9_.-]{1,128}$'", name="name_format"),
        CheckConstraint("char_length(description) <= 2000", name="description_length"),
        CheckConstraint("permission IN ('allow', 'ask', 'off')", name="permission_valid"),
        CheckConstraint("state IN ('active', 'pending')", name="state_valid"),
        CheckConstraint("char_length(definition_hash) = 64", name="definition_hash_length"),
        Index("ix_mcp_server_tool_user_server", "user_id", "server_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        BigInteger,
        ForeignKey("app_user.id", ondelete="CASCADE"),
        nullable=False,
    )
    server_id: Mapped[int] = mapped_column(BigInteger, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''")
    )
    input_schema: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONB, nullable=True)
    annotations: Mapped[dict[str, Any]] = mapped_column(
        JSONB,
        nullable=False,
        default=dict,
        server_default=text("'{}'::jsonb"),
    )
    definition_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    approved_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    permission: Mapped[str] = mapped_column(String(8), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )
    # The agent's tool search (experimental, APSOR_AGENT_TOOL_SEARCH_ENABLED):
    # the tool's index text as an fp16 unit vector, the embedding model that
    # wrote it, and the ``definition_hash`` it was computed from. Filled lazily
    # at search time; a vector of another model, dimension, or definition is
    # stale and embedded again. A changed definition needs no reset here.
    embedding: Mapped[list[float] | None] = mapped_column(UnitHalfVector(), nullable=True)
    embedding_model: Mapped[str | None] = mapped_column(String(128), nullable=True)
    embedding_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)


class McpLanHostModel(Base):
    """A root-approved local-network host MCP servers may use.

    ``pattern`` is an exact host name, an IP address, or a CIDR network. A
    matching server may use plain http and resolve to a private address;
    loopback, link-local, and metadata addresses stay blocked regardless.
    """

    __tablename__ = "mcp_lan_host"
    __table_args__ = (
        UniqueConstraint("pattern", name="uq_mcp_lan_host_pattern"),
        CheckConstraint("char_length(pattern) BETWEEN 1 AND 253", name="pattern_length"),
        CheckConstraint("char_length(note) <= 200", name="note_length"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    pattern: Mapped[str] = mapped_column(String(253), nullable=False)
    note: Mapped[str] = mapped_column(
        String(200), nullable=False, default="", server_default=text("''")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=utcnow,
        server_default=text("now()"),
    )


__all__ = ["McpLanHostModel", "McpServerModel", "McpServerToolModel"]
