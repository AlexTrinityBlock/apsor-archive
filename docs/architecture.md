# Architecture

**English** · [繁體中文](zh-TW/architecture.md) · [简体中文](zh-CN/architecture.md)

## What Apsor Archive is

Apsor Archive is a private memory house for a family or a small team. You put
in files (photos, PDFs, notes, spreadsheets) and write down memories. The system
reads them, cuts them into small searchable passages, and lets you search or ask
questions in plain language. An AI librarian answers from your own material and
shows which passages it used. It runs on a machine you control, every account
has its own private archive, and nothing about the design is hidden: the
documents linked in [Read more](#read-more) explain every table, job, and tool.

This page is the front door. It shows the big picture, follows one request and
one upload through the system, names the components and what each one owns,
explains how the code is laid out, and summarizes the security model. Each
deeper topic has its own document.

## The big picture

```text
 Browser (React single-page app)
        │  HTTPS
        ▼
 Cloudflare Tunnel ──▶ Caddy (reverse proxy)        (home network: browser ──▶ Caddy/port 8080)
                          │
                          ▼
              ┌──────────────────────┐        ┌────────────────────────┐
              │ api  (FastAPI)       │        │ worker                 │
              │  /api/v1  + the SPA  │        │  ingestion jobs, backfills,
              │  agent runs, search  │        │  cleanup, history indexer
              └─┬──────┬──────┬────┬─┘        └─┬──────┬──────┬────┬───┘
                │      │      │    │            │      │      │    │
                ▼      ▼      ▼    ▼            ▼      ▼      ▼    ▼
         PostgreSQL  Valkey  RabbitMQ  Object storage     (both processes share all four)
         (truth,     (cache, (wake-up  (original bytes:
          RLS,        progress hints)   RustFS / R2 / S3 / local disk)
          pgvector)   bus)

   api and worker ──▶ AI providers (chat, embedding, web search/fetch, MCP servers)
```

- **PostgreSQL is the source of truth.** Accounts, metadata, extracted text,
  vectors, memories, conversations, and the durable job queue are all there.
- **Valkey is disposable.** It caches and carries progress events; losing it
  loses nothing permanent.
- **RabbitMQ is only a nudge.** It wakes the worker quickly; the job table in
  PostgreSQL is the only ledger, so a lost message is harmless.
- **Object storage holds the original bytes**, never PostgreSQL.
- **The worker is a separate process** that does the slow work so requests stay fast.

Details: [Storage](./storage.md) and [Background work](./background-work.md).

## One request: asking a question

1. The browser sends the question to `/api/v1` with its session cookie.
2. The auth dependency looks the cookie up (only a SHA-256 hash of the token is
   stored in `user_session`) and finds the account and its role.
3. The request opens a database transaction as the non-login `apsor_app` role
   and sets `app.user_id` / `app.user_role` for that transaction. From here on
   PostgreSQL itself only shows the caller's own rows.
4. The router validates input and calls a service. The service decides what to
   do and calls repositories for SQL.
5. For an agent question the API starts an **agent run**: it saves the question,
   then loops between the account's chat model and tools (search the archive,
   read a file, save a memory, ...). Search recalls passages by meaning and
   re-ranks them with keyword scoring. The run does not hold a request-scoped database session for its
   lifetime. Events stream back to the browser as they happen.
6. The answer cites passages (`[file:id#chunk]`) and is stored in the
   conversation transcript.

See [Agent](./agent.md) and [Chunks and retrieval](./chunks-and-retrieval.md).

## One upload: adding a file

1. The browser posts the file to `POST /api/v1/files/async`. The body is read
   in 1 MiB pieces and the upload limit is enforced while streaming.
2. The API writes the bytes to object storage under an opaque key
   (`users/{user_id}/files/{2 hex}/{32 hex}{ext}`; the visible library path is
   not part of the key) and creates a durable `file_ingest_job` row in
   PostgreSQL. It then publishes a wake-up to RabbitMQ and returns at once.
