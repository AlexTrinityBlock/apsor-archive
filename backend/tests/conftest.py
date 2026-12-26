"""Integration fixtures: one migrated PostgreSQL database per test process.

The application request boundary always runs ``SET LOCAL ROLE apsor_app``, so
the test schema must be the real migrated schema. Each pytest run migrates one
disposable template database with ``alembic upgrade head`` as the owning login
and verifies the role, grants, RLS flags, and policies. Every test process
(each pytest-xdist worker, or the single process of a serial run) then clones
its own database from that template with ``CREATE DATABASE ... TEMPLATE`` and
verifies it again before any test starts. ``Base.metadata.create_all`` is
deliberately not used: it cannot reproduce the role, grants, or policies that
requests depend on.

Database names carry a per-run id, so concurrent pytest runs on one cluster
never share or drop each other's databases. A run drops its databases when it
ends; a later run also drops the databases of runs that died without cleaning
up, detected through the session advisory lock every live run holds.

The owning login is used only for migration, reset, and fixture data. Requests
keep using ``apsor_app`` with transaction-local settings; nothing here disables
or bypasses row-level security.
"""

import hashlib
import os
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import partial
from itertools import count
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, create_engine, text
from sqlalchemy.exc import DBAPIError, OperationalError, ProgrammingError
from sqlalchemy.pool import NullPool

from alembic import command
from app.bootstrap import build_state_ingest_worker
from app.infrastructure.ai.probe import ProbeOutcome
from app.infrastructure.ai.runtime import AiRuntime
from app.infrastructure.config.settings import Settings
from app.infrastructure.security.password_hasher import Argon2PasswordHasher
from app.main import create_app
from app.module.agent.domain.system_entry_domain import default_sections
from app.module.auth.domain.auth_domain import AuthDomain
from app.module.companion.domain.seed_domain import SEED_BUNDLE
from app.module.companion.model.companion_world_model import (
    CompanionCanonEntityModel,
    CompanionConfigModel,
    CompanionPresetModel,
    CompanionPresetTextModel,
    CompanionPromptTemplateModel,
    CompanionSeedStateModel,
    CompanionWorldDocModel,
)
from app.module.companion.service.seed_catalog import load_seed_bundle
from app.module.knowledge.domain.provider_config_domain import ProviderCapability
from app.module.knowledge.domain.provider_runtime_domain import ProviderConfig

BACKEND_ROOT = Path(__file__).resolve().parents[1]

# Cluster maintenance and migrations connect to the maintenance database, not
# to the live archive. The disposable database names must stay test-only.
# APSOR_TEST_DATABASE_PORT selects another local development cluster (always
# on 127.0.0.1); it defaults to the docker-compose.dev.yml port.
TEST_DATABASE_PORT = int(os.environ.get("APSOR_TEST_DATABASE_PORT", "55432"))
_SERVER_URL = f"postgresql+psycopg://apsor:apsor@127.0.0.1:{TEST_DATABASE_PORT}"
ADMIN_DATABASE_URL = f"{_SERVER_URL}/postgres"
# APSOR_TEST_DATABASE_NAME is a name prefix and must end with "_test". The run
# id and the process id go before the suffix: the run migrates
# ``apsor_archive_<run>_tpl_test`` once and each process clones its own
# ``apsor_archive_<run>_gw0_test`` (``..._main_test`` without xdist).
TEST_DATABASE_BASE_NAME = os.environ.get("APSOR_TEST_DATABASE_NAME", "apsor_archive_test")
_TEST_SUFFIX = "_test"
_TEST_STEM = TEST_DATABASE_BASE_NAME.removesuffix(_TEST_SUFFIX)
# pytest-xdist exports the controller's run id and the worker id to each worker
# before this module is imported; a serial run makes its own run id.
TEST_RUN_ID = os.environ.get("PYTEST_XDIST_TESTRUNUID", uuid.uuid4().hex)[:12]
TEST_WORKER_ID = os.environ.get("PYTEST_XDIST_WORKER", "main")
TEMPLATE_DATABASE_NAME = f"{_TEST_STEM}_{TEST_RUN_ID}_tpl{_TEST_SUFFIX}"
TEST_DATABASE_NAME = f"{_TEST_STEM}_{TEST_RUN_ID}_{TEST_WORKER_ID}{_TEST_SUFFIX}"
TEST_DATABASE_URL = f"{_SERVER_URL}/{TEST_DATABASE_NAME}"
# APSOR_TEST_PGBOUNCER_PORT routes the application's pooled engine through a
# local PgBouncer (transaction mode, a wildcard ``[databases]`` entry for this
# cluster) on 127.0.0.1. Fixture maintenance and the application's direct
# engine still connect to PostgreSQL itself.
TEST_PGBOUNCER_PORT = os.environ.get("APSOR_TEST_PGBOUNCER_PORT", "").strip()
TEST_POOLED_DATABASE_URL = (
    f"postgresql+psycopg://apsor:apsor@127.0.0.1:{int(TEST_PGBOUNCER_PORT)}/{TEST_DATABASE_NAME}"
    if TEST_PGBOUNCER_PORT
    else None
)
# Every database this naming scheme creates; ``run`` identifies its pytest run.
_RUN_DATABASE_PATTERN = re.compile(
    rf"^{re.escape(_TEST_STEM)}_(?P<run>[0-9a-f]{{12}})_(?:tpl|main|gw[0-9]+){_TEST_SUFFIX}$"
)
# A live run holds a session advisory lock (this class id, its run key) in the
# maintenance database for its whole lifetime.
_RUN_LOCK_CLASS = 0x41505352
APP_ROLE = "apsor_app"

