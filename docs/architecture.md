# Architecture

**English** · [繁體中文](zh-TW/architecture.md) · [简体中文](zh-CN/architecture.md)

## Stack

| Layer | Choice |
|---|---|
| API | Python 3.13, FastAPI, SQLAlchemy 2 async, Alembic, psycopg 3 |
| Storage | PostgreSQL 17 with pgvector (`vector`/`halfvec` embeddings, no approximate index) and `pg_trgm` for path fuzzy search; original bytes in RustFS (default), Cloudflare R2, any S3-compatible bucket, or local disk |
| Cache | Valkey / Redis-compatible, with a memory fallback |
| Retrieval | CJK bigram + Latin token n-grams, BM25, exact pgvector cosine recall (signed hashing or a hosted embedding model), RRF |
| AI | DeepSeek `deepseek-flash`, Anthropic Claude, or any OpenAI-compatible chat endpoint |
| Frontend | React 19, TypeScript, Vite, React Router, React Query, Orval |
| Deploy | Docker Compose with Caddy and Cloudflare Tunnel, or bare metal with `uv` |

## How retrieval works

1. **Normalize** with NFKC and lower-case. Punctuation becomes whitespace.
2. **Index** overlapping CJK bigrams, Latin words, and Latin trigrams. Each chunk
   stores a unique n-gram list with term frequencies.
3. **BM25** scores candidates (`k1=1.2`, `b=0.75`). A union query such as
   `automobile ford` naturally favours chunks that contain both terms.
