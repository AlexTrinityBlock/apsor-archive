# Backend Tests — Agent Guide

`backend/tests/` is the integration safety net for the public FastAPI behavior. Tests exercise the app through `TestClient`, a disposable PostgreSQL schema, and injected fakes for every external provider.

## Purpose

Prove HTTP contracts, persistence behavior, transaction boundaries, and error envelopes without calling a live archive, model provider, embedding service, or web API. The suite is intentionally small and behavioral rather than a mirror of every implementation function.

## Architecture

- The suite runs in parallel under pytest-xdist (`addopts = -n auto --dist loadgroup` in `pyproject.toml`); every worker process owns a whole database, so tests never share tables. `test_database` is a session fixture. The first worker of a run creates the run's template database on the local development PostgreSQL instance (`127.0.0.1`, port `APSOR_TEST_DATABASE_PORT`, default `55432`; the image must include pgvector), drops and recreates its public schema, runs `alembic upgrade head` as the owning login, and verifies the `apsor_app` role, grants, RLS flags, and policies, all under an advisory lock; each worker then clones its own database with `CREATE DATABASE ... TEMPLATE`, sets `synchronous_commit = off` on it (crash durability only), verifies it again, and drops it at session end. `Base.metadata.create_all` is deliberately not used: it cannot reproduce the role or policies requests depend on.
- Database names are `<prefix>_<run id>_<gwN|main|tpl>_test`; the prefix comes from `APSOR_TEST_DATABASE_NAME` (default `apsor_archive_test`, must end with `_test`). The controlling process (the xdist controller, or a serial `-n 0` run) holds a session advisory lock in the `postgres` database for the whole run, drops the run's databases at exit, and at start drops the databases of any run whose lock is no longer held. Concurrent runs on one cluster therefore never share or drop each other's databases.
- The suite therefore executes the migration upgrade chain, but not a downgrade. Validate downgrade separately against development PostgreSQL.
- `clean_database` is autouse and runs before every test. The first reset of a worker truncates every classified application table with `RESTART IDENTITY CASCADE`, resets `agent_commit_seq`, reseeds the four default system-prompt sections and the companion world, and records a baseline: a fingerprint of the seeded tables' live tuple versions (`ctid`, `xmin`) and every sequence position. Later resets delete only the non-empty unseeded tables (with `session_replication_role = replica`, so triggers and FK checks are skipped while everything is emptied) and restore every sequence to the baseline; if a test touched a seeded table the fingerprint differs and the full truncate-and-reseed runs again. The resulting state is the same as a full truncate. The cheap path needs a superuser owner login; with a BYPASSRLS-only login every reset is a full truncate.
- `settings` points at the test database, a per-test temporary data directory, a memory cache, no SPA directory, no external AI, no R2 storage, and no lifespan ingestion worker. In-app migrations are disabled because the fixture already ran Alembic.
- Every client is built by `app_client(settings)`, which starts the production app and attaches an `ingest_worker` (environment defaults, no polling loop) to `app.state`. Ingestion tests drive it directly with `client.portal.call(client.app.state.ingest_worker.run_once)` or `.process_job(job_id)`.
- `anonymous_client` starts a clean app. `client` additionally creates the bootstrap root account and keeps its session cookie. `root_account` exposes that identity; `client_factory` / `user_client_factory` create independent cookie jars and normal accounts, optionally keeping `must_change_password=true` or completing the forced change. Most tests use `client`; auth-boundary tests use `anonymous_client`.
- The app factory is still the production `create_app`; only dependencies/resources are substituted. Fake seams are installed on `client.app.state`, not by patching transport internals.
- Provider seams are installed on `client.app.state` when a test needs them: `agent_chat_generator` uses `FakeChatGenerator`, `provider_tester` uses a deterministic probe, `vision_extractor` uses a fake vision adapter, and `web_research_service` uses a local fake. No DeepSeek/OpenAI/Anthropic/Tavily/Exa request is made.
- `owner_engine` is the privileged migration/reset/fixture connection. `rls_connection(...)` opens a rollback-only `apsor_app` transaction with optional `app.user_id` / `app.user_role`; use it for direct-SQL RLS proof instead of querying as the owner.
- Tests use fixed aware timestamps and API helpers where practical. Assertions favor HTTP status, parsed JSON, stable `error` codes, entry ordering, lineage, and persisted effects over exact human-readable detail strings.
- `pyproject.toml` sets `filterwarnings = ["error"]` and strict markers. A new warning fails the test; do not silence warnings globally.

## Key files