# Expected schema classification. A new application table must be added here
# and to the migration; otherwise the session fixture fails before tests run.
PRIVATE_TABLES: tuple[str, ...] = (
    "agent_approval",
    "agent_conversation",
    "agent_entry",
    "agent_run",
    "agent_schedule",
    "agent_web_source",
    "agent_wakeup",
    "chat_upload_backfill",
    "chunk",
    "companion",
    "companion_bond",
    "companion_frame",
    "companion_preference",
    "companion_story",
    "companion_story_job",
    "companion_generated_story",
    "connector_connection",
    "file",
    "file_index_rebuild_job",
    "file_ingest_job",
    "file_share",
    "file_thumbnail",
    "folder",
    "frequently_used_prompt",
    "librarian_access",
    "life_story_ref_map",
    "life_story_ref_rewrite",
    "mcp_server",
    "mcp_server_tool",
    "memory",
    "memory_summary",
    "saved_question",
    "storage_cleanup_notice",
    "storage_cleanup_tombstone",
    "trash_entry",
    "url_download",
    "user_profile_card",
)
# Private companion tables root may also read and write under the companion
# admin scope (``{table}_owner`` + ``{table}_companion_admin``).
COMPANION_ADMIN_TABLES: tuple[str, ...] = (
    "companion_bond",
    "companion_generated_story",
    "companion_story",
    "companion_story_job",
)
# Private tables root writes for an account; the account may only read its row
# (``{table}_owner_read`` + ``{table}_companion_admin``).
ADMIN_MANAGED_PRIVATE_TABLES: tuple[str, ...] = (
    "companion_account_policy",
    "companion_admin_story_override",
    "companion_user_config",
)
# Account settings root writes and the account may only read
# (``{table}_owner_read`` + ``{table}_root_write``): the extra chat endpoints an
# account may choose per conversation.
ROOT_MANAGED_PRIVATE_TABLES: tuple[str, ...] = ("account_chat_endpoint_grant",)
# Append-only audit: root reads and inserts under the companion admin scope.
AUDIT_TABLES: tuple[str, ...] = ("companion_admin_access_log",)
# Root-only tables: no read-all, no owner; every command requires
# ``app.user_role = 'root'`` (``{table}_root``). The storage cleanup run
# ledger holds per-account counts only, never archive content.
ROOT_ONLY_TABLES: tuple[str, ...] = ("storage_cleanup_run",)
# ``companion`` is owner-only plus a root read policy for custom companion names.
COMPANION_ADMIN_READ_TABLES: tuple[str, ...] = ("companion", "companion_preference")
# Archive tables a share recipient may read, SELECT-only, under the
# ``app.share_scope = 'recipient'`` marker (``{table}_share_read``). ``chunk``
# is readable only for the current chunks of shared files (shared search).
SHARE_READ_TABLES: tuple[str, ...] = ("chunk", "file", "folder")
# The one shared-read exception besides file shares: the global story memories
# (``memory.subject = 'story'``, ``user_id IS NULL``) and their chunks
# are readable by every signed-in account (``{table}_story_read``, SELECT only)
# and writable only by root (``{table}_story_root_write``).
STORY_TABLES: tuple[str, ...] = ("chunk", "memory")
# The owner-approved companion admin exception on an archive table: root under
# ``app.admin_scope = 'companion'`` may SELECT and UPDATE life stories
# (``memory.subject = 'life_story'``) and nothing else of that table
# (``{table}_life_story_admin_read`` / ``_update``). Never on ``chunk``.
LIFE_STORY_ADMIN_TABLES: tuple[str, ...] = ("memory",)
# ``file_share`` is owner-managed plus a recipient read of rows addressed to them.
SHARE_RECIPIENT_TABLES: tuple[str, ...] = ("file_share",)
GLOBAL_TABLES: tuple[str, ...] = (
    "agent_config",
    "chat_provider_config",
    "companion_canon_entity",
    "companion_config",
    "companion_preset",
    "companion_preset_text",
    "companion_prompt_template",
    "companion_seed_state",
    "companion_world_doc",
    "companion_world_doc_revision",
    "connector_oauth_client",
    "embedding_provider_config",
    "file_index_config",
    "ingest_config",
    "mcp_lan_host",
    "provider_error_notice",
    "system_prompt_section",
    "vector_search_config",
    "web_fetch_provider_config",
    "web_search_provider_config",
)
# Outside RLS: looked up before a user context exists (sign-in, sessions,
# Google sign-in identities, and pending OAuth authorization requests).
AUTH_TABLES: tuple[str, ...] = (
    "app_user",
    "auth_identity",
    "connector_oauth_state",
    "user_session",
)
ALEMBIC_TABLE = "alembic_version"
APPLICATION_TABLES = frozenset(
    (
        *PRIVATE_TABLES,
        *ADMIN_MANAGED_PRIVATE_TABLES,
        *ROOT_MANAGED_PRIVATE_TABLES,
        *AUDIT_TABLES,
        *ROOT_ONLY_TABLES,
        *GLOBAL_TABLES,
        *AUTH_TABLES,
    )
)
EXPECTED_TABLES = APPLICATION_TABLES | {ALEMBIC_TABLE}

OWNER_USERNAME = "owner"
OWNER_PASSWORD = "correct-horse-battery"
USER_PASSWORD = "correct-horse-battery-user"

_TABLE_PRIVILEGES = frozenset({"SELECT", "INSERT", "UPDATE", "DELETE"})


@dataclass(frozen=True)
class UserClient:
    """A signed-in account and its independent cookie jar.

    User-factory instances own a separate app lifespan and ``TestClient``; the
    bootstrap root shares the ``client`` app. All clients share the migrated
    test database and the per-test data directory but never share cookies.
    """

    client: TestClient
    user_id: int
    username: str
    display_name: str
    role: str
    password: str


def _require(condition: object, message: str) -> None:
    """Fail fixture setup with a deterministic message."""
    if not condition:
        raise RuntimeError(message)


def _verify_app_role(connection: Connection) -> None:
    """Reject any application role that could bypass or weaken RLS."""
    role = (
        connection.execute(
            text("SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles WHERE rolname = :role"),
            {"role": APP_ROLE},
        )
        .mappings()
        .one_or_none()
    )
    _require(role is not None, f"{APP_ROLE} role is missing")
    assert role is not None
    _require(not role["rolsuper"], f"{APP_ROLE} must not be a superuser")
    _require(not role["rolbypassrls"], f"{APP_ROLE} must not have BYPASSRLS")
    _require(not role["rolcanlogin"], f"{APP_ROLE} must be NOLOGIN")
    memberships = connection.execute(
        text(
            "SELECT count(*) FROM pg_auth_members m "
            "JOIN pg_roles r ON r.oid = m.member WHERE r.rolname = :role"
        ),
        {"role": APP_ROLE},
    ).scalar_one()
    _require(memberships == 0, f"{APP_ROLE} must not inherit another role's privileges")


def _require_test_database_name(name: str) -> None:
    """Refuse any database name this fixture did not generate for a test run."""
    _require(name != "apsor_archive", "refusing to use the live archive")
    _require(
        TEST_DATABASE_BASE_NAME.endswith(_TEST_SUFFIX),
        "APSOR_TEST_DATABASE_NAME must end with '_test'",
    )
    _require(
        _RUN_DATABASE_PATTERN.fullmatch(name) is not None,
        f"unexpected test database name {name!r}",
    )
    _require(len(name) <= 63, f"test database name {name!r} exceeds PostgreSQL's 63 bytes")


def _database_url(name: str) -> str:
    return f"{_SERVER_URL}/{name}"


def _admin_engine() -> Engine:
    """An autocommit connection to the cluster's maintenance database."""
    return create_engine(ADMIN_DATABASE_URL, isolation_level="AUTOCOMMIT", poolclass=NullPool)


def _run_lock_key(run_id: str) -> int:
    """A stable signed 32-bit advisory-lock key for one pytest run."""
    return int.from_bytes(hashlib.sha256(run_id.encode()).digest()[:4], "big", signed=True)


def _database_exists(connection: Connection, name: str) -> bool:
    return (
        connection.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": name}
        ).scalar_one_or_none()
        is not None
    )


def _drop_database(connection: Connection, name: str) -> None:
    """Drop one generated test database, closing any connection still open to it."""
    _require_test_database_name(name)
    connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))


