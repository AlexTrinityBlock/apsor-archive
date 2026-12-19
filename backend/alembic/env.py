"""Alembic environment for the Apsor Archive database."""

from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool

from alembic import context
from app.infrastructure.config.settings import get_settings
from app.infrastructure.database.base import Base
from app.module.agent import model as agent_model  # noqa: F401
from app.module.auth import model as auth_model  # noqa: F401
from app.module.companion import model as companion_model  # noqa: F401
from app.module.connector import model as connector_model  # noqa: F401
from app.module.knowledge import model as knowledge_model  # noqa: F401
from app.module.mcp import model as mcp_model  # noqa: F401
from app.module.prompt import model as prompt_model  # noqa: F401

config = context.config

if config.config_file_name is not None:
    # Embedded migrations must not disable application loggers that were
    # imported before this fileConfig call. The application reconfigures the
    # root logger immediately after the migration.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

if not config.get_main_option("sqlalchemy.url", None):
    config.set_main_option("sqlalchemy.url", get_settings().direct_database_url)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Emit SQL without connecting to a database."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations against a live PostgreSQL connection."""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
