# Background Work and Supporting Services

**English** · [繁體中文](zh-TW/background-work.md) · [简体中文](zh-CN/background-work.md)

## What this is and why it exists

When you upload a 30-page PDF, the archive has a lot of slow work to do: read the pages (sometimes with a vision model), cut the text into pieces, ask an embedding model for a vector for each piece, draw a small preview picture, and write everything down. That can take from a few seconds to several minutes, and a web request should not hang that long, so the web server does only the quick part. It saves the original bytes, writes one row that says "please process this file", and answers at once. A second program, the **worker**, picks the row up and does the slow part.

That row is called a **job**. The set of jobs is the work queue, and it lives in PostgreSQL (the `file_ingest_job` table). PostgreSQL is the only place that remembers what work exists and how far it got. Two helper services make things faster, but neither one is ever the source of truth:

- **RabbitMQ** is an optional doorbell. It rings the worker the moment a job is queued so the worker does not have to wait for its next poll. If the doorbell is broken or missing, the worker simply checks the database every second.
- **Valkey** (a Redis-compatible in-memory store) is a disposable notebook. It holds caches and live progress messages. If it is wiped or unreachable, nothing is lost; things are just a little slower until it fills up again.

Besides ingestion, the worker runs a handful of small housekeeping loops (indexing conversation history, drawing thumbnails for old files, filling in missing embeddings, and so on). Each one is described below, together with how it stays inside one account's privacy boundary and what happens if the worker is killed in the middle.

Related documents: [architecture](./architecture.md), [configuration](./configuration.md), [features](./features.md), [security](./security.md), [chunks and retrieval](./chunks-and-retrieval.md), [storage](./storage.md).

## Contents