def _ensure_app_role(connection: Connection) -> None:
    """Create the cluster-wide application role when missing, then verify it.

    The role is cluster-wide and may survive an earlier test database, so it is
    created only when missing. Its security attributes are verified instead of
    silently altered: a login, superuser, BYPASSRLS, or role membership would
    invalidate every RLS test.
    """
    role_exists = connection.execute(
        text("SELECT 1 FROM pg_roles WHERE rolname = :role"),
        {"role": APP_ROLE},
    ).scalar_one_or_none()
    if role_exists is None:
        try:
            connection.execute(text(f"CREATE ROLE {APP_ROLE} NOLOGIN"))
        except DBAPIError:
            # A concurrent run on the same cluster created it first.
            pass
    _verify_app_role(connection)


def _alembic_config(database_url: str) -> Config:
    """Build an Alembic config without loading the logging ini in-process."""
    config = Config()
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    config.set_main_option("path_separator", "os")
    config.set_main_option("prepend_sys_path", str(BACKEND_ROOT))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def _reset_schema(engine: Engine) -> None:
    """Drop the public schema so the migration chain always starts empty."""
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL lock_timeout = '15s'"))
        connection.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))


def _verify_migrated_schema(engine: Engine) -> None:
    """Prove the migrated schema keeps the runtime security boundary intact."""
    with engine.connect() as connection:
        _verify_app_role(connection)

        tables = set(
            connection.execute(
                text(
                    "SELECT c.relname FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
                )
            )
            .scalars()
            .all()
        )
        _require(
            tables == EXPECTED_TABLES,
            f"unexpected public tables: missing={sorted(EXPECTED_TABLES - tables)} "
            f"extra={sorted(tables - EXPECTED_TABLES)}",
        )

        _verify_grants(connection)
        _verify_rls_flags(connection)
        _verify_policies(connection)

        _require(
            connection.execute(
                text("SELECT has_schema_privilege(:role, 'public', 'USAGE')"),
                {"role": APP_ROLE},
            ).scalar_one(),
            f"{APP_ROLE} is missing USAGE on schema public",
        )
        _require(
            not connection.execute(
                text("SELECT has_schema_privilege(:role, 'public', 'CREATE')"),
                {"role": APP_ROLE},
            ).scalar_one(),
            f"{APP_ROLE} must not have CREATE on schema public",
        )

    # The request boundary's exact statement must work and must not be able to
    # rewrite Alembic history. Auth tables are readable before a user context.
    with engine.begin() as connection:
        connection.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
        _require(
            connection.execute(text("SELECT current_user")).scalar_one() == APP_ROLE,
            "SET LOCAL ROLE did not switch to the application role",
        )
        connection.execute(text("SELECT count(*) FROM app_user")).scalar_one()
        connection.execute(text("SELECT count(*) FROM system_prompt_section")).scalar_one()

    try:
        with engine.begin() as connection:
            connection.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
            connection.execute(text(f"SELECT version_num FROM {ALEMBIC_TABLE}"))
    except ProgrammingError:
        pass
    else:
        raise RuntimeError(f"{APP_ROLE} must not be able to read {ALEMBIC_TABLE}")


def _verify_grants(connection: Connection) -> None:
    """Check current table and sequence privileges for the application role."""
    grant_rows = connection.execute(
        text(
            "SELECT table_name, privilege_type FROM information_schema.role_table_grants "
            "WHERE grantee = :role AND table_schema = 'public'"
        ),
        {"role": APP_ROLE},
    ).all()
    table_privileges: dict[str, set[str]] = {}
    for table_name, privilege_type in grant_rows:
        table_privileges.setdefault(table_name, set()).add(privilege_type)

    for table in sorted(APPLICATION_TABLES):
        _require(table in table_privileges, f"{APP_ROLE} has no grants on {table}")
        expected = {"SELECT", "INSERT"} if table in AUDIT_TABLES else set(_TABLE_PRIVILEGES)
        _require(
            table_privileges[table] == expected,
            f"{APP_ROLE} has unexpected grants on {table}: {sorted(table_privileges[table])}",
        )
    _require(
        ALEMBIC_TABLE not in table_privileges,
        f"{APP_ROLE} must have no grants on {ALEMBIC_TABLE}",
    )

    sequence_rows = connection.execute(
        text(
            "SELECT c.relname, "
            "has_sequence_privilege(:role, c.oid, 'USAGE') AS has_usage, "
            "has_sequence_privilege(:role, c.oid, 'SELECT') AS has_select "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind = 'S'"
        ),
        {"role": APP_ROLE},
    ).all()
    _require(sequence_rows, "no application sequences found after migration")
    _require(
        any(name == "agent_commit_seq" for name, _, _ in sequence_rows),
        "agent_commit_seq is missing after migration",
    )
    for name, has_usage, has_select in sequence_rows:
        _require(has_usage, f"{APP_ROLE} lacks USAGE on sequence {name}")
        _require(has_select, f"{APP_ROLE} lacks SELECT on sequence {name}")

    # The migration deliberately creates no ALTER DEFAULT PRIVILEGES grant for
    # apsor_app. A future table must arrive with an explicit grant and RLS
    # policy in its own migration; otherwise it stays fail-closed.


def _verify_rls_flags(connection: Connection) -> None:
    """Private and global tables must force RLS; auth tables must not use it."""
    rows = connection.execute(
        text(
            "SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity "
            "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')"
        )
    ).all()
    flags = {name: (enabled, forced) for name, enabled, forced in rows}

    for table in (
        *PRIVATE_TABLES,
        *ADMIN_MANAGED_PRIVATE_TABLES,
        *ROOT_MANAGED_PRIVATE_TABLES,
        *AUDIT_TABLES,
        *ROOT_ONLY_TABLES,
        *GLOBAL_TABLES,
    ):
        _require(
            flags.get(table) == (True, True),
            f"{table} must have RLS enabled and forced",
        )
    for table in (*AUTH_TABLES, ALEMBIC_TABLE):
        _require(
            flags.get(table) == (False, False),
            f"{table} must not have RLS enabled",
        )


def _verify_admin_policy(entry: Any, table: str, cmd: str) -> None:
    """A companion admin policy must require root plus the companion scope."""
    _require(entry is not None, f"{table} is missing its companion admin {cmd} policy")
    assert entry is not None
    _require(entry["cmd"] == cmd, f"{entry['policyname']} must be {cmd}")
    _require(set(entry["roles"]) == {APP_ROLE}, f"{entry['policyname']} has the wrong role")
    clauses = [entry["qual"] or ""]
    if cmd == "ALL":
        clauses.append(entry["with_check"] or "")
    for clause in clauses:
        _require(
            "app.user_role" in clause
            and "'root'" in clause
            and "app.admin_scope" in clause
            and "'companion'" in clause,
            f"{entry['policyname']} must require root and the companion admin scope",
        )


def _verify_share_policy(entry: Any, table: str) -> None:
    """A share policy must be SELECT-only and require the recipient share scope."""
    _require(entry is not None, f"{table} is missing its {table}_share_read policy")
    assert entry is not None
    _require(entry["cmd"] == "SELECT", f"{entry['policyname']} must be SELECT")
    _require(set(entry["roles"]) == {APP_ROLE}, f"{entry['policyname']} has the wrong role")
    qual = entry["qual"] or ""
    # The share predicate is inline (folder) or the one ``file_share_covers``
    # function (file, chunk), whose body ``_verify_share_function`` checks.
    _require(
        "app.share_scope" in qual
        and "'recipient'" in qual
        and (
            ("recipient_user_id" in qual and "app.user_id" in qual) or "file_share_covers(" in qual
        ),
        f"{entry['policyname']} must require the recipient share scope",
    )


