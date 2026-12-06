# backend/ — Agent Guide

The backend owns the HTTP API, authentication, PostgreSQL persistence, durable ingestion, retrieval, AI provider adapters, and the persistent archive agent. `backend/README.md` is the detailed contract; this guide explains where code belongs and which rules must survive changes.

## Purpose

Serve the Apsor Archive API and the committed SPA, process asynchronous ingest jobs, and expose the archive and agent behavior through one stable `application/json` and `text/event-stream` contract.

## Architecture

- `app/main.py` builds the FastAPI application. Its lifespan calls `app/bootstrap.py` to create the database, cache, progress bus, storage router, secret cipher, provider-error notices, and AI runtime; it also owns the RabbitMQ dispatch publisher, recovers incomplete agent runs, and optionally runs Alembic migrations. `app/worker.py` builds the same process state and runs the background loops.
- The API is versioned at `/api/v1`. Auth, health, and SPA assets are public; knowledge and prompt routers are mounted behind `require_authenticated`. The agent and ingest-progress routers stream SSE, so they are mounted behind `require_stateless_authenticated`, which authenticates without holding the request session for the stream's lifetime. Account management and global configuration routers additionally require `role='root'`.
- The codebase is organized as vertical slices under `app/module/`: `auth`, `knowledge`, `agent`, `prompt`, `web_research`, and `mcp` (per-account remote MCP servers: the client in `app/infrastructure/mcp/` is the official MCP Python SDK (`mcp`) running on our own pinned, guarded `httpx2` client from `net_guard.py`; never hand-roll a protocol step the SDK provides, and the agent reaches the slice only through `agent/protocol/mcp_protocol.py`, wired in `agent/dependencies.py`). Each slice owns its router, service, repository, protocol, domain, schema, exception, and model layers as needed. Account listing/create/disable/enable/reset live in the auth slice's account router/service.
- A normal request flows router → service → repository. Routers translate HTTP; services make decisions and coordinate transactions; repositories contain SQL and do not own business rules. Every private repository method takes the acting `user_id` explicitly or captures it in the repository instance.
- `app/module/*/dependencies.py` is each slice's composition root. It builds repositories, services, caches, provider clients, and worker helpers, and is the place to inject test seams. `app/dependency/` contains dependencies shared across slices: `get_current_user`, `require_authenticated`, `require_stateless_authenticated`, and `require_root`. Cross-slice wiring happens only in a `dependencies.py` or the entrypoint tier (`main.py`, `worker.py`, `bootstrap.py`).
- Adapters live in `app/infrastructure/`: async SQLAlchemy sessions and RLS context, Alembic runner, Valkey-compatible cache, local and R2 original-byte storage, DeepSeek/OpenAI-compatible/Anthropic chat and vision clients (Anthropic through the official `anthropic` SDK, `max_retries=0`; DeepSeek and OpenAI-compatible chat, vision, and embedding calls go through the official `openai` SDK built in `infrastructure/ai/openai_sdk.py` with `max_retries=0`; never hand-roll an HTTP or SSE client for them), embeddings (HTTP, including the default local model service and its a8m override, and the offline signed-hashing embedder, a weak code default), the RabbitMQ dispatch publisher/consumer (`queue/rabbitmq.py`), security primitives, DeepSeek/Tavily/Exa web access (Tavily through the official `tavily-python` SDK's `AsyncTavilyClient`, handed our own `httpx.AsyncClient` whose hooks enforce the header allowlist, byte caps, timeout, and error mapping; Exa through the official `exa-py` SDK's `AsyncExa` with the key, base URL, and timeout passed explicitly; `AsyncExa` builds its own httpx client, so Exa replies are bounded by the documented `num_results`/highlights and `text.max_characters` request parameters plus the web cache and paging, not by a client byte cap), and logging. MCP tool arguments are checked with the official `jsonschema` validator built on an empty `referencing.Registry`, so a `$ref` is never fetched; the class is `jsonschema.validators.extend`ed so regex keywords never run on the event loop (`pattern`, `patternProperties`, `unevaluatedProperties` skipped, `additionalProperties` against `properties` only and not at all beside `patternProperties`, no format checker), every keyword, every error, and the size of the values compared or reported are metered against a work budget, and `required`/`enum`/`const` errors never quote a value; arguments with an array over 100 items or an exhausted budget go to the server unchecked, and the check runs outside the store transaction.
- AI is selected per capability through `AiRuntime` (`chat`, `embedding`, `web_search`, `web_fetch`). Database provider rows override environment defaults; secrets are encrypted with Fernet and never serialized back to clients. Chat is additionally per account: `app_user` holds only the primary/auxiliary endpoint row ids, their optional explicit backup row ids (`chat_backup_provider_config_id` / `aux_backup_provider_config_id`), and optional budgets. The model and reasoning effort always come from the endpoint row, resolved by exact row id with no implicit chat fallback; the backup is the only failover, wrapped by `FallbackTextGenerator` in `infrastructure/ai/user_models.py`. Saving a chat endpoint runs its connection test first and persists only on success. Provider rows stay global root-write configuration, and a shared endpoint key rotates for every assigned account.
- PostgreSQL is authoritative. Alembic owns the schema and enables `pg_trgm`. The request session commits once on successful exit and rolls back on any exception. It starts as `apsor_app` with no user context; authentication sets `app.user_id` / `app.user_role` on the same transaction.
- Every private table is protected by forced row-level security. The runtime connects with the owning login but every request or scoped worker transaction that touches private data runs `SET LOCAL ROLE apsor_app` and sets the transaction-local context through the session helpers. The owner connection is reserved for explicit worker claim/recovery maintenance and maintenance-only owner-id enumeration; it must never read another account's archive content.
- Durable ingestion uses `file_ingest_job` plus `SELECT ... FOR UPDATE SKIP LOCKED`. The dedicated `apsor-archive worker` process (`make worker`) owns the queue, the RabbitMQ consumer, the chat-image cleanup sweep, and the conversation-history indexer. The API only enqueues jobs and publishes RabbitMQ wake-ups; RabbitMQ is an optional latency hint and PostgreSQL stays the only job ledger. `APSOR_INGEST_WORKER_ENABLED=true` (default `false`) is an opt-in single-process development mode that runs the same loops in the API lifespan. The worker claims across accounts with a maintenance session, then processes each job inside the owner's `user_session`. The deprecated synchronous `POST /files` (`uploadFile`) and `POST /files/text` still extract or embed inside the request; clients should use `uploadFileAsync`.
- Agent SSE and tool calls use a scoped `user_session` rather than the request session, so a stream does not pin a database connection and never loses the owner's RLS context. Runtime settings are loaded as immutable snapshots in short-lived system sessions.
- Every domain exception is registered with `ExceptionRegistry`. Unexpected exceptions still become the shared JSON envelope; request validation becomes `400 invalid_request`, not FastAPI's default 422.