4. **Vector recall** compares the query vector with the stored chunk vectors,
   which live in PostgreSQL with pgvector; recall is an exact scan inside the
   database, with no approximate index. The default embedder is an offline
   384-dimensional signed feature-hashing model that needs no key. A hosted
   OpenAI-compatible model such as `text-embedding-3-small` (1536 dimensions)
   adds semantic recall, so `car` also finds `automobile`. If you have an API
   key, the hosted model is the recommended choice for home use; hashing stays
   the no-key option. See [Do I need an embedding model key?](#do-i-need-an-embedding-model-key)
5. **Fuse** with reciprocal rank fusion. Each archive source kind keeps its own
   top `result_number`, so a summary cannot be crowded out by file chunks.
6. **Deduplicate** by chunk id, then hydrate the file, memory, or summary row.
7. **Conversation history** runs a separate flat-index lane. Every user or
   assistant message longer than 256 characters is cut into 256-character
   windows with a 32-character overlap (stride 224). The query embedding takes
   the top 128 windows by cosine similarity; BM25 scores every recalled window;
   reciprocal rank fusion reranks the union and keeps the top 15. History
   windows are always included, regardless of the archive-history switch. Each
   hit carries the stable `agent_entry` id, which the agent expands with
   `history_message`. The model-written `<summary>` of a `pi.compaction` entry
   (the agent's own handoff note) is windowed into the same lane and labelled as a compaction summary with
   the entry range it covers. When that display summary was shortened, the
   full summary is stored as `pi.full-summary` parts in the same
   conversation, and each part is windowed into the lane under its own id,
   labelled with its position and the ids of the parts around it. Deleted conversations are marked non-current and
   disappear from this lane.

If vector recall is unavailable, search still returns BM25 results. An
embedding failure never loses a passage: when the provider is out of credits
(for example OpenAI `insufficient_quota`), rejects the key, is unreachable, or
the account's embedding allowance is spent, every ingestion path (durable
worker jobs, synchronous text, Markdown edits, memories, summaries, and
conversation history) still stores the chunk's text and n-grams, so keyword
search finds it at once, and leaves its vector *pending* (`embedding IS NULL`).
The dedicated worker's `EmbeddingBackfill` loop
(`APSOR_EMBEDDING_BACKFILL_ENABLED`, on by default) fills pending vectors in
automatically:

- Provider failures (billing, quota, authentication, rate limits, outages)
  pause the loop with exponential backoff up to 30 minutes and never count
  against a passage. It resumes on its own after the backoff, immediately when
  the embedding provider configuration changes, or when root presses
  **Retry now** in the system notices after recharging.
- An account whose own embedding allowance is spent is skipped until root raises
  the grant or the period resets; the backfill records usage like any other
  embedding.
- A passage the provider rejects as input (HTTP 400/413/422) is retried alone
  up to five times and then left keyword-only.

Root sees the pending count, the worker state, and the next retry time in the
system notices (`GET /api/v1/system/embedding-backfill`; `POST
/api/v1/system/embedding-backfill/retry`). Only a provider refresh that would
switch model or dimension in the middle of a durable job still fails that job,
so one file never mixes two vector spaces.

### Contextual retrieval for file chunks

A chunk cut from the middle of a document often lacks the words that name what
it is about. Contextual retrieval fixes that for **file chunks only**:

1. After chunking, the durable worker asks the account's **auxiliary** chat
   model (the same slot that writes titles and summaries; there is no global or
   environment fallback) for a short context per chunk. The prompt holds the
   file path, up to two chunks before, the chunk itself, and up to two chunks
   after. A file with a single chunk gets a short summary of the whole
   document instead. The context situates the chunk (document, section, who or
   what "it" refers to, dates) rather than restating it, and is written in the
   document's language.
2. Each request is capped at **100 output tokens** and asks for one to three
   sentences. OpenAI-compatible endpoints are called with reasoning switched
   off; Anthropic endpoints use the lowest effort (`low`). A reply cut off by
   the cap is trimmed back to its last complete sentence. The prompt keeps the
   fixed instructions and the document path first, so providers with prefix
   caching reuse them across a file's chunks.
3. The context is stored in `chunk.context`; `chunk.content` is never changed,
   so display, citations, `read_file`, and grep see the original text. The
   embedding, the BM25 n-grams, and the BM25 document length are built from
   `context + "\n\n" + content`, so both vector and keyword search can match a
   word that appears only in the context. The embedding backfill and an
   embedding reindex use the same composed text.
4. Calls run with bounded concurrency shared by every job in the worker and
   are retried with exponential backoff. If the auxiliary model is not
   assigned, the chat allowance is spent, the file has more chunks than the
   limit, or a call still fails, that chunk keeps `context IS NULL` and is
   embedded as plain text exactly as before. Context generation never fails an
   ingestion. Usage counts against the account's chat token allowance.
5. Progress appears under the `chunking` status as "Contextualizing chunks
   n/total" (60–80 %) before embedding.

Request-path writes (pasted text, Markdown edits, copies) do not call the model
and are stored without context. Existing chunks are never rewritten on read or
on deploy. To fill missing contexts, run the explicit command described in
[Configuration](./configuration.md#contextual-retrieval).

**Cost.** Each chunk is one request whose input is roughly the chunk plus up to
four neighbours (about five times the chunk size, plus about 250 tokens of
instructions) and whose output is at most 100 tokens. With the default
256-token passages that is about 1,500 input tokens per chunk, and because
small passages mean many more calls, a file still costs roughly five times its
own length in input tokens. The worker is slower accordingly; this trade-off is
intentional.

### Page numbers for file chunks

Every file chunk can record the pages of the original document its text came
from, as `chunk.page_start` / `chunk.page_end` (1-based, inclusive):

| Format | What a "page" is |
|---|---|
| PDF (text layer) | the PDF page; pages without text keep their number |
| Scanned PDF (vision) | the rendered page the vision text, tables, or layout note came from |
| PPTX | the slide number |
| DOCX | the page as Word last laid it out (`w:lastRenderedPageBreak`), or the author's explicit page breaks when the file has no rendered breaks; approximate, because another renderer may paginate differently |
| Everything else | no pages (`NULL`) |

Extraction returns the text plus character ranges per page; it never changes
the extracted text, so chunk boundaries and embeddings are what they were
before. After chunking, each chunk is located in that text in order, ignoring
whitespace (the chunker re-joins sentences), and gets the pages its characters
overlap; a chunk that crosses a page break records the range. A chunk that
cannot be located keeps `NULL`. A DOCX file with neither kind of page break
also keeps `NULL`. A file-index rebuild and a file copy re-chunk from the
stored chunks, so they carry the old chunks' pages over to the new ones.

Agent results show the page: a file `<source>` of `search_knowledge`, a
`read_file` `<chunk>`, and a `read_file` grep `<match>` carry `page="12"` or
`pages="3-4"` from `archive-tools-v30` on (conversations frozen earlier keep
their exact result format). The citation label stays `[file:id#chunk]`; the
agent may mention the page beside it. In the chat, a file citation chip and the
Citations tab show "p. 12" / "pp. 3–4", and opening a cited PDF, PPTX, or DOCX
starts the viewer at that page (DOCX scrolls to the page as laid out by the
viewer, best effort). Without a page the viewer opens as before.

`file.page_index_version` stamps every file version ingested with page
awareness. Files ingested earlier have no pages until they are re-ingested;
the explicit `apsor-archive reindex-pages` command queues that re-ingest (see
[Configuration](./configuration.md#page-re-index)).

### Do I need an embedding model key?

No. The default signed feature-hashing embedder runs offline and gives real
lexical vector recall. BM25 over CJK bigrams handles exact terms and names. If
you want semantic or cross-lingual recall, point the service at an
OpenAI-compatible embedding endpoint:

```bash
mkdir -p .secrets
cat > .secrets/openai.env <<'EOF'
APSOR_EMBEDDING_PROVIDER=openai
APSOR_EMBEDDING_BASE_URL=https://api.openai.com/v1
APSOR_EMBEDDING_MODEL=text-embedding-3-small
APSOR_EMBEDDING_DIMENSION=1536
APSOR_EMBEDDING_API_KEY=sk-...
EOF
chmod 755 .secrets
sudo chgrp 10001 .secrets/openai.env
chmod 640 .secrets/openai.env
```

The Settings page can also store this configuration in the database. After
changing the embedding model, open Settings and run **Re-embed library** (or call
`POST /api/v1/settings/providers/embedding/reindex`) so existing chunks get vectors in
the new dimension. Until then, text search still works and vector search skips
the incompatible chunks.

### What is a signed hashing embedder?

It is a deterministic feature-hashing vectorizer, not a trained neural model.
Each token (a CJK bigram, a Latin word, or a Latin trigram) is hashed with
BLAKE2b into one of 384 buckets. One bit of the digest becomes the sign, so
collisions partially cancel instead of always adding up. The bucket values are
accumulated and the vector is L2-normalized.

```text
token -> BLAKE2b -> bucket 0..383 + sign(+1/-1) -> accumulate -> normalize
```

Consequences:

- **No model download, no GPU, no key.** It runs on the CPU in microseconds per
  chunk and needs only a few kilobytes of RAM per vector.
- **Lexical, not semantic.** `car` and `automobile` are different tokens. BM25
  handles exact terms, but query phrasing matters.
- **Deterministic.** The same text always produces the same vector, which makes
  ingestion and tests reproducible.

### How vector search is stored and scanned

This applies to every embedder, hashing or hosted.

- **Stored in pgvector.** Each chunk's embedding is a pgvector `vector`
  (float32) in `chunk.embedding`. Its dimension follows the configured model:
  384 for the hashing embedder, 1536 for `text-embedding-3-small`. After a
  model change, rows of the old dimension are skipped by vector search (text
  search still finds them) until **Re-embed library** refreshes them.
- **Exact scan at personal scale.** Recall scans up to 20,000 of the owner's
  vectors in `id` order (`APSOR_SEARCH_VECTOR_SCAN_LIMIT`), entirely in one SQL
  statement and without an approximate (HNSW or IVFFlat) index. The scan scores
  a trigger-maintained fp16 copy (`chunk.embedding_half`, scaled by a power of
  two) and keeps a shortlist that provably contains every row of the exact top
  results; only those rows are re-scored with the exact float32 cosine (`<=>`)
  and ranked, so the result equals an exact full scan. The margin proof lives
  in `backend/app/module/knowledge/domain/vector_recall_domain.py`. The archive
  and history vector scans run concurrently with BM25 on short-lived sessions
  that carry the same owner's RLS context. At a much larger corpus, an
  approximate index or a hosted vector store would trade exactness for speed;
  the `EmbedderProtocol` boundary stays the same.


## Data model

The schema follows three rules: source metadata lives in its owning table, the
unified chunk table stores only the source key, and every private row carries
exactly one owner.

```text
file ─────────────┐
folder ───────────┤
memory ───────────┼──> chunk ──> chunk_ngram
memory_summary ───┤
agent_entry ──────┘  (source_kind = history)
```

The private archive tables below carry `user_id bigint NOT NULL`. The exceptions
are the global config tables (`agent_config`, `ingest_config`,
`system_prompt_section`, `mcp_lan_host`, and the four provider tables), which are shared
deployment configuration, and the auth tables (`app_user`, `user_session`),
which hold identity rather than archive content.
Parent/child links in private tables use composite `(id, user_id)` foreign keys,
so a row cannot point into another account's lineage. Forced PostgreSQL
row-level security on the `apsor_app` role is the database backstop; request
transactions set `app.user_id` for the duration of one transaction. Auth tables
deliberately stay outside RLS because login and session lookup happen before a
user context exists; global config tables are read-all/root-write.
`storage_cleanup_run` is the one root-only table (the storage cleanup audit
ledger, readable and writable only by a root transaction); its per-account
counts and deletions run in each owner's own RLS session, never through a
widened policy, and leave an owner-only `storage_cleanup_notice` (and a
`storage_cleanup_tombstone` per pruned version).

- `file`: one row per version. `is_current` and `deleted_at` are soft state;
  ids are never reused. File leaves are not duplicated in the folder table:
  their placement is `raw_file_path`. `storage_backend` records `local`, `r2`, or
  `s3` for the original bytes and is null exactly when `storage_key` is null.
- `folder`: explicit folder records (`parent_id`, `path`, `name`, `depth`).
  Empty folders and folder identity survive independently of files. Uniqueness
  is per account: `(user_id, path)`.
- `chunk`: `(source_kind, source_id, chunk_index)` with an optional pgvector
  `vector` embedding and its trigger-maintained `halfvec` copy.
  `source_kind` is `file`, `memory`, `summary`, or `history`; a history chunk's
  `source_id` is the immutable `agent_entry` id and its content is one raw
  256-character window.
- `chunk_ngram`: the inverted index used by BM25.
- `memory`: linear timeline with an auto-generated `title`, `supersedes_ids`,
  `superseded_by_id`, `status=active|deprecated`, and the direct-retirement
  provenance `deprecated_at` / `deprecated_reason`. A deprecated row must have a
  successor or a `deprecated_at` timestamp.
- `memory_summary`: period, source memory ids, themes, generator, and model.
- `chat_provider_config` / `embedding_provider_config` /
  `web_search_provider_config` / `web_fetch_provider_config`: one row per saved
  provider, with an encrypted API key, a safe hint, and the model/base
  URL/dimension. `chat_provider_config` also stores an optional
  `max_output_tokens` and admits `anthropic`, `deepseek`,
  `openai-compatible`, and `none`; a chat row is an endpoint that accounts are
  assigned to. A partial unique index on `is_active` enforces one active row
  per capability. `web_search` and `web_fetch` are independent credentials.
- `app_user`: one row per account. `role` is `root` or `user`; `is_active`,
  `must_change_password`, `disabled_at`, `created_by_user_id`, and the password
  audit timestamps model the account lifecycle. The five assignment columns are
  the AI endpoint row ids `chat_provider_config_id`, `aux_provider_config_id`,
  `chat_backup_provider_config_id`, and `aux_backup_provider_config_id`, plus
  the optional `chat_compaction_threshold_tokens` (the account's one context
  limit); the
  model and reasoning effort always come from the endpoint row. A partial unique index enforces exactly
  one root, and usernames stay globally unique and immutable.
- `user_profile_card`: ordered title/content cards that describe the account; the
  full set is frozen into a new conversation as the `user_profile` section.
- `frequently_used_prompt`: private, account-editable shortcuts for the empty
  chat page, ordered by `sort_order` and capped at 20 rows per account.
- `librarian_access`: the account's optional "ask before" switches for the
  librarian's library changes (`ask_before_write`, `ask_before_move`,
  `ask_before_trash`); owner-only, and a missing row means every switch is off.
- `agent_conversation` / `agent_entry` / `agent_run`: the persistent agent's
  transcript scope, immutable entry log, and per-submission run state.
  `agent_commit_seq` groups entries written in one transaction. Page snapshots
  are `pi.page-context` entries in the same log, not a separate table.
- `agent_approval`: durable pending/approved/rejected/expired human decisions for
  confirmation-required writes, with validated arguments, a safe preview, and
  the loop snapshot used to resume the waiting run.
- `mcp_server` / `mcp_server_tool`: the account's remote MCP servers and the
  tools each one lists. A server row holds the URL, the encrypted header map,
  the header names, a key hint, the negotiated protocol era and version, the
  last test result, and the server's own `instructions` (shown to the owner,
  never to the model). A tool row stores the definition, its SHA-256
  `definition_hash`, the `approved_hash`, the owner's `permission`
  (`allow`/`ask`/`off`), and `state` (`active` or `pending`); it references its
  server through the composite `(server_id, user_id)` key. Both are owner-only
  under RLS. `mcp_lan_host` is the global, root-written home-network allowlist.
- `agent_config`: one row (`id=1`) with the sixteen validated runtime limits
  used by the agent loop and the settings API, including the compaction
  threshold (the one context limit) and the escalation switch. It holds no
  context window, output cap, or compaction template: the model's window and
  maximum output come from the model catalog or the endpoint row.
- `saved_question`: the account's Q&A library. `question` is user-authored;
  `answer`, `citations`, `conversation_id`, and the run status/error fields are
  written only by an ask. `conversation_id` uses `ON DELETE SET NULL`, and
  `last_asked_at` records the most recent attempt.
- `file_ingest_job`: the durable intake queue. It stores the source kind, path,
  payload key and backend, status/stage, `progress_pct`, chunk counts, bounded
  error fields, and attempt/timestamps. A path can have only one active job per
  account. The job points at its staged file, clears that link on failure, and
  the file and chunks become current only when the job publishes them.
- `file_thumbnail`: one tiny WebP per file version, keyed by `file_id`, with
  `status` (`ready`, `none`, or `failed`), pixel size, SHA-256, generator
  version, and attempt count. It cascades with its file.
- `companion` / `companion_frame` / `companion_preference`: an account's custom
  chat companions, their encoded AVIF (or WebP) frames per action with position,
  size, and SHA-256, and the account's companion choice, visibility, motion
  level, and position.
- `companion_story` / `companion_bond`: an account's per-locale persona
  overrides for a companion, and the run and conversation counts plus when
  they first met.
- `memory.subject` splits the one memory table: `user` (the archive),
  `agent` (the account's own agent memories, shared by all its librarians and
  the plain assistant), and `story` (the librarians' central story: global
  rows with `user_id IS NULL` and a `locale`, read by every account of that
  story language, written only by root). Their chunks use the same `chunk` /
  `chunk_ngram` tables with `source_kind = 'agent_memory'` or
  `'story_memory'`; archive search lists its kinds and filters its owner, so
  it never sees either. The agent's `scope="self"` look-ups run one SQL
  statement per lane over `(subject = 'agent' AND user_id = <account>) OR
  (subject = 'story' AND locale = <account's story_locale>)`, filtered before
  the limit.
- `ingest_config`: one row (`id=1`) with the validated worker poll, extraction,
  in-flight, embedding, and chunk-size settings. It is not a chunk source; the
  queue references the file that is eventually published.

Original bytes are not stored in PostgreSQL. They live on local disk, in the private R2
bucket, or in an S3-compatible bucket (RustFS by default), selected per file by
`storage_backend`; the extracted chunks
and their n-grams remain in PostgreSQL.

Uploads and downloads stream original bytes in 1 MiB chunks instead of loading
whole files into memory. `POST /files/async`, the deprecated synchronous `POST /files`,
chat images, and companion frames read the request body chunk by chunk and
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
single-file copies, copying a shared item, and chat-image promotion stream from
one stored object into another, hashing the bytes as they pass.

Parsers that need random access to the whole file (PDF, DOCX, PPTX,
spreadsheets, thumbnails, and image decoding) never receive an in-memory
original. The ingestion worker and the synchronous `POST /files` stream the
original into a private temporary file and hand the parser its path, so memory
holds one chunk plus what the parser decodes; the temporary file is deleted
when extraction ends, whether it succeeds or fails. Chat images and companion
frames are decoded from such a file too, so only the decoded image and its
small re-encoded output are in memory. Three inputs are still read whole
because their consumer needs one buffer: a plain-text original (decoded as a
single string, bounded by the upload limit), an image sent inline to a vision
provider, and the chat images attached to an agent turn.

Code, comments, and documentation are written in English, which is canonical.
The interface and this README also ship complete Traditional and Simplified
Chinese translations that are updated together with the English source.