def _verify_share_function(connection: Connection) -> None:
    """``file_share_covers`` must be an invoker function over the caller's shares."""
    row = (
        connection.execute(
            text(
                "SELECT prosrc, prosecdef, provolatile FROM pg_proc "
                "WHERE proname = 'file_share_covers'"
            )
        )
        .mappings()
        .one_or_none()
    )
    _require(row is not None, "file_share_covers is missing")
    assert row is not None
    source = row["prosrc"] or ""
    _require(not row["prosecdef"], "file_share_covers must not be SECURITY DEFINER")
    _require(row["provolatile"] == "s", "file_share_covers must be STABLE")
    _require(
        "recipient_user_id" in source and "app.user_id" in source,
        "file_share_covers must match only shares addressed to app.user_id",
    )
    _require("public.file_share" in source, "file_share_covers must name public.file_share")
    grants = (
        connection.execute(
            text(
                "SELECT has_function_privilege('apsor_app', p.oid, 'EXECUTE') AS app, "
                # A NULL acl is the default, which lets PUBLIC execute.
                "p.proacl IS NULL OR EXISTS (SELECT 1 FROM aclexplode(p.proacl) a "
                "WHERE a.grantee = 0 AND a.privilege_type = 'EXECUTE') AS public "
                "FROM pg_proc p WHERE p.proname = 'file_share_covers'"
            )
        )
        .mappings()
        .one()
    )
    _require(grants["app"], "apsor_app must execute file_share_covers")
    _require(not grants["public"], "PUBLIC must not execute file_share_covers")


def _verify_chunk_share_policy(entry: Any) -> None:
    """Shared search reads only current, non-staged file chunks of shared files."""
    qual = entry["qual"] or ""
    for clause in ("'file'", "is_current", "rebuild_job_id IS NULL", "file_share_covers"):
        _require(clause in qual, f"chunk_share_read must require {clause}")


def _verify_policies(connection: Connection) -> None:
    """Check the owner/global-write policy shapes and the auth-table exception."""
    rows = (
        connection.execute(
            text(
                "SELECT tablename, policyname, cmd, roles, qual, with_check "
                "FROM pg_policies WHERE schemaname = 'public'"
            )
        )
        .mappings()
        .all()
    )
    by_table: dict[str, list[Any]] = {}
    for row in rows:
        by_table.setdefault(row["tablename"], []).append(row)
    _verify_share_function(connection)

    for table in PRIVATE_TABLES:
        entries = by_table.get(table, [])
        policies = {entry["policyname"]: entry for entry in entries}
        extra: set[str] = set()
        if table in COMPANION_ADMIN_TABLES:
            extra = {f"{table}_companion_admin"}
            _verify_admin_policy(policies.get(f"{table}_companion_admin"), table, "ALL")
        elif table in COMPANION_ADMIN_READ_TABLES:
            extra = {f"{table}_companion_admin_read"}
            _verify_admin_policy(policies.get(f"{table}_companion_admin_read"), table, "SELECT")
        elif table in SHARE_READ_TABLES:
            extra = {f"{table}_share_read"}
            _verify_share_policy(policies.get(f"{table}_share_read"), table)
            if table == "chunk":
                _verify_chunk_share_policy(policies[f"{table}_share_read"])
        elif table in SHARE_RECIPIENT_TABLES:
            extra = {f"{table}_recipient_read"}
            read = policies.get(f"{table}_recipient_read")
            _require(read is not None, f"{table}_recipient_read is missing")
            assert read is not None
            _require(read["cmd"] == "SELECT", f"{table}_recipient_read must be SELECT")
            _require(
                "recipient_user_id" in (read["qual"] or "")
                and "app.user_id" in (read["qual"] or ""),
                f"{table}_recipient_read must be scoped to the recipient",
            )
        if table in STORY_TABLES:
            extra |= {f"{table}_story_read", f"{table}_story_root_write"}
            story_read = policies.get(f"{table}_story_read")
            _require(story_read is not None, f"{table}_story_read is missing")
            assert story_read is not None
            _require(story_read["cmd"] == "SELECT", f"{table}_story_read must be SELECT")
            _require(
                "user_id IS NULL" in (story_read["qual"] or "")
                and "app.user_id" in (story_read["qual"] or ""),
                f"{table}_story_read must expose only signed-in reads of ownerless rows",
            )
            story_write = policies.get(f"{table}_story_root_write")
            _require(story_write is not None, f"{table}_story_root_write is missing")
            assert story_write is not None
            for clause in (story_write["qual"] or "", story_write["with_check"] or ""):
                _require(
                    "user_id IS NULL" in clause and "'root'" in clause,
                    f"{table}_story_root_write must be root-only and ownerless rows only",
                )
        if table in LIFE_STORY_ADMIN_TABLES:
            for suffix, cmd in (("read", "SELECT"), ("update", "UPDATE")):
                name = f"{table}_life_story_admin_{suffix}"
                extra = {*extra, name}
                entry = policies.get(name)
                _require(entry is not None, f"{name} is missing")
                assert entry is not None
                _require(entry["cmd"] == cmd, f"{name} must be {cmd}")
                _require(set(entry["roles"]) == {APP_ROLE}, f"{name} has the wrong role")
                clauses = [entry["qual"] or ""]
                if cmd == "UPDATE":
                    clauses.append(entry["with_check"] or "")
                for clause in clauses:
                    _require(
                        "app.user_role" in clause
                        and "'root'" in clause
                        and "app.admin_scope" in clause
                        and "'companion'" in clause
                        and "'life_story'" in clause,
                        f"{name} must require root, the companion scope, and life stories",
                    )
        _require(
            set(policies) == {f"{table}_owner", *extra},
            f"{table} must have exactly the {table}_owner policy"
            + (f" and {sorted(extra)}" if extra else ""),
        )
        entry = policies[f"{table}_owner"]
        _require(entry["cmd"] == "ALL", f"{table}_owner must be FOR ALL")
        _require(set(entry["roles"]) == {APP_ROLE}, f"{table}_owner has the wrong role")
        qual = entry["qual"] or ""
        check = entry["with_check"] or ""
        _require(
            "user_id" in qual and "app.user_id" in qual,
            f"{table}_owner USING clause is not owner-scoped",
        )
        _require(
            "user_id" in check and "app.user_id" in check,
            f"{table}_owner WITH CHECK clause is not owner-scoped",
        )

    for table in ADMIN_MANAGED_PRIVATE_TABLES:
        policies = {entry["policyname"]: entry for entry in by_table.get(table, [])}
        _require(
            set(policies) == {f"{table}_owner_read", f"{table}_companion_admin"},
            f"{table} must have only {table}_owner_read and {table}_companion_admin",
        )
        read = policies[f"{table}_owner_read"]
        _require(read["cmd"] == "SELECT", f"{table}_owner_read must be SELECT")
        _require(set(read["roles"]) == {APP_ROLE}, f"{table}_owner_read has the wrong role")
        _require(
            "app.user_id" in (read["qual"] or ""),
            f"{table}_owner_read USING clause is not owner-scoped",
        )
        _verify_admin_policy(policies.get(f"{table}_companion_admin"), table, "ALL")

    for table in ROOT_MANAGED_PRIVATE_TABLES:
        policies = {entry["policyname"]: entry for entry in by_table.get(table, [])}
        _require(
            set(policies) == {f"{table}_owner_read", f"{table}_root_write"},
            f"{table} must have only {table}_owner_read and {table}_root_write",
        )
        read = policies[f"{table}_owner_read"]
        _require(read["cmd"] == "SELECT", f"{table}_owner_read must be SELECT")
        _require(set(read["roles"]) == {APP_ROLE}, f"{table}_owner_read has the wrong role")
        _require(
            "app.user_id" in (read["qual"] or ""),
            f"{table}_owner_read USING clause is not owner-scoped",
        )
        write = policies[f"{table}_root_write"]
        _require(write["cmd"] == "ALL", f"{table}_root_write must be FOR ALL")
        _require(set(write["roles"]) == {APP_ROLE}, f"{table}_root_write has the wrong role")
        for clause in (write["qual"] or "", write["with_check"] or ""):
            _require(
                "app.user_role" in clause and "'root'" in clause,
                f"{table}_root_write must require the root role",
            )

    for table in AUDIT_TABLES:
        policies = {entry["policyname"]: entry for entry in by_table.get(table, [])}
        _require(
            set(policies) == {f"{table}_root_read", f"{table}_root_insert"},
            f"{table} must have only {table}_root_read and {table}_root_insert",
        )
        _verify_admin_policy(policies.get(f"{table}_root_read"), table, "SELECT")
        insert = policies[f"{table}_root_insert"]
        _require(insert["cmd"] == "INSERT", f"{table}_root_insert must be INSERT")
        check = insert["with_check"] or ""
        _require(
            "app.admin_scope" in check and "'root'" in check,
            f"{table}_root_insert must require root and the companion admin scope",
        )

    for table in ROOT_ONLY_TABLES:
        policies = {entry["policyname"]: entry for entry in by_table.get(table, [])}
        _require(
            set(policies) == {f"{table}_root"},
            f"{table} must have only the {table}_root policy",
        )
        entry = policies[f"{table}_root"]
        _require(entry["cmd"] == "ALL", f"{table}_root must be FOR ALL")
        _require(set(entry["roles"]) == {APP_ROLE}, f"{table}_root has the wrong role")
        for clause in (entry["qual"] or "", entry["with_check"] or ""):
            _require(
                "app.user_role" in clause and "'root'" in clause,
                f"{table}_root must require the root role",
            )

    for table in GLOBAL_TABLES:
        entries = by_table.get(table, [])
        _require(len(entries) == 2, f"{table} must have read and root-write policies")
        policies = {entry["policyname"]: entry for entry in entries}

        read = policies.get(f"{table}_read")
        _require(read is not None, f"{table}_read is missing")
        assert read is not None
        _require(read["cmd"] == "SELECT", f"{table}_read must be SELECT")
        _require(set(read["roles"]) == {APP_ROLE}, f"{table}_read has the wrong role")
        _require((read["qual"] or "").strip().lower() == "true", f"{table}_read must allow all")

        root_write = policies.get(f"{table}_root_write")
        _require(root_write is not None, f"{table}_root_write is missing")
        assert root_write is not None
        _require(root_write["cmd"] == "ALL", f"{table}_root_write must be FOR ALL")
        _require(
            set(root_write["roles"]) == {APP_ROLE},
            f"{table}_root_write has the wrong role",
        )
        qual = root_write["qual"] or ""
        check = root_write["with_check"] or ""
        _require(
            "app.user_role" in qual and "'root'" in qual,
            f"{table}_root_write USING clause is not root-scoped",
        )
        _require(
            "app.user_role" in check and "'root'" in check,
            f"{table}_root_write WITH CHECK clause is not root-scoped",
        )

    for table in (*AUTH_TABLES, ALEMBIC_TABLE):
        _require(not by_table.get(table), f"{table} must not have RLS policies")


