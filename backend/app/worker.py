"""Dedicated durable-ingestion worker process.

Run ``python -m app.worker`` (or ``apsor-archive worker`` / ``make worker``) as
its own service; this is the supported way to drain ingestion. The API only
enqueues jobs and publishes wake-ups unless ``APSOR_INGEST_WORKER_ENABLED=true``
opts it into a single-process development mode. Both modes share the same
PostgreSQL job queue and lease, so either can drain a queue left by the other.

The loop polls immediately, processes every claimable job without sleeping,
and waits ``APSOR_INGEST_POLL_SECONDS`` (one second by default) only when the
queue is empty. The same process also runs the one-time chat-upload backfill,
which moves the retired temporary chat images into their owners' archives and
then stops. SIGINT/SIGTERM stop every loop gracefully.

At most ``APSOR_INGEST_MAX_IN_FLIGHT_JOBS`` jobs run concurrently, and their
parsing/chunking work is capped by a shared ``ThreadPoolExecutor`` sized by
``APSOR_INGEST_EXTRACT_WORKERS`` (two by default). Embedding has a separate
shared async semaphore ``APSOR_INGEST_EMBEDDING_CONCURRENCY`` (six by
default). Pure-Python CPU-bound work can later move to a process pool; the job,
lease, and progress contracts do not depend on the executor type.

Only this process backfills WebP thumbnails for files that predate them
(``APSOR_THUMBNAIL_BACKFILL_ENABLED``) and fills in chunk embeddings left
pending by provider outages, billing or quota failures, or a spent account
allowance (``APSOR_EMBEDDING_BACKFILL_ENABLED``); it also re-embeds every chunk
written by another embedding model after a model change and keeps the pgvector
HNSW index in step with the vector search settings. The API never starts those
loops.
"""

import argparse
import asyncio
import logging
import signal
from collections.abc import Sequence

from starlette.datastructures import State

from app.bootstrap import build_background_services, close_process_state, open_process_state
from app.infrastructure.config.settings import Settings, get_settings
from app.infrastructure.database.migrations import upgrade_to_head
from app.infrastructure.logger.logging import configure_logging
from app.module.knowledge.dependencies import build_page_reindexer, build_recontextualizer
from app.module.knowledge.service.page_reindex_service import PageReindexSummary
from app.module.knowledge.service.recontextualize_service import RecontextualizeSummary

logger = logging.getLogger(__name__)


def _install_signal_handlers(stop_event: asyncio.Event) -> None:
    """Stop the polling loop cleanly when the container is asked to exit."""
    loop = asyncio.get_running_loop()
    for signum in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(signum, stop_event.set)
        except (NotImplementedError, RuntimeError):
            # Windows event loops and some test harnesses do not support this.
            logger.debug("Signal handler for %s is unavailable", signum)


