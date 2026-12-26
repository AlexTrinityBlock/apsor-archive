# Chunks and retrieval

**English** · [繁體中文](zh-TW/chunks-and-retrieval.md) · [简体中文](zh-CN/chunks-and-retrieval.md)

This page explains how a file, a memory, or a past conversation becomes
searchable, and how a search turns a question into a ranked list of passages.
It is written for a curious reader first; the exact tables, limits, and
versions follow each plain-language opening so you can verify every claim in
the code.

Related pages: [Architecture](./architecture.md), [Features](./features.md),
[Configuration](./configuration.md), [The agent](./agent.md).

## Contents

1. [The idea in plain language](#the-idea-in-plain-language)
2. [From file to text: extraction](#from-file-to-text-extraction)
3. [The chunker](#the-chunker)
4. [The `chunk` table](#the-chunk-table)
5. [Character ranges and verbatim reads](#character-ranges-and-verbatim-reads)
6. [Page spans](#page-spans)
7. [Contextual retrieval](#contextual-retrieval)
8. [Embeddings](#embeddings)
9. [Conversation-history windows](#conversation-history-windows)
10. [Retrieval: how a search answers](#retrieval-how-a-search-answers)
11. [What search never sees](#what-search-never-sees)
12. [How the agent reads files](#how-the-agent-reads-files)
13. [Glossary](#glossary)

## The idea in plain language

**What is this?** A language model cannot read a whole library for every
question, and a person cannot either. So the archive cuts everything it stores
into small passages called **chunks**, stores each passage with a vector that
represents its meaning, and at question time fetches only the few passages that
look relevant.

**Why overlapping pieces?** A phrase that straddles a cut would otherwise be
split in half and become hard to find. Each chunk therefore starts with the
last 32 characters of the previous one (the *overlap*), so any phrase of up to
32 characters appears whole in at least one chunk.

**One shape for everything.** Files, memories (the person's, the agent's, and
the story memories), and past conversation messages are all cut the same way:
windows of 256 characters, each repeating the last 32 characters of the one
before. Nothing about the shape is configurable.

**Two ways to judge a passage.**

- An **embedding** is a list of numbers (a vector) that represents the
  *meaning* of a passage. Two passages about similar things get vectors that
  point in similar directions, so `car` can find a passage that only says
  `automobile`. This is how candidates are found, so an embedding model is
  required.
- **BM25** is the classic keyword score. It rewards a passage that contains
  the words you typed, rewards rare words more than common ones, and does not
  let a very long passage win just by being long. It is computed at question
  time, only over the passages the meaning search already recalled, so no
  keyword index is stored.

**Worked example.** Take a 30-page PDF of about 9,000 words, roughly 55,000
characters. Cut into 256-character windows with a stride of 224 it becomes
about 245 chunks. One of them contains: "The Ford was repaired in March
after the gearbox failed." The archive stores:

1. the text itself (`chunk.content`);
2. its embedding (`chunk.embedding`);
3. where it came from: chunk number, character range, and PDF page.

You later ask "when did the car break down?". The embedding recognises that a
Ford is a car and that "gearbox failed" is a breakdown, so the chunk is among the
passages recalled by meaning. BM25 then scores those recalled passages on the
words of the query; it finds nothing for `car` here, because the chunk says
`Ford`, so the chunk is ranked by meaning alone. A second question, "Ford
March", recalls the same chunk by meaning too, and now BM25 also scores it high
because it holds both words. The two orders are merged (reciprocal-rank
fusion), so a passage that scores well in both rises to the top.

```text
file / memory / summary / chat message
        |  extract text, normalize
        v
   chunker  -->  overlapping chunks  (chunk table: text + embedding)
        |
        |  at question time
        v
   query embedding --> exact dot-product recall of 256 candidates per kind
                           |
                           +--> in-memory BM25 over those candidates --> RRF

   (files only, optional) short model-written context stored with each chunk
```

## From file to text: extraction

**What this is.** Before cutting, the archive needs plain text. Each file type
has its own reader. The original bytes are never changed; extraction only
produces text for the index.

| Input | How its text is produced |
|---|---|
| Plain text, Markdown, code, JSON, CSV, `.html`, `.htm`, `.svg`, `.xml`, `.css`, `.js`, `.yaml`, `.yml` | Decoded as text. HTML and SVG are indexed as text (their markup is searchable); their bytes are never executed on the app origin. |
| PDF with a text layer | Page text read with pypdf; pages without text keep their page number. |
| Scanned PDF | Pages rendered with PDFium and read by the vision model (OCR, Markdown tables, and a short layout note). |
| DOCX | Paragraphs and tables read from the file; embedded images go to the vision model. |
| PPTX | Per slide: shape text, tables, and speaker notes; embedded images go to the vision model. |
| Spreadsheets (`.xlsx`, `.xls`, `.xlsm`, `.ods`) | Text only, never vision. Each sheet becomes a Markdown table under `## Sheet: <name>`. Bounded to 10,000 rows per sheet, 100 columns, and 4,000 characters per cell, behind zip and grid-size guards. |
| Images (`.jpg`, `.jpeg`, `.png`, `.webp`) | The vision model returns the verbatim text, Markdown tables, and a description, composed under English section headings. |

Vision extraction needs a vision-capable model; a vision-extracted file records
the hash of the rendered prompt, its mode, and the language. The two prompt
templates and the description language are settings (see
[Configuration](./configuration.md)). Re-ingest of an existing image, PDF,
DOCX, or PPTX is a durable job that forces the vision pass and publishes a new
version.

Durable ingestion runs as `queued -> parsing -> chunking -> embedding ->
summarizing -> ready` (or `failed`) in `file_ingest_job`. Pasted text,
Markdown edits, copies, memories, and summaries are indexed inside the request
instead. All of them write through one path, `IndexerService`
(`backend/app/module/knowledge/service/indexer_service.py`), so there is exactly
one chunking and embedding pipeline.

A file whose text produces more chunks than `max_chunks_per_file` (default
10,000, `TooManyChunksError`) is refused. A 2 MiB text file is about 9,400
windows.

## The chunker

**What this is.** One function cuts every indexed text: `text_windows` in
`backend/app/shared/text/windows.py`. It is deterministic: the same text always
gives the same windows. The constants `WINDOW_CHARS = 256`,
`WINDOW_OVERLAP_CHARS = 32`, and `WINDOW_STRIDE_CHARS = 224` are defined there
and nowhere else.

**Normalization.** Before cutting, `normalize_window_text` turns `\r\n` and
lone `\r` into `\n`, removes NUL characters, and trims outer whitespace.

**Algorithm.** The normalized text is walked in steps of 224 characters; each
window is the next 256 characters, so neighbouring windows share 32. A text of
at most 256 characters is one window, and the last window is emitted only when
the previous one did not reach the end. A window is an exact slice of the
normalized text: no sentence logic, no stripping, no token estimate. A
whitespace-only window is dropped and the 1-based numbers count only the
windows kept.

**Who calls it.** Every indexed text goes through it the same way (cut, build
drafts, write chunks, replace on edit):

| Text | Caller | What is kept besides the window |
|---|---|---|
| File | `chunk_text` (`chunking_domain.py`), via `chunk_with_pages` | character range in the original (`char_start`, `char_end`) and pages |
| Memory, agent memory, story memory | `MemoryService`, `StoryMemoryService` (both through `chunk_text`) | the memory id; story windows have no owner |
| Periodic summary | `SummaryService` (through `chunk_text`) | the summary id |
| Past conversation message | `AgentHistoryIndexer` (through `chunk_text`) | the `agent_entry` id |

**Search result counts.** The only chunk-related setting is how many results of
each kind a search keeps, one global row managed by root (`file_index_config`,
`backend/app/module/knowledge/domain/file_index_domain.py`):
`file_search_top_k`, `memory_search_top_k`, and `summary_search_top_k` (1 up to
the candidate pool, default 16 each); "reset" restores 16. Every count is bounded by the candidate pool
(`search_candidate_limit`, 256 by default): the settings API reports the bound
as `limits.top_k_max`, and saving a larger value returns `400 invalid_request`.
If the pool is made smaller, every bound shrinks with it, and a stored count
above the pool simply returns at most the pool, because a kind cannot return
more than it recalled.

**Shape key.** Every file version records the shape its chunks were cut
with in `file.chunk_profile`: `WINDOW_SHAPE`, currently `windows:256:32:w1`
(`w1` is `WINDOW_VERSION`; bump it when `text_windows` output changes for the
same input). A file with any other key (for example `chars:4000:500:c1` or
`tokens:256:32:c1+e1`, the shapes before the windows) is "out of date" until it
is re-cut.

**Re-cutting older indexes automatically.** The dedicated worker's
`WindowReindexWorker`
(`backend/app/module/knowledge/service/window_reindex_worker.py`) brings every
index cut before the windows to the window shape, with search working
throughout:

- **Memories** (all three kinds) are re-cut one memory per transaction: the
  memory row is locked, its old chunks are marked non-current, and its windows
  are written before the commit, so a search sees either the old chunk or the
  new windows. A memory is old-shape while it has a current chunk longer than
  256 characters, so the data itself is the to-do list and a restart carries
  on. Each account's memories run in its own session; the ownerless story
  memories in a root system session.
- **Files** are re-cut by the durable rebuild below: the worker queues an
  `outdated` rebuild with `requested_by = 'system'` for every account that
  still has an out-of-date file, at start and then at most once a day. A
  system rebuild never calls a model: each new window keeps the context of the
  old chunk it overlaps most.

**Per-account rebuild.** Besides the automatic system jobs, the owner (or root,
queueing one job per account) can start a rebuild, through
`file_index_rebuild_job`
(`queued, running, paused, cancelling, cancelled, completed, failed`;
`requested_by` is `self`, `root`, or `system`). The worker
(`backend/app/module/knowledge/service/file_index_rebuild_worker.py`) works file
by file and never holds a database session across a model or embedding call:

1. **Plan**: read the file's current chunk texts.
2. **Cut and contextualize**: rebuild the text from the old chunks
   (`reassemble_chunks` removes the overlap they were built with, so no
   re-extraction and no vision calls), cut it into windows, and give each
   window its context: carried from the old chunks in a `system` job, written by
   the account's auxiliary model in a `self` or `root` job.
3. **Stage**: write the new chunks through `IndexerService` with
   `is_current = false` and `chunk.rebuild_job_id` set to the job. Every search
   ignores them.
4. **Swap**: in one short transaction, lock the file; if it is still current,
   replace its chunks with the staged rows and stamp `file.chunk_profile`;
   otherwise discard the staged rows.

Search therefore keeps working: each file is wholly old or wholly new. A spent
chat or embedding allowance pauses the job before the file is touched, and the
owner can resume or cancel it; the worker requeues a paused `system` job by
itself at its next daily pass. Pages and character ranges are carried over from
the old chunks. A copy of a file is rebuilt the same way, from stored chunks.

## The `chunk` table

**What this is.** One table holds every searchable passage, whatever it came
from. Source metadata stays in the owning table and is joined by
`(source_kind, source_id)`. One vector column and one result format serve
all sources
(`backend/app/module/knowledge/model/chunk_model.py`).

`source_kind` values:

| `source_kind` | What `source_id` points to | Notes |
|---|---|---|
| `file` | `file.id` (one version) | The only kind with context, pages, and staged rebuild rows. |
| `memory` | `memory.id` with `subject = 'user'` | The memory's 256-character windows. |
| `summary` | `memory_summary.id` | The summary's 256-character windows. |
| `history` | `agent_entry.id` | A 256-character window of a past message. |
| `agent_memory` | `memory.id` with `subject = 'agent'` | Windows of the account's own agent memories; never in archive search. |
| `story_memory` | `memory.id` with `subject = 'story'` | Windows of the global story memories, one set per memory; `user_id IS NULL`; never in archive search. |
| `life_story` | `memory.id` with `subject = 'life_story'` | Windows of a published life story a librarian wrote for the account, written by the worker in the owner's session; only in that librarian's self pool; never in archive search. |

Main columns:

| Column | Meaning |
|---|---|
| `id`, `user_id` | Primary key and owner. `user_id` is `NULL` only for `story_memory` (enforced by a check constraint). Row-level security keeps each account to its own rows. |
| `source_kind`, `source_id`, `chunk_index` | The source and the chunk's 1-based number within it. |
| `content` | The chunk text as stored. Never changed by contextual retrieval. |
| `context` | Optional model-written context (file chunks only, enforced by a check constraint). |
| `char_count`, `token_count` | Length of `content`; `token_count` is the number of index terms of the text (context included); it is kept as metadata and no longer used for ranking, because BM25 lengths are measured on the candidate text at query time. |
| `char_start`, `char_end` | Half-open character range of the chunk in its text (both `NULL` or both set). |
| `page_start`, `page_end` | Inclusive 1-based page range (both `NULL` or both set, `page_start <= page_end`). |
| `embedding` | pgvector `halfvec`: the L2-normalized embedding rounded to fp16, the only vector column; `NULL` means pending. |
| `embedding_model`, `embedding_failures` | Which model produced the vector; per-chunk failure count for the backfill. |
| `is_current` | `false` for superseded versions, deprecated memories, deleted conversations, and staged rebuild rows. |
| `rebuild_job_id` | Set only while a rebuild stages the row (file chunks, never current). |
| `created_at`, `updated_at` | Timestamps. |

A partial unique index allows one current row per `(user_id, source_kind,
source_id, chunk_index)`.

**Query-time terms.** There is no stored keyword index: the former
`chunk_ngram` inverted table was dropped by migration `f3a8c1e6b2d9`. BM25 terms
are produced when a search runs, by `backend/app/shared/text/ngram.py`, for the
query and for the candidate text alike: text is normalized with NFKC,
lower-cased, and punctuation becomes whitespace; then overlapping CJK
**bigrams** (two adjacent characters, so a Chinese word is found without a word
segmenter) and **Latin words** (lower-case letters and digits, one letter long
only if it is a digit) become terms. For example `咖啡館` becomes `咖啡` and `啡館`.
The signed-hashing embedder additionally uses Latin trigrams of words with five
or more letters; they are never BM25 terms.

## Character ranges and verbatim reads

**What this is.** Every chunk can say exactly which characters of its text it
covers, so the agent can report "chunk 3 of 12, characters 4,001 to 6,000 of
23,456" and quote the original byte for byte.

- `char_start` and `char_end` are half-open offsets (`[start, end)`). For a
  plain-text file they are offsets into the decoded stored original, so
  `original[char_start:char_end]` is exactly the text the chunk came from. For
  other formats they are offsets into the normalized extracted text.
- New chunks get their range **while they are cut**, never searched for
  afterwards, so repeated text is placed exactly (`RawOffsets` maps positions in
  the normalized text back to the raw text).
- `read_file` shows the original slice (a *verbatim read*), not the normalized
  window text kept for embeddings, but only when `verbatim_slice` confirms that
  the slice holds exactly the chunk's non-whitespace characters. A range that
  does not match (a re-cut file, a changed original) is never shown as if it
  were the chunk.
- Stored windows are placed exactly: each is expected one stride after the
  previous window. Chunks of an older shape are placed by matching their
  non-whitespace characters.
- **Older chunks** were stored before ranges existed (and chunks re-cut from
  rebuilt text by a rebuild or a copy start without them). The worker's
  `ChunkRangeBackfill` loop
  (`backend/app/module/knowledge/service/chunk_range_backfill.py`) fills them in
  the background, never on a request path:
  - It discovers file ids with `char_start IS NULL` across accounts in a
    maintenance session that returns ids only, then processes each file in its
    owner's RLS session. It skips staged rows.
  - A plain-text file's chunks are located in its stored original, so their
    ranges index the original exactly like new chunks. Other files' chunks (and a
    text version that never stored an original) are placed in the text
    reassembled from the chunks.
  - A file in the **paper basket** is filled too, because its original is kept
    until it is purged; a restored file already has its ranges.
  - Only rows that are still `NULL` are written, so the loop is idempotent. The
    cursor lives in memory; a file that cannot be placed is skipped until the
    process restarts, and a restart is always safe because a `NULL` range is the
    to-do list.

## Page spans

**What this is.** For paged documents the archive records which pages a chunk
came from, so an answer can say "p. 12" and the viewer can open at that page.

| Format | What a "page" is |
|---|---|
| PDF (text layer) | the PDF page; pages without text keep their number |
| Scanned PDF (vision) | the rendered page the vision text came from |
| PPTX | the slide number |
| DOCX | the page as Word last laid it out (`w:lastRenderedPageBreak`), or explicit page breaks when there are none; approximate, because another renderer may paginate differently |
| Everything else | no pages (`NULL`) |

Extraction returns the text plus `PageSpan` ranges (character offsets and the
page they came from) and never changes the text, so chunk boundaries and
embeddings are the same as without pages
(`backend/app/module/knowledge/domain/page_span_domain.py`). After cutting,
each window gets the pages its characters overlap; a window that crosses a page
break records the range. A chunk that cannot be located keeps `NULL`.

`file.page_index_version` is stamped with `PAGE_INDEX_VERSION` (currently `1`)
for every version ingested with page awareness. Files ingested earlier have no
pages until re-ingested. Nothing does that on deploy; the explicit command
`apsor-archive reindex-pages` queues ordinary durable re-ingest jobs
(`reingest_mode = 'pages'`) for current PDF, DOCX, and PPTX files whose chunks
predate pages (see [Configuration](./configuration.md)). A rebuild or a copy
carries the old chunks' pages to the new ones.

## Contextual retrieval

**What this is.** A chunk cut from the middle of a long document often lacks
the words that name what it is about ("It was approved the following week").
Contextual retrieval asks a model to write one to three sentences that situate
the chunk (which document, which section, what "it" is, which dates), and
indexes that note together with the chunk. For **file chunks only**.

How it works:

1. After chunking, the durable worker asks the account's **auxiliary** chat
   model (no global or environment fallback) for a context per chunk. The prompt
   holds the file path, up to two chunks before, the chunk, and up to two after.
   A single-chunk file gets a short summary of the whole document instead.
2. Each request is capped at 100 output tokens (`CONTEXT_MAX_OUTPUT_TOKENS`); a
   reply cut off by the cap is trimmed to its last complete sentence. Stored
   text is capped at 800 characters.
3. The context is stored in `chunk.context`. `chunk.content` never changes, so
   display, citations, `read_file`, and grep all see the original text.
4. The **composed text** is `context + "\n\n" + content`
   (`compose_contextual_text`). The embedding and `token_count` are built from it,
   and the search scores BM25 over it too, so both the meaning recall and the
   keyword score can match a word that appears only in the context. The
   embedding backfill and an embedding reindex use the same composed text.
5. Calls use bounded concurrency shared by the whole worker, with exponential
   backoff. If no auxiliary model is assigned, the chat allowance is spent, the
   file has more chunks than `APSOR_CONTEXTUAL_RETRIEVAL_MAX_CHUNKS`, or a call
   keeps failing, that chunk keeps `context IS NULL` and is indexed as plain
   text. Context generation never fails an ingestion. Usage counts against the
   account's chat allowance.

Request-path writes (pasted text, Markdown edits, copies) do not call the model
and store no context. Existing chunks are never rewritten on read or deploy; the
explicit command `apsor-archive recontextualize` fills the missing contexts of
current file chunks and re-embeds just those chunks (see
[Configuration](./configuration.md#contextual-retrieval)).

**Cost.** One request per chunk, with input of roughly the chunk plus four
neighbours plus about 250 tokens of instructions. A file therefore costs roughly
five times its own length in input tokens. With 256-character windows a file
makes about one request per 224 characters, about 2.3 times as many requests as
the former default shape (256 estimated tokens, about 515 characters per chunk),
each with a smaller input. The automatic re-cut of older files makes no
requests: it carries the old contexts. This trade-off is intentional.

## Embeddings

**What this is.** An embedding is the meaning of a passage as a vector. Two
passages with similar meaning score high against each other (the angle between
their vectors is small; for unit vectors the dot product is the cosine).

**An embedding model is required.** Search recalls by meaning first, so a
deployment needs a working embedder. Choose one of these ways:

- **The built-in small model (default).** `docker-compose.yml` runs
  `blink-multilingual-64M` (256 dimensions, a static token-embedding model) as
  an OpenAI-compatible `embedding` service on the Compose network; it needs no
  key and no external service. The optional `docker-compose.embedding-a8m.yml`
  override swaps in the stronger `bekko-embedding-v1-a8m` (384 dimensions,
  sentence-transformers with OpenVINO on the CPU, the model's full 8192-token
  window); see [Configuration](./configuration.md).
- **An external OpenAI-compatible embedding API**, such as
  `text-embedding-3-small` (1,536 dimensions), configured in Settings ->
  Provider registry -> Embedding or in `.secrets/openai.env`, with
  `docker-compose.embedding-external.yml` switching the local service off.

An embedding row's provider is `hashing`, `openai` (any
OpenAI-compatible endpoint, including the local model), or `none`; the choice
and the model live only on the row in Settings, and with no active row startup
seeds one for the bundled local model. The **signed
feature-hashing** embedder is deterministic, offline, 384-dimensional, and needs
no key: each token (CJK bigram, Latin word, Latin trigram) is hashed with BLAKE2b
into one of 384 buckets, one digest bit gives the sign, and the vector is
L2-normalized. It is lexical, not semantic (`car` and `automobile` are different
tokens), so it is only a weak default and **not recommended**; with `none`, or
whenever no query vector can be made, search returns nothing.

**Changing the model.** Every vector read compares only rows written by the
active model, at its dimension, so two models never meet in one similarity,
not even when they share a dimension (the hashing embedder and a8m are both
384). When the model changes, in Settings or by switching the Compose
embedding service, the worker's vector maintenance loop re-embeds every chunk
whose `embedding_model` differs, account by account, and then rebuilds the
HNSW index if it is in use (see
[Background work](background-work.md#411-vector-maintenance)). Search keeps
working during the run: a query vector of the old model can no longer be made,
so recall covers the chunks already re-embedded and grows as the run advances.
**Re-embed library** (`POST /api/v1/settings/providers/embedding/reindex`) still
re-embeds every current chunk at once, through the same batch code.

**Storage.** `chunk.embedding` is a pgvector `halfvec` without a fixed
dimension, so rows of different models and dimensions can coexist during a
model change; recall filters by `embedding_model` and `vector_dims`. It holds an **fp16 unit vector**: whatever the
provider returns (float32 or float64 JSON, any scale, normalized or not), the
backend divides by the largest magnitude, then by the L2 norm, and rounds each
component to fp16 once (`to_unit_half` in
`backend/app/shared/unit_vector.py`). The
`UnitHalfVector` column type applies this on every write, so a high-precision
embedding API needs no configuration, and queries are prepared the same way.
Cosine ignores length, so normalizing changes no score, and the dot product of
two unit vectors equals their cosine; components lie in
[-1, 1], far below the fp16 limit, so overflow is impossible. A zero vector stays
zero and never scores, and non-finite input is rejected. Each vector costs about
2 bytes per dimension (256 dimensions is about 0.5 KB, 1536 about 3 KB). In
tests the fp16 score differs from the float64 cosine by under 1e-3; on a copy of
a real archive (20,474 chunks, 384 dimensions) the largest score change was
0.000046 and the chunk table shrank from 68 MB to 36 MB, so only near-ties can
swap order. This replaced an earlier float32 column with a trigger-maintained
fp16 shortlist copy.

**Pending embeddings.** An embedding failure never loses a passage. When the
provider is out of credits, rejects the key, is unreachable, or the account's
allowance is spent, every ingestion path still stores the text and leaves
`embedding IS NULL` (pending). A pending chunk is **not searchable** until the
worker's `EmbeddingBackfill` loop (`APSOR_EMBEDDING_BACKFILL_ENABLED`, on by
default) embeds it; each backfill that embeds chunks bumps the account's search
cache version, so the passage shows up in the next search. The loop fills
pending vectors in:

- Provider failures (billing, quota, authentication, rate limits, outages) open a
  circuit breaker with exponential backoff from 30 seconds up to 30 minutes and
  never count against a passage. It closes on its own after the backoff,
  immediately when the embedding configuration changes, or when root presses
  **Retry now** in the system notices.
- An account whose own embedding allowance is spent is skipped until root raises
  it or the period resets.
- A passage the provider rejects as input (HTTP 400, 413, or 422) is retried
  alone and counted in `embedding_failures`; after 5 failures it stays
  pending and is never searchable until its text or the provider changes.

Embedding batches during ingestion hold 16 chunks, with bounded concurrency and
a small retry. A durable job fails only when a provider refresh would switch
model or dimension in the middle of it, so one file never mixes two vector
spaces.

## Conversation-history windows

**What this is.** The agent can recall what was said in earlier conversations.
Each user or assistant message is cut into the archive's windows (256
characters, 32 overlapping, stride 224; `backend/app/shared/text/windows.py`); a
message at or below 256 characters is one window
(`backend/app/module/agent/domain/history_domain.py` builds the text). They are stored as
`chunk` rows with `source_kind = 'history'` and `source_id` = the immutable
`agent_entry` id, and they get embeddings like everything else. The raw text is stored with no XML tags; the id envelope is
added only when results are shown to the model.

The worker's history indexer discovers new `pi.user`, `pi.assistant`, and
`pi.compaction` entries by id across accounts and indexes them in the owner's
session. The model-written handoff note of a compaction entry is windowed into
the same lane and labelled as such; a longer full summary stored as
`pi.full-summary` parts is windowed under its own ids. Deleting a conversation
marks its windows non-current, so they leave the lane.

## Retrieval: how a search answers

**What this is.** A search takes a query of 1 to 200 characters and returns the
best passages from files, memories, and summaries, plus (separately) the best
past conversation windows. It is **vector first**: it recalls candidates by
meaning, scores the keywords of only those candidates, then merges the two
orders.

```mermaid
flowchart LR
  Q[query] --> E[query embedding]
  Q --> T[terms: CJK bigrams, Latin words]
  E --> V[exact dot-product recall: top 256 candidates per kind]
  V --> B[in-memory BM25 over the candidates]
  T --> B
  V --> R[reciprocal-rank fusion]
  B --> R
  R --> S[per-kind selection]
  S --> H[hydrate file / memory / summary]
  E --> HV[history lane: top 256 windows]
  T --> HV
  HV --> HR[BM25 + RRF, top 16]
```

`SearchService`
(`backend/app/module/knowledge/service/search_service.py`) runs these steps:

1. **Cache check.** The key is owner-scoped and includes the account's index
   version, the query, `result_number`, `include_history`, and the per-kind
   limits.
   Any file, memory, summary, or folder change bumps the version, and so does an
   embedding backfill that makes pending chunks searchable, so an old result can
   never be served after a change. Namespace `search_v7`; the TTL is
   `cache_ttl_seconds` (default 120). A cached payload that no longer validates
   counts as a miss. For the Search page and the agent the key also carries a
   shared-file fingerprint: the ids of the shares addressed to the account
   (of active owners), each sharing owner's index version, and the owner's
   name. Revoking a share, re-sharing (a new id), or any change to the owner's
   files or folders is a new key, so a cached shared hit never outlives its
   share, and the key stays in the caller's own namespace.
2. **Terms.** The query is normalized like indexed text and cut into unique CJK
   bigrams and Latin words.
3. **Query vector.** The query is embedded once, for both lanes. If there is no
   vector (no embedder, a spent embedding allowance, or a provider failure),
   search returns nothing; there is no keyword-only fallback.
4. **Vector recall.** A dot-product search (equal to cosine on unit vectors; an exact scan by default, or pgvector's HNSW index) takes, for each source kind (file,
   memory, summary) separately, the top `search_candidate_limit` (default 256)
   current chunks of the owner. Every kind is its own pool, so one kind cannot
   crowd another out. There is no similarity floor and no score threshold
   anywhere in retrieval: each pool ranks, then takes the top. A weak vector match that contains the query words
   can still be rescued by BM25. The single deliberate exception is the
   companion librarian's **topical recall** (`topical_min_similarity`, default
   0.30, in `companion_config`): that recall fires on its own, beside a
   document, an attachment, or a tool result, without the person asking, so a
   floor keeps unrelated memories out. Root can see and tune it in companion
   admin. It is a cosine value, so it depends on the embedding model and should
   be revisited when the model changes. Every other retrieval path, including
   self queries and story moments, stays threshold-free. Pending chunks (`embedding IS NULL`) are not in
   the scan. Details below.

   **Shared files.** On the Search page and in the agent's `search_knowledge`,
   files other accounts shared with this one, read-only, join the file pool.
   A second exact scan, run in its own statement under the recipient share
   scope (see [Security](security.md)), takes the top `search_candidate_limit`
   current chunks of the files an active share covers: the shared file itself
   or the files in a shared folder subtree, current versions only and never
   one in the owner's paper basket. Like the own recall it scores only
   vectors of the active embedding model at its dimension, so a sharing
   owner's chunk still waiting for a re-embed is left out, never compared
   across models; this scan is always exact, in HNSW mode too. The file pool
   then keeps the top `search_candidate_limit` of the own and shared
   candidates together by the same dot product, which (with exact search) is
   exactly the top of one scan over every file chunk the account may see. There is no separate pool, slot, or quota for
   shared files: BM25, RRF, and the file count rank them like the account's
   own. A shared chunk is read as text only: its contextual-retrieval
   `context` never leaves the database for the recipient, so BM25 scores its
   `content` alone. Memories, summaries, and history are never shared.
5. **In-memory BM25.** Only the candidates are scored lexically, on the text of
   `context + content` for file chunks and `content` for the others. The
   statistics come from the candidate set itself: the number of documents `N`,
   the average length, and each term's document frequency are counted over the
   256 candidates of that pool, with `k1 = 1.2` and `b = 0.75`. A query such as `ford march`
   naturally favours candidates with both terms. If no candidate matches and the
   query has CJK terms, a second pass retries with single characters (the
   unigram fallback).
6. **Reciprocal-rank fusion (RRF).** Within each pool, the vector order and the order of the
   candidates with a positive BM25 score (ties keep the vector order) are merged:
   each chunk gets `1 / (60 + rank)` from each order it appears in and the parts
   are added. A candidate with no text match keeps only its vector part, and one
   found by both beats one found by only one. Fusion uses ranks, not raw scores,
   because BM25 and vector scores are on different scales.
7. **Per-kind selection.** From each pool's fused order, the best N chunks are
   kept, so a short summary cannot be crowded out by many file chunks. N is the root-configured
   `file_search_top_k`, `memory_search_top_k`, or `summary_search_top_k` (1 up
   to the candidate pool each, default 16); an explicit `result_number` from 1 up to the
   candidate pool (the agent may pass one; a larger value returns at most the pool) replaces all three. Each kind can return up to its full N; it
   returns fewer only when that kind has fewer chunks. Every search returns up to N results even when nothing is truly relevant;
   there is no "nothing found" cutoff, and the outcome no longer depends on an
   embedding model's similarity baseline.
8. **Deduplicate and hydrate.** Chunks are de-duplicated by id and joined with
   their file, memory, or summary row. A memory hit is one window, exactly like
   a file or history hit: several windows of one memory can appear, each with
   its `memory_id`, window number `chunk`, `chunk_id`, and `memory_chars` (the
   whole memory's length). Nothing collapses them per memory; the agent opens
   the whole memory with `read_memory`. Because each pool holds 256 windows, a
   long memory takes several places in the memory pool, just as a long file
   does in the file pool. A summary hit is a window the same way, with its
   `memory_summary_id`, `chunk`, `chunk_id`, and `summary_chars`; the agent
   opens the whole summary with `read_summary`, and the search page's summary
   card loads it when expanded. A shared file hit carries `shared`: the
   share id and kind, the shared item's name, the path inside the share, and
   the owner (id, username, display name); its `raw_file_path` is
   `/<shared name>/<path inside the share>`, never the owner's own path.
   Each result's `matched_by` is
   `["vector"]` when only the meaning recall found it and `["text", "vector"]`
   when the keywords matched too. The search statistics report
   `vector_candidates` (the candidates recalled) and `text_candidates` (the
   candidates with a positive BM25 score).

### Vector recall: exact scan or HNSW

Root chooses the mode in **Settings → Search index → Vector search**
(`vector_search_config`, see
[Configuration](configuration.md#vector-search-exact-or-hnsw)). Both modes are
one SQL statement (`ChunkRepository.vector_candidates`,
`backend/app/module/knowledge/repository/chunk_repository.py`) over the same
rows: the owner's current chunks of the pool's kinds, written by the active
model at its dimension. Both score `-(embedding <#> query)`, the pgvector dot
product on the fp16 unit vectors, which equals the cosine up to fp16 rounding
(about 1e-3). No minimum similarity is applied, and ties keep `id` order.

**Exact** (the default) scores every matching row and keeps the top 256. There
is no scan cap, so the newest windows are always considered.

**HNSW** uses pgvector's own HNSW index; nothing approximate is written by hand.
The worker keeps one partial expression index for the active embedding space:

```sql
CREATE INDEX CONCURRENTLY ix_chunk_embedding_hnsw_<dimension>_<hash> ON chunk
  USING hnsw ((embedding::halfvec(<dimension>)) halfvec_ip_ops)
  WITH (m = <m>, ef_construction = <ef_construction>)
  WHERE embedding_model = '<model>' AND vector_dims(embedding) = <dimension>;
```

`chunk.embedding` has no fixed dimension, so the index is built on a cast to
the active dimension, and the predicate keeps every other model out of it. The
search repeats exactly that expression and predicate (the model and dimension
are rendered as literals so the planner can match the partial index even in a
prepared statement), orders by distance, and takes the top 256 in a
materialized subquery before sorting by score and `id`. Each statement first
sets `hnsw.ef_search`, `hnsw.iterative_scan`, `hnsw.max_scan_tuples`, and
`hnsw.scan_mem_multiplier` for its own transaction. The planner still decides:
for a small account or pool it scans exactly, and while the index is being
built or is invalid it cannot use it, so search runs exactly and never waits.

**Filtering and the full top-N.** An HNSW scan walks a graph of every account's
rows of that model, and the per-account filter (`user_id`, the kind, current
rows; RLS on top) is applied to what the walk returns. With iterative scans off,
pgvector returns at most `ef_search` rows before filtering, so a filtered pool
can come back short or empty. With `iterative_scan = relaxed_order` (the
default here) pgvector keeps walking until the filter yields the asked-for
rows, up to `max_scan_tuples` visited rows or the memory of
`scan_mem_multiplier`; `relaxed_order` may return rows slightly out of order,
which the outer sort corrects. If the HNSW statement still returns fewer rows
than asked for, the exact statement runs instead, so the pool is never cut
short. The fallback has a cost: a pool with fewer than 256 rows in total (a
small account, or a rarely used kind) always comes back short, so in `hnsw`
mode it runs both statements. Such a pool is small, so the exact repeat is
cheap, and the planner usually scans it exactly in the first place. The remaining risk is approximation, not truncation: a true neighbour the
graph walk never reaches is replaced by the next closest row. That is the
trade-off the measurement below quantifies.

### HNSW accuracy, measured on a real archive

**Method.** A copy of a real archive (22,047 embedded chunks from blink, 256
dimensions, plus 2,511 story chunks) was restored into a throwaway PostgreSQL
17 with pgvector 0.8. One account holds most of it (14,842 history, 1,214 file,
122 memory, and 124 agent-memory windows); three small accounts hold the rest.
328 chunks were drawn at random, stratified by account and kind, and each one's
own stored vector was the query, with that chunk excluded. Every query ran all
four pools (file, memory, summary, history; 916 non-empty pool queries) as
`apsor_app` under RLS with the production filters, once with an exact scan and
once through the partial HNSW index, both keeping 256 candidates. Recall@k is
the share of the exact top k that HNSW also returned in its top k. For the
end-to-end effect, a random 20 to 40 character slice of the query chunk's text
was the keyword query, the backend's own BM25 and RRF (k = 60) ran over each
candidate set, and the two top-16 lists were compared. Latency is the warm
median and 95th percentile of one search (the four pool statements, summed).
Builds used `CREATE INDEX CONCURRENTLY` with `maintenance_work_mem = 512MB` and
no parallel workers; `max_scan_tuples` and `scan_mem_multiplier` stayed at
pgvector's defaults. The queries were stored chunk vectors, which sit close to
other passages of the archive; a typed question lands in emptier regions of the
space, so recall for real queries may be somewhat lower than measured here.

**Build.** m 16 / ef_construction 64: 10.1 s, 16 MB. m 24 / ef_construction
128: 21.0 s, 18 MB.

**Exact scan latency.** One search: median 24.6 ms, p95 55.0 ms. Per pool
(median): file 2.6 ms, memory 0.8 ms, summary 0.4 ms, history 20.3 ms.

| m / ef_construction | ef_search | iterative scan | recall@10 | recall@40 | recall@256 | pools short | top-16 set differs | top-16 overlap | search ms (median / p95) |
|---|---|---|---|---|---|---|---|---|---|
| 16 / 64 | 40 | off | 0.787 | 0.664 | 0.506 | 52.4% | 51.1% | 67.9% | 5.7 / 23.9 |
| 16 / 64 | 200 | off | 0.931 | 0.852 | 0.621 | 52.4% | 43.8% | 82.6% | 10.7 / 34.0 |
| 16 / 64 | 400 | off | 0.968 | 0.911 | 0.738 | 40.3% | 33.3% | 88.5% | 13.1 / 42.6 |
| 16 / 64 | 40 | relaxed_order | 0.995 | 0.994 | 0.993 | 0% | 9.8% | 99.3% | 32.5 / 110 |
| 16 / 64 | 64 | relaxed_order | 0.996 | 0.995 | 0.993 | 0% | 8.7% | 99.4% | 39.0 / 116 |
| 16 / 64 | 100 | relaxed_order | 0.997 | 0.995 | 0.994 | 0% | 8.8% | 99.4% | 33.9 / 93 |
| 16 / 64 | 200 | relaxed_order | 0.998 | 0.996 | 0.995 | 0% | 6.7% | 99.5% | 34.3 / 105 |
| 16 / 64 | 400 | relaxed_order | 0.998 | 0.998 | 0.996 | 0% | 5.2% | 99.6% | 33.9 / 110 |
| 16 / 64 | 40 | strict_order | 0.970 | 0.970 | 0.974 | 0% | 24.3% | 97.2% | 36.6 / 132 |
| 16 / 64 | 400 | strict_order | 0.992 | 0.992 | 0.989 | 0% | 12.2% | 99.0% | 36.2 / 93 |
| 24 / 128 | 40 | off | 0.790 | 0.665 | 0.506 | 52.4% | 51.2% | 68.0% | 6.2 / 33.8 |
| 24 / 128 | 40 | relaxed_order | 0.999 | 0.998 | 0.997 | 0% | 4.9% | 99.6% | 39.9 / 173 |
| 24 / 128 | 100 | relaxed_order | 0.999 | 0.999 | 0.998 | 0% | 4.1% | 99.7% | 37.9 / 106 |
| 24 / 128 | 200 | relaxed_order | 0.999 | 0.999 | 0.998 | 0% | 3.4% | 99.8% | 39.8 / 90 |
| 24 / 128 | 400 | relaxed_order | 1.000 | 0.999 | 0.998 | 0% | 2.3% | 99.8% | 43.2 / 116 |
| 24 / 128 | 40 | strict_order | 0.986 | 0.987 | 0.989 | 0% | 15.2% | 98.5% | 37.0 / 109 |
| 24 / 128 | 400 | strict_order | 0.997 | 0.997 | 0.996 | 0% | 6.0% | 99.5% | 41.4 / 107 |

"Pools short" counts pool queries where HNSW returned fewer candidates than
the exact scan (production would then rerun them exactly). "Top-16 set
differs" counts pool queries whose final top 16 after BM25 and RRF holds a
different set of passages; "overlap" is the average share they still have in
common. The order of the top 16 differs more often than its set (22.5% at
16 / 64, `ef_search` 40, `relaxed_order`).

Per pool at 16 / 64, `ef_search` 40, `relaxed_order`: file recall@10 0.995 and
6.4% of top-16 sets differ, with a median of 21.4 ms against 2.6 ms exact;
history recall@10 0.992 and 21.0% differ, with 7.0 ms against 20.3 ms exact;
memory and the small accounts' pools were planned as exact scans, so they never
differed. EXPLAIN confirmed that the large pools used the partial index, and
that with iterative scans off the large account's file pool could return no row
at all: every one of the 40 graph candidates belonged to another account or
kind.

**What it means.**

- **How much accuracy HNSW costs.** With the recommended HNSW settings
  (16 / 64, `ef_search` 40, `relaxed_order`), about 0.5 to 0.7% of the 256
  candidates differ from the exact scan, and the final top 16 of a pool changes
  membership in about 10% of searches, about one result in 130 on average. The
  history pool, with its many near-identical conversation windows, accounts
  for most of the change.
- **Iterative scans are required.** With them off, half of the filtered pools
  came back short, which would be a hidden cap; `strict_order` is less accurate
  and no faster than `relaxed_order`. The default is therefore `relaxed_order`,
  the one departure from pgvector's defaults among the HNSW settings.
- **`ef_search` and the build.** Raising `ef_search` from 40 to 400 moves
  recall@256 only from 0.993 to 0.996. m 24 / ef_construction 128 halves the
  top-16 changes (4.9% against 9.8%) for twice the build time and 2 MB more,
  with no faster search; it is a reasonable choice for an owner who prefers
  accuracy, but the pgvector defaults stay the defaults.
- **Exact is the default mode.** At this size HNSW is not faster: it wins on
  the 14,842-row history pool (7.0 ms against 20.3 ms) but loses on a pool
  that is a small, filtered slice of the index (21.4 ms against 2.6 ms),
  because the walk visits many rows of other accounts and kinds. The four pools
  run concurrently, so the slowest pool sets the wait, and that is about 20 ms
  either way. Exact search is as fast and never differs. Switch to `hnsw` when
  one account holds several times more passages, and re-measure then.

The four recalls (file, memory, summary, and history; `SEARCH_LANES = 4`) run
concurrently, each on its own short-lived session that carries the same owner
and role, so row-level security applies to every lane. The process-wide lane
budget `SEARCH_LANE_CONNECTIONS` is 8, enough for two concurrent searches. When
no lanes are available the four recalls run one after the other on the request
session.

### The separate history lane

Conversation history does not compete with archive passages. For the same query:

1. Vector recall takes the top `search_candidate_limit` history
   windows (the same pool size as every other kind, 256 by default) (same vector search, restricted to `source_kind = 'history'`).
2. BM25 scores those windows in memory, with statistics taken from the
   recalled windows.
3. RRF fuses the two orders (constant 60) and keeps the top
   `HISTORY_RESULT_LIMIT = 16` (an explicit `result_number` replaces the 16). There is no similarity or text-length gate, so
   an unrelated query still returns up to 16 windows.
4. With no query vector, the lane returns nothing, like the archive lane.

History results are returned alongside the archive results (`history_results`)
and are always included, regardless of the archive-history switch. Each carries
the stable `agent_entry` id, which the agent expands with `history_message`.

### Design rationale

Earlier versions stored an inverted keyword index (`chunk_ngram`) next to the
vectors and ran BM25 over the whole corpus. In practice that table was usually
the largest object in the database (the inverted rows, their covering index, and
the primary key), and it had to be written and kept in step with every chunk. The
current design keeps only text and embeddings and computes BM25 on the few
recalled candidates.

The change was judged on 200 real queries, graded by a language model, and
scored by nDCG@10. Vector top-128 plus in-memory BM25 plus RRF stayed within
noise of the stored-table hybrid:

| Embedder | Stored BM25 table (hybrid) | Vector top-128 + in-memory BM25 + RRF | Difference (95% CI) |
|---|---|---|---|
| Local `bekko-embedding-v1-a8m` | 60.7 | 59.2 | -1.4 ([-4.5, +1.6]) |
| OpenAI `text-embedding-3-small` | 63.7 | 62.0 | -1.7 ([-3.7, +0.4]) |

A second judged run (200 real queries, nDCG@10, same pipeline) compared the
default small model with the stronger local one:

| Setup | nDCG@10 | Candidate recall in the top 128 |
|---|---|---|
| Stored BM25 table (old design) | 63.2 | not measured |
| `bekko-embedding-v1-a8m` | 63.1 | 92.3% |
| `blink-multilingual-64M` (default) | 58.6 (-4.4 vs a8m, 95% CI [-7.0, -1.8]) | 88.9% |

Candidate recall counts the directly relevant items that reach the top 128.
Fusing with RRF beat a BM25-only rerank by +2.6 for a8m (CI [+0.2, +5.1]) but
made no difference for blink (-0.1), because its vector order adds little. In
practice the first result is about as good, but blink misses somewhat more
related items when an answer needs several documents. Choose a8m or an external
API when that matters.

A later judged run (200 real queries, graded by gpt-5.4-mini) raised every recall
pool from 128 to 256 candidates: file nDCG improved by +1.1, +1.3, and +2.9 at top
8, 16, and 32, history by +0.5, +0.8, and +1.7, and memories were unchanged. That
run also set the default of 16 results per kind. The tables above were measured
at 128 candidates.

Pure vector order without the BM25 rerank was clearly worse (5.7 to 15 points
lower), which is why the in-memory BM25 stays. The trade-off is that a passage
the meaning recall misses cannot be rescued by an exact keyword hit, and that an
embedding model became a requirement.

## What search never sees

Every search path filters by owner (and the database enforces it again with
row-level security) and by visibility:

- **Staged rows**: chunks with `rebuild_job_id` set belong to an unfinished
  rebuild and are never returned, not even when history is requested.
- **Non-current rows**: older file versions, deprecated or superseded memories,
  and chunks of deleted files or conversations are excluded unless the caller
  asks for superseded versions (`include_history` / the agent's
  `include_superseded`); even then, staged rows stay hidden.
- **Other accounts**: one account's chunks and vectors are never in
  another account's own query. The one exception is read-only file sharing: the
  separate shared-file recall reads, under the recipient share scope, only the
  current chunks of files a share covers (see step 4); no other kind of another
  account's chunks is ever searchable.
- **Agent and story memories**: archive search lists only `file`, `memory`, and
  `summary` kinds, so `agent_memory` and `story_memory` chunks never appear
  there; the agent reads them through its own `scope = "self"` lookups, filtered
  in SQL before any limit.
- **Pending and mismatched vectors**: chunks without an embedding, and rows whose
  dimension differs from the active embedder, are not recalled, so they are not
  searchable until the backfill or **Re-embed library** gives them a vector.

## How the agent reads files

Search returns passages; to read around a hit the agent uses the `read_file`
tool (the full tool surface is in [The agent](./agent.md)). It addresses a file
by `file_id`:

- **Contiguous read.** One slice of the file's text of at most 4,000
  characters (`show_char_length`), starting at a character `offset` or at a
  chunk's first character (`chunk`). It reports `offset_start`, `offset_end`
  (exclusive), `total_chars`, `truncated`, and `next_offset`, and a `<seams>`
  element gives the chunks it touches, with their offsets and pages, as
  coordinates; the 32-character overlap is never repeated in the text. A
  plain-text file's text is its decoded original (`verbatim="true"`); any other
  file's is rebuilt from its windows on every read.
- **Grep within a file.** `grep` finds literal, case-insensitive terms
  (2 to 200 characters, at most 8 space-separated terms, quotes keep a phrase
  whole) inside that one file, and returns up to 20 matching chunk numbers with
  the matched terms and a 240-character snippet cut verbatim from the original.
  It is not a regular expression.
- **Page location.** `page` (1-based page, slide, or DOCX page) finds the first
  chunk that covers it and starts the read there; with `show_user_file` the
  viewer opens at that page. `page` and `grep` cannot be combined.
- **Unindexed text.** A text file whose job has not published yet is cut on
  the fly into the same windows, so it can still be read and grepped.

The practical routine is: search, open the best hit with a window of a couple of
neighbouring chunks, and grep the file when a name or number needs to be located
exactly. Results show page attributes (`page="12"` or `pages="3-4"`) while the
citation stays `[file:id#chunk]`.

## Glossary

- **Chunk / window**: one 256-character passage of text with its own embedding.
- **Overlap**: the last 32 characters of one window repeated at the start of the next.
- **Embedding / vector**: a list of numbers representing meaning; compared by
  dot product (equal to cosine similarity for unit vectors).
- **BM25**: a keyword scoring formula that favours rare matching terms and
  normalizes for passage length; here it is computed in memory over the recalled
  candidates only.
- **Bigram**: two adjacent characters, used as a term for Chinese, Japanese, and
  Korean text.
- **RRF (reciprocal-rank fusion)**: merging rankings by summing `1 / (k + rank)`.
- **pgvector / halfvec**: the PostgreSQL extension that stores vectors; `halfvec`
  is its 16-bit float type, used for every embedding.
- **Staged row**: a chunk written by a rebuild but not yet swapped in.
- **Pending embedding**: a chunk stored with its text but no vector yet; it is not searchable until the backfill embeds it.
- **RLS**: PostgreSQL row-level security, which restricts each query to the
  signed-in account's rows.