_RUN_LOCK_CONNECTION: Connection | None = None


def pytest_configure(config: pytest.Config) -> None:
    """Hold this run's lock, share its id with xdist workers, and drop dead runs.

    Only the controlling process (the xdist controller, or a serial run) does
    this; xdist workers inherit the run id and create databases only while the
    controller holds the lock, so a concurrent run never drops a live run's
    databases.
    """
    global _RUN_LOCK_CONNECTION
    if hasattr(config, "workerinput"):
        return
    if config.pluginmanager.hasplugin("xdist"):
        config.option.testrunuid = TEST_RUN_ID
    try:
        connection = _admin_engine().connect()
    except OperationalError:
        # Without a cluster there is nothing to lock or clean; the session
        # fixture reports the missing database when a test needs it.
        return
    connection.execute(
        text("SELECT pg_advisory_lock(:lock_class, :key)"),
        {"lock_class": _RUN_LOCK_CLASS, "key": _run_lock_key(TEST_RUN_ID)},
    )
    _RUN_LOCK_CONNECTION = connection
    _drop_abandoned_runs(connection)


def pytest_unconfigure(config: pytest.Config) -> None:
    """Drop every database of this run, then release the run lock."""
    global _RUN_LOCK_CONNECTION
    connection = _RUN_LOCK_CONNECTION
    if hasattr(config, "workerinput") or connection is None:
        return
    _RUN_LOCK_CONNECTION = None
    try:
        for name in _run_databases(connection).get(TEST_RUN_ID, []):
            _drop_database(connection, name)
    finally:
        connection.close()


def _run_databases(connection: Connection) -> dict[str, list[str]]:
    """Generated test databases on the cluster, grouped by run id."""
    names = connection.execute(text("SELECT datname FROM pg_database")).scalars().all()
    runs: dict[str, list[str]] = {}
    for name in names:
        match = _RUN_DATABASE_PATTERN.fullmatch(name)
        if match is not None:
            runs.setdefault(match["run"], []).append(name)
    return runs


def _drop_abandoned_runs(connection: Connection) -> None:
    """Drop databases left by runs whose process died without cleaning up."""
    for run_id, names in _run_databases(connection).items():
        if run_id == TEST_RUN_ID:
            continue
        lock = {"lock_class": _RUN_LOCK_CLASS, "key": _run_lock_key(run_id)}
        if not connection.execute(
            text("SELECT pg_try_advisory_lock(:lock_class, :key)"), lock
        ).scalar_one():
            continue  # the run is still alive
        try:
            for name in names:
                _drop_database(connection, name)
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:lock_class, :key)"), lock)