## Key files

- `app/main.py` — application factory, lifespan resources, middleware, router mounting, SPA fallback.
- `app/cli.py` / `app/worker.py` — `apsor-archive` API and worker entrypoints.
- `app/root_cli.py` — host-side `reset-root-password`, `init-root`, and `show-initial-root-password` commands; first-run root auto-init lives in `module/auth/dependencies.py` and is called from `bootstrap.py`.
- `app/bootstrap.py` — process state and background loops shared by the API lifespan and the worker.
- `app/dependency/auth.py` — authenticated, stateless (SSE), and root-only guards used by protected routers.
- `app/infrastructure/database/session.py` — engine, session factory, RLS helpers (`public_session`, `user_session`, `system_session`, `maintenance_session`, `commit_and_reapply`), and the request transaction boundary.
- `app/infrastructure/config/settings.py` — all `APSOR_*` settings, storage backend selection, and local env-file loading.
- `app/infrastructure/files/` — local/R2 storage adapters, router, and provider-safe errors.
- `script/` — operational entrypoints: OpenAPI export, storage and chat-attachment migrations, and the Wikipedia sample ingester.
- `app/infrastructure/ai/runtime.py` — four-capability provider snapshot and reload behavior.
- `app/shared/exception/registry.py` — global error and validation envelope.
- `app/module/auth/router/account_router.py` — root-only account management.
- `app/module/*/dependencies.py` — per-slice assembly roots.
- `alembic/versions/` — ordered schema history; never treat model metadata as migration proof.
- `tests/conftest.py` — migrated disposable PostgreSQL test database, RLS verification, and deterministic root/user fixtures.