- `conftest.py` — per-run template and per-worker database lifecycle, role/grant/policy verification, reset, root/user fixtures, RLS connection helper.
- `helpers.py` — `create_text`, `create_memory`, and `build_pptx_deck` fixtures through the public API.
- `test_agent.py` — transcript replay, tools, SSE events, retry, compaction, fork, approval, page context, saved questions, web tools, cache usage.
- `test_multi_user.py` — account lifecycle, forced password change, root-only routes, private-archive isolation, per-account prompts, direct-SQL RLS, checkpoint reapplication.
- `test_file_library.py` — upload/text ingestion, paths, versions, folders, move/copy, async jobs, image fallback, R2 adapter safety.
- `test_markdown_update.py` — optimistic version updates, historical/deleted 404s, schema limits.
- `test_versions.py` — lineage, current-only search, soft-delete visibility.
- `test_memories.py`, `test_search.py`, `test_summaries.py`, `test_timeline.py` — retrieval and memory behavior.
- `test_system.py` — auth/session, health, gzip, cache invalidation, provider registry.
- `test_system_prompt.py` — seeded sections, ordering, CRUD, frozen conversations, cache scope.
- `test_errors.py` — shared validation envelope and fail-closed agent configuration.
- `test_worker_entrypoint.py` — worker opt-in default, in-API dev mode lifecycle, and `worker --once`.
- The list above is representative. Newer areas have their own modules: ingest dispatch/progress/re-ingest, usage quotas, provider chains/fallbacks/notices, model assignments and probes, reasoning/context budgets, vision, web research, and chat attachments.

## Conventions

- Use only the generated disposable test databases. `conftest.py` creates and drops them; never repoint it at the live archive or put production data in reach.
- Tests within one worker run one after another on that worker's database, so a test may assume it is alone in its database. Never assume anything about another worker: no fixed ports, fixed paths outside `tmp_path`, or cluster-wide objects (roles, other databases) changed by a test. A test that genuinely needs one of these must be pinned with `@pytest.mark.xdist_group("name")` so its group runs on one worker. Use `-n 0` to debug in one process.
- Exercise behavior through the public API with `TestClient`. Use direct SQL only for fixture setup or to verify a persistence invariant that the API cannot expose. For RLS proof, use `rls_connection` and let it roll back.
- Add a new application table to the correct `PRIVATE_TABLES` / `GLOBAL_TABLES` / `AUTH_TABLES` classification in `conftest.py`; the fixture compares the live catalog with that set and fails on drift. The reset is derived from the catalog, so a new table cannot silently leak state. A new seeded table must be added to the fixture seed (`_seed_table_names`) so the reset reseeds it.
- A new private table must arrive with `user_id`, owner-safe composite lineage foreign keys, grants, and an RLS policy in the same migration, plus a test that touches it. A new global config table needs read-all/root-write policies.
- Inject every external capability through the documented `app.state` seams or a dependency override. Never make a test depend on credentials, network access, provider availability, or R2.
- If a test changes schema metadata, add/verify the corresponding Alembic migration outside this suite. The fixture runs the upgrade chain, but it does not replace a downgrade check.
- Keep the four system-prompt seeds in the fixture path aligned with migration seed data. Tests that need different prompt rows should create/edit them through the API.
- Freeze or pass explicit time values for time-sensitive behavior. Use `tmp_path`/the settings fixture for files; never write into `backend/data`.
- Assert stable status/code contracts and durable rows. Avoid asserting incidental log text, stack traces, or provider wording.
- When adding coverage, extend the matching test module rather than creating a second suite with duplicate fixtures. Keep focused tests readable and independent.
- Do not hard-code historical test counts from the README; coverage evolves. The authoritative test list is the files under `backend/tests/`.

## Verification

```bash
# From the repository root: start the disposable local PostgreSQL dependency
docker compose -f docker-compose.dev.yml up -d --wait

cd backend
PYTHONUNBUFFERED=1 uv run pytest -q        # parallel: one database per xdist worker
uv run pytest -q tests/test_agent.py
uv run pytest -q -n 0 tests/test_agent.py  # serial, one process, for debugging
uv run ruff check . && uv run mypy app script && uv run lint-imports
```

Frontend unit tests (`bun test` in `frontend/`) are a separate suite; `make test` runs both.

The full suite must pass both in parallel and serially (`-n 0`) with warnings treated as errors. Missing PostgreSQL, failed schema setup, or a real provider call is a test-environment failure, not a reason to weaken the suite.

## Related guides

- [Parent](../AGENTS.md)
- [Application package](../app/AGENTS.md)
- [Agent slice](../app/module/agent/AGENTS.md)
- [Knowledge slice](../app/module/knowledge/AGENTS.md)