def _build_template_database(connection: Connection) -> None:
    """Migrate the run's template database once; the caller holds the build lock."""
    if _database_exists(connection, TEMPLATE_DATABASE_NAME):
        return
    connection.execute(text(f'CREATE DATABASE "{TEMPLATE_DATABASE_NAME}"'))
    template_url = _database_url(TEMPLATE_DATABASE_NAME)
    engine = create_engine(template_url, poolclass=NullPool)
    try:
        _reset_schema(engine)
        command.upgrade(_alembic_config(template_url), "head")
        _verify_migrated_schema(engine)
    except BaseException:
        engine.dispose()
        _drop_database(connection, TEMPLATE_DATABASE_NAME)
        raise
    engine.dispose()


def _run_is_alive(connection: Connection) -> bool:
    """Whether this run's controlling process still holds its run lock."""
    return bool(
        connection.execute(
            text(
                "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' "
                "AND granted AND database = (SELECT oid FROM pg_database "
                "WHERE datname = current_database()) "
                "AND classid::bigint = :lock_class AND objid::bigint = (:key)::bigint "
                "& 4294967295 AND objsubid = 2)"
            ),
            {"lock_class": _RUN_LOCK_CLASS, "key": _run_lock_key(TEST_RUN_ID)},
        ).scalar_one()
    )


@pytest.fixture(scope="session", autouse=True)
def test_database() -> Iterator[None]:
    """Clone this process's database from the run's migrated template and verify RLS.

    The first process of a run migrates the template under an advisory lock;
    the others wait for it and clone. ``CREATE DATABASE ... TEMPLATE`` copies
    the migrated schema, grants, and policies without rerunning Alembic, and
    the clone is verified again before any test uses it. The database is
    dropped when the session ends.
    """
    _require_test_database_name(TEMPLATE_DATABASE_NAME)
    _require_test_database_name(TEST_DATABASE_NAME)
    admin_engine = _admin_engine()
    try:
        with admin_engine.connect() as connection:
            _require(
                _run_is_alive(connection),
                "the pytest run lock is not held; the test database cannot be protected "
                "from cleanup by concurrent runs",
            )
            _ensure_app_role(connection)
            build_lock = {"lock_class": _RUN_LOCK_CLASS + 1, "key": _run_lock_key(TEST_RUN_ID)}
            connection.execute(text("SELECT pg_advisory_lock(:lock_class, :key)"), build_lock)
            try:
                _build_template_database(connection)
                _drop_database(connection, TEST_DATABASE_NAME)
                connection.execute(
                    text(
                        f'CREATE DATABASE "{TEST_DATABASE_NAME}" '
                        f'TEMPLATE "{TEMPLATE_DATABASE_NAME}"'
                    )
                )
            finally:
                connection.execute(text("SELECT pg_advisory_unlock(:lock_class, :key)"), build_lock)
            # Test data is disposable: skip the WAL flush at every commit. This
            # changes crash durability only, never what a transaction sees.
            connection.execute(
                text(f'ALTER DATABASE "{TEST_DATABASE_NAME}" SET synchronous_commit = off')
            )
        engine = create_engine(TEST_DATABASE_URL, poolclass=NullPool)
        try:
            _verify_migrated_schema(engine)
        finally:
            engine.dispose()
        yield
    finally:
        with admin_engine.connect() as connection:
            _drop_database(connection, TEST_DATABASE_NAME)
        admin_engine.dispose()


@pytest.fixture(scope="session")
def owner_engine(test_database: None) -> Iterator[Engine]:
    """A superuser/owner connection for migrations, truncation, and fixture data.

    Requests never use this engine: the application always switches its own
    connections to ``apsor_app``. A non-superuser table owner cannot seed
    forced-RLS tables or act as the maintenance connection, so the test cluster
    must provide one.
    """
    engine = create_engine(TEST_DATABASE_URL, pool_pre_ping=True)
    with engine.connect() as connection:
        privileged = connection.execute(
            text("SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user")
        ).scalar_one()
    if not privileged:
        engine.dispose()
        raise RuntimeError(
            "The test database login must be a superuser or have BYPASSRLS so "
            "migrations, truncation, and fixture seeding can bypass forced RLS."
        )
    yield engine
    engine.dispose()


@contextmanager
def rls_connection(
    engine: Engine,
    *,
    user_id: int | None = None,
    role: str | None = None,
) -> Iterator[Connection]:
    """Open a rollback-only ``apsor_app`` transaction for direct-SQL tests.

    This is the supported way to prove RLS from a test without weakening it.
    ``SET LOCAL ROLE`` is always applied; ``user_id`` and ``role`` become
    transaction-local settings exactly like the request path.
    """
    if role is not None and role not in {"root", "user"}:
        raise ValueError(f"Unsupported application role: {role!r}")
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(f"SET LOCAL ROLE {APP_ROLE}"))
            if user_id is not None:
                connection.execute(
                    text("SELECT set_config('app.user_id', :value, true)"),
                    {"value": str(user_id)},
                )
            if role is not None:
                connection.execute(
                    text("SELECT set_config('app.user_role', :value, true)"),
                    {"value": role},
                )
            yield connection
        finally:
            transaction.rollback()


def _seed_system_prompt_defaults(connection: Connection) -> None:
    """Reinsert the four seed rows a real migration writes into a fresh database.

    The rows are ordinary global sections; the test suite may edit, delete, or
    reorder them. The owner connection writes them because the fixture resets
    state outside a request transaction.
    """
    for index, section in enumerate(default_sections(), start=1):
        connection.execute(
            text(
                "INSERT INTO system_prompt_section (title, body, sort_order) "
                "VALUES (:title, :body, :sort_order)"
            ),
            {
                "title": section["title"],
                "body": section["body"],
                "sort_order": index * 10,
            },
        )


_COMPANION_SEED_ROWS: list[tuple[Any, list[dict[str, Any]]]] | None = None


def _companion_seed_rows() -> list[tuple[Any, list[dict[str, Any]]]]:
    """Return the seed bundle as (table, rows) inserts, computed once per session.

    The librarians' lore is not part of it: story memories live in the memory
    table and tests insert the few they need.
    """
    global _COMPANION_SEED_ROWS
    if _COMPANION_SEED_ROWS is not None:
        return _COMPANION_SEED_ROWS
    bundle = load_seed_bundle()
    rows = bundle.rows
    _COMPANION_SEED_ROWS = [
        (CompanionPresetModel.__table__, rows["companion_preset"]),
        (CompanionPresetTextModel.__table__, rows["companion_preset_text"]),
        (CompanionCanonEntityModel.__table__, rows["companion_canon_entity"]),
        (CompanionWorldDocModel.__table__, rows["companion_world_doc"]),
        (CompanionPromptTemplateModel.__table__, rows["companion_prompt_template"]),
        (CompanionConfigModel.__table__, rows["companion_config"]),
        (
            CompanionSeedStateModel.__table__,
            [
                {
                    "bundle": SEED_BUNDLE,
                    "content_hash": bundle.content_hash,
                    "content_version": 1,
                    "seed_version": 1,
                }
            ],
        ),
    ]
    return _COMPANION_SEED_ROWS


def _seed_companion_world(connection: Connection) -> None:
    """Reinsert the companion seed exactly as the seeder would write it."""
    for table, table_rows in _companion_seed_rows():
        if table_rows:
            connection.execute(table.insert(), table_rows)