## Conventions

- Add behavior to the owning slice. Do not put business logic in `main.py`, `app/dependency/`, or a shared utility module merely to avoid a slice boundary.
- Depend on protocols for adapters and repositories where the slice defines one. Keep concrete SQLAlchemy repositories behind the service boundary; do not import another slice's repository or service into a router.
- Do not commit inside request-scoped repositories or services. Flush when later logic needs an identity; let `get_db_session` own the commit/rollback. Long-lived workflows may use their own explicit session/transaction boundary.
- Use the scoped session helpers, never `session_factory()` directly for private data. `public_session()` is for auth status/setup/login/logout and health; `user_session(user_id, role)` for authenticated services, agent tools, and worker job work; `system_session()` for global config reads/writes. `maintenance_session()` is only for worker claim/stale recovery, agent startup recovery, and maintenance-only cross-user enumeration that returns owner ids rather than archive content (for example the global embedding reindex). Ordinary request paths must never use it, and any workflow that gets an owner id must switch to that owner's `user_session` before reading or writing private rows.
- `SET LOCAL ROLE` and `set_config(..., true)` end at the transaction boundary. A bare `session.commit()` inside a scoped workflow silently returns the connection to the owning login and bypasses RLS. Use `commit_and_reapply(session, user_id, role)` for every mid-workflow checkpoint.
- A repository constructed for one account must never be reused for another. `AgentRepository` and short-session repositories capture `user_id`; the SSE stream re-applies it to every later transaction. Cache keys and cache versions for private data include `user_id`.
- Root checks are defense in depth, not the data boundary. Root-only routers must still call `require_root`, and private queries must still be owner-scoped even when the caller is root.
- Read-only sharing is the owner-granted cross-account exception. `file_share` rows (owner `user_id`, `recipient_user_id`, a file id or a folder id plus its trigger-maintained `folder_path`, fixed `read` permission) are managed under `file_share_owner` and readable by the recipient under `file_share_recipient_read`. The recipient reads the owner's rows only through `SharedItemRepository`, which wraps each statement in `share_recipient_scope(session)` (`app.share_scope = 'recipient'`, cleared on exit) and repeats the owner, current/not-deleted, and subtree predicates in SQL; `file_share_read` and `folder_share_read` are SELECT-only and require that scope. Never add a share policy to `chunk`, memories, summaries, thumbnails, or conversations, never set the scope outside the shared-with-me service, and expose recipient paths relative to the shared root. `trg_folder_share_path` keeps `folder_path` in step with folder renames and `trg_file_share_version` moves a file share to the new current version.
- Story memories are the second shared read. Global `memory` rows with `subject = 'story'` and `user_id IS NULL`, and their ownerless `chunk` rows (`source_kind = 'story_memory'`), are readable by every signed-in account (`*_story_read`, SELECT) and writable only by root (`*_story_root_write`). `MemoryRepository(subject="agent")` reads `(subject='agent' AND user_id=<owner>) OR (subject='story' AND locale=<owner's story_locale>)`; `MemoryRepository()` (subject `user`) and every archive query keep filtering the owner and the archive kinds. `MemoryService` refuses any write that targets a story row (`StoryMemoryReadOnlyError`, `403 story_memory_read_only`); only `StoryMemoryService` (root system or admin session) writes them. `ChunkRepository(session, None)` scopes to story chunks (SQLAlchemy renders `== None` as `IS NULL`).
- The companion admin scope is the single root cross-account exception. `companion/router/companion_admin_router.py` depends on `get_companion_admin_service`, which runs `require_root` and then `apply_admin_scope(session, 'companion')`; RLS policies named `{table}_companion_admin` (and `_companion_admin_read`) open only companion tables to that scope. Never apply the scope outside the companion admin surface, never add it to an archive table, and log every full-text read of a generated story and every per-account write to `companion_admin_access_log`. List responses must not include story text.
- Keep route handlers thin: typed request/response schemas, explicit `operation_id`, stable status codes, and domain errors raised by services.
- Add a domain exception and register it in the slice's exception handler rather than returning ad-hoc JSON. Never leak provider stack traces, ciphertext, SQL, or secret values in responses.
- New configuration belongs in `Settings` with the `APSOR_` prefix. Seed defaults may come from the environment, but mutable runtime limits must have one database source of truth and validation that matches PostgreSQL constraints. R2 credentials are `SecretStr` values loaded from `.secrets/r2.env`; never log them or return them.
- Schema changes require an Alembic revision, deterministic constraint names, and both upgrade and downgrade validation. A new private table must also add `user_id`, composite owner-safe foreign keys, grants for `apsor_app`, and an RLS policy; a new global config table needs read-all/root-write policies. Register the table in `tests/conftest.py`.
- Use async I/O end to end. Blocking parsing, hashing, and file work belongs in the worker's bounded executor or `asyncio.to_thread`, not on the event loop. Storage writes go through the storage router so local and R2 rows can coexist during a migration.
- Any API contract change must regenerate the checked-in OpenAPI document and Orval client before the change is complete.
- Never run backend tests against a live archive. The integration suite creates and destroys the schema of a dedicated test database.