async def run_worker(settings: Settings, *, once: bool = False) -> None:
    """Own the worker's database, cache, storage, and AI runtime resources."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if settings.run_migrations:
        await asyncio.to_thread(upgrade_to_head, settings.direct_database_url)
    # Alembic's alembic.ini logging config resets the root logger to WARNING.
    # Configure application logging after the migration so worker job logs
    # remain visible.
    configure_logging(debug=settings.debug)

    state = State()
    try:
        await open_process_state(state, settings)
        services = await build_background_services(state, settings)
        try:
            stop_event = asyncio.Event()
            _install_signal_handlers(stop_event)
            if once:
                moved = sum((await services.chat_upload_backfill.run_once()).values())
                history_batch = await services.history_indexer.run_once()
                # Downloads first, so their ingest jobs are drained below.
                downloads = (
                    await services.url_downloads.drain()
                    if services.url_downloads is not None
                    else 0
                )
                processed = await services.worker.run_once()
                if services.url_downloads is not None:
                    await services.url_downloads.maintain()
                thumbnails = (
                    (await services.thumbnail_backfill.run_once()).processed
                    if services.thumbnail_backfill is not None
                    else 0
                )
                life_stories = (
                    await services.life_stories.drain() if services.life_stories is not None else 0
                )
                embeddings = (
                    (await services.embedding_backfill.run_once()).embedded
                    if services.embedding_backfill is not None
                    else 0
                )
                if services.window_reindex is not None:
                    await services.window_reindex.run_once()
                rebuilds = (
                    await services.file_index_rebuild.drain()
                    if services.file_index_rebuild is not None
                    else 0
                )
                cleanups = (
                    await services.storage_cleanup.drain()
                    if services.storage_cleanup is not None
                    else 0
                )
                if services.chunk_range_backfill is not None:
                    await services.chunk_range_backfill.run_once()
                if services.vector_maintenance is not None:
                    await services.vector_maintenance.drain()
                wakeups = len(await services.wakeups.drain()) if services.wakeups is not None else 0
                schedules = (
                    len(await services.schedules.drain()) if services.schedules is not None else 0
                )
                headless_runs = (
                    await services.headless_runs.drain()
                    if services.headless_runs is not None
                    else 0
                )
                logger.info(
                    "Worker --once finished; rebuild_jobs=%s processed=%s "
                    "chat_uploads_backfilled=%s history_examined=%s history_indexed=%s "
                    "thumbnails=%s life_stories=%s embeddings_backfilled=%s storage_cleanups=%s "
                    "url_downloads=%s wakeups=%s schedules=%s headless_runs=%s",
                    rebuilds,
                    processed,
                    moved,
                    history_batch.examined,
                    history_batch.indexed,
                    thumbnails,
                    life_stories,
                    embeddings,
                    cleanups,
                    downloads,
                    wakeups,
                    schedules,
                    headless_runs,
                )
            else:
                services.start_side_loops(settings, stop_event)
                services.start_thumbnail_backfill(stop_event)
                services.start_life_stories(stop_event)
                services.start_embedding_backfill(stop_event)
                services.start_file_index_rebuild(stop_event)
                services.start_window_reindex(stop_event)
                services.start_storage_cleanup(stop_event)
                services.start_url_downloads(stop_event)
                services.start_agent_wakeups(stop_event)
                services.start_chunk_range_backfill(stop_event)
                services.start_vector_maintenance(stop_event)
                await services.worker.run_forever(stop_event)
        finally:
            await services.stop()
    finally:
        await close_process_state(state)


async def run_recontextualize(
    settings: Settings,
    *,
    user_id: int | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> RecontextualizeSummary | int:
    """Fill missing contextual-retrieval contexts on current file chunks.

    Explicit and operator-run only; it never starts with the worker. It uses
    each account's auxiliary chat model and embedding allowance, touches only
    current file chunks whose ``context`` is NULL, and re-embeds just those.
    Returns the candidate file count for a dry run.
    """
    configure_logging(debug=settings.debug)
    state = State()
    try:
        await open_process_state(state, settings)
        runner = build_recontextualizer(
            state,
            state.db,
            user_id=user_id,
            limit=limit,
        )
        if dry_run:
            return await runner.count_files()
        return await runner.run()
    finally:
        await close_process_state(state)


def recontextualize_main(argv: Sequence[str] | None = None) -> None:
    """``apsor-archive recontextualize [--user ID] [--limit N] [--dry-run]``."""
    parser = argparse.ArgumentParser(
        prog="apsor-archive recontextualize",
        description=(
            "Generate contextual-retrieval contexts for current file chunks "
            "that have none, and re-embed those chunks."
        ),
    )
    parser.add_argument("--user", type=int, default=None, help="Limit to one account id.")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process at most N files in this run.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count the files that would be processed, then exit.",
    )
    arguments = parser.parse_args(argv)
    outcome = asyncio.run(
        run_recontextualize(
            get_settings(),
            user_id=arguments.user,
            limit=arguments.limit,
            dry_run=bool(arguments.dry_run),
        )
    )
    if isinstance(outcome, int):
        print(f"recontextualize_candidate_files={outcome}")
        return
    print(
        f"recontextualize owners={outcome.owners} files={outcome.files} "
        f"chunks_updated={outcome.chunks_updated} "
        f"chunks_without_context={outcome.chunks_without_context}"
    )


async def run_reindex_pages(
    settings: Settings,
    *,
    user_id: int | None = None,
    limit: int | None = None,
    dry_run: bool = False,
) -> PageReindexSummary | int:
    """Enqueue page re-index jobs for current PDF, DOCX, and PPTX files.

    Explicit and operator-run only. It only writes durable re-ingest jobs;
    the worker re-extracts, re-chunks with pages, and re-embeds each file under
    the account's usual allowances. Returns the candidate count for a dry run.
    """
    configure_logging(debug=settings.debug)
    state = State()
    try:
        await open_process_state(state, settings)
        runner = build_page_reindexer(state.db, user_id=user_id, limit=limit)
        if dry_run:
            return await runner.count_files()
        return await runner.run()
    finally:
        await close_process_state(state)


def reindex_pages_main(argv: Sequence[str] | None = None) -> None:
    """``apsor-archive reindex-pages [--user ID] [--limit N] [--dry-run]``."""
    parser = argparse.ArgumentParser(
        prog="apsor-archive reindex-pages",
        description=(
            "Queue a re-ingest of every current PDF, DOCX, and PPTX file whose "
            "chunks have no page numbers yet. The worker re-extracts, re-chunks, "
            "and re-embeds each one (vision and embedding usage apply). Files "
            "that already had a page re-index job are never queued again."
        ),
    )
    parser.add_argument("--user", type=int, default=None, help="Limit to one account id.")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Queue at most N files in this run.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Count the files that would be queued, then exit.",
    )
    arguments = parser.parse_args(argv)
    outcome = asyncio.run(
        run_reindex_pages(
            get_settings(),
            user_id=arguments.user,
            limit=arguments.limit,
            dry_run=bool(arguments.dry_run),
        )
    )
    if isinstance(outcome, int):
        print(f"reindex_pages_candidate_files={outcome}")
        return
    print(f"reindex_pages owners={outcome.owners} jobs_enqueued={outcome.jobs_enqueued}")


def main(argv: Sequence[str] | None = None) -> None:
    """Parse CLI flags and run the worker until it is stopped."""
    parser = argparse.ArgumentParser(description="Run the Apsor Archive ingestion worker.")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Process at most one queued job, then exit.",
    )
    arguments = parser.parse_args(argv)
    try:
        asyncio.run(run_worker(get_settings(), once=arguments.once))
    except KeyboardInterrupt:
        logger.info("Ingestion worker interrupted")


if __name__ == "__main__":
    main()