def _truncate_application_tables(connection: Connection, table_names: list[str]) -> None:
    """Reset every application table, preserving the Alembic version row."""
    quoted = ", ".join(f'"{name}"' for name in table_names)
    connection.execute(text("SET LOCAL lock_timeout = '15s'"))
    connection.execute(text(f"TRUNCATE TABLE {quoted} RESTART IDENTITY CASCADE"))
    # agent_commit_seq is a standalone sequence used for cross-table ordering;
    # RESTART IDENTITY only resets sequences owned by the truncated tables.
    connection.execute(text("ALTER SEQUENCE agent_commit_seq RESTART WITH 1"))
    _seed_system_prompt_defaults(connection)
    _seed_companion_world(connection)


def _seed_table_names() -> tuple[str, ...]:
    """Tables the reset reseeds: the system prompt and the companion world."""
    return ("system_prompt_section", *(table.name for table, _ in _companion_seed_rows()))


def _seed_fingerprint(connection: Connection) -> str:
    """Identify the exact live tuple versions in the seeded tables.

    Any insert, update, or delete gives a table a different set of
    ``(ctid, xmin)`` pairs, so an unchanged fingerprint proves the seed rows
    are still the ones the last full reset wrote.
    """
    parts = " UNION ALL ".join(
        f"SELECT '{name}' AS name, coalesce(string_agg(ctid::text || ':' || xmin::text, ',' "
        f"ORDER BY ctid), '') AS tuples FROM \"{name}\""
        for name in _seed_table_names()
    )
    rows = connection.execute(text(f"SELECT name, tuples FROM ({parts}) AS t ORDER BY name"))
    return hashlib.sha256(repr(rows.all()).encode()).hexdigest()


def _sequence_states(connection: Connection) -> list[tuple[str, int | None, int]]:
    """Every public sequence with its last written value and start value."""
    rows = connection.execute(
        text(
            "SELECT format('%I.%I', schemaname, sequencename), last_value, start_value "
            "FROM pg_sequences WHERE schemaname = 'public' ORDER BY 1"
        )
    ).all()
    return [(str(name), last, int(start)) for name, last, start in rows]


@dataclass(frozen=True)
class _ResetBaseline:
    """State right after a full truncate-and-seed, used for cheap later resets."""

    seed_fingerprint: str
    sequences: list[tuple[str, int | None, int]]


_RESET_BASELINE: _ResetBaseline | None = None


def _application_table_names(connection: Connection) -> list[str]:
    table_names = (
        connection.execute(
            text(
                "SELECT c.relname FROM pg_class c "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') "
                "AND c.relname <> :alembic_table"
            ),
            {"alembic_table": ALEMBIC_TABLE},
        )
        .scalars()
        .all()
    )
    _require(
        set(table_names) == APPLICATION_TABLES,
        "truncation table set drifted from the expected application tables",
    )
    return list(table_names)


def _reset_application_tables(connection: Connection) -> None:
    """Return every application table to the freshly truncated and seeded state.

    The first reset of a session, and any reset after a test changed a seeded
    table, runs the full ``TRUNCATE ... RESTART IDENTITY`` and reseeds. Every
    other reset deletes the rows of only the non-empty unseeded tables, with
    triggers and foreign-key checks suspended for this transaction because
    every such table is emptied, and restores every sequence to the value it
    had right after the last full reset. The resulting rows and sequence
    positions are the same as a full reset; TRUNCATE's per-table file swap is
    what makes it slow.
    """
    global _RESET_BASELINE
    table_names = _application_table_names(connection)
    connection.execute(text("SET LOCAL lock_timeout = '15s'"))
    baseline = _RESET_BASELINE
    if baseline is None or _seed_fingerprint(connection) != baseline.seed_fingerprint:
        _truncate_application_tables(connection, table_names)
        _RESET_BASELINE = _ResetBaseline(
            seed_fingerprint=_seed_fingerprint(connection),
            sequences=_sequence_states(connection),
        )
        return

    seeded = set(_seed_table_names())
    unseeded = [name for name in table_names if name not in seeded]
    probe = " UNION ALL ".join(
        f"SELECT '{name}' WHERE EXISTS (SELECT 1 FROM \"{name}\")" for name in unseeded
    )
    dirty = connection.execute(text(probe)).scalars().all()
    if dirty:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        for name in dirty:
            connection.execute(text(f'DELETE FROM "{name}"'))
        connection.execute(text("SET LOCAL session_replication_role = origin"))

    current = _sequence_states(connection)
    _require(
        [name for name, _, _ in current] == [name for name, _, _ in baseline.sequences],
        "sequence set drifted from the expected application sequences",
    )
    restore = [
        (name, last, start)
        for (name, last, start), (_, now, _) in zip(baseline.sequences, current, strict=True)
        if now != last
    ]
    if restore:
        params: dict[str, Any] = {}
        calls = []
        for index, (name, last, start) in enumerate(restore):
            params[f"n{index}"] = name
            params[f"v{index}"] = start if last is None else last
            params[f"c{index}"] = last is not None
            calls.append(f"setval(CAST(:n{index} AS regclass), :v{index}, :c{index})")
        connection.execute(text(f"SELECT {', '.join(calls)}"), params)


@pytest.fixture(scope="session")
def _owner_can_skip_triggers(owner_engine: Engine) -> bool:
    """The cheap reset needs ``session_replication_role``, a superuser setting."""
    with owner_engine.connect() as connection:
        return bool(
            connection.execute(
                text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")
            ).scalar_one()
        )


@pytest.fixture(autouse=True)
def clean_database(
    test_database: None, owner_engine: Engine, _owner_can_skip_triggers: bool
) -> Iterator[None]:
    """Reset every application table before each test."""
    with owner_engine.begin() as connection:
        if _owner_can_skip_triggers:
            _reset_application_tables(connection)
        else:
            _truncate_application_tables(connection, _application_table_names(connection))
    yield


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings that point at the test database and disable external AI."""
    return Settings(
        _env_file=None,
        database_url=TEST_POOLED_DATABASE_URL or TEST_DATABASE_URL,
        database_direct_url=TEST_DATABASE_URL,
        data_dir=tmp_path,
        # Never let a developer .env or secret file point tests at object storage.
        storage_backend="local",
        static_dir=tmp_path / "no-spa",
        cors_origins=[],
        cache_url="memory://",
        cache_ttl_seconds=5,
        run_migrations=False,
        deepseek_api_key=None,
        ai_summary_enabled=False,
        auto_summary_threshold=999,
        gzip_minimum_size=1,
        # Models come only from provider rows: the app would seed the bundled
        # local model's row, which is unreachable offline. ``app_client`` keeps
        # the offline hashing embedder while no embedding row is active.
        embedding_seed_enabled=False,
        cookie_secure=False,
        login_attempt_limit=100,
        ingest_worker_enabled=False,
        # Never let a developer .env point tests at a live broker.
        rabbitmq_enabled=False,
        # Tests create root through the setup form; the first-run auto-init has
        # its own tests that opt back in.
        root_auto_init=False,
        # Importing the shipped lore as ~2,500 story memories per app start is
        # too slow for every test; tests that need story memories insert them.
        story_memory_seed_enabled=False,
    )


class OfflineProviderProbe:
    """Default endpoint probe for every test app: succeeds without any I/O.

    Saving an AI endpoint runs a connection probe, so no test may reach the
    real factory. A test that exercises a failure installs its own fake on
    ``app.state.provider_probe``.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[int | None, str, str | None]] = []
        self.prompts: list[str | None] = []

    async def probe(
        self,
        config: ProviderConfig,
        *,
        model: str,
        reasoning_effort: str | None,
        prompt: str | None = None,
    ) -> ProbeOutcome:
        self.calls.append((config.row_id, model, reasoning_effort))
        self.prompts.append(prompt)
        return ProbeOutcome(ok=True, latency_ms=1, resolved_model=model)