3. The **worker** claims the job (a privileged maintenance session may claim
   jobs across accounts, then switches to the job owner's context), extracts
   text (PDF, DOCX, PPTX, spreadsheets, images with vision, ...), cuts it into
   chunks, optionally asks the auxiliary model for a short context per chunk,
   computes embeddings, and writes `chunk` rows (text plus embedding).
4. Only when the job publishes does the new file version become current.
   Progress appears in the browser through Valkey events.
5. If something fails (for example the embedding provider is out of credit),
   the chunk text is still stored with a pending embedding. The passage becomes
   searchable once a backfill loop fills the vector in.

See [Storage](./storage.md), [Background work](./background-work.md), and
[Chunks and retrieval](./chunks-and-retrieval.md).

## Stack

| Layer | Choice |
|---|---|
| API | Python 3.13, FastAPI, SQLAlchemy 2 async, Alembic, psycopg 3 |
| Storage | PostgreSQL 17 with pgvector (fp16 `halfvec` embeddings, an HNSW index or exact scan chosen by root) and `pg_trgm` for path fuzzy search; original bytes in RustFS (default), Cloudflare R2, any S3-compatible bucket, or local disk |
| Cache | Valkey / Redis-compatible, with a memory fallback |
| Queue hint | RabbitMQ (`apsor.ingest`), optional |
| Retrieval | Exact pgvector dot-product recall (a local embedding model or an OpenAI-compatible embedding API), in-memory BM25 over CJK bigrams and Latin words, RRF |
| AI | DeepSeek `deepseek-flash`, Anthropic Claude, OpenAI GPT, Google Gemini, or any OpenAI-compatible chat endpoint; DeepSeek, OpenAI, and OpenAI-compatible chat, vision, and embedding calls use the official `openai` Python SDK, Claude the official `anthropic` SDK, and Gemini the official `google-genai` SDK (its stateless Interactions API) |
| Frontend | React 19, TypeScript, Vite, React Router, React Query, Orval |
| Deploy | Docker Compose with Caddy and Cloudflare Tunnel, or home-network mode on port 8080 |

## Components and what each owns

| Component | Owns |
|---|---|
| `frontend/` SPA | The interface in English, Traditional and Simplified Chinese; server state through React Query and a committed Orval client generated from `frontend/openapi.json`. Compiled inside the Docker image. |
| `api` (`backend/app/main.py`) | Authentication, accounts, the `/api/v1` routes, the SPA fallback (API routes win first), file and memory writes, search, the persistent agent, settings. |
| `worker` (`apsor-archive worker`, `backend/app/worker.py`) | The default drain for durable ingestion jobs, plus the embedding, thumbnail, chunk-range, index-rebuild, window re-index, storage-cleanup, chat-upload backfill, history-indexer, and companion life-story loops. `APSOR_INGEST_WORKER_ENABLED=true` runs the same loops inside the API for single-process development. |
| PostgreSQL | Every durable fact, row-level security, vectors, the job queue. |
| Valkey | Caches, progress events, the SVG render cache. Disposable. |
| RabbitMQ | Low-latency job wake-ups. Never a second ledger. |
| Object storage | Original bytes. |
| Caddy + Cloudflare Tunnel | TLS-terminated entry without open ports; Caddy proxies to `api`. |

Both processes build their shared resources (database, cache, progress bus,
storage, secret cipher, AI runtime) in `backend/app/bootstrap.py` and expose
them through `app.state`.

## Code layout: vertical slices

Backend code is grouped by feature, not by technical layer. Each slice under
`backend/app/module/` (`knowledge`, `agent`, `auth`, `companion`, `mcp`,
`prompt`, `web_research`) has the same folders: `router`, `schema`, `service`,
`repository`, `model`, `domain`, `protocol`, `exception`, and a
`dependencies.py`.

```text
request ─▶ router ─▶ service ─▶ repository ─▶ PostgreSQL
           (HTTP)    (rules)     (SQL)
                      │
                      └─▶ domain (pure functions) / protocols (adapters)
```

- A **router** handles HTTP only. A **service** holds the rules and never imports
  FastAPI. A **repository** owns SQL. **Domain** modules are pure logic.
- Each slice assembles its own dependencies. Cross-slice wiring happens only in
  a `dependencies.py` (and the entrypoint-tier `bootstrap.py`).
- `backend/app/infrastructure/` holds adapters (database sessions, cache, files,
  queue, AI providers, security, MCP client); `backend/app/shared/` holds small
  pure helpers.
- `uv run lint-imports` enforces the contracts in `backend/pyproject.toml`:
  services, domain, protocols, and repositories do not import the web
  framework; domain is pure; services reach persistence and adapters through
  protocols; and no slice reaches into another slice's internals. On the
  frontend, `bun run check:boundaries` enforces workspace boundaries.

See [Development](./development.md) for the full project structure and gates.

## Security model in brief

The short version: one root account manages people and global settings, every
account has its own private archive, and the database itself refuses to show one
account's rows to another.

- **One root, many accounts.** Exactly one `root` account exists (enforced by a
  partial unique index); everyone else is a normal `user`. Root manages
  accounts and global runtime settings, but is **not** a data superuser and
  cannot read another account's archive through normal API queries.
- **Sessions.** Passwords are hashed with Argon2. Session tokens are stored only
  as SHA-256 hashes in `user_session`; the cookie is HttpOnly, SameSite=Lax, and
  Secure behind HTTPS.
- **Row-level security (RLS) as the backstop.** Every private row carries
  `user_id`, composite `(id, user_id)` foreign keys keep lineage inside one
  account, and forced RLS on the `apsor_app` role denies cross-account reads and
  writes even if a service forgets a filter. The auth tables are outside RLS
  (login happens before a user exists); global config tables are
  read-all/root-write. See [Data model](./data-model.md).
- **Encrypted provider keys.** API keys saved in the database are encrypted at
  rest (Fernet), never logged, never returned in plaintext, and never placed in
  URLs. R2 credentials are mounted read-only and never become environment
  variables.
- **Trusted recovery.** Root can reset a password and can explicitly impersonate
  an account. Impersonation is visible, uses a marked target session, and ending
  it requires the root password. Treat root as the highest-trust credential; RLS
  is not protection against a malicious root.
- **The narrow, documented exceptions.** Read-only sharing of one file or folder
  subtree with named accounts (`file_share`, read only inside the
  shared-with-me service, which also lets the recipient search the current
  chunks of shared files); the librarians' global story memories (read by every
  signed-in account, written only by root); per-account MCP servers with
  encrypted static headers; companion administration (root sees companion
  tables, with an access log, never archive tables); and storage cleanup (root
  sees per-account counts only). No other archive table has a share or admin
  policy.