1. [The processes and who does what](#1-the-processes-and-who-does-what)
2. [The ingestion pipeline](#2-the-ingestion-pipeline)
3. [Re-ingest and text jobs](#3-re-ingest-and-text-jobs)
4. [Every loop the worker runs](#4-every-loop-the-worker-runs)
5. [Explicit maintenance commands](#5-explicit-maintenance-commands)
6. [Valkey](#6-valkey)
7. [RabbitMQ](#7-rabbitmq)
8. [The SVG sandbox](#8-the-svg-sandbox)
9. [Provider failures never fail ingestion](#9-provider-failures-never-fail-ingestion)
10. [Glossary](#10-glossary)

## 1. The processes and who does what

```text
 browser ──► API process (FastAPI) ──► PostgreSQL  (the ledger: jobs, files, chunks)
                │      │                   ▲
                │      └─ wake-up ──► RabbitMQ ─┐   (optional hint)
                │                               ▼
                └─ progress events ◄── Valkey ◄── worker process
                                (cache + pub/sub, disposable)
```

| Process | Job |
| --- | --- |
| API (`api` service) | Validates requests, stores original bytes, inserts job rows, publishes a RabbitMQ wake-up, relays progress over SSE. It never drains the queue by default. |
| Worker (`worker` service, `apsor-archive worker`, `make worker`; code in `backend/app/worker.py`) | Claims and runs jobs and runs every loop in section 4. |

`backend/app/bootstrap.py` builds the same resources (database, cache, progress bus, storage, secret cipher, AI runtime) for both processes. The worker then adds `BackgroundServices`, the set of loops.

**Single-process development mode.** With `APSOR_INGEST_WORKER_ENABLED=true` (default `false`) the API also runs the ingest loop, the RabbitMQ consumer, the chat-upload backfill, the history indexer, and the storage cleanup worker inside its own process (`backend/app/main.py`). The thumbnail, embedding, life-story, file-index-rebuild, window re-index, chunk-range, and vector maintenance loops are started only by the dedicated worker. Both modes use the same PostgreSQL queue and the same lease, so either one can finish a queue the other left behind.

`apsor-archive worker --once` runs each loop exactly once (a drain for the loops that have one) and exits; it is meant for tests and debugging.

### How a loop stays inside one account's privacy boundary

Every private table has forced row-level security (RLS: PostgreSQL itself refuses to show a row to a session that is not acting as its owner; see [security](./security.md)). The worker therefore follows one pattern everywhere:

1. A **maintenance session** is used only to find *ids* (job ids, file ids, owner ids). It never reads names, paths, or content.
2. All real work on an account's data happens inside that owner's `user_session(user_id, role)`, which sets `app.user_id` / `app.user_role` for the transaction.
3. A mid-job commit uses `commit_and_reapply`, because a bare `commit()` would silently return the connection to the owning login and drop the RLS context.
4. No database transaction is held open across a slow call to a model, an embedding provider, or storage.

The root-only storage cleanup worker is the one exception in style: it uses a root `system_session` for its own ledger and still purges each account inside that account's `user_session` (see [4.8](#48-storage-cleanup-worker)).

## 2. The ingestion pipeline

### 2.1 Job states

```text
queued ─► parsing ─► chunking ─► embedding ─► summarizing ─► ready
   ▲          │          │            │            │
   │          └──────────┴────────────┴────────────┴──► failed
   └─────────────── retry (failed jobs, bounded) / stale-lease requeue
```

`file_ingest_job.status` is one of `queued`, `parsing`, `chunking`, `embedding`, `summarizing`, `ready`, `failed` (`backend/app/module/knowledge/model/ingest_job_model.py`). `summarizing` is the final "publishing" step. A separate human-readable `stage` sentence is shown next to the progress bar.

Key columns: `source_kind` (`upload`, `text`, or `reingest`), `path`, `storage_key` / `storage_backend` (the payload; NULL for re-ingest), `attempts`, `attempt_token`, `target_file_id`, `base_file_id` / `base_known`, `source_file_id`, `reingest_mode`, `chunk_profile`, `error_code`, `error_detail`, and the progress fields below. A partial unique index allows only one active job per `(user_id, path)`, so two uploads of the same path cannot run at once.

### 2.2 Claiming and leases

The worker claims the oldest queued job with `SELECT ... FOR UPDATE SKIP LOCKED`: rows another worker has already locked are skipped instead of waited for, so two workers never take the same job. Claiming sets `status = parsing`, adds one to `attempts`, and writes a fresh random `attempt_token`.

- **The lease is the heartbeat.** While a job runs, a reporter writes progress about once a second and every write refreshes `updated_at`. A processing job whose `updated_at` is older than `APSOR_INGEST_JOB_STALE_SECONDS` (default 300 seconds) is considered abandoned.
- **The token is the fence.** Every progress write, checkpoint commit, and publish is conditional on the job still carrying this attempt's `attempt_token` (`owns_attempt` locks the row). An attempt that lost its lease (for example a worker that froze for ten minutes) changes nothing: it rolls back what it staged under its own token and stops (`IngestLeaseLostError`).
- **Stale recovery.** At worker start (`IngestWorker.startup`) and when a RabbitMQ message points at an expired lease, `requeue_stale` / `requeue_one` return abandoned jobs to `queued` and clear their token. Recovery does not consume a second attempt. A job whose `attempts` already reached `APSOR_INGEST_JOB_MAX_ATTEMPTS` (default 3) becomes `failed` with `error_code = ingest_worker_lost`, and its temporary payload is deleted. The half-staged file version of the interrupted attempt is discarded first, inside the owner's session.
- **Retry.** The owner can retry a failed job through the API; the attempt counter is not reset, so retries are bounded. A job that failed with `ingest_target_changed` can never be retried (see section 3).

Limits seeded from the environment and editable at runtime in `ingest_config`: poll interval (`APSOR_INGEST_POLL_SECONDS`, 1 s), concurrent jobs (`APSOR_INGEST_MAX_INFLIGHT_JOBS`, 2), extraction threads (`APSOR_INGEST_EXTRACT_WORKERS`, 2, a shared `ThreadPoolExecutor` for parsing and chunking), embedding concurrency (`APSOR_INGEST_EMBEDDING_CONCURRENCY`, 6, a shared semaphore), embedding batch size (16), and the per-file upload limit (`APSOR_MAX_UPLOAD_BYTES`, 100 MiB, read when each upload starts). See [configuration](./configuration.md).

The loop (`IngestWorker.run_forever`) claims jobs without sleeping while the queue has work and waits `poll_seconds` only when it is empty. On SIGINT/SIGTERM it stops claiming and lets claimed jobs finish. Provider settings are reloaded only between batches, so a key edit never changes the clients under a running job.

### 2.3 Staged rows, published atomically

A new version of a file must never appear half-built. So the worker writes everything for the new version as **staged** rows: a `file` row carrying a `staging_token`, and `chunk` rows with `is_current = false`. Search, the library, and the agent all ignore staged rows. Checkpoints commit the staged rows periodically (fenced by the token) so a crash can be cleaned up.

At the very end one short transaction, `FileService.publish_pending`, does the whole switch together: it marks the previous version non-current, marks the new file and its chunks current, creates the parent folder if needed, bumps the search-cache version, and sets the job to `ready`. If anything fails earlier, the staged rows are deleted (`discard_pending`, only rows still carrying a staging token, never a published version). The stored original of a *re-ingest* is shared with the live file, so failure and recovery never delete it.

### 2.4 Progress, live over SSE

While `parsing` or `chunking`, nullable `stage_done`, `stage_total`, and `stage_unit` say what is happening ("page 7 of 30", "chunk 12 of 40", a DOCX paragraph or row, a PPTX slide, a rendered PDF page). They are cleared at the embedding, publish, and terminal boundaries. Spreadsheet progress is coarse (per sheet). `chunks_total` / `chunks_embedded` track embedding.

Live progress is an optimisation:

1. Every committed update publishes a compact event on the Valkey channel `apsor:ingest:progress:{job_id}`. A publish has a one second timeout; a broker outage costs one missed UI update, never extraction time.
2. `GET /api/v1/files/ingest-jobs/{id}/events` streams events as Server-Sent Events (SSE), with a keep-alive every 15 seconds.
3. If Valkey is unavailable, the same endpoint falls back to one-second, owner-scoped database polling until the job is terminal. The JSON job endpoint is the durable fallback of the fallback.

## 3. Re-ingest and text jobs

All three `source_kind` values go through the same worker pipeline and the same staging and publish rules; they differ in where the bytes come from.

| `source_kind` | Created by | Payload |
| --- | --- | --- |
| `upload` | `uploadFileAsync` (and copies into the archive) | original bytes already stored under the job's `storage_key` |
| `text` | direct text, and the agent's `text_edit` tool | the exact UTF-8 text stored as a small temporary payload that the worker deletes afterwards |
| `reingest` | the owner's Re-ingest action, and `apsor-archive reindex-pages` | none: it reads the current file's original through the owner-scoped file service (`source_file_id`) |

**Re-ingest modes** (`reingest_mode`, set only on re-ingest rows). `vision` is the owner's explicit re-ingest and forces the vision pass with the current prompt (a NULL value on older rows means `vision`). `pages` is the page-number re-index: the file is extracted like a fresh upload (vision only when the normal rules ask for it, no vision provider required) so its chunks gain page numbers. Either way the new version is staged and published with `expected_current_file_id`: if a newer upload became current meanwhile, publication fails with `ingest_source_stale` and the newer file stays.

**Text jobs from `text_edit`.** The agent never writes bytes or rows itself; it enqueues an ordinary text job, so storage, chunking, embedding, versioning, and RLS are the normal ones. The details that make this safe:

- **Reserved file ids.** At enqueue time the job reserves the id of the version it will publish (`target_file_id`, unique per owner). The agent can therefore name the new file before its row exists, and the worker uses that id when it stages the version. If an earlier attempt already published the reserved id and then died before marking the job ready, the retry ends as done (`ReservedFileAlreadyPublishedError`) and never publishes the same text over a newer version.
- **Staging tokens per attempt.** Each attempt stages under its own `attempt_token`, so a second attempt can discard or publish only its own row.
- **The publish fence `ingest_target_changed`.** An upload or text job records which file was current at its path when it was queued (`base_file_id`, NULL when the path was free; `base_known` marks jobs that record it). At publish time, if a different file is current there now (something was moved onto the path) or the expected one is gone (it was moved away), the job fails with `ingest_target_changed` (HTTP 409 code) and cannot be retried: it would otherwise hide a moved file or silently lose an edit.
- **Per-account tree advisory lock.** An *advisory lock* is a named lock that PostgreSQL holds for a transaction without locking any table row. Each account has one tree lock. Every enqueue (and every retry) takes it **shared**; a move or rename takes it **exclusive** (tried for a few seconds, then it reports busy rather than queueing behind a long copy). A move therefore sees every job queued before it, and no job is queued while a move decides.
- **Per-path lock.** `text_edit` also takes a transaction-level advisory lock on `(user_id, path)` and refuses while a job for that path is still active, so two edits cannot both start from the same version.

## 4. Every loop the worker runs

`run_worker` in `backend/app/worker.py` starts these as concurrent tasks (names in the second column are the asyncio task names in `bootstrap.py`). Intervals are the defaults.

| Loop | Task name | Cadence | Where it can run |
| --- | --- | --- | --- |
| Ingestion | `ingest-worker` | continuous; `poll_seconds` (1 s) when idle | worker; API dev mode |
| RabbitMQ consumer | `ingest-rabbitmq-consumer` | event driven | worker; API dev mode |
| Chat upload backfill | `chat-upload-backfill` | at start; retried every 300 s only while a row waits, then stops | worker; API dev mode |
| Conversation history indexer | `conversation-history-indexer` | batches of 100 back to back; 30 s when idle | worker; API dev mode |
| Thumbnail backfill | `file-thumbnail-backfill` | batches of 50 back to back; 60 s when idle | worker only |
| Embedding backfill | `embedding-backfill` | batches of 32 back to back; 30 s when idle or breaker open | worker only |
| File index rebuild | `file-index-rebuild` | next job at once; 5 s poll when idle | worker only |
| Window re-index | `window-reindex` | every 300 s; file rebuilds queued at start, then at most daily | worker only |
| Storage cleanup | `storage-cleanup` | next job at once; 5 s poll when idle | worker; API dev mode |
| Life stories | `companion-life-stories` | configured poll, at least 5 s | worker only |
| Chunk range backfill | `chunk-range-backfill` | batches of 20 back to back; 300 s when idle | worker only |
| Vector maintenance | `vector-maintenance` | back to back while re-embedding; 30 s when idle or paused | worker only |
| URL downloads | `url-downloads` | 1 s poll; at most 2 downloads at once | worker; API dev mode |
| Agent wake-ups | `agent-wakeups` | `APSOR_AGENT_WAKEUP_POLL_SECONDS` (2 s); a nudge when a download settles | worker; API dev mode |
| Agent schedules | `agent-schedules` | `APSOR_AGENT_SCHEDULE_POLL_SECONDS` (2 s) | worker; API dev mode |
| Headless agent runs | `agent-headless-runs` | 1 s poll, with a nudge when the dispatcher creates a run; at most 4 at once | worker; API dev mode |

A failing cycle is logged (ids and counts only, never content) and the loop continues; one bad item never stops a loop.

### 4.1 Ingest worker

Described in section 2. After a crash: leases expire, startup recovery requeues the job, staged leftovers are discarded.

### 4.2 RabbitMQ consumer

See [section 7](#7-rabbitmq). After a crash the unacknowledged message is redelivered, and the job is re-read from the database either way.

### 4.3 Chat upload backfill

*What it does.* Earlier releases kept pasted chat images in a temporary area (`agent_chat_attachment`). Migration `e3c9a7d1f5b8` copied every image still stored into the `chat_upload_backfill` ledger and dropped that table; this loop moves each one into its owner's chat-upload folder as an ordinary file. For each row it reads the old object (a missing object marks the row `missing`, and the transcript keeps a "no longer available" note), uploads the bytes through the normal chat-upload path (staged original, durable ingest job, reserved file id), rewrites every transcript item that named the image to name the file, and marks the row `moved`, all in one transaction. Only after that commit is the old object deleted and the row marked `done`. *Cadence.* Once at start; it repeats every 300 seconds only while a row is still `pending` or `moved`, and stops when the ledger is settled (a fresh install has nothing to do). *RLS.* The maintenance session returns row and owner ids only; every read, upload, and rewrite happens in the owner's session. *Crash.* Idempotent: a crash before the commit leaves the row `pending` (at worst an unreferenced copy in storage); after it, the row is `moved` and only the deletion repeats. A row whose read or upload fails five times is `failed`; so is a `moved` row whose old object could not be deleted after five attempts (the attempt count restarts when a row is moved, and its file id is kept). Either way the row stays in the ledger as the record.

### 4.4 Conversation history indexer

*What it does.* The agent can search earlier conversations. This loop cuts each user message, assistant message, and model-written compaction summary into raw 256-character windows (32-character overlap) and writes them as `history` chunks so the normal search machinery finds them. *Cadence.* Batches of 100 entries without sleeping while candidates remain, then every 30 seconds. *RLS.* The maintenance session returns entry ids only; text is read and indexed in each owner's session. It also marks the windows of deleted conversations non-current. *Crash.* The cursor is in memory and starts at id 0 on process start; already indexed entries are skipped, so a restart is safe and a first deployment back-fills all past conversations.

### 4.5 Thumbnail backfill

*What it does.* Every ingestible file version has one tiny WebP thumbnail (long edge 320 px) in `file_thumbnail`. This loop draws the missing ones for files that predate thumbnails, retries earlier failures, and redraws rows made by an older generator. *Cadence.* Batches of 50 files back to back while candidates remain, then a 60-second sleep when a scan finds nothing. *Rules* (`backend/app/module/knowledge/domain/thumbnail_domain.py`): `GENERATOR_VERSION` is 7; `none`/`failed` rows below the current version are redone; `ready` rows below `MIN_READY_GENERATOR_VERSION` (2) are redrawn, with higher floors for text-style snapshots (4), SVG (5), and snapshots drawn from a decoded text head, that is text, `.env`, Markdown, and CSV (7, after the shared text decoding and the `.env` masking fixes) so a snapshot-only change redraws only those files. A failed render is retried at most `MAX_THUMBNAIL_ATTEMPTS` (3) times. Release note for version 7: besides redrawing the ready text-head snapshots, the bump requeues every `none` and `failed` row of every format once, because those rows are redone whenever their version is below `GENERATOR_VERSION`. Byte-identical content (a copy, a re-upload, a folder copy) reuses an existing thumbnail instead of rendering again. A render failure is recorded and never fails ingestion. *RLS.* Ids found by the maintenance session; each file is rendered in its owner's session through `FileService`. *Crash.* The cursor is in memory and restarts at id 0 after the end of a scan; a missing or outdated row is the to-do list, so a restart is always safe. The loop can be turned off with `APSOR_THUMBNAIL_BACKFILL_ENABLED=false` (it reads every original once). Unreadable SVGs go through the sandbox in [section 8](#8-the-svg-sandbox).

### 4.6 Embedding backfill

*What it does.* If the embedding provider is down, out of credit, rejects the key, or an account's allowance is spent, ingestion still succeeds: the chunk keeps its text and a NULL `embedding`. Because retrieval is vector-first, a pending chunk is not searchable until this loop embeds it, which it does as soon as the provider and account allow, so nothing is silently lost. *Cadence.* Batches of 32, back to back while progress is made, sleeping 30 seconds when idle or while the breaker is open. *Failure handling* (`backend/app/module/knowledge/domain/embedding_backfill_domain.py`): systemic errors (billing, quota, auth, rate limit, outage, network) open a **global circuit breaker** with exponential backoff, 30 s, 60 s, 120 s ... up to 30 minutes, and never count against a row. Errors that blame the text itself (HTTP 400, 413, 422) are retried one chunk at a time and counted in `chunk.embedding_failures`; at 5 the chunk is no longer retried. The breaker closes at once when the embedding provider configuration changes or when root presses retry (`POST /system/embedding-backfill/retry`; the nudge travels through Valkey, so the API can reach the worker). The loop publishes a small status record in Valkey (24 h TTL) for `GET /system/embedding-backfill`. Contextual chunks are embedded from the same composed text as at ingest. Staged rebuild rows are excluded. *RLS.* Owner ids only from the maintenance session (ownerless story-memory chunks are one more "owner", handled in a root system session); chunk reads and writes happen in each owner's session in short, separately committed batches. *Crash.* `embedding IS NULL` is the to-do list. Off switch: `APSOR_EMBEDDING_BACKFILL_ENABLED`.

### 4.7 File index rebuild worker and window re-index

*What it does.* Every file version records the `chunk_profile` it was cut with; a file cut before the 256-character windows is out of date. A rebuild (`file_index_rebuild_job`) is requested by the owner, by root for every account, or by the window re-index below (`requested_by = 'system'`). This worker performs it file by file: plan (short owner session) → cut into windows and give each window its context, carried from the old chunks in a system job or asked of the account's auxiliary model otherwise (no session open) → stage new chunks with `is_current = false` and the job id, embedding in batches → swap (one short transaction: lock the file, and if it is still current replace its chunks, otherwise discard the staged rows). Search keeps working throughout because every file is wholly old or wholly new. A spent chat or embedding allowance pauses the job before it touches the next file; the owner resumes it, and the window re-index below requeues a `system` job paused by the embedding allowance at its next daily pass (it pauses again if the allowance still refuses). *Cadence.* Polls every 5 seconds, claims at most one queued job per cycle; a running job renews its lease every 60 seconds, the lease lasts 10 minutes. Each cycle first settles cancellations nobody holds and requeues expired leases. *RLS.* Maintenance session for ids; every file runs in the owner's session. *Crash.* The lease expires, the job is requeued, and the interrupted file's staged rows are never visible to search; only a completed swap changes what is current.

*Window re-index* (`backend/app/module/knowledge/service/window_reindex_worker.py`). Brings every index cut before the 256-character windows to the window shape. At start and then at most once a day it queues an `outdated` rebuild with `requested_by = 'system'` for every account that still has an out-of-date file (an account with an active job is left alone). Every 300 seconds it re-cuts memories that still have a current chunk longer than one window, one memory per transaction: the memory row is locked, its old chunks are marked non-current, and its windows are written before the commit, so search sees either the old chunk or the new windows. Only a live memory (active, not deleted) is re-cut, and the status test is re-checked on the locked row, so a memory retired meanwhile keeps its retired chunks. If the account's embedding allowance cannot cover the memory, or any new window comes back without an embedding (the embedder is down), the transaction rolls back, the old chunk stays searchable, and that account waits for the next cycle. *RLS.* Account ids from the maintenance session; each account's memories in its own session; the ownerless story memories in a root system session. *Crash.* Harmless: an old-shape chunk is the to-do list.

### 4.8 Storage cleanup worker

*What it does.* Root can permanently remove old paper-basket entries and old non-current versions to free disk space. Root sees only per-account counts and bytes, never names or content, and starts a run only after re-entering the root password. This worker executes the run. *Cadence.* Polls every 5 seconds. *Style.* The run ledger, `storage_cleanup_run`, is root-only and claimed in a root `system_session`. The claim increments `attempts`, and that **attempt number fences** every later progress write and lease renewal, so a worker that lost its lease cannot overwrite the run of the one that took over (lease 10 minutes). A run that lost its worker three times (`CLEANUP_MAX_ATTEMPTS`) is failed. Each account is purged in that owner's own `user_session` in small batches (one basket entry, or 100 versions, at a time); the owner's `storage_cleanup_notice` totals and `storage_cleanup_tombstone` rows are updated in the same transaction as each batch, and stored bytes are deleted after the commit. The run removes only the ids counted at its start. *Crash.* After a lease expiry the next attempt resumes from the notice totals and per-account cursor. Details: [features](./features.md) and [security](./security.md).

### 4.9 Life story worker

*What it does.* Writes each companion's per-account life story from that account's own memories and files, using that account's auxiliary model and chat allowance. *Phases.* Prepare (owner session: checks, persona, a bounded selection of material, allowance) → write (no session; one model call with bounded output) → save (owner session: cancel check, judge the output, store the story as a `life_story` memory of the owner with its metadata row, cut its windows, stamp the bond). *Sync jobs.* After root edits or deletes a life story, the admin service queues a `sync` job (never counted as a story job); the worker runs it first, in the owner's session, re-cutting the windows of published stories, removing the windows of drafts and retired ones, and deleting the memory of a deleted story. Missing pieces end the job as `skipped` with a stable code. *Cadence.* Polls at the configured `life_story.poll_seconds` (never below 5 s), one job at a time, and recovers expired leases (600 s) at the start of each cycle, failing a job after the configured maximum attempts. *RLS.* Maintenance session for ids; each job in its owner's session. Logs carry ids and codes only.

### 4.10 Chunk range backfill

*What it does.* Newer chunks record `char_start` / `char_end`, the character range of the chunk inside the original, which lets `read_file` show verbatim excerpts. Chunks written before ranges existed (and chunks re-cut by a rebuild or copy) keep NULL. This loop fills them one file at a time, without re-reading anything on the request path. A plain-text file's chunks are located in its stored original, so the ranges index the original exactly like new chunks; for other files the chunks are placed in the text rebuilt from them. Files in the paper basket are filled too (their originals are kept until purge). Only rows still NULL are written, so it is idempotent. *Cadence.* Batches of 20 files back to back while candidates remain, then a 300-second sleep when idle. *Cursor and skip set.* The cursor lives in memory. A file whose chunks cannot be placed is added to an in-memory skip set and left alone until the process restarts, so a scan always ends and a broken file is not re-read every cycle. *RLS.* Ids from the maintenance session; each file in its owner's session through `FileService.backfill_chunk_ranges`. *Crash.* Harmless: NULL ranges are the to-do list.

### 4.11 Vector maintenance

*What it does* (`backend/app/module/knowledge/service/vector_maintenance_worker.py`). Keeps the stored vectors and the HNSW index in step with the active embedding model and the root vector search settings. Each cycle refreshes the provider snapshot, so a Settings change or a different Compose embedding service (blink 256, a8m 384, or an external API) is noticed without a restart. **Re-embed.** Every chunk whose `embedding_model` differs from the active model, or whose vector has another dimension, is stale; the loop re-embeds them through `EmbeddingReindexer`, the same batch path as root's **Re-embed library**: 64 chunks per batch, at most 8 batches per account per cycle so every account advances, the batch read in the owner's session, the provider called outside any session, and each row written only if its `updated_at` is unchanged (a chunk edited meanwhile keeps its newer state). Text the provider rejects (HTTP 400, 413, 422) or answers with a malformed vector is retried one chunk at a time; a chunk still rejected becomes pending (NULL embedding, one more `embedding_failures`) for the embedding backfill, so one bad text never stalls the run. Vectors of another dimension than the embedder reports mean a misconfigured model: the loop pauses instead of re-embedding forever. **Index.** Once nothing is stale and the mode is `hnsw`, it builds pgvector's HNSW index for the active model and dimension with `CREATE INDEX CONCURRENTLY` on an autocommit connection (`maintenance_work_mem = 512MB`, no parallel build workers, because Docker's default 64 MB `/dev/shm` cannot hold a parallel build's shared memory), guarded by a PostgreSQL advisory lock so two workers never build at once. Then it drops every other managed index (an older model's, an older `m` / `ef_construction`, or all of them in `exact` mode). A change of model drops the old index at once and builds the new one after the re-embed. *Search meanwhile.* Recall scores only rows of the active model, because a query vector of the old model can no longer be made; during a re-embed search covers the rows already re-embedded and grows as the loop advances. The planner ignores an index until it is valid, so search runs as an exact scan until the build finishes and never waits for it. *Failure handling.* A provider failure opens the embedding backfill's circuit breaker (30 s doubling to 30 minutes) and pauses the loop; a model change closes it at once. A failed build drops the invalid index and retries after the same backoff; a worker killed mid-build leaves an invalid index that the next cycle drops and rebuilds. *Status.* The loop publishes its state (`idle`, `reembedding`, `building`, `paused`, `disabled`), the last error code, and the last build time to Valkey (24 h TTL); `GET /api/v1/settings/vector-search` (root) adds the stale and current chunk counts and the index list from PostgreSQL. *RLS.* Owner ids and counts from the maintenance session; every chunk read and write in the owner's session (ownerless story chunks in a root system session). The DDL touches no row content. *Crash.* Harmless: stale rows are the re-embed's to-do list and the catalog is the index's. `apsor-archive worker --once` drains it.

### 4.12 URL downloads

*What it does* (`backend/app/module/knowledge/service/url_download_service.py`). Runs the downloads the agent's `download_url` tool queued. The tool only inserts a `url_download` row; this loop holds the HTTP connection. *Cadence.* Polls every `APSOR_URL_DOWNLOAD_POLL_SECONDS` (1 s) and runs at most `APSOR_URL_DOWNLOAD_CONCURRENCY` (2) downloads at once; there is no RabbitMQ message. *Style.* A claim in the maintenance session returns ids and a fresh `attempt_token` (`FOR UPDATE SKIP LOCKED`); everything else runs in the owner's `user_session`. No database transaction is open across network I/O: the guarded fetcher (public addresses only, pinned connection, manual redirects re-vetted per hop) opens the URL, the body is streamed into storage under the byte cap, and progress is written in a short owner transaction at most about once a second. Each progress write renews the lease, reads `cancel_requested`, and is published to Valkey (`apsor:url-download:progress:<id>`) for the chat's SSE stream. The stored bytes are then handed to an ordinary upload ingest job at a free path (a taken name gets a number) and the row becomes `ingesting`; each cycle settles rows whose ingest job finished (`ready` with the file id, or `failed` with the job's error code). A refused, failed, or canceled download deletes its partial object. *Crash.* An expired lease (at least 120 s, and twice the idle-read timeout plus 30 s) is requeued with its bytes reset, at most `APSOR_URL_DOWNLOAD_MAX_ATTEMPTS` (3) claims in all; then it fails with `url_download_failed`. `apsor-archive worker --once` drains the queue before the ingest pass. Details: [agent tools](./agent-tools.md#download_url).

### 4.13 Agent wake-ups and headless runs

*What it does* (`backend/app/module/agent/service/wakeup_dispatcher.py`, `headless_run_executor.py`). Two loops start together (`start_agent_wakeups`) and turn finished background work into an agent turn. The worker never knows the model, and the dispatcher never knows how the work was done: a database trigger on `url_download` writes one `agent_wakeup` row when a download ends (`ready` only after its ingestion job finished, `failed`, or `canceled`), in the same transaction as that transition, so a repeat inserts nothing. With `APSOR_AGENT_WAKEUP_ENABLED=false` no dispatcher is built and `download_url` records no interest; the headless executor still runs any headless run that exists.

*Dispatcher cadence.* It looks for due rows every `APSOR_AGENT_WAKEUP_POLL_SECONDS` (2 s), and at once when a download in the same process settles; the poll is the floor for an API-side cancel or another process. *Style.* A claim in the maintenance session returns ids only: every open row of one origin run under one lease (attempt token, `FOR UPDATE SKIP LOCKED`, at most 20 runs per cycle). Everything else happens in the owner's own session. For one origin run it:

1. **Barrier.** While another download of that run is still running the rows stay `waiting_barrier`, and the producer trigger releases them the moment the next one ends. The TTL, `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` plus `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS` (900 s), ends the wait: what finished is delivered and each missing download is reported as `timed_out`.
2. **Active run.** While the conversation has a `running` or `waiting` run, request-bound or headless, the rows wait `APSOR_AGENT_WAKEUP_RETRY_SECONDS` (5 s) and try again. A message from the person in the meantime marks the delivery `merged`.
3. **Quota.** An account out of chat allowance gets a `wakeup_failed` notice (no model call) and the rows become `failed`. A deleted conversation or a disabled account ends the rows too (`reason` says why).
4. Otherwise it appends one notification entry (append-only) and creates a headless `agent_run` (`origin = wakeup`) in the same transaction; the rows become `delivered` with `delivered_run_id`.

There is no cap on consecutive wake-ups. The remaining limits are the account's chat quota, the Stop button on a background run, and the download size and timeout limits.

*Headless executor.* It polls for `headless` runs with no attempt token (`ix_agent_run_headless_running`), every 1 s or at once when the dispatcher creates one, and runs at most `APSOR_AGENT_HEADLESS_CONCURRENCY` (4) at a time. A claim in the maintenance session returns the run id and a fresh `attempt_token` with a lease of `APSOR_AGENT_HEADLESS_LEASE_SECONDS` (60 s). The owner's `AgentService` is then built outside any request and drives the ordinary turn loop; each `AgentStreamEvent` is published, best effort, on a per-run Valkey channel for the attach endpoint. A heartbeat about once a second renews the lease (fenced by the token) and reads `abort_requested`; a stop request cancels the loop and the run settles as `cancelled`. A run that pauses for approval ends here as `waiting`; the approval endpoints resume it request-bound. A run whose lease ran out (the worker died) is failed as `interrupted` and never re-run. A settled run sets the conversation's `background_activity_at`.

*Failure.* A failing cycle is logged (ids and counts only) and the loop continues. If the model cannot be reached (no endpoint assigned, endpoint inactive, quota), the run fails with the matching code and the person sees the failure in the chat. Wake-up rows and runs are private rows in the owner's archive and are removed with the account. See [The agent](./agent.md#wake-ups-and-headless-runs) for the product behaviour.

### 4.14 Agent schedules

*What it does* (`backend/app/module/agent/service/schedule_dispatcher.py`). Fires each account's due schedules ([the agent](./agent.md#daily-schedules)) into the schedule's own conversation, reusing the wake-up path: one notification entry and one headless `agent_run` (`origin = schedule`, `schedule_id`) that the headless executor above runs. It starts with the wake-up loops (`start_agent_wakeups`); with `APSOR_AGENT_SCHEDULE_ENABLED=false` it is not built and no schedule fires (the rows are kept). The API never runs it, except in the `APSOR_INGEST_WORKER_ENABLED` development mode.

*Cadence.* It looks for due schedules every `APSOR_AGENT_SCHEDULE_POLL_SECONDS` (2 s). A schedule is due when it is enabled and `next_run_at` has come, or a "Run now" request (`run_now_requested_at`) waits; a postponed one waits for `retry_after`. *Style.* A claim in the maintenance session returns ids, the owner's role, whether the account is active, and a fresh attempt token (`FOR UPDATE SKIP LOCKED`, lease of `APSOR_AGENT_HEADLESS_LEASE_SECONDS`, at least 30 s). Everything else runs in the owner's own session:

1. **Conversation.** If the schedule's conversation is gone (deleted or archived), a new one titled with the schedule's name is created first, in its own short sessions, before the firing transaction.
2. **Firing transaction.** The schedule is locked and checked against the claim's token (a lost lease fires nothing). A `running` run in the conversation postpones the firing by `APSOR_AGENT_SCHEDULE_RETRY_SECONDS` (15 s); `next_run_at` is not touched. A `waiting` run is cancelled and its approvals expire (`expired_reason = newer_run`).
3. **Coalescing.** A regular firing counts the occurrences it missed (`merged_count`) and moves `next_run_at` to the next occurrence after now. A Run now firing leaves `next_run_at` as it was.
4. **Quota.** An account out of chat allowance gets a `schedule_failed` notice and no run.
5. Otherwise it appends one notification entry and creates the headless run; the entry, the run, the advanced schedule, and the firing's line in `history` (the last 10 firings) commit together, so a schedule fires exactly once.

A disabled account's due occurrence is skipped (`next_run_at` moves on, nothing is written to the transcript).

*Failure.* A failing cycle is logged (ids and counts only) and the loop continues; the lease runs out and a later cycle claims the schedule again. Schedules are private rows (`agent_schedule`, owner-only RLS) and are removed with the account. Deleting a schedule keeps its conversation and runs (`schedule_id` becomes NULL).

## 5. Explicit maintenance commands

These never start by themselves; an operator runs them. Inside Docker, run them in the `worker` (or `api`) container, for example `docker compose exec worker apsor-archive recontextualize --dry-run`.

| Command | What it does |
| --- | --- |
| `apsor-archive worker [--once]` | The worker process (`backend/app/cli.py` forwards to `backend/app/worker.py`). |
| `apsor-archive recontextualize [--user ID] [--limit N] [--dry-run]` | Fills **contextual retrieval** contexts for current file chunks whose `context` is NULL, and re-embeds just those chunks. It uses each account's auxiliary chat model and embedding allowance, re-reads chunks before applying, and never touches memories, summaries, or history. `--dry-run` prints `recontextualize_candidate_files=N`. |
| `apsor-archive reindex-pages [--user ID] [--limit N] [--dry-run]` | Queues one `reingest` job with `reingest_mode = 'pages'` for each current PDF, DOCX, and PPTX file whose `file.page_index_version` is NULL, so its chunks gain page numbers. Owner ids come from a maintenance session; candidates and job writes happen in each owner's session. A file that ever had a page re-index job (any status) is never queued twice. The worker does the actual work, under the account's usual allowances. |
| `apsor-archive reset-root-password`, `init-root`, `show-initial-root-password` | Host-side root-account recovery (`backend/app/root_cli.py`). |
| `python -m script.backfill_thumbnails --dry-run` or `--apply [--user-id N] [--regenerate]` | One-off equivalent of the thumbnail loop, to finish the work immediately or redraw after a renderer change. Counts only in the output. |
| `script/migrate_storage_to_r2.py`, `migrate_storage_user_prefix.py` | One-off storage migrations (`--dry-run` / `--apply`): move originals to R2 and move keys under `users/{user_id}/...`. |
| `script/export_openapi.py`, `script/ingest_wikipedia.py` | Developer tools: export the OpenAPI document; load sample Wikipedia articles through the API. |

## 6. Valkey

Valkey is a Redis-compatible in-memory store (`valkey/valkey:8-alpine` in `docker-compose.yml`, started with `--maxmemory 256mb --maxmemory-policy allkeys-lru`). When it is full it quietly forgets the least recently used keys; that is exactly what a cache should do.

**What is in it**

| Use | Notes |
| --- | --- |
| Search and read caches | Keys look like `apsor:u:{user_id}:{version}:{namespace}:{hash}` for private data. The `version` is a counter in the same store (`apsor:u:{user_id}:{scope}:version`). Any change to files, memories, summaries, or folders **bumps the version**, so old entries are never read again and simply age out: invalidation without deleting anything. Default entry lifetime `APSOR_CACHE_TTL_SECONDS` = 120 s. Cache keys for private data always contain the `user_id`. |
| Web research caches | Search results 900 s, fetched pages 3600 s (`web_search_cache_ttl_seconds`, `web_fetch_cache_ttl_seconds`). |
| Small config caches | System prompts (30 s), frequent prompts (60 s), provider registry (30 s). |
| SVG renders for `read_image` | The rendered picture of a drawing is cached for 1 hour (not cached above 1,500,000 bytes); a failed render (parse error, timeout, too large) is remembered for 10 minutes so a pathological file does not cost a render per read. Replay hints (what a replayed drawing showed) live 24 hours, placeholders 7 days. |
| Embedding backfill status and nudge | `apsor:embedding-backfill:status` and `:nudge`, 24 h. |
| Ingest progress pub/sub | Channel `apsor:ingest:progress:{job_id}`; nothing is stored. |

**Why losing it is harmless.** Nothing in Valkey is a record of anything. Every cached value can be recomputed from PostgreSQL, and every progress message can be re-read from the job row. `ResilientCache` (`backend/app/infrastructure/cache/resilient_cache.py`) wraps the Valkey client and, on any error, logs one warning and falls back to a per-process in-memory cache (`memory_cache.py`); version bumps are applied to both layers so a stale version is never read after Valkey comes back. If the whole store restarts empty, searches are recomputed once. The progress bus falls back to database polling. The only thing you notice is speed.

## 7. RabbitMQ

RabbitMQ (`rabbitmq:4-management-alpine`, memory limit 384 MB, on the Compose network only) is optional; `APSOR_RABBITMQ_ENABLED` is `true` for the worker in the supplied Compose file. Topology (`backend/app/infrastructure/queue/rabbitmq.py`): a durable direct exchange `apsor.ingest`; a durable queue `apsor.ingest.jobs` (routing key `job`); a retry queue `apsor.ingest.jobs.retry` (routing key `retry`) with a 30-second message TTL (`rabbitmq_retry_ttl_ms`) that dead-letters back to the main queue.

- The API publishes a persistent message `{job_id, retry_count}` after the job row is committed. The message holds no payload and no state. A publish has a one-second timeout, so a broker problem never delays an upload response.
- The consumer uses **manual acknowledgement** and **prefetch 1**: a message is acked only after the handler returns, so a process crash leaves it unacked and RabbitMQ redelivers it.
- The handler re-reads the job from `file_ingest_job` and claims it there. If a job is not ready to claim yet (its lease is still fresh, or its status is in flux), the consumer publishes a delayed copy to the retry queue with `retry_count + 1` and acks the original. After `rabbitmq_max_dispatch_retries` (20) it gives up and acks; the polling worker will find the job anyway.
- The consumer reconnects with capped exponential backoff (1 s up to 30 s).

Duplicate, late, or lost messages can only cost latency, because the database claim decides everything.

## 8. The SVG sandbox

An SVG file is XML that can in principle reference other files or run scripts, and renderers have had bugs. The archive therefore never renders SVG inside the API or worker process (`backend/app/module/knowledge/service/svg_rasterizer.py`, `svg_raster_child.py`). The same sandbox draws SVG thumbnails and the agent's `read_file(read_image=true)` pictures.

- **A child process.** Each render starts `python -I` (isolated mode: no user site, no `PYTHON*` variables) with an **empty environment** and an empty working directory, and kills it after 10 seconds (`SVG_RENDER_TIMEOUT`).
- **Resource limits** set inside the child: address space 512 MiB (`RLIMIT_AS`), CPU 15 s, 64 open files, zero bytes of file writes, no core dumps. It also tries an empty network namespace, best effort only (Docker refuses it, so the design never relies on it).
- **Safe parsing.** The XML is parsed with `defusedxml` (no external entities). Every `href` that is not `#fragment` or `data:` is removed before rendering on a white background; otherwise the renderer (resvg) could read `<image>` or `<feImage>` sources from any local path. `script` and `foreignObject` elements are counted and not run.
- **One renderer slot.** Only one child runs per process at a time (a bounded semaphore). A read for the agent waits at most 15 seconds for the slot, otherwise it reports `busy`.
- **Size caps.** An SVG over 2 MiB is drawn as a text snapshot instead; the child's output is capped at 16 MiB. Reading renders at a long edge of at most 1,568 px.
- **Failures are data, not exceptions.** The child writes a one-line JSON report (removed references, element counts, renderer version, or the rejection reason); the parent turns any failure into a status (`svg_timeout`, `svg_invalid`, `svg_render_failed`, `busy`, `blank`) with a redacted message. A thumbnail failure never fails ingestion and is retried at most 3 times.
- **The container as a second wall.** The worker service in `docker-compose.yml` has `mem_limit: 2g`, so even a hostile PDF, Office file, or SVG cannot take the whole host's memory.

## 9. Provider failures never fail ingestion

Providers (chat, vision, embedding) are other people's servers and fail in boring ways: out of credit, rate limits, outages, wrong keys. The design rule is that **a provider problem delays smartness, never loses the file.**

- **Embeddings.** A failed embedding leaves the chunk with its text and a NULL vector; the file is `ready`, but its chunks are not searchable until the embedding backfill (4.6) fills the vectors later. The only embedding error that fails a strict worker job is a mid-job change of embedding model or dimension (`EmbeddingConfigurationChangedError`), because the chunks would be mixed.
- **Contextual retrieval.** If there is no auxiliary model, the allowance is spent, the provider keeps failing after bounded retries, or the file has more chunks than `APSOR_CONTEXTUAL_RETRIEVAL_MAX_CHUNKS` (2,000), the chunks are indexed without context. It never fails a job.
- **Notices for the operator.** When a whole provider chain fails, `ProviderErrorNoticeService` (`backend/app/module/knowledge/service/provider_error_notice_service.py`) writes a sanitized row to `provider_error_notice` in its own short system session, so the call never holds a connection. Notices are deduplicated by `(capability, operation, error_code)` while unresolved and seen within 15 minutes; credentials and authorization headers are redacted; the table never stores prompts, documents, or archive content. Root sees them in the system notices panel and can retry the embedding backfill from there.
- **Chat endpoints** switch to their explicit backup endpoint on timeouts, transport errors, non-2xx answers, or malformed answers before any streamed output (see [architecture](./architecture.md)).

## 10. Glossary

- **Job**: one durable row in `file_ingest_job` saying "process this file".
- **Worker**: the separate process that claims and runs jobs and housekeeping loops.
- **Ledger**: the single trustworthy record of state; here, PostgreSQL.
- **Lease / heartbeat**: a job claimed by a worker is "rented" for a while; frequent progress writes renew the rental, and an expired rental lets another worker take over.
- **`SKIP LOCKED`**: a PostgreSQL option that makes a query pass over rows another transaction has locked, so workers never fight over one job.
- **Advisory lock**: a named, transaction-scoped lock that guards a rule (such as "no move while jobs are being queued") instead of a row.
- **Staged row**: a row written but marked not current, invisible to every reader until publication.
- **RLS (row-level security)**: PostgreSQL's per-row access rules, here keyed on the owning account.
- **SSE (Server-Sent Events)**: a one-way stream from server to browser over plain HTTP.
- **Pub/sub**: publish/subscribe messaging; a message is delivered to whoever is listening now and is then gone.
- **Circuit breaker**: after repeated failures, stop trying for a growing delay instead of hammering a broken service.
- **Embedding / chunk / BM25**: see [features](./features.md) and [architecture](./architecture.md).
- **KV cache** (the language model's, unrelated to Valkey): see [architecture](./architecture.md).