## Verification

```bash
# Start the local PostgreSQL/Valkey dependencies once
docker compose -f ../docker-compose.dev.yml up -d --wait

cd backend
uv sync
uv run alembic upgrade head
uv run ruff check .
uv run mypy app script
uv run lint-imports                     # architecture contracts in pyproject.toml
PYTHONUTF8=1 uv run bandit -q -r app script -c pyproject.toml
PYTHONUNBUFFERED=1 uv run pytest -q
uv run pip-audit                        # needs network; part of `make audit`
```

`mypy` runs with `ignore_missing_imports`, so it does not catch a stale first-party import after a module move; `lint-imports` and the test suite do. Keep the `ignore_imports` debt lists in `pyproject.toml` shrinking: remove an entry when its layering fix lands, and do not add one without a reason comment.

The suite runs in parallel by default (`addopts = -n auto --dist loadgroup`, pytest-xdist). Each run migrates one template database with `alembic upgrade head` and verifies the `apsor_app` role/grants/policies; every xdist worker clones its own database from it (`CREATE DATABASE ... TEMPLATE`), verifies it again, resets it before each test, and drops it at the end. Names are `<prefix>_<run id>_<gwN|main|tpl>_test`, where the prefix comes from `APSOR_TEST_DATABASE_NAME` (default `apsor_archive_test`, must end with `_test`), so concurrent runs and worktrees on one cluster never collide; a run also drops the databases of runs that died without cleaning up. `APSOR_TEST_DATABASE_PORT` selects another local pgvector cluster (default `55432`). Use `-n 0` to debug serially in one process. A test that must not share the machine with others can be pinned to one worker with `@pytest.mark.xdist_group("name")`. Warnings are errors. Migration downgrade is a separate check against a development database.

## Related guides

- [Parent](../AGENTS.md)
- [Application package](./app/AGENTS.md)
- [Tests](./tests/AGENTS.md)