- **AI endpoints are per account.** An account is assigned AI endpoints (rows of
  `chat_provider_config`); the model, effort, and key live on the endpoint, which
  root manages globally.

The complete model, with threat notes, is in [Security and privacy](./security.md).

## Language policy

English is canonical: code, comments, documentation, commit messages, and pull
requests are written in English. The interface and every document ship complete
Traditional (zh-TW) and Simplified (zh-CN) Chinese translations that are updated
together with the English source. User archive content, file names, citations,
and model output are never translated.

## Retrieval in brief

Search is vector first and finds passages in three steps. The query is embedded
once, and a dot-product search inside PostgreSQL (an exact scan by default,
or pgvector's HNSW index) recalls, for each source kind, the 256 closest current passages. **BM25** keyword scoring (BM25
ranks passages by how well their words match the query) is then computed in
memory over only those passages of each kind, on CJK bigrams and Latin words; no keyword
index is stored in the database. Finally, **reciprocal rank fusion** (RRF)
merges the vector order with the BM25 order, keeping a separate top list for
each source kind so a summary cannot be crowded out by file chunks. A separate
lane does the same over conversation history in 256-character windows. An
embedding model is required: without a query vector search returns nothing, and
a chunk whose embedding failed is stored at once but is not searchable until the
worker's `EmbeddingBackfill` loop fills the vector in. Details and the design
rationale: [Chunks and retrieval](./chunks-and-retrieval.md).