TEST_EMBEDDING_MODEL = "apsor-hash-384"
TEST_EMBEDDING_DIMENSION = 384
_UNCONFIGURED = AiRuntime._unconfigured


def _offline_unconfigured(capability: ProviderCapability) -> ProviderConfig:
    """Test seam: an app with no active embedding row embeds offline by hashing.

    Production has no embedder until a row is active (models come only from
    rows). Tests keep the deterministic hashing embedder in that empty state so
    search and ingestion tests need no row, while every embedding row a test
    saves still replaces it exactly as a production row would.
    """
    if capability != "embedding":
        return _UNCONFIGURED(capability)
    return ProviderConfig(
        capability="embedding",
        provider="hashing",
        label="hashing",
        model=TEST_EMBEDDING_MODEL,
        base_url=None,
        api_key=None,
        dimension=TEST_EMBEDDING_DIMENSION,
        enabled=True,
        source="default",
    )


@contextmanager
def app_client(settings: Settings) -> Iterator[TestClient]:
    """Start the app and attach an ingestion worker as a test seam.

    The API no longer builds an ingestion worker unless the opt-in dev mode is
    enabled. Tests that drive ingestion call ``client.app.state.ingest_worker``
    directly (``run_once`` / ``process_job``), so this attaches one built over
    the same process state, with environment defaults and no polling loop.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(AiRuntime, "_unconfigured", staticmethod(_offline_unconfigured))
        with _started_app(settings) as test_client:
            yield test_client


@contextmanager
def _started_app(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as test_client:
        state = test_client.app.state
        state.provider_probe = OfflineProviderProbe()
        worker = test_client.portal.call(
            partial(build_state_ingest_worker, state, settings, load_config=False)
        )
        state.ingest_worker = worker
        try:
            yield test_client
        finally:
            worker.close()


@pytest.fixture
def anonymous_client(settings: Settings) -> Iterator[TestClient]:
    """A TestClient with no owner account and no session."""
    with app_client(settings) as test_client:
        yield test_client


@pytest.fixture
def client(anonymous_client: TestClient) -> Iterator[TestClient]:
    """A TestClient with the bootstrap root account created and signed in."""
    response = anonymous_client.post(
        "/api/v1/auth/setup",
        json={
            "username": OWNER_USERNAME,
            "password": OWNER_PASSWORD,
            "confirm_password": OWNER_PASSWORD,
        },
    )
    assert response.status_code == 201, response.text
    yield anonymous_client


@pytest.fixture
def root_account(client: TestClient) -> UserClient:
    """The bootstrap root identity and its signed-in client."""
    response = client.get("/api/v1/auth/me")
    assert response.status_code == 200, response.text
    body = response.json()
    _require(body["role"] == "root", "the bootstrap account must have role='root'")
    return UserClient(
        client=client,
        user_id=int(body["user_id"]),
        username=str(body["username"]),
        display_name=str(body["display_name"] or body["username"]),
        role=str(body["role"]),
        password=OWNER_PASSWORD,
    )


@pytest.fixture
def client_factory(settings: Settings) -> Iterator[Callable[[], TestClient]]:
    """Create independent anonymous clients, each with its own app and cookies."""
    with ExitStack() as stack:

        def create() -> TestClient:
            return stack.enter_context(app_client(settings))

        yield create


def _insert_user(
    engine: Engine,
    *,
    username: str,
    display_name: str,
    password_hash: str,
    created_by_user_id: int,
    must_change_password: bool,
) -> int:
    """Insert one normal user as the owner; the request path stays RLS-scoped."""
    with engine.begin() as connection:
        return int(
            connection.execute(
                text(
                    "INSERT INTO app_user ("
                    "username, display_name, password_hash, role, is_active, "
                    "must_change_password, created_by_user_id, created_at, updated_at"
                    ") VALUES ("
                    ":username, :display_name, :password_hash, 'user', true, "
                    ":must_change_password, :created_by_user_id, now(), now()"
                    ") RETURNING id"
                ),
                {
                    "username": username,
                    "display_name": display_name,
                    "password_hash": password_hash,
                    "must_change_password": must_change_password,
                    "created_by_user_id": created_by_user_id,
                },
            ).scalar_one()
        )


@pytest.fixture
def user_client_factory(
    settings: Settings,
    owner_engine: Engine,
    root_account: UserClient,
) -> Iterator[Callable[..., UserClient]]:
    """Create normal accounts and return independently signed-in clients.

    Users are inserted as fixture data because account-management routes are a
    separate feature under test; login, session cookies, and password changes
    still go through the public API. Set ``must_change_password=True`` with
    ``complete_password_change=False`` to keep the forced-change state.
    """
    numbers = count(1)
    stack = ExitStack()

    def create(
        username: str | None = None,
        *,
        display_name: str | None = None,
        password: str = USER_PASSWORD,
        must_change_password: bool = False,
        complete_password_change: bool = True,
    ) -> UserClient:
        number = next(numbers)
        normalized_username = AuthDomain.normalize_username(username or f"member{number}")
        if not AuthDomain.is_valid_username(normalized_username):
            raise ValueError(f"Invalid test username: {normalized_username!r}")
        if not AuthDomain.is_valid_password(password):
            raise ValueError("Test user password must satisfy the authentication policy")

        resolved_display_name = (display_name or f"Member {number}").strip()
        if not resolved_display_name or len(resolved_display_name) > 80:
            raise ValueError("Test user display name must contain between 1 and 80 characters")

        user_id = _insert_user(
            owner_engine,
            username=normalized_username,
            display_name=resolved_display_name,
            password_hash=Argon2PasswordHasher().hash(password),
            created_by_user_id=root_account.user_id,
            must_change_password=must_change_password,
        )

        test_client = stack.enter_context(app_client(settings))
        login = test_client.post(
            "/api/v1/auth/login",
            json={"username": normalized_username, "password": password},
        )
        _require(login.status_code == 200, f"test user login failed: {login.text}")

        if must_change_password and complete_password_change:
            changed = test_client.post(
                "/api/v1/auth/password",
                json={
                    "current_password": password,
                    "new_password": password,
                    "confirm_password": password,
                },
            )
            _require(changed.status_code == 204, f"forced password change failed: {changed.text}")

        return UserClient(
            client=test_client,
            user_id=user_id,
            username=normalized_username,
            display_name=resolved_display_name,
            role="user",
            password=password,
        )

    try:
        yield create
    finally:
        stack.close()