### Contextual retrieval for file chunks

A chunk cut from the middle of a document often lacks the words that name what
it is about. For file chunks only, the worker can ask the account's auxiliary
chat model for a short context (at most 100 output tokens) per chunk and store
it in `chunk.context`. The original `chunk.content` is never changed; the
embedding and the BM25 scoring use the context plus the content. It never fails
an ingestion. Full description:
[Chunks and retrieval](./chunks-and-retrieval.md); the backfill command is in
[Configuration](./configuration.md#contextual-retrieval).

### Page numbers for file chunks

File chunks from PDFs, PPTX slides, and DOCX files can record the pages their
text came from (`chunk.page_start` / `chunk.page_end`, 1-based). Agent results
and citation chips show them, and opening a cited file starts the viewer at that
page. Full description: [Chunks and retrieval](./chunks-and-retrieval.md);
re-indexing older files is described in
[Configuration](./configuration.md#page-re-index).

## Embedding FAQ

### Do I need an embedding model?

Yes. Search is vector first, so every chunk needs an embedding and a search
without a query vector returns nothing. Compose already runs one for you.

**Default: the built-in small model.** `docker-compose.yml` runs an `embedding`
service with `blink-multilingual-64M` (MIT license, 256 dimensions, run with
the official model2vec library, about 550 MiB of memory). It needs no key, no host port, and no internet after the image
build, so `docker compose up -d --build` is enough.

**Stronger local model.** Add the a8m override to `COMPOSE_FILE` in `.env` to
swap in `bekko-embedding-v1-a8m` (384 dimensions, run with the official
sentence-transformers library on its OpenVINO CPU backend, about 1 GiB of
memory idle and about 2.5 GiB peak after long chunks, about 10 chunks per second
when re-embedding). The override only swaps the container; as root, then edit
the bundled embedding row in Settings to `bekko-embedding-v1-a8m` and dimension
384, and the library re-embeds on its own:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-a8m.yml
docker compose up -d --build
```

**An external OpenAI-compatible embedding API.** Add
`docker-compose.embedding-external.yml` to `COMPOSE_FILE` to stop the local
service and switch off the bundled row's seed, then add the API as a row in
Settings -> Provider registry -> Embedding (endpoint, model, and dimension; the
key is stored encrypted, or it may stay in `.secrets/openai.env`, which is
mounted read-only). Models are never set by environment variables, and
`APSOR_EMBEDDING_API_KEY` in the root `.env` does not reach the containers.

```bash
mkdir -p .secrets
cat > .secrets/openai.env <<'EOF'
APSOR_EMBEDDING_API_KEY=sk-...
EOF
chmod 755 .secrets
sudo chgrp 10001 .secrets/openai.env
chmod 640 .secrets/openai.env
```

Until the API is configured, search returns nothing and uploads wait to be
embedded. With no active embedding row, startup seeds one for the bundled local
service, so an external API is a row you add in Settings. See [Configuration](./configuration.md#choose-an-embedding-model).

After the embedding model changes, the worker re-embeds existing chunks on its
own and then rebuilds the vector index; search keeps working meanwhile, over the
chunks already re-embedded. See
[Background work](./background-work.md#411-vector-maintenance).

### What is a signed hashing embedder?

It is an offline embedder you can choose on a row, kept only as a weak option;
it is **not recommended**. It is a deterministic feature-hashing vectorizer, not a trained
neural model. Each token (a CJK bigram, a Latin word, or a Latin trigram) is
hashed with BLAKE2b into one of 384 buckets. One bit of the digest becomes the
sign, so collisions partially cancel instead of always adding up. The bucket
values are accumulated and the vector is L2-normalized.

```text
token -> BLAKE2b -> bucket 0..383 + sign(+1/-1) -> accumulate -> normalize
```

Consequences:

- **No model download, no GPU, no key.** It runs on the CPU in microseconds per
  chunk and needs only a few kilobytes of RAM per vector.
- **Lexical, not semantic.** `car` and `automobile` are different tokens, so
  recall is little better than word overlap, and the vector-first search
  inherits that weakness. Use a real embedding model for good results.
- **Deterministic.** The same text always produces the same vector, which makes
  ingestion and tests reproducible.

## Data model in brief

The schema follows three rules: source metadata lives in its owning table, the
unified chunk table stores only the source key, and every private row carries
exactly one owner. Files, folders, memories, summaries, and agent history
entries all feed one `chunk` table (text plus embedding; no stored keyword
index). There are 57 application tables. Private tables carry `user_id` with forced
row-level security; global configuration tables are read-all and root-write; the
auth tables (`app_user`, `user_session`) sit outside RLS because sign-in happens
before a user context exists. The one root-only table is `storage_cleanup_run`.
Every table, with its access class, is documented in
[Data model](./data-model.md).

## Original bytes in brief

Original bytes are not stored in PostgreSQL. They live on local disk, in a
private Cloudflare R2 bucket, or in an S3-compatible bucket (RustFS by
default), selected per file by `file.storage_backend`. The storage key is
opaque, so the visible library path can change without touching bytes; the
extracted chunks stay in PostgreSQL. Details, including versions,
the paper basket, purge, and cleanup, are in [Storage](./storage.md).

### Streaming and memory use

Uploads and downloads stream original bytes in 1 MiB chunks instead of loading
whole files into memory. `POST /files/async`, the deprecated synchronous `POST /files`,
chat uploads, and companion frames read the request body chunk by chunk and
enforce their upload limit while streaming: an oversized upload is stopped at
the first byte past the limit and returns the same `413` error as before. On local disk each write goes to a temporary
file in the destination folder and is renamed into place only after the last
chunk. On R2 and S3-compatible storage a file smaller than one 8 MiB part is
written with a single request; a larger one uses an S3 multipart upload with
8 MiB parts, and any failure, rejection, or cancelled request aborts the
multipart upload so no partial object or orphaned parts remain. Inline content,
attachment downloads, shared-file downloads, and folder ZIPs stream from
storage, and HTTP `Range` requests are served with the backend's own range
reads (a seek on disk, a ranged `GET` on object storage); a range the store
itself rejects (S3 `InvalidRange`) is answered with `416` and
`Content-Range: bytes */size`, never as a storage outage. Folder copies,
single-file copies, and copying a shared item stream from
one stored object into another, hashing the bytes as they pass.

Parsers that need random access to the whole file (PDF, DOCX, PPTX,
spreadsheets, thumbnails, and image decoding) never receive an in-memory
original. The ingestion worker and the synchronous `POST /files` stream the
original into a private temporary file and hand the parser its path, so memory
holds one chunk plus what the parser decodes; the temporary file is deleted
when extraction ends, whether it succeeds or fails. Images sent with a chat
message and companion frames are decoded from such a file too, so only the decoded image and its
small re-encoded output are in memory. Three inputs are still read whole
because their consumer needs one buffer: a plain-text original (decoded as a
single string, bounded by the upload limit), an image sent inline to a vision
provider, and the image rendition sent with a chat message.

### Keeping the event loop responsive

The API serves every request, SSE stream, and agent run from one asyncio
event loop, so a synchronous function that runs for a while delays all of
them. Each process (API and worker) therefore keeps one bounded thread pool
for pure-CPU work (`APSOR_CPU_WORKERS` threads, `min(2, CPUs)` by default),
built in `bootstrap.py` and handed to services as `state.cpu_runner`. The
in-memory BM25 rerank of every search pool (files, memories, summaries,
history, and the agent's own memory pool) runs there on plain strings; the
rows are read on the loop first, and no database session or ORM object ever
reaches a thread. A pure-Python function still holds the GIL while it runs,
so the pool does not make it faster; it lets the loop take its turn every few
milliseconds instead of waiting for the whole function. The rerank's text
normalization also classifies each character once and then translates whole
strings at C speed, which makes the rerank about a fifth cheaper with the
same terms.

Two more changes keep an agent step from stalling the loop. A step loads its
transcript once and reuses it for the compaction check, the context, and the
status measure (it used to load the whole conversation three times; entries
are append-only and nothing is written in between). That load reads the
entries' JSON columns as text: the query runs on the loop, and decoding the
JSON into transcript entries runs on the CPU pool on plain strings, which
keeps a long conversation's tens of milliseconds of decoding off the loop
(the history indexer and the backfill read entries in the worker and are
unchanged). DeepSeek's official
token count encodes through the tokenizer's GIL-releasing batch call, one
64,000-character piece at a time, on a worker thread; the plain call held the
GIL for about 40 ms per piece. Results, tool results, and the context sent to
the model are byte-identical either way (`tests/test_event_loop_offload.py`).

Three INFO lines show where the time goes, in the usual `key=value` style and
never with user text: `search phases` (cache key and lookup, query embedding,
each pool's recall, the chunk count, the reranks, hydration, the cache write),
`search_knowledge phases` (the search, rendering the tool result, and the
history labels) with `agent tool phases` (the tool itself and the companion's
recall beside it), and `agent step phases` (transcript load, enrichment,
context build, count plan and official count, the compaction check, which
includes its own load and count, offered tools, the status block, and the
request) before every provider call. Concurrent phases are timed separately,
so one line can add up to more than its `total_ms`.

The API also runs an event-loop lag monitor: a timer that sleeps 250 ms at a
time and logs `event loop lag lag_ms=... threshold_ms=...` as a WARNING when
it wakes up at least `APSOR_EVENT_LOOP_LAG_WARN_MS` (100 by default, `0` turns
it off) late. Such a line means something held the loop, and every request
in flight waited with it.

## Read more

| Document | What it covers |
|---|---|
| [Data model](./data-model.md) | Every table, grouped, with its access class (RLS, auth, global config, shared story rows, sharing). |
| [Chunks and retrieval](./chunks-and-retrieval.md) | How text becomes chunks with character ranges and pages, contextual retrieval, embeddings, and vector-first search with in-memory BM25 and RRF. |
| [Memory and context](./memory-and-context.md) | The unified memory table, summaries, the timeline, the agent transcript, append-only context, and compaction. |
| [Storage](./storage.md) | Library paths versus storage keys, backends, versions, folders, the paper basket, purge, cleanup, sharing, and chat uploads. |
| [Agent](./agent.md) | The run loop, tool catalog, `file_id` addressing, approvals and librarian access, web and MCP. |
| [Agent tools](./agent-tools.md) | The complete reference of every agent tool: parameters, results, error codes, approvals, and examples. |
| [Background work](./background-work.md) | Ingestion jobs, the worker and every background loop, RabbitMQ, Valkey caches, and the SVG sandbox. |
| [Features](./features.md) | What the product does, page by page. |
| [Configuration](./configuration.md) | Providers, per-account models, agent and ingestion settings. |
| [Deployment](./deployment.md) | Step-by-step install, home network, storage, updates. |
| [Development](./development.md) | Local setup, checks, project structure. |
| [Security and privacy](./security.md) | Account isolation, secrets, and the documented exceptions. |
| [Cloudflare Tunnel](./cloudflare-tunnel.md) | Publishing the archive without opening ports. |
