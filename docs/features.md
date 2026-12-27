# Features in depth

**English** · [繁體中文](zh-TW/features.md) · [简体中文](zh-CN/features.md)

A local-first knowledge and memory archive with a branching file library, a
linear memory timeline, hybrid retrieval, and grounded AI answers. Each account
has its own private archive; one root account manages membership and shared
runtime settings.

Apsor Archive is not a note list. It is a retrieval surface designed for a small
number of deliberate tool calls: search a passage, read its neighbours, walk the
path, sample a season, press a new memory, or trace a superseded one. Every
result carries its source, chunk number, and time.

> Status: v0.1.0 — file/memory archive, root plus per-user accounts, persistent
> Pi-shaped agent with database-backed runtime limits, compaction, parallel
> tools, SSE chat, a saved-question Q&A library, durable async ingestion,
> dedicated PDF/DOCX/PPTX/spreadsheet/image/text preview engines, a folder workspace,
> and a three-panel chat workspace.


## Highlights

- **Files have lineage.** A path is a branch, not an overwrite. Re-uploading a
  file grows a new leaf; the previous edition remains addressable as history.
- **Ingestion is durable.** An upload or direct text can return a
  `file_ingest_job` immediately while a bounded worker parses, chunks, embeds,
  and publishes it. The queue survives restarts, reports progress, and never
  exposes a half-indexed file.
- **The library is a folder workspace.** Folders are first-class: create them in
  place, drop files onto a folder card to upload, drag a file card onto another
  folder to move it, and use an explicit Copy action when you want an
  independent second record.
- **The agent has one workspace.** Chat is a three-panel desk: a collapsible
  conversation drawer, the streaming transcript, and a tool inspector with a
  draggable, persisted split. There is no second composer or command palette.
- **Agent limits are database-backed.** The parallel width, compaction
  controls, and plot budgets live in one validated `agent_config` row and apply
  to new runs without a restart. The compaction threshold is the one context
  limit, with an optional per-account override: nothing is trimmed below it,
  and a request that still does not fit, or a reply that runs out of output,
  is recovered by the assistant's own compaction instead of failing the turn.
- **Chat models are assigned per account.** Root links each account to a saved
  AI endpoint for agent chat and a second one for summaries, memory, ingestion,
  and vision, with an optional backup endpoint for each. An account stores
  endpoints only. Each AI endpoint has a required name and stores the model,
  the reasoning effort, and a model-version note, and every account assigned to
  it uses them, so editing an endpoint changes all of its accounts. For a model
  it recognises, the endpoint editor offers the documented reasoning-effort
  values as a dropdown; any other model takes free text. Saving an endpoint
  runs a real provider test first, and a failed test saves nothing. Endpoint
  rows hold the encrypted key, so rotating a key affects every account assigned
  to that endpoint.
- **Long threads can be folded or cleared.** Compaction writes a summary
  boundary; clear starts an empty active context. The full transcript remains
  readable in both cases.
- **Memories are linear and traceable.** A new belief can supersede an old one.
  The old memory leaves the search surface but stays readable through its chain.
- **Search is vector-first and hybrid.** The query is embedded and the closest
  256 chunks of each kind (file, memory, summary) by exact vector similarity (dot product of unit vectors)
  become that kind's candidates; BM25 over CJK
  bigrams and Latin words is then computed in memory over only those
  candidates, and the two orders are fused with reciprocal rank fusion. Nothing
  keyword-related is stored, so search needs an embedding provider (the
  built-in local model or an external API); a chunk waiting for its embedding
  is not searchable until the worker's backfill embeds it. Results are
  de-duplicated and fused, with the reason recorded. Past conversation messages
  are also indexed as raw 256-character windows; a separate vector → BM25 → RRF
  lane returns the best 16 windows, and the agent can expand any hit by its
  stable message id.
- **File chunks carry their context.** When a file is ingested by the worker,
  the account's auxiliary model writes a short context (at most 100 tokens) for
  every chunk from the two chunks before it, the two after it, and the file
  path; a one-chunk file gets a short document summary instead. The context is
  added to the chunk's embedding and its in-memory BM25 text, so a passage that only says
  "it was approved on Tuesday" is still found by the project it belongs to. The
  chunk text you read, cite, and grep never changes. Memories, summaries, and
  past conversations are indexed as before. See
  [Contextual retrieval](./architecture.md#contextual-retrieval-for-file-chunks).
- **Citations know their page.** Every chunk of a PDF, PPTX, or DOCX records
  the page (slide, or Word page) it came from. The agent sees `page="12"` in
  search results and when it reads a file, and may mention the page beside the
  `[file:id#chunk]` label. Citation chips and the Citations tab show "p. 12",
  and opening a cited PDF, presentation, or Word document starts at that page.
  Files ingested before this are re-indexed with `apsor-archive reindex-pages`.
  See [Page numbers](./architecture.md#page-numbers-for-file-chunks).
- **Time is sampled honestly.** The agent's timeline tool returns up to five
  anchors per event kind and reports exactly how many events were skipped. The
  human Timeline page requests the complete selected window (`complete=true`)
  and loads earlier windows automatically as you scroll. Its **Write memory**
  button opens the dialog where a person records a new memory.
- **AI answers are grounded.** The assigned chat model receives retrieved
  passages, not the whole library, and every claim must carry a citation.
  Without a usable assignment, agent turns fail closed with a stable code.
- **Questions outlive the conversation.** Save a question before you have an
  answer, ask it later, and keep the answer, its citations, the run status, and
  a link to the conversation on the same row. Editing the question clears the
  stale answer instead of leaving a mismatched pair on screen.
- **Chat uploads are archive files.** A file added in the chat composer
  (picked, dropped, or a pasted screenshot; any type the Library accepts, up
  to 8 per message) is uploaded at once, with byte progress and cancel, into
  the account's **chat-upload folder** and ingested like any other upload:
  stored original, durable ingest job, versions, search. The folder is a
  **system folder** (see below). A taken file name gets a numbered suffix.
  The message names each file by its archive id; the agent sees one line per
  file (`[file:123 name="screenshot.png" type="image/png" size=...]`) and reads
  the contents itself with `read_file`, in segments. A vision-capable model
  also sees an image inline (downscaled to 2,048 px). The transcript links
  each file to the Library. The file lines the agent saw never change
  afterwards; if a file is deleted later, `read_file` says so, and an image
  the model saw becomes a short note. Removing a chip from the composer
  never deletes the file.
- **Images live in the File Library.** An image is a normal file record with its
  original bytes, path, and chunks. A vision-capable chat provider adds OCR,
  GitHub-Flavored Markdown tables, and a complete visual description; the OCR
  text stays in its original language while the description language and the
  image/document prompt templates are root-only settings. Each vision-extracted
  file records the SHA-256 of the exact rendered prompt, its mode, and the
  description language. Without a provider, a filename-derived caption keeps
  local uploads searchable. There is no separate image index.
- **Vision prompts are editable, without prompt version history.** Root can
  replace the full image and scanned-page system prompts. Saving validates only
  that the nine output JSON keys remain present; the current templates live in
  `ingest_config`. Existing files keep their extraction until an explicit
  re-ingest creates a new file version.
- **Documents choose their extractor.** PDFs try text first and fall back to
  vision for scanned pages. DOCX, PPTX, TXT, JSON, CSV, and logs use text, with
  AI structured metadata; images use vision or the filename fallback. XLSX, XLS,
  XLSM, and ODS workbooks are read sheet by sheet into Markdown tables, including
  dates, numbers, merged headers, hidden sheets, and formula fallbacks; they
  never enter the vision path.
- **The interface speaks three languages.** English, Traditional Chinese, and
  Simplified Chinese can be switched from the Settings page. The choice is
  stored per browser and applies to the whole interface, never to archive
  content.
- **The archive is private, multi-account, and local-first.** One root account
  manages accounts and global runtime settings; every other account gets a
  private archive of files, folders, chunks, memories, summaries, conversations,
  entries, runs, approvals, saved questions, prompts, and profile cards.
  PostgreSQL row-level security enforces ownership on every private table, so a
  missing query filter cannot expose another person's archive. Passwords use
  Argon2 and sessions use HttpOnly cookies. Run it on your own machine; put it
  behind Cloudflare Tunnel only with your own access controls.
- **Original bytes live in S3-compatible storage.** The bundled RustFS service
  is the default; Cloudflare R2, any S3 endpoint, or local disk can be chosen
  in the setup wizard. Reads follow the backend recorded on each row, so a
  staged migration can serve a mixed archive. Buckets stay private and the app
  never issues presigned or public URLs.

## Tool surface

The archive exposes six small HTTP tools. Each JSON endpoint mirrors a retrieval
or memory operation the agent can call; each payload is deliberately small enough
for an LLM to use in sequence.

| Tool | Endpoint | What it returns |
|---|---|---|
| `search_knowledge` | `GET /api/v1/search?query=&result_number=2` | Top results per archive source kind: dot-product top-256 candidates (exact by default, or pgvector HNSW), in-memory BM25 over them, fused with RRF; plus the top 16 past-conversation windows |
| `read_file` | `GET /api/v1/files/{file_id}/chunks/{chunk}?chunk_range=1` | A 1-based chunk window |
| `read_timeline` | `GET /api/v1/timeline?year=&month=&day=&day_range=1` | Sparse by default: up to five sampled events per kind, density, and skip counts; `complete=true` returns the whole window |
| `read_path` | `GET /api/v1/paths?path=/history&path_depth=1&fuzzy_search=` | Directories and files, or fuzzy path matches |
| `save_memory` | `POST /api/v1/memories` | A new memory with an auto-generated title, the deprecated memories it replaced, and any new summary; omit `content` to deprecate `supersedes` ids without a replacement |
| `read_memory` | `GET /api/v1/memories/{memory_id}?memory_range=1&trace_history=true` | Target, neighbours, supersedes, successor, and chain |

`/api/v1/tools/read_timeline` keeps the sparse default. The agent tool keeps it
for a range longer than one day; with `day_range=1` it lists the whole day in
time order, 60 events per page with 320-character excerpts (`page`,
`next_page`). The
Timeline page adds `complete=true` for the selected window and auto-loads the
previous window when you scroll. Complete responses report `mode="complete"`,
`sampled == total == len(events)`, `skipped=0`, empty `skips`, and an
`anchor=null` on every event. The page excludes its event spine from the page
context, so the complete list is never sent to the agent as context.

The persistent archive agent exposes ten model tools: the six above plus
`present_resource`, `web_search`, `web_fetch`, and `history_message`. The HTTP
examples use explicit parameters; the HTTP server defaults are
`result_number=2`, `chunk_range=1`, `day_range=1`, `path_depth=1`, and
`memory_range=0`. Every indexed text (files, memories, agent and story
memories, periodic summaries, and past conversation messages) is cut into the
same fixed windows:
256 characters with a 32-character overlap (stride 224); see
`chunks-and-retrieval.md`. A memory search hit is one window; the agent reads the
whole memory with `read_memory`. The agent's tool schemas
choose their own defaults, such as `day_range=7`; an omitted `result_number`
returns the configured number of file passages, memories, and summaries (16
each by default; Settings, Search index), in every conversation.
`history_message` takes the `id` shown on a `<history_message>` search hit and
returns the full message plus bounded neighbours, or, with `grep`, finds words
in past conversations (see below). For external LLM callers, the
separate `/api/v1/tools/*` facade renders the same services as compact XML; the
persistent agent calls the services directly through its own registry.

`present_resource` returns a resource URL such as `/viewer/file/{id}?chunk={n}`
or `/viewer/memory/{id}` and never fetches the resource. The client redirects
file links into the File Library preview modal and memory links into the memory
reader.

From `archive-tools-v26` the agent's `read_file` takes three more optional
arguments beside `file_id` and its reading arguments (`offset`, `chunk`,
`page`, and `show_char_length`; `chunk_range` was removed in
`archive-tools-v40`):

- `grep` finds words inside that one file instead of reading a window
  (at most 200 characters). Space-separated terms are OR'd, a double-quoted
  phrase stays one term, duplicates and terms shorter than two characters are
  dropped, and at most eight terms are kept. Each term is a literal,
  case-insensitive substring (SQLAlchemy's `icontains(..., autoescape=True)`
  escapes `%`, `_`, and the escape character, and every pattern is a bound
  parameter of one `ILIKE ... OR ILIKE ...` query, so nothing is a wildcard), scoped to the file id under the owner's row-level security. It
  lists at most 20 matching chunks in chunk order, each with its chunk number,
  the terms that hit, a match count, and a snippet around the first hit, plus
  `has_more` when more chunks match. The model cites a match as
  `[file:id#chunk]` and opens it with `chunk`, or reads around it with
  `offset` (each match carries its chunk's `offset_start` and `offset_end`).
- `read_image` applies to the account's own image files (`.jpg`, `.jpeg`,
  `.png`, `.webp`). By default (`false`) an image file returns its usual text
  window (vision description and OCR) plus a small thumbnail of at most 256
  pixels, from the stored File Library thumbnail when one exists. With `true`
  it attaches the picture itself, re-encoded server-side as JPEG with the long
  side at most 1,568 pixels and about 1.2 MB, together with the file's summary
  and tags. On another file `read_image` is ignored with a short note.
- `read_image` also works on SVG drawings (`.svg`). With `true` the result is
  the same verbatim text as always (the source the librarian copies when it
  edits the drawing) plus the drawing rendered as a PNG (a large render is sent
  as JPEG), at most 1,568 pixels on the long side, on white; a tiny drawing is
  enlarged at most four times. It is drawn from the stored file by the same
  sandboxed resvg renderer as the File Library thumbnail: external references
  are removed, scripts and `foreignObject` are never drawn, and only the
  bundled fonts are used, so a render can differ slightly from a browser (no
  CSS animation, some filters). A short render note says whether the drawing
  rendered, or why not (a parse error with its line and column, a render
  error, a timeout, a busy renderer, or a file over 2 MB), how many external references were
  skipped, how many text elements and unsupported elements it has, and whether
  the picture is one uniform colour (light content on a transparent background
  is invisible on white). When it fails, no picture is attached and the
  text is still there. Renders are cached for an hour (a failed render for ten
  minutes), which saves rendering
  time only: each picture the librarian attaches still adds to the
  conversation. Without `read_image`, an SVG returns its text only, and the
  librarian looks at the drawing again after an edit only when it chooses to.
- `show_user_file` also shows the file to the user as the viewer card that
  `present_resource` used to return; `read_memory` takes `show_user_memory` for
  the same memory card. `present_resource` is therefore retired: no
  conversation is offered it any more, and the tool steps of conversations
  that used it still render the same card.
  For a Markdown or plain-text file (TXT, JSON, logs, TOML, INI, and `.env`
  with its values masked) the card shows the file's first lines as live,
  selectable text, never a picture: Markdown is lightly rendered (headings,
  lists, emphasis, and inline code; images and raw HTML are dropped and links
  keep only their text), the excerpt is cut on a line boundary, and a bottom
  fade plus a small "… more" mark appear only when the file continues. A text
  file whose excerpt is unavailable shows its file-type tile. A CSV file or
  spreadsheet shows a small table of its top-left cells with the sheet name.
  DOCX, PPTX, PDF, and images show their thumbnail; cards saved before this
  preview existed keep the thumbnail they always had. An HTML or SVG file
  (up to 512 KiB) renders in the card itself, through the same sandboxed,
  network-less frame as the viewer (see `security.md`): the page is as wide as
  the reply, as tall as its content up to about 480 px (340 px on a phone),
  and a taller page ends in a fade with **Open the full page**. Its scripts
  run, but the page ignores the pointer and keyboard until you click it
  (**Click to interact**), so scrolling the conversation never gets caught in
  it. A frame is only built when the card comes near the screen and is
  dropped again far away, and at most four run at once; a card that loses its
  turn shows **Show the rendered page**. A larger file, a file without a
  stored original, or one that cannot be loaded keeps the text card (with
  **Retry** on a load error). Every file card names the version it shows
  ("Version 3"), because each `text_edit` writes a new version. Clicking the
  card's details opens a preview with two tabs: **Full
  text** (the default, the whole file) and **Citations** (the passage the
  agent cited).

Every `read_file` read is one contiguous slice of the file's text, at most
4,000 characters (`show_char_length`), and says where it is: `offset_start` and
`offset_end` (0-based character offsets, the end exclusive), `total_chars`,
`truncated`, and `next_offset` to continue from. A read starts at an `offset`, at
a chunk's first character (`chunk`), or at a page's first chunk (`page`). The
text is never repeated at a chunk boundary: neighbouring windows overlap by
exactly 32 characters, and a `<seams>` element states that as coordinates only
(the chunks the read touches with their offsets and pages, the chunk starts
inside it, and how many of its characters the chunk before and after also
hold). Every grep match carries its chunk's `offset_start` and `offset_end` in
the same text.

For a plain-text file (txt, md, html, svg, json, csv, code, and the other text
formats) the text is the decoded stored original, and the result is
`verbatim="true"`: the read and every grep snippet are exact slices of the
original, with every space, line break, and long line as written. Text
containing `<`, `&`, or `]]>` is wrapped in `<![CDATA[ ... ]]>` instead of being
escaped (a literal `]]>` is split across two sections), so text copied from a
read or a grep snippet works as `text_edit` `old_str`. A grep snippet is a
fixed-width window cut exactly from the file's text around the first hit and
names its own `offset_start` and `offset_end`, in the same unit as a read. The index keeps its cleaned chunk text for embeddings and search. PDF,
DOCX, PPTX, spreadsheets, and images read their extracted text, rebuilt from the
file's windows on every read. A read places every chunk again (in the original,
or in the rebuilt text) rather than trusting stored ranges, so chunks indexed
before ranges were recorded read the same way.

A file id always reads its own version, so a citation to it stays valid after
the file changes. A text job reserves the `file.id` of the version it will
publish when it is enqueued (`file_ingest_job.target_file_id`); the worker
cuts it into the archive's windows and publishes the version under exactly
that id. `text_edit` therefore returns a
usable `file_id` even with `status="indexing"`, including for a brand-new
file: until the worker publishes it, `read_file` on that id chunks the job's
text on the spot into the same windows, with the same per-file chunk limit, so
the chunk numbers and ranges are the ones indexing will store, and says
`indexed="false"`. A text file without stored chunks is read the same way.
Chunking is by size, never by lines, so a single very long line of minified
HTML, SVG, or JSON is read in chunks like any other text. If the write fails,
its id answers `file_not_found` with a message that the write failed. The job
lease is fenced by a per-claim token, so a retried job never deletes or
republishes a version another attempt owns, and a retry whose version was
already published simply finishes.

An image is sent only when the assigned chat model can see images. The model
catalog decides for a known model; an unknown model counts as able to see images
only on an Anthropic endpoint, and root can override this per chat endpoint
with **Image input** in the provider settings. Without image input the result
is the text with a note that says so. Anthropic receives the image inside the
`tool_result` block; an OpenAI-compatible endpoint, whose tool messages are text
only, receives the tool text unchanged and one following user message that
carries the images, each labelled with its tool call id.

The transcript never stores image bytes. An image `read_file` result stores its
text and an `image_ref` (file id, rendition, source hash) in the UI data, and
every later provider request re-renders the same rendition from the same
immutable file version, so the replayed context is byte-identical and the
prompt cache survives. If the file can no longer be read, or the account
switches to a model that cannot see images, only the image part becomes a fixed
text note. Files shared with the person appear in `search_knowledge`
results, marked as shared with the owner's name, and `read_file` reads their
indexed text through the shared-with-me service; their pictures are never
attached. Images count toward the
context estimate by pixel area (about one token per 750 pixels).
The seeded Instructions (`archive-agent-v29`, new conversations
only) also tell the model not to answer from the first hit: it reads the
text around the passage (`read_file` with `offset`) or messages
(`history_message` with `message_range`) and answers only after checking that
conditions, exceptions, continuing paragraphs, lists, tables, or footnotes
around the passage do not change the answer. The chat shows a small thumbnail chip on the tool step that says
whether the model saw the picture, a thumbnail, or text only.

From `archive-agent-v30` (new conversations only, librarian conversations
included) the seeded Instructions add one more rule right after that one: be
curious. Whether or not the model thinks it already knows, it looks the answer
up first and goes one step further after a find, because the same thing can
mean something different in another context; it treats this archive as a new
context instead of relying on assumptions. The rule is added to the stored
`Instructions` row only where that row still holds the seeded text, so a
section root has edited is left alone.

From `archive-tools-v27` the agent's `history_message` also takes `grep`, the
same multi-keyword search as `read_file` but over past conversations. Exactly
one of `message_id` or `grep` is required. `grep` (at most 200 characters)
follows the same rules: space-separated terms are OR'd, a double-quoted phrase
stays one term, duplicates and terms shorter than two characters are dropped,
at most eight terms are kept, and each term is a literal, case-insensitive
substring matched by one parameterised `ILIKE ... OR ILIKE ...` query with
`%`, `_`, and the escape character escaped by SQLAlchemy's `autoescape`. It searches the text of the account's own user and
assistant messages (never tool calls, tool results, page context, system
prompts, or image parts) in conversations that are not deleted, leaving out
the conversation that is asking, under the owner's row-level security. It
lists at most 20 messages, newest first, each with its entry id, conversation
title, time, who said it, the terms that hit, and a snippet around the first
hit, plus `has_more`; the model cites a match as `[history:id]` and opens it
with `message_id` and `message_range`. Because it reads the messages
themselves, a message is found as soon as it is saved, before the history
indexer has run. In a librarian conversation `scope="self"` greps only her own
past replies (from the `said_memory_since` cutoff on), labeled as her memory
and never cited; her other memories are found with `search_knowledge`
`scope="self"`. The tool step lists the matching
messages with their ids and conversation titles.

When a tool cannot be used for a step, the model is told so plainly instead
of being silently denied. The web tools are withheld when no web search or
fetch service is configured (`no_provider`), when the account's web switch is
off (`disabled_for_account`), or when its allowance is used up
(`allowance_exhausted`); the librarian's own recall is withheld when no
librarian speaks (`no_librarian`). From `archive-agent-v32` (new conversations
only) the trailing per-request status message then carries one compact
element per capability, for example
`<tool_status><web_access reason="no_provider" state="off" tools="web_fetch,web_search" /></tool_status>`,
and the frozen system prompt explains it once: with web access off the model
must not claim to have browsed, answers from the archive, and says web lookup
is unavailable. Older conversations keep the `unavailable_tool_names`
attribute their prompt describes. The frozen system prompt is never
rewritten. In the chat, every step that had a tool switched off shows a
collapsed **Tool status** line (for example "Web tools off: no web search or
fetch service is configured"); opening it shows the exact injected element and
the whole status message that step sent, in full. The record is kept only for
review and is never sent back to the model.

In the chat inspector, `web_search` opens the query, provider, retrieval time,
and every result with a clickable URL, excerpt, and score; `web_fetch` opens the
source metadata and the fetched body. Web result URLs and fetched content have
copy actions. Memory citations display as `Memory: <generated title>` for people
while the model and tooltip keep the stable `[memory:id]`. Memory text, each file
chunk, and the conversation transcript also have one-click copy actions. Every
memory card or row (the memory reader, related memories,
Timeline, Dashboard, Search, chat memory steps and presented memories, and the
chat inspector) has a copy button beside its location that copies the
`[memory:id]` reference; pasting it into chat points the assistant at that
memory. Every copy action in the app uses the same icon, tooltip, and Copied
feedback, and copying never opens the card it sits on.

Every memory row stores a short auto-generated `title`. On save and edit the
backend asks the configured chat provider for a name before the single insert or
update, so the body and title are stored atomically. If the provider is
unavailable, the first 80 characters of the body become the fallback title. The
chat renders each memory citation as the numeric label plus that name; older
transcripts resolve the missing name on demand through `read_memory`.

`save_memory` has a replacement-free deprecation form: omit `content`, pass the
existing ids in `supersedes`, and optionally include `reason`. The backend marks
those rows deprecated, stamps `deprecated_at`, marks their search chunks
non-current, and writes no new memory. The same call with `content` keeps the
original supersession behavior.

Persisted `pi.tool-result` entries also carry UI-only `data`: bounded excerpts,
dimensions, tags, and viewer URLs for the expanded inspector. This payload never
enters the provider message; the model still sees only the XML tool result.

`save_memory` takes `subject`. The default, `"user"`, writes your archive and
follows the rules below. `"agent"` writes the agent's **own** memory: the same
memory table, supersession chain, timeline, and search as yours, private to
your account and shared by every librarian and the plain assistant. It needs no
request and no approval (the tool description tells the model so), and the
agent may supersede or retire only the agent memories it added itself. The
librarians' **story memories** (the central story every account reads in its
story language) are read-only to everyone but root: a `save_memory` that
targets one returns the tool error `story_memory_read_only`. A life story a
librarian wrote for you is read-only too (`life_story_read_only`). A call without
`subject` always means `"user"`.

A `"user"` save is a write action. The `save_memory_requires_approval` runtime
setting (default `true`, editable in **Settings → Agent runtime → Tool
execution**) controls how it is authorized:

- **On (default):** the loop does not execute the write. It persists a durable
  `agent_approval` row, appends no tool result yet, moves the run to `waiting`,
  and emits `approval_required` with a bounded preview. A deprecation-only call
  previews the target ids and reason instead of a proposed body. `POST
  /api/v1/agent/approvals/{approval_id}/approve` is the only path that executes
  the write; `.../reject` appends a `memory_rejected` tool result and resumes
  without writing. The model's `user_confirmed` argument is ignored for
  authorization.
- **Off:** no waiting run or approval row is created. The backend authorizes the
  validated write itself (`approved=True` in the tool registry) and the call
  completes in the same turn. Model-supplied `user_confirmed` still never
  authorizes a write.

Duplicate or stale resolutions return `409 agent_approval_not_pending`, and
archived or deleted conversations fail closed. Disabling the setting does not
approve or cancel approvals that already exist; they remain explicit pending
rows and their cards keep rendering. The expanded inspector still renders the
resulting receipt after a write.

Additional surfaces: `POST /api/v1/files` (multimodal intake), `POST
/api/v1/files/text`, `DELETE /api/v1/files/{file_id}` (moves the file to the
paper basket), `GET /api/v1/paths`,
`GET /api/v1/memories`, `POST /api/v1/memories` (both, and the edit,
retire, and read routes below, take `?subject=user|agent`; `agent` lists the
agent's own memories together with the read-only story memories, each marked
`subject` and `is_story`),
`PATCH /api/v1/memories/{memory_id}` (edit text; the title is regenerated),
`POST /api/v1/memories/{memory_id}/deprecate` (retire directly with an optional
`reason`), `GET /api/v1/memories/{memory_id}/related` and
`GET /api/v1/memories/related/files/{file_id}` (related memories from stored
embeddings and keywords; no provider call), `POST /api/v1/summaries`, `GET /api/v1/stats`,
`GET /api/v1/health`, and `GET /api/v1/ai/status`. `ai/status` reports the
deployment-global runtime for root diagnostics; it is not an account's model
assignment. `health` reports `ai: missing` while no chat endpoint row is
configured.

### Folder workspace

`/library` is a folder-first workspace. A breadcrumb and folder rail describe
where you are; the main area shows folder cards and file cards for the current
path. The previous table remains available as a compact list view for dense
browsing, selected explicitly with `view=list`.

- **New folder** creates the requested folder and any missing ancestors. The
  operation is idempotent: repeating it returns the same folder with `201`.
- **Drag upload** accepts files dropped from the desktop onto a folder card or
  the current folder surface. The upload uses the same intake path, extension
  allowlist, and server limits as the upload dialog: the per-file upload limit
  root sets in Settings (100 MB by default, shown in the dialog and the drop
  zone) and `.md`, `.markdown`, `.txt`, `.csv`, `.json`, `.jsonl`, `.toml`, `.ini`,
  `.env`, `.log`, `.html`, `.htm`, `.svg`, `.xml`, `.css`, `.js`, `.yaml`,
  `.yml`, `.pdf`, `.docx`, `.pptx`, `.xlsx`, `.xls`, `.xlsm`, `.ods`,
  `.jpg`, `.jpeg`, `.png`, or `.webp`. The dialog also supports a 2 MB
  plain-text creation. Dropped files are never opened or executed.
- **Text encodings.** A plain-text upload with a byte-order mark is decoded
  in that Unicode encoding (UTF-8, UTF-16, or UTF-32) and the mark is dropped.
  Without a mark, a NUL byte in the first 8 KiB rejects the file as binary,
  valid UTF-8 is always read as UTF-8, other bytes are detected with
  `charset-normalizer` (for example GBK, Big5, or Shift-JIS), and bytes no
  encoding fits are read as latin-1. Detection only considers the East Asian
  multi-byte encodings (GB18030, Big5, Shift-JIS, EUC-JP, EUC-KR), reads at
  most the first 64 KiB, and falls back to latin-1 when the whole file does
  not decode with what it found, so Western single-byte text (for example
  cp1252) keeps the latin-1 reading; only a short text whose bytes also form
  valid Big5 can still be misread, as before. Stored chunks are not re-decoded: their
  text changes only when the file is uploaded again or reindexed. The
  `read_file` verbatim view does decode the original again at read time; when
  that text no longer matches a stored chunk's character range (a file
  indexed under the old rule), it shows the stored chunk text instead.
  Thumbnails and card previews decode the file's first bytes with the same
  rule, dropping a character cut by the byte limit.
- **Clipboard paste** uploads files through the same intake path. When the
  clipboard name already exists in the target folder, the paste gets the first
  free ` (n)` suffix (`image (1).png`) instead of silently becoming a new
  version; pasting several files with one name numbers each in order. Dragging
  or using the upload dialog keeps the explicit same-name version behavior.
- **System folders.** Each account has two fixed folders, `/Chat uploads`
  (the chat-upload folder) and `/Downloads` (where the agent's `download_url`
  saves files by default). Each is created on demand at the library root and
  is identified by the folder's `system_role` (`chat_upload` or `downloads`),
  never by its name. The stored path is always `/Chat uploads` or
  `/Downloads`, but the Library, breadcrumb, pickers, and chat cards show the
  name in the reader's language (English, Traditional Chinese, or Simplified
  Chinese). At the root they are always listed first
  (Chat uploads, then Downloads) whatever the sort, with a small lock icon.
  A system folder cannot be renamed, moved, or deleted, by any route (menu,
  drag, cut and paste, batch actions, or the agent's tools): the request
  returns `409 system_folder_locked`, naming the folder, and those actions
  are disabled in the UI. What is inside stays fully manageable, and items
  can be moved into them. A one-time migration gave existing accounts these
  folders: a chat-upload folder that carried a localized name or had been
  moved is renamed and moved to `/Chat uploads` (its files follow), an
  existing root `/Downloads` folder becomes the `downloads` folder, and an
  ordinary folder that already held either canonical path is renamed
  `<name> (1)` (then `(2)`, and so on) to make room.
- **Images are ordinary files.** They appear on the Files board with their
  thumbnails and open in the same preview; there is no separate Media gallery.
  Old `/library/media/...` links redirect to the same Files folder or file.
- **Selecting and opening** works like a desktop file manager. A click selects
  a file or folder; Ctrl/Cmd+click adds or removes one item, Shift+click
  selects a range, and Escape or a click on empty space clears the selection.
  Dragging with the mouse from empty space draws a selection box: every item
  it touches is selected, and items it leaves again drop out; hold Shift or
  Ctrl/Cmd while dragging to add to the current selection. The arrow keys,
  Home, and End move between items (Shift+arrow extends the range from where
  it started, Ctrl/Cmd+arrow moves without changing the selection).
  A double-click or Enter opens the item. On a phone or tablet a tap still
  opens, and **Select** mode turns a tap into a check. While items are
  selected, a selection bar replaces the toolbar row at the top of the
  Library (as in Google Drive), at the same height, and reads "N items
  selected". It offers **Copy**, **Cut**, **Move selected** (files), and
  **Delete selected**; with a system folder in the selection, Cut, Move, and
  Delete are disabled.
- **Move versus copy** is explicit. A normal drag onto a folder card, a folder
  row, or a folder in the breadcrumb trail moves the item; holding Alt/Option
  while dropping copies it. Dragging a selected item carries the whole
  selection, folders included. An item cannot be dropped into the folder it is
  already in, and a folder cannot be dropped into itself. Touch and keyboard
  users get separate **Move** and **Copy** actions instead of drag.
- **Keyboard shortcuts**: Ctrl/Cmd+C copies the selection, Ctrl/Cmd+X cuts it
  (cut items are dimmed until pasted), Ctrl/Cmd+V pastes into the open folder,
  and Ctrl/Cmd+A selects everything in it. The shortcuts do nothing while you
  type in a field, while a dialog or menu is open, or while page text is
  selected.
- A **move** keeps the same file id, version, chunks, embeddings, and original
  bytes. Only `raw_file_path` and the file name change, so existing search,
  timeline, citation, and viewer links remain valid.
- A **copy** creates a new current file id at version 1, clones the stored
  original when one exists, rebuilds chunks and embeddings, and copies the AI
  summary, tags, document type, and extraction method. Both files remain
  current and searchable.
- Moves and copies must keep the original extension. A target occupied by
  another folder or current file returns `409 tree_path_conflict`; an invalid
  path or a changed extension returns `422 invalid_path`. Renaming, moving, or
  deleting a system folder returns `409 system_folder_locked`.

| Method | Path | Body | Purpose |
|---|---|---|---|
| `POST` | `/api/v1/folders` | `{path}` | Create a folder and missing ancestors; idempotent `201` |
| `POST` | `/api/v1/files/{file_id}/move` | `{path}` | Move one current file in place; `200` |
| `POST` | `/api/v1/files/{file_id}/copy` | `{path}` | Copy one current file to a new record; `201` |

All three endpoints require an authenticated account and operate only on that
account's folder tree. They bump that account's archive cache version when they
change the folder or file index; a path in another account is a separate,
non-conflicting tree.

#### Context menu, clipboard, and sharing

Right-click (or press Shift+F10 or the ContextMenu key) on a file or folder card
to open the Library's own menu; the browser's native menu is suppressed with
`preventDefault()`. The menu is positioned at the pointer and kept inside the
viewport, closes on Escape, an outside click, or a scroll, and is traversed with
the arrow keys, Home/End, and Enter.

- **Download** saves a file's original. On a folder it is **Download as ZIP**:
  the server streams the subtree (stored originals only; legacy text-only rows
  without an original are skipped) as a ZIP, bounded to 2,000 files and 1 GiB
  (`422 folder_download_too_large`).
- **Rename** opens the existing file or folder rename dialog.
- **Copy** puts a reference to the item on the Library's in-app clipboard. It is
  not the operating-system clipboard, holds ids and paths only, lives in this
  tab's memory, and belongs to the account that copied it. **Cut** does the
  same but marks the items to be moved by the next paste. When the item is part
  of a selection, both act on the whole selection.
- **Share…** opens the share dialog (below). **Move to…** and **Copy to…** keep
  the path dialogs.

Right-click on empty space in a folder (or long-press it on touch, or press
Shift+F10 with the folder surface focused) opens **Paste** and **New folder**.
**Paste** is disabled while the clipboard is empty. After **Copy** it copies each
item into the open folder with the existing server-side copy (`copyFile`, or
`copyFolder`, which copies the whole subtree), and a name that is already taken
becomes `name (copy).ext`, then `name (copy 2).ext`. After **Cut** it moves each
item with `moveFile` or `moveFolder`, so ids, versions, and chunks stay the
same; a taken name becomes `name (2).ext`, an item already in the folder stays
put, and the clipboard empties once everything moved (items that failed stay cut
for another try). A folder cannot be pasted into its own subtree. When the
operating-system clipboard holds files that are newer than the Library copy,
Ctrl/Cmd+V uploads those files instead.

**Sharing** is read-only and per item. The share dialog searches other accounts
with a debounced, keyboard-accessible picker (`GET /api/v1/users/search`: at
least two characters, at most 20 results, only active accounts other than you,
and only id, username, and display name), lists who has access, and removes a
person at once. A shared file follows its newest version; a shared folder
follows renames and moves and includes everything below it. Deleting the item
ends the share.

The recipient finds shared items under **Library → Shared with me**. They can
browse inside a shared folder (paths are relative to the shared folder, so the
owner's parent folder names are never shown), download a file or a folder ZIP,
and **Copy** an item and **Paste** it into their own files. A pasted copy is
re-ingested in the recipient's own archive as ordinary durable jobs (up to 200
files and 256 MiB per folder; `422 shared_copy_too_large`) and is theirs from
then on. Recipients cannot rename, move, delete, re-share, or edit the owner's
items.

Files and Shared with me are the Library's two tabs and share one header: the
breadcrumb, search, sort, upload, new note, new folder, and view controls stay
in the same place on both tabs. Because shared items are read-only, those
controls are disabled on Shared with me rather than removed, so switching tabs
never moves the page.

Shared files are also **searchable** by the recipient. Search and the
agent's `search_knowledge` rank the current text of every file a share covers
together with the recipient's own files; such a hit carries a **Shared** badge
and "Shared by <owner> · read-only", shows the path inside the share, and
opens Shared with me at the file's folder. Revoking a share removes its files
from search at once. Shared items never appear in the recipient's timeline,
dashboard counts, or related memories, and nothing else of the owner's
(memories, summaries, conversations, other files) is ever searchable; a copy
pasted into the recipient's own archive is indexed there as their own.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/folders/download?path=` | Stream one of your folders as a ZIP |
| `GET` | `/api/v1/users/search?q=` | Find share recipients (minimal fields) |
| `GET` | `/api/v1/shares?file_id=` or `?folder_path=` | List who one of your items is shared with |
| `POST` | `/api/v1/shares` | Share a file (`file_id`) or folder (`folder_path`) with one account; repeating it returns the same share |
| `DELETE` | `/api/v1/shares/{share_id}` | Revoke a share (owner only) |
| `GET` | `/api/v1/shared-with-me` | Items shared with you |
| `GET` | `/api/v1/shared-with-me/{share_id}/paths?path=` | Browse inside a share |
| `GET` | `/api/v1/shared-with-me/{share_id}/files/{file_id}/download` | Download a shared file |
| `GET` | `/api/v1/shared-with-me/{share_id}/download?path=` | Download a shared folder as a ZIP |
| `POST` | `/api/v1/shared-with-me/{share_id}/copy` | Copy a shared file or folder into your own archive |

### Paper basket

Deleting from the File library never erases anything. A file or folder moves to
the **Paper basket** (`/trash`, in the sidebar below the File library): it
leaves the Library, path listings, search, the timeline, and every agent
retrieval at once, but its rows, versions, chunks, and stored originals stay.
Each move creates one basket entry (`trash_entry`, owner-only under RLS): a
deleted file is one entry, a deleted folder is one browsable entry for its whole
subtree, and the same path deleted twice is two entries. An entry records who
moved it (you, or your librarian and the conversation) and is never purged
automatically. Items in the basket still count toward storage.

- **Browse.** One table, like the Windows Recycle Bin, with the columns Name,
  Original location, Date deleted, Size, Item type, and Date modified. Click a
  header to sort by it (click again to reverse); the default is Date deleted,
  newest first. Rows load 50 at a time with a keyset cursor, and the totals
  cover the whole basket. **Date modified** is what the Library showed just
  before the deletion (a folder shows the newest of its files); entries deleted
  before this column existed carry an approximation (the deleted version's
  creation time). The name search at the top right matches file and folder
  names (case-insensitive substring), inside deleted folders too, and shows its
  results in the same table, sorted within the loaded matches. On a narrow
  screen (720 px and below) the rows become cards.
- **Select.** Click selects one row; Ctrl or Cmd plus click toggles one; Shift
  plus click selects a range; Ctrl/Cmd+A selects all loaded rows; Esc clears the
  selection; the arrow keys move the focus. The toolbar shows "N items selected"
  and **Restore selected items** (it appears with a selection; there is no
  "restore all") beside **Empty paper basket**.
- **Context menu.** Right-click a row (or the selection), the "⋯" button,
  Shift+F10, or a long press on touch opens **Restore**, **Delete forever**, and
  **Properties**. Double-click or Enter on a folder entry opens that entry's
  page, where one file can still be restored on its own; on a file it opens
  Properties. The basket never opens a file's content.
- **Restore.** Restoring clears the delete flags, makes the version current
  again, marks its chunks current, recreates missing parent folders, and bumps
  the search index version. A folder is never a conflict: a restored folder
  merges into a folder that already exists at its path, so restoring one file
  and later the rest of its folder puts everything back in the same place. Only
  a file whose path is taken comes back as `name (restored).ext`, then
  `name (restored 2).ext` (the name is shortened to fit the 1,024-character path
  limit), and the response reports the actual path and how many files were
  renamed; a folder whose own path is held by a file comes back as
  `name (restored)`. A restore that races an upload to the same path moves on to
  the next free name. One file can be restored out of a folder entry; the rest
  of the folder stays in the basket.
- **Delete forever.** Only the person can do it, for the selected entries (up to
  200 per call) or with **Empty paper basket**. It hard-deletes every version of the entry's files with their
  chunks, embeddings, summaries, thumbnails, and ingestion jobs, then
  deletes the stored bytes of every version after the transaction commits (a
  storage failure is logged, not shown). A permanent delete never removes an
  older version that is still the history of a live file or of another basket
  entry. Emptying sends the newest deletion time and the entry count seen when
  the confirmation opened: anything set aside later is kept, and if more entries
  match than the person confirmed, nothing is deleted (`409 trash_changed`) and
  the dialog asks again.
- After a move, the File library toast offers **Undo**, which restores the
  entries that move created.

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/files/batch-delete` | Move files and folders to the paper basket; returns `trash_entry_ids` |
| `DELETE` | `/api/v1/files/{file_id}` | Move one file to the paper basket (`204`) |
| `GET` | `/api/v1/trash` | One page. The app uses `view=table` with `sort` (`deleted_at` default, `name`, `original_location`, `size`, `type`, `modified_at`), `order` (`desc` default, `asc`), `limit` (1-200, default 50), and the opaque `table_cursor` / `next_table_cursor` keyset cursor (it is tied to its `sort` and `order`; a stale or foreign one is `422 invalid_trash_request`). `view=location&location=` and `view=recent` (integer `cursor`) remain for the librarian's `trash` tool and API clients |
| `GET` | `/api/v1/trash/totals` | Entries, files, bytes, entries moved by the librarian, newest deletion time |
| `GET` | `/api/v1/trash/search?q=` | Name search, inside deleted folders too |
| `GET` | `/api/v1/trash/entries/{entry_id}?path=` | One entry and one level inside it |
| `POST` | `/api/v1/trash/entries/{entry_id}/restore` | Restore an entry |
| `POST` | `/api/v1/trash/entries/restore` | Restore 1-200 entries (`entry_ids`); one result per unique id: `restored`, `renamed`, `missing`, or `failed` (the others still go through) |
| `POST` | `/api/v1/trash/entries/delete-forever` | Delete 1-200 entries forever (`entry_ids`); one result per id: `deleted`, `missing`, or `failed` (for example `trash_entry_busy`), plus the entries left in the basket |
| `POST` | `/api/v1/trash/files/{file_id}/restore` | Restore one file out of a folder entry |
| `DELETE` | `/api/v1/trash/entries/{entry_id}` | Delete one entry forever |
| `POST` | `/api/v1/trash/empty` | Delete forever every entry deleted up to `deleted_through`, when no more than `expected_entries` match |

The two batch endpoints answer `400 invalid_request` for zero or more than 200
ids and ignore duplicate ids. Errors: `404 trash_entry_not_found`, `404 trash_file_not_found`,
`409 trash_entry_busy` (an ingestion job is still running for it),
`409 trash_restore_conflict`, `409 trash_changed` (the basket changed while
the empty confirmation was open), and `422 invalid_trash_request`; moving the
archive root returns `422 invalid_path`, and deleting a system folder returns
`409 system_folder_locked`.

### Storage cleanup (root)

The root account's **Storage cleanup** page frees space across accounts without
seeing what is removed. It lists, per account, the paper basket (entries, files,
bytes) and the old non-current versions (count, bytes); names, paths, and
content never appear. Two actions, each for all accounts or one account:

- **Empty paper baskets**: delete forever the entries set aside more than N days
  ago (N = 0 means everything up to the preview), with every version of their files.
- **Prune old versions**: keep each live file's current version and its newest K
  old versions (default 0), optionally only versions replaced more than N days
  ago. Rows, derived chunks, and original bytes are removed; current versions,
  basket items, and story memories are never touched.

Preview first: the run repeats the preview's options and its cutoff time, needs
the root password again, is refused if it would now remove more items than the
preview showed, removes only what it counted when it started, and is carried
out by the worker with live progress. A version whose file moved to the paper
basket meanwhile, or that is also a basket file's history, is skipped.
Every run stays in the cleanup history. Each affected account sees a notice on
its paper basket page; a chat card that names a removed version says "This
version was cleaned up".

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/v1/admin/storage-cleanup/usage` | Per-account counts and bytes |
| `POST` | `/api/v1/admin/storage-cleanup/preview` | What a cleanup would remove, per account |
| `POST` | `/api/v1/admin/storage-cleanup/runs` | Start a run (`password`, `confirm`, the preview's `as_of` and `expected_items`) |
| `GET` | `/api/v1/admin/storage-cleanup/runs` | Cleanup history |
| `GET` | `/api/v1/admin/storage-cleanup/runs/{run_id}` | One run's progress and result |
| `GET` | `/api/v1/trash/cleanup-notices` | The caller's cleanup notices |
| `POST` | `/api/v1/trash/cleanup-notices/{notice_id}/dismiss` | Hide one notice |

Errors: `400 admin_password_invalid`, `409 storage_cleanup_active`,
`409 storage_cleanup_preview_expired`, `409 storage_cleanup_preview_changed`, `404 storage_cleanup_account_not_found`,
`404 storage_cleanup_run_not_found`, `404 storage_cleanup_notice_not_found`, and
`422 invalid_storage_cleanup`. A file read of a pruned version answers
`404 file_version_cleaned_up`.

### Agent conversations

`/api/v1/agent` is a persistent, Pi-shaped multi-turn archive agent. The term
refers to the durable-transcript model of the Pi coding-agent harness: a
conversation is an append-only log of immutable entries, and the provider
context is rebuilt from that log after the newest reset or compaction boundary
rather than from a mutable chat array. Apsor Archive implements the model in
Python and PostgreSQL; it does not run the Pi runtime or depend on its packages.
The tables are:

- `agent_conversation` — transcript scope, provider/model identity, and metadata.
- `agent_entry` — immutable `pi.user`, `pi.assistant`, `pi.tool-result`,
  `pi.page-context`, `pi.system`, `pi.reset`, `pi.compaction`, `pi.full-summary`,
  and `ui.notice` entries. `model` is the canonical provider message text; linked temporary
  images are materialized as `image_url` parts at provider-call time, and `data`
  is UI/diagnostics only.
- `agent_run` — durable state for one submission (`request_id`, status, abort,
  last entry, safe error). `agent_commit_seq` groups entries written in one
  transaction.
- `agent_approval` — one durable pending/approved/rejected/expired human decision
  for a confirmation-required tool call, including validated arguments, a safe
  preview, and the loop snapshot used to resume the waiting run.
- `chat_upload_backfill` — the owner-only ledger of the one-time move of the
  retired temporary chat images into each owner's chat-upload folder (old
  attachment id to new file id).
- `agent_config` — the singleton runtime configuration (`id=1`) holding the
  validated token, step, tool, page-context, and compaction limits.

User and assistant entries are also copied into the shared flat chunk index as
`source_kind='history'`, with one row per 256-character window. The background
history indexer backfills existing conversations, skips empty tool-call-only
assistant entries, and marks a soft-deleted conversation's windows non-current.
The agent sees each hit as `<history_message id="...">` and calls
`history_message` to read the full immutable entry and its neighbours.

Compaction summaries live in the same `agent_entry` table as the messages and
share this index. The `<summary>` of a `pi.compaction` entry written by a
model (the assistant's handoff note, or an older auxiliary-model summary) is
windowed like a message (the copied request log and the
verbatim latest request are not, because the user messages they copy are
already indexed; a deterministic fallback summary is not either). A
`search_knowledge` hit, a `history_message` grep match, and a `history_message`
read of one carry `role="compaction"`, `view="display_summary"`
(`view="compaction_summary"` before `compaction-summary-v3`), the
conversation id, and `covers="first-last"` (the entry ids it summarizes), plus
one `<compaction_hint>` that tells the agent the item is a summary, not a
verbatim message, and how to open the original messages. Neighbours stay
user and assistant messages, the `[history:id]` endpoint returns the summary
with `role: "compaction"`, and the indexer backfills existing model-written
compactions on its next start. No schema change is involved.

When the model's summary is longer than the display-summary target
(`compaction_display_summary_chars`, 2,000–40,000, default 15,000), nothing is
cut from its tail. From `compaction-summary-v3` the summariser is told the
target, asked to fit everything within it with Goal and completion criteria,
Decisions and constraints, Open questions, and Next steps complete, and told
that anything beyond it is kept only in the full summary, so the most
important results come first. The target is soft: the provider output cap and
a marked hard clip come from a separate runaway ceiling (four times the
target, at most 60,000 characters). A longer answer is stored whole as the
**full summary**, split on heading and bullet boundaries (never inside a
citation) into `pi.full-summary` entries of at most 16,000 characters (or the
target, when smaller). The parts are written in the same transaction just
before the compaction, with reserved ids, so no entry is rewritten later;
their `model` is empty, so they never join a provider context. Each part's
text starts with a header naming the compaction, `part k of N`, and the
previous and next part ids. The compaction shows the **display summary**: the
four protected sections whole (clipped with a pointer each, every heading
kept, only when they alone exceed the target), and Progress and results and
Dead ends keeping whole bullets from the start, each followed by a counted
pointer such as `[12 more results and their sources: open history_message
message_id=<part id> to read them in the full summary]`; its first line names
every part. A summary without the six headings keeps its head and tail with
one counted pointer. The `<summary>` element carries `view="display_summary"`,
`complete`, and `full_summary_ids`. Both the display summary and every part
are history records: indexed, grep-able, and readable by id, labelled
`view="display_summary"` (with `complete="true"` when it is the whole summary,
indexed once) or `view="full_summary"` (with `compaction_id`, `part`, `parts`,
`previous_part_id`, and `next_part_id`). The `[history:id]` endpoint returns
the same fields. A later compaction reads the previous full summary, not its
display summary. Entry `data` records `summary_view`, `full_summary_chars`,
`display_summary_chars`, `display_summary_condensed`,
`full_summary_part_ids`, and `prev_summary_id`.

The first entry is a frozen `pi.system` prompt and tool snapshot. The context
builder replays entries deterministically: it honors `head_entry_id` and `edits`,
keeps system entries, moves tool results directly after their assistant call,
synthesizes missing results, drops orphan results, and excludes failed assistant
attempts. Tool calls are validated and returned as structured results; a tool
failure never becomes an HTTP 500.

Tools are always the latest (`archive-tools-v38`): every request sends the
current tool set and definitions, whatever tools version the conversation
froze. The stored snapshot and every stored call and result replay byte for
byte, so an old call such as `text_edit` with the `path` of an existing file
still replays; only a new call is checked against the current rules. Every
tool that acts on one existing file takes its `file_id`, and every listing
and search result names files as `file:<id> <path>` and folders as
`folder:<id> <path>` (`read_path`, `search_knowledge`, `read_file` and its
grep, `read_timeline`, the `trash` list and search, and move results).

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/agent/conversations` | Create a conversation and its system entry |
| `GET` | `/api/v1/agent/conversations` | List active/archived conversations, newest activity first |
| `GET` | `/api/v1/agent/conversations/{conversation_id}` | Metadata plus the first entry page |
| `GET` | `/api/v1/agent/conversations/{conversation_id}/entries?after_id=&limit=` | Ascending entry page |
| `PATCH` | `/api/v1/agent/conversations/{conversation_id}` | Rename, archive, or restore |
| `DELETE` | `/api/v1/agent/conversations/{conversation_id}` | Soft delete; entries stay for audit |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/compact` | Append a manual compaction boundary |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/clear` | Append a reset boundary; transcript is preserved |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/fork` | Copy entries through an inclusive cutoff into a new thread |
| `POST` | `/api/v1/files/chat-uploads` | Upload one chat file into the chat-upload folder (`multipart/form-data`: `file`, optional `folder_name`); `202` with the reserved `file_id` and the ingest `job_id` |
| `GET` | `/api/v1/files/chat-uploads/folder` | The account's chat-upload folder, or `null` before the first chat upload |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/messages` | Append a user entry and run the loop |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/retry` | Retry the latest failed/cancelled run |
| `GET` | `/api/v1/agent/conversations/{conversation_id}/approvals?status=` | Durable approvals, oldest first (default `pending`) |
| `POST` | `/api/v1/agent/approvals/{approval_id}/approve` | Execute once, append the tool result, resume |
| `POST` | `/api/v1/agent/approvals/{approval_id}/reject` | Append `memory_rejected`, resume without writing |
| `GET` | `/api/v1/agent/tools` | Current tool catalog plus prompt/tools versions |
| `GET` | `/api/v1/agent/settings/system-prompt` | List every system prompt section |
| `POST` | `/api/v1/agent/settings/system-prompt` | Create one section (`201`) |
| `PUT` | `/api/v1/agent/settings/system-prompt/order` | Reorder every section |
| `PUT` | `/api/v1/agent/settings/system-prompt/{section_id}` | Replace one section |
| `DELETE` | `/api/v1/agent/settings/system-prompt/{section_id}` | Delete one section (`204`) |
| `POST` | `/api/v1/agent/settings/system-prompt/reset` | Replace every section with the four seeded defaults |

`POST /api/v1/agent/conversations/{conversation_id}/messages` accepts
`{content, file_ids?, request_id?, page_context?, client_timezone?,
client_utc_offset_minutes?}` and `.../retry` accepts `{request_id?}`. Up to eight
of the account's own files may be sent (usually chat uploads; a file still
being indexed counts); text may be empty when a file is present. Another
account's or an unknown id is `422 agent_chat_file_invalid`.
Both stream
`text/event-stream` by default. The client timezone is stored with a
server-rendered `<current_time>` block on each user entry; the block is appended
after the message text exactly once. The ordered system prompt sections are
written at conversation creation and frozen into that thread. The four defaults
are seeded as ordinary rows; Settings lets the root account edit, delete, or
reorder every row for the whole deployment. The event names are
`run_start`, `message_start`, `message_delta`, `reasoning_delta`,
`tool_call_delta`, `message_end`, `tool_start`, `tool_end`, `approval_required`, `step_retry`, `step_failed`,
`run_end`, and `error`. `step_retry` names its `kind` (`reconnect`,
`compaction`, `tool_retry`, or `continue`) and tells the client whether to
discard a step's partial output (`discarded`) before an automatic retry;
`continue` keeps the text. `step_failed` (`entry_id`, `code`, `detail`,
`provider`, `recovery`) carries the stored error entry of a step the agent
recovers from, so the live chat equals a reload. `error` carries the redacted
provider details (see **When a step fails**). `reasoning_delta` carries provider reasoning text that arrived before the
corresponding answer or tool call and is never merged into `message_delta`.
`tool_call_delta` (`call_index`, `name`, `arguments_delta`) carries a raw JSON
fragment of a tool call's arguments while the model is still writing it, from
every provider; `call_index` is the call's position in the step (the same
number as `parallel_index` on its later `tool_start`), `name` is set on a
call's first fragment, and the fragments of one index concatenate to the
arguments. It is display only: never stored, and the call still runs only from
the complete, validated arguments. A `step_retry` with `discarded: true` drops
the step's fragments too. `run_start` reports
`page_context_entry_id` (or `null`), `page_context_attached`, and `resumed` so
the client can mark whether a new snapshot was written and whether the stream
continues a durable waiting run. `tool_start` and `tool_end` also carry
`parallel`, `batch_size`, and `parallel_index` for the assistant call batch.
`tool_end` carries the persisted tool-result `data` payload plus `duration_ms`
and `error_code`, so the inspector can render previews before the transcript
refetch settles. `message_start` has `entry_id=null` because the assistant entry
is persisted only at `message_end`; deltas are transport-only. Provider
reasoning is kept as bounded display telemetry in the assistant entry, together
with `reasoning_ms`, the wall-clock time the step spent streaming it; it never
enters provider messages, the frozen system prefix, or the cache-prefix hash. A
deterministic compaction summary may carry one bounded `Thinking:` line. In the
chat, a step that is thinking opens a short, self-scrolling thinking panel with
a live timer; it collapses to a "Thought for 12s" line at the step's first
answer text, tool call, or end, and the reader can reopen it for the full
trace. A manual toggle is never overridden. Claude models that always think but
hide the text by default (the Opus, Sonnet, and Haiku 5 families, Fable, and
Mythos) are asked for `thinking.display: "summarized"` so the summary streams;
an endpoint that rejects the field is retried once without it and remembered.
OpenAI-compatible servers may send reasoning as `reasoning_content` or
`reasoning`. Send `Accept: application/json` for the completed turn instead.
SSE responses set `Cache-Control: no-cache, no-transform` and
`X-Accel-Buffering: no`, Starlette's GZip middleware excludes
`text/event-stream`, and a `: keepalive` comment frame is written after 15
seconds without an event so proxies and tunnels keep a quiet turn open.

Each conversation allows one active run at a time. The defaults allow 6
parallel tools and 75,000 tokens of active context before compaction. There is
no step cap, tool-call cap, or cumulative per-turn token ceiling; a turn ends
only on a final answer, a user cancellation, or a provider failure that its
recovery could not fix. The compaction threshold (the deployment default unless
the account assigns its own) is the one context limit; nothing is trimmed below
it. The context is measured as the input tokens the provider reported for the
newest completed call in the current context segment (when the same endpoint
and model answer next) plus only what was appended since, counted with the provider's official counter (Anthropic's
token counting endpoint, or DeepSeek's published tokenizer for `deepseek-*`
models) or, for any other endpoint, estimated with CJK characters at roughly
1.6 characters per token and ASCII text at the model catalog ratio; see
[Memories and Conversation Context](memory-and-context.md#41-limits).
`context_window_used_estimated_tokens` in the provider-only status block adds
the block itself and is still reported as an estimate, not the provider's
authoritative usage; its
`context_window_limit_tokens` is the model's context window from the model
catalog and is absent for an unknown model. One tool result may use at most a
quarter of the threshold, converted with the model's characters per token (at
least 4,000 characters, but never more than a quarter of the threshold). The
calls of a parallel batch split it evenly, each keeping at least the
4,000-character floor but never more than the one-result cap; calls that run
one at a time (parallel tools off, and the compaction turn) are not split and
each gets the full cap. With parallel tools on, the status block also states
`parallel_tool_results_text_max_chars_total`, the total one parallel batch
shares. A longer result
is clipped with a visible `<truncated />` element (the XML stays well-formed).
This cap is derived, not a setting, and there is no turn-wide result budget or
second summarization call.
The other limits are runtime settings, not code constants; see **Agent runtime
settings** in the configuration guide. Eligible tool calls start together and execute through `asyncio.gather`
when parallel tools are enabled. Result persistence and `tool_end` order follow
assistant call order, not completion order. When parallel tools are disabled,
execution is sequential and the events report `parallel=false`.

A failed or cancelled run can be retried without duplicating the user entry. The
chat desk and the docked agent expose a Retry action when the latest entry is a
failed/cancelled assistant answer, a trailing hard-limit tool result
(`step_limit`, `token_limit`, `tool_call_limit`, or
`tool_result_budget_exhausted`), or the last stream failed before an assistant
entry was recorded. Retry starts a new run for the same user entry; the UI does
not append a second message and disables the action while a stream is active.
The endpoint returns `409 agent_run_not_retryable` when the latest run
is completed or otherwise not failed/cancelled; the UI refetches the transcript
after that error so a stale Retry action disappears.

#### When a step fails

A chat call never gets an output limit below the model's own: it sends the
endpoint's `max_output_tokens` when set, otherwise the model catalog's maximum
output (an unknown model leaves the limit to the provider). A failure is told
honestly, with a plain headline and a collapsible **Details** block (provider,
HTTP status, error code and type, the provider's message with keys and tokens
redacted, request id, endpoint, model, attempt), in English, Traditional
Chinese, and Simplified Chinese. When a backup endpoint also failed, the error
names the backup, the endpoint that really failed, and the details list the
earlier endpoints' failures. A headline mentions the number of tries only when
the call was retried.

- **A temporary provider problem** (rate limited, overloaded, server error,
  timeout, network error, or a DeepSeek reply that thought but then finished
  with no answer) is retried up to three times, one second apart, or
  after the provider's own `Retry-After` when it is five seconds or less. If
  part of the reply had already streamed, the chat clears it and shows that it
  is retrying; the retried request tells the assistant what went wrong. After
  the last retry the run stops with the problem's headline.
- **A problem only root can fix** (insufficient balance, a rejected key, a
  missing permission, an unknown model) or a rejected request is not retried;
  the headline says who can fix it. The slot's backup endpoint, when set, is
  still tried first.
- **A request that is too long for the model, or a reply that ran out of
  output** (the thinking used the whole output budget and left no answer and
  no tool call) gets one recovery. The chat shows the error entry first; then
  the assistant writes its own handoff note, as at the compaction threshold,
  seeing the provider's error and, for a cut-off reply, its unfinished
  thinking; then the same run retries the step on the compacted context. The
  note is never requested on the context the provider rejected: the copy sent
  out is shortened first (longest tool results first, keeping head and tail),
  and the stored chat never changes. The retried step is told that carried
  tool results may be shortened (a note marks each cut; the stored result is
  whole). If the step fails the same way again, the
  run stops with the honest warning. There is no model escalation for these.
  With automatic compaction off, it stops at once.
- **An answer cut off in the middle of its text** is kept as it is and marked
  as cut off, never shown as complete. The run continues it once, and the chat
  keeps the text. The continuation stores `data.continued_from_entry_id` (the
  cut-off entry's id), and the chat marks the cut-off answer "continued below"
  only when a later entry names it there. The JSON turn result's `answer`, and
  a saved question's answer and citations, join the cut-off answer and its
  continuation. A second cut-off answer is kept, marked, and ends the run.
- **A tool call cut off inside its arguments** (for example a very long file
  write) does not run and is not compacted. The chat shows the error entry and
  the step is retried once with advice for that tool: `text_edit` writes a
  large file in parts (create it with the first part, then add each next part
  by replacing a short unique tail of the file), and `render_plot` draws 50–100
  points. A second cut-off stops the run.

After a recovered or final provider failure, the chat also keeps a permanent
notice with the category, endpoint, model, status, provider code, redacted
message, and what happened next (compaction, retry, or stopped). The
assistant sees it in every later request, also after a compaction.

#### Human approval for `save_memory`

With `save_memory_requires_approval=true` (the default), a valid confirmation
call never writes from the model loop. It persists `agent_approval` with the
conversation, run, tool-call id, validated arguments, a safe preview, and a
resume snapshot; safe calls in the same batch still run and their results are
appended. The run becomes `waiting`, the SSE stream ends with
`approval_required` plus `run_end {status: "waiting"}`, and the assistant tool
call remains in the transcript. A batch with multiple confirmation calls creates
one approval per call; resolutions must follow approval id order, and the loop
resumes after the last pending row is resolved.

With the setting off, the validated call executes immediately with backend
authorization (`approved=True`), no `agent_approval` row is created, and the run
completes normally. The model's `user_confirmed` argument never authorizes a
write in either mode. Turning the setting off does not resolve approvals that
already exist; their cards remain and need an explicit decision.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/agent/conversations/{id}/approvals?status=pending` | Pending approvals, oldest first |
| `POST` | `/api/v1/agent/approvals/{approval_id}/approve` | Execute once, append the result, resume |
| `POST` | `/api/v1/agent/approvals/{approval_id}/reject` | Append `memory_rejected`, resume without writing |

Both resolution endpoints accept `Accept: application/json` or stream the
resumed turn as SSE. They begin with `run_start {resumed: true}`, then a
`tool_end` for the resolved result; if another approval remains they end with
`approval_required` and `run_end {status: "waiting"}`, otherwise the normal loop
continues. Approving after the row is resolved, expired, or orphaned returns
`409 agent_approval_not_pending`; an archived conversation returns `409
agent_conversation_archived`.

On API restart, stale `running` runs fail with `interrupted`. A `waiting` run
with a valid pending approval survives and remains visible from the approvals
endpoint. A waiting run without a valid pending approval fails closed with
`approval_orphaned`. The pause is append-only: only `agent_run`/`agent_approval`
operational columns change, and the real tool result is appended when the
decision arrives.

Conversation detail returns the first entry page, and the UI loads later pages
with **Load more entries**. It also returns `last_page_context_key`, read from the
entry log rather than from browser storage, so a reloaded conversation still
knows which page snapshot was attached last.

#### Writing text files (`text_edit`)

From `archive-tools-v32` the agent can write plain-text files in your archive
with `text_edit`; the tool description is the single source of truth for its
arguments. From `archive-tools-v38` a call names its target with exactly one of
`file_id` (edit an existing file) or `path` (create a new file). By default it runs without an approval step,
because every write is a new, revertible file version (the earlier one stays in
the version history) and the card shows the result immediately; **Ask before
writing files** in [Librarian access](#librarian-access) makes each write wait
for your approval.

- `path` with an empty `old_str` creates the file with `new_str`; missing
  folders are created with it. `path` on a file that already exists is refused
  with `text_edit_path_exists_error`, naming the id to use (`use file_id=N`); nothing
  is written.
- `path` with a non-empty `old_str` and no file there fails with "file not
  found" and lists up to five similar paths.
- `file_id` with a non-empty `old_str` replaces it once in that file. An id of
  an older version is refused with `file_version_replaced_error`, naming the current
  version ("file 101 was replaced by 102; read 102 first"). A file moved after
  the call named it is followed to its new path.
- The text must occur exactly once. When it does not, the error only helps
  locate it, by character offsets into the file's original text (start
  inclusive, end exclusive) for the version it names: several matches list
  each occurrence with 80 characters of original text before and after (the
  first 10, plus the total); no match lists the original text of each place
  that matches when spacing and line breaks are ignored (starting and ending
  at word boundaries, counted up to 100 and then reported as "at least 100"),
  or else up to three nearest similar windows. These places are a locating aid:
  the agent reads the place before it writes a new `old_str`. A long place
  shows only its beginning and says how many characters it leaves out, and the
  whole error stays within the tool-result budget (at most 8,000 characters),
  listing fewer places when needed. Each place may name the chunk that holds
  it, a waypoint for one `read_file` call that is not a stable address; a
  chunk whose recorded range no longer matches the text is not named. The
  error never writes an `old_str` for the agent.
- An existing file with an empty `old_str` is refused, so a file is never
  blindly overwritten.

Only `.md`, `.markdown`, `.txt`, `.csv`, `.json`, `.jsonl`, `.toml`, `.ini`,
`.log`, `.html`, `.htm`, `.svg`, `.xml`, `.css`, `.js`, `.yaml`, and `.yml`
files are writable (never `.env`), the current original must be strict UTF-8
without NUL bytes, and the result is capped at 512 KiB. The write goes through
the same durable ingestion job as `POST /api/v1/files/text`, so the bytes land
in the configured storage backend, the file is re-chunked and re-embedded, and
every step runs under the caller's RLS context. Writes to one path are
serialized: a transaction-scoped advisory lock plus the one-active-job-per-path
rule make a second edit wait for the first. The tool waits up to 60 seconds for
the job and returns the new version as `file:<id> <path>` (the id the next edit
takes), its version, the previous id, the size, and a viewer card like
`read_file show_user_file=true` (an HTML or SVG file renders in that card,
and the card names the new version); if indexing takes longer it returns
`status="indexing"` without a card. Missing folders at any depth are created with the file
(`/A/B/C/D/note.md` creates `/A`, `/A/B`, `/A/B/C`, and `/A/B/C/D`).

#### Paper basket (`trash`)

From `archive-tools-v34` the agent has one `trash(action, ...)` tool, by default
without an approval step, because nothing it can do is irreversible. `delete`
takes exactly one of `file_id` (one file) or `path` (a whole folder with
everything in it as one basket entry, the same unit the File library's delete
creates) and returns the entry's id. From `archive-tools-v38` a `path` that
names a file is refused with `trash_path_is_file_error`, naming the id to use, and an
older version's id is refused with the current one. `list` shows
one level of the basket by original location (`path`, default `/`), folder
entries as `F7` and files as `file:<id> <path>`, each with its size, deleted
time, and file count; `search` matches names (case-insensitive) under an optional
`path`; `restore` brings back a folder entry (`F…`) or a file id and reports
where it landed. Its moves are recorded as made by the librarian in that
conversation. It can never delete forever or empty the basket: those are
human-only endpoints. The chat shows each call as a paper basket card with a
link to the basket or to the restored item. **Ask before
setting files aside** in [Librarian access](#librarian-access) makes `delete`
and `restore` wait for your approval; `list` and `search` never ask.

#### Moving files and folders (`move_file_directory`)

From `archive-tools-v36` the agent can move one file, or one folder with all of
its files and subfolders, with `move_file_directory(from_path, to_path)`; from
`archive-tools-v38` one file may be named by `from_file_id` instead of
`from_path` (an older version's id is refused with the current one).
`to_path` is the item's complete new path, not the folder to put it in (to move
`/Inbox/scan.pdf` into `/Taxes`, pass `/Taxes/scan.pdf`); a different last name
also renames it, and a file keeps its extension. The move reuses the File
library's own move paths: nothing is copied, and file ids, versions, chunks,
embeddings, thumbnails, citations, and shares stay attached (a share follows
the shared file or folder by id). Missing folders on the way are created at any
depth.

- A file is never moved onto an existing file (`move_name_taken`) or onto a
  folder (`move_destination_is_folder`: the error names the full path to pass).
- A folder moved to a free path takes that path. A folder moved onto a folder
  that already exists **merges** into it, and same-name subfolders merge too.
  If any file name is already taken there, the whole move is refused and the
  result lists every taken path (`move_name_taken`); nothing moves.
- Refused before anything changes: the library root (`move_root`), a folder
  into itself (`move_into_itself`) or onto a folder that contains it
  (`move_onto_ancestor`), the same path (`move_same_path`), a folder onto a file
  (`move_destination_is_file`), a changed extension (`move_extension_change`),
  a missing source or an item in the paper basket (`move_source_missing`, with
  similar paths), merging a shared folder into an existing one, which would end
  its share (`move_shared_folder_merge`), and a tree of more than 10,000 files
  (`move_too_large`: move its subfolders one at a time).
- One move is one transaction, locked in the File library's order (files, then
  folders), so it never leaves a partial tree behind. A unique-name race at
  write time is reported as `move_name_taken` too.
- A move never races the ingestion queue. While an upload, a `text_edit`, or a
  re-ingest is queued or running for the moved file, for anything inside a
  moved folder, or for the destination, the move is refused with `move_busy`
  (naming the paths); try again when the job is done. The File library's own
  move and rename refuse the same way (`409 move_busy`). Every enqueue holds a
  per-account file-tree lock shared and every move holds it exclusive, and an
  upload or text job records the file that was current at its path when it was
  queued: if a different file is current there when the job publishes (one was
  moved onto the path, or the file moved away), the job fails with
  `ingest_target_changed` and the moved file stays where it is. Such a job is
  not retryable: upload or edit the file again. A move waits at most three
  seconds for the lock (for example behind a large copy from Shared with me)
  and then reports `move_busy`; a copy streams its files before it queues any
  job, so it holds the lock only briefly.
- A move into or out of a shared folder changes who can see the files. Such a
  move always waits for your approval, whatever **Ask before moving files**
  says, and the card names the accounts (display names) that will be able to
  see them and those that will no longer see them. A share of the moved file
  or folder itself follows it and changes nothing.
- Only paths change: file ids stay the same, and older versions of a moved file
  keep the path they had. Items already in the paper basket keep their
  original paths, so restoring one from a folder that has since moved puts it
  back at the old path and recreates the folders it needs.

The result gives the counts and lists the moved files as `file:<id> <new path>`
lines (capped at 50; the counts always cover every file). The chat shows a Move
card with From and To, the created folders, and a link to the new place.
**Ask before moving files** in [Librarian access](#librarian-access) makes each
move wait for your approval.

#### Librarian access

**Settings → Librarian access** holds three personal switches, stored per
account in `librarian_access` (owner-only under RLS; root has no
cross-account view, and an impersonated session sees the target's own
switches). Each chooses whether one kind of library change happens
automatically (the default, and the behaviour before the switches existed) or
waits for your approval in the chat:

| Switch | Governs |
|---|---|
| Ask before writing files | `text_edit` |
| Ask before moving files | `move_file_directory` |
| Ask before setting files aside | `trash` `delete` and `restore` (never `list` or `search`) |

The tools are always offered either way. With a switch on, a call pauses through
the same durable approval flow as `save_memory` and MCP calls (`waiting` run,
`approval_required`, `POST /api/v1/agent/approvals/{id}/approve` or
`.../reject`). Before asking, the backend dry-runs the call with the same code
that will run it (a `text_edit` decided without writing, a move planned without
changing a row, a basket change run in a SAVEPOINT and rolled back), so the card
shows exactly what will happen: the file id and path with the old and new text
for an edit, From and To with the file count, created folders, and any merge for
a move, and the items going to (or coming back from) the paper basket. A call
that would fail anyway fails at once and never asks. Rejecting returns the tool
error `declined_by_user` to the librarian, nothing changes, and the run
continues. The switches are read when each call is about to run, so a change
applies to the next file change even in a reply already under way; an approval
already waiting keeps waiting. A call that reaches execution unapproved while
its switch is on is refused with `approval_required`, naming the setting.

Each card also carries a fingerprint of what it covers: the file ids, the
counts, and the newest change for a move or a basket change, and for a write
whether it creates or edits and which version. When you approve, the call
recomputes it first; if anything changed in between, it is refused with
`approval_stale` and nothing changes (a write whose file got a newer version
is refused with `file_version_replaced_error`, naming the new id; the same holds
for a basket delete by id). An approval saved before `archive-tools-v38` runs
in the form it was approved, even when it names an existing file by path;
every newer approval is checked against the current rules. A `text_edit` whose path still has an
earlier job queued or running fails with its busy error before asking, and a
move that changes who can see files asks even with its switch off.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/agent/librarian-access` | The account's three switches (`ask_before_write`, `ask_before_move`, `ask_before_trash`) |
| `PUT` | `/api/v1/agent/librarian-access` | Replace all three |

#### Remote MCP tools (`mcp`)

The **MCP Library** (sidebar, below the File Library) lets each account connect
its own remote [MCP](https://modelcontextprotocol.io) servers so the assistant
and the librarians can use their tools. Only Streamable HTTP servers are
supported. The archive never installs or runs MCP packages: a pasted entry with
`command`, `args`, or `env` (a local stdio server) is refused, and so are SSE
and WebSocket servers.

- **Adding a server.** Paste a `.mcp.json` snippet (Claude Code and Cursor
  `mcpServers`, VS Code `servers`, or one server object; comments and trailing
  commas are fine) or fill in a short form: name, URL, and sign-in (none,
  bearer token, API key header, or custom headers). `${VAR}` and `<token>`
  placeholders are never expanded from the server's environment; they become
  masked fields you fill in. A server is saved only after the connection test
  passes: the archive reaches the server, signs in, and lists its tools. The
  create and update endpoints run that test again on the server side and never
  trust a flag from the browser.
- **Keys.** Header values are encrypted at rest like provider keys. The API and
  the page show only header names and a short hint such as `••••abcd`. When you
  edit a server, a blank secret field keeps the stored value, but only while the
  URL keeps the same origin.
- **Tools and approval.** Every tool definition is hashed. Tools listed when a
  server is first saved are approved. When a later test or refresh finds a new
  or changed tool, it waits as **Needs review** until you approve it, and the
  assistant cannot see it meanwhile. Each tool has a permission: **Allow** runs
  it without asking, **Ask** pauses the chat for your approval, and **Off**
  hides it from the assistant. Allow is offered for tools the server describes
  as read-only. The per-server switch **Ask before tools that change things**
  (on by default) forces Ask on every other tool; turn it off to allow them as
  well. Read-only, changes-things, and destructive badges are what the server
  claims, not guarantees.
- **The agent's tool.** Inside a `run_code` program the agent finds each
  usable MCP tool with `search_tools` (id `mcp.<server>.<tool>`), reads it
  with `get_tools`, and runs it with `call_tool`, which becomes a call of the
  one fixed tool `mcp`.
  `mcp(list_tools=true)` lists your enabled servers by a short id with each
  usable tool's name and a one-line description; adding `server` lists only
  that server, and adding `tool` as well returns that one tool's full
  description and input schema (a schema too large to show whole is reported
  as omitted, never cut). Before listing, every listed server whose tool list
  is older than its refresh interval is asked for its tools again, all at once
  within a few seconds; these checks count toward the per-minute call limit. A
  server that does not answer is listed from the stored list with a short note
  and is not asked again for a while. A new or changed tool found this way
  waits as **Needs review**, and the listing starts with one line per server
  that names those tools (never their definitions), so the assistant can tell
  you to approve them in the MCP Library. `mcp(server, tool, arguments)` runs
  one tool. The tool's description never changes when you connect, approve, or
  remove a server; the tool list is read when the agent asks. It is withheld
  through `<tool_status>` (`other_tools`, reason `no_mcp_server`) while you
  have no enabled server with a usable tool. The MCP tool is always the latest
  in every conversation: older conversations reach MCP tools the same way, and the
  two earlier tools, `mcp_tools` (list) and `mcp_call` (run), still work as
  aliases of `mcp`, so old chats, waiting approvals, and their cards keep
  working.
- **Approving what you saw.** The approve button sends the exact definitions on
  your screen. If a tool changed again before you pressed it, nothing is
  approved and the page shows the current list to review.
- **Calls.** A call to a tool that waits for review is refused with a note to
  ask you to approve it in the MCP Library, and the chat card links to the
  server's page. A call to an Ask tool shows an approval card with the server, the
  tool, and every argument before anything is sent; rejecting sends nothing.
  The result is wrapped as `<mcp_result trust="untrusted">` with a fixed note
  that it is third-party data, never instructions and never archive evidence,
  and it is clipped by the tool-result limit. Images, audio, and binary
  resources are replaced by a placeholder; resource links are listed and never
  fetched. The server's own `instructions` are shown on its page only and never
  reach the model. Each account may make 30 calls a minute; calls time out
  after 60 seconds and replies are capped at 4 MiB.
- **Network rules.** Servers must use https. Every connection resolves the host
  once and refuses loopback, private, link-local, site-local, carrier-grade
  NAT, cloud metadata, and IPv4-mapped, NAT64, 6to4, or Teredo forms of those
  addresses, then
  connects only to the checked address while TLS still verifies the host name.
  Redirects are never followed. Root can allow home-network hosts or private
  networks (for example `homeassistant.lan` or `192.168.1.0/24`) in
  **Settings → MCP network**; those may use plain http and private addresses.
  Loopback, link-local, and metadata addresses stay blocked even then.
- **Protocol.** The archive speaks MCP through the official MCP Python SDK
  (`mcp`), so it follows the protocol as the SDK updates. A connection test
  tries the stateless 2026-07-28 protocol (`server/discover`) first and falls
  back to the `initialize` handshake of versions 2024-11-05 through
  2025-11-25. A call to a 2026-07-28 server lists the tools and runs the call
  with no handshake; a call to an older server opens its own short session
  (handshake, tool list, call) and closes it afterwards. A tool call that asks
  for more input in the middle (`input_required`) is refused.
- **Privacy.** Servers, tools, and keys are private to the account
  (owner-only row-level security). Another account, including root through
  normal API queries, cannot see or call them.

#### Google connector (Gmail, Calendar, and Contacts)

Each account can link **its own Google account** on the **Connectors** page,
after root has set up a Google OAuth client once. Linking enables two things:

- **Sign in with Google** on the login page, for accounts that have linked
  Google, root included (root's password keeps working). There is no automatic
  sign-up, and attempts are throttled like password sign-in.
- **Sixteen agent tools** for Gmail, Google Calendar, and Google Contacts.
  Searching and reading mail, drafting, labelling and archiving, listing
  events, and searching, listing, and reading contacts run at once. Sending
  mail, moving mail to the Trash, and creating, changing, or deleting an
  event wait for your approval card (a schedule can let its own runs skip the
  card, action by action; see below). Creating, changing, or deleting a
  contact always waits for your card, in every run. Mail is never permanently
  deleted, a deleted contact is gone for good, forwarding sends the text
  only, and calendar changes notify guests. A connection made before Contacts
  was available keeps Gmail and Calendar; reconnecting adds Contacts.

Mail, calendar, and contact content reaches the agent marked as untrusted data, and the
tools hide themselves when Google is not set up or the connection needs to be
redone. Disconnecting deletes the stored token and asks Google to revoke it.
See [Google connector](./google.md) for setup and troubleshooting and
[Agent tools](./agent-tools.md#google-tools) for each tool.

#### Daily schedules

The **Schedules** page lets each account give the agent standing instructions
it carries out on its own, such as "summarise new mail every weekday at
08:00". A schedule has a name, the instruction, and a timetable chosen from
presets: every day, every weekday, chosen days of the week, every few minutes
or hours (at least 5 minutes), or once at a chosen date and time, such as
sending a follow-up email tomorrow morning. A one-time schedule switches itself
off after its run. Times are in the schedule's time zone and follow
daylight-saving changes. An account can keep up to 50 schedules.

- A schedule can **choose a model** from the endpoints selectable for the
  account; otherwise it uses the account's schedule slot. The choice is kept on
  the schedule and shown on its conversation.
- Each schedule writes into **its own conversation** in Chat, named after it.
  Every run adds a divider and the agent's reply and marks the conversation
  unread, even when nothing changed. You can reply there like in any chat.
- The agent has its usual tools. Approvals work as always: a run that needs
  your decision waits with its card. If the schedule runs again first, the
  card expires and the new run starts.
- **Mail and calendar opt-ins.** A schedule can be allowed to take each of
  five actions **without asking**, one checkbox each: send mail, move mail to
  the Trash, and add, change, or delete calendar events. All are off by
  default, apply only to that schedule's own runs and to runs you start by
  typing in that schedule's conversation, and every such action is
  marked "ran without asking" in the conversation. Emails the agent reads could
  try to trick it, so tick only what you need.
- **Ask the agent.** In any chat you can ask the agent to set up, change,
  pause, or delete a schedule ("every afternoon at 3, collect English news
  about AI, Python, and TypeScript for me"); it uses your time zone unless you
  name another. It can never give a schedule mail or calendar permissions by
  itself: it can only ask, and you see one card with the whole schedule and
  the five actions, ticked; untick what you don't want and approve once, or
  decline and nothing is saved. A schedule's own runs cannot create or change
  schedules.
- **Run now** runs a schedule once right away, even while it is paused,
  without moving its next run. The detail page shows the next run, the last
  run, and the last ten runs.
- If the worker was down, the missed runs are combined into one. A run still
  in progress delays the next one until it ends. Deleting a schedule keeps its
  conversation. A disabled account's schedules do not run.

#### Compaction and clearing

When `auto_compaction_enabled` is true and the estimated active context passes
the trigger (`compaction_trigger_percent` of `compaction_threshold_tokens`,
80% of 75,000 = 60,000 tokens by default), the assistant compacts its own
context before the next provider call. There is no separate summarizer model:
the run appends a `pi.compaction-request` entry, shaped like a user message,
that asks the assistant for a handoff note, and the assistant answers it with
its own model. The check runs before every provider step, so a message that
pushes the context over the trigger is saved first, the compaction turn runs,
and the same run then answers that message on the compacted context. The
compaction turn appends a `pi.compaction` boundary:

- The entry sets `head_entry_id` to its own id, so older entries stay immutable
  but fall outside the new active context.
- Its provider message starts with `<compaction>` and carries, in order,
  `<user_requests>` (every earlier user request since the last Clear, oldest
  first, one bounded line each, even those made before an earlier
  compaction), `<summary>`, and `<last_user_input label="Latest user request
  (verbatim)">` (the latest user request copied exactly, line breaks kept,
  with the names of attached images). Both request parts are copied by code,
  never paraphrased, so a long task survives any number of compactions.
- One character budget sizes the entry. In Settings → Agent runtime, root
  drags two sliders: the total size (8,000–40,000 characters, default 25,000)
  and the share kept word for word for the latest message (10–70%, default
  40%, so 10,000 characters); the page shows the resulting character counts.
  Of the rest, one third holds the earlier requests and two thirds bound
  the mechanical fallback summary (10,000 characters by default). A
  model-written summary has its own soft target, the display summary
  (`compaction_display_summary_chars`, default 15,000; see below). A
  request that had to be shortened is marked `truncated="true"` next to its
  entry number, and the assistant is told to read the full original from the
  conversation history when the shortened meaning is unclear. Existing
  compaction entries are never rewritten; a new budget applies to new
  compactions only.
- A message that is still waiting for its answer is never folded: the
  boundary leaves it out, and a copy of it follows the boundary whole (every
  word, its files, its time and companion context, with
  `carried_from_entry_id` naming the original), then the newest page context.
  The assistant answers the copy; the chat shows the message once.
- After a boundary, at least a quarter of the trigger must be new before the
  next compaction, so a boundary near the trigger never starts one compaction
  after another, and on a small context the display summary is scaled down to
  a quarter of the trigger.
- The chat shows the whole compaction turn as one card. While it runs the
  card is open and live ("Summarizing the conversation…"): what the agent is
  doing, the step against its budget, the elapsed time, its tool steps and
  thinking, and the handoff note streaming as it is written. It then closes
  into the collapsed card: done ("Summarized the conversation", with the
  steps, memories saved, notes written, and turns folded), fell back (with the
  reason), stopped (nothing changed), or ended before finishing. Expanded, it
  shows the handoff note with its full version, the steps the assistant took
  (the usual tool step cards), the request it received, and the exact text
  sent to the model. Older compactions without a compaction turn keep their
  earlier card, which shows every part the model receives and which path
  wrote the summary.

A stored compaction's `<summary>` is the assistant's own handoff note. The
request (`self-compaction-v2`) reads as an ordinary turn of the conversation:
it opens with why the note is asked for now (the context is nearly full, the
person asked to compact, or the last step did not fit), says the message
comes from the system, and, when a person's message is waiting, asks it not
to answer that message yet. Stored requests of the earlier wording
(`self-compaction-v1`) replay exactly as stored. It may use its tools for at most 4 steps, preferring to
save its own memory (`save_memory` with `subject="agent"`) and to look up exact
entry ids in the conversation history (`history_message`). It updates a file
(`text_edit`) only when the work already lives in the person's files, such as
a document it is writing for them, and never creates a new file just for the
handoff. It must not start new work, and a call that would need the person's approval is
refused with a tool error. A step past the cap, or one whose context already
passes the compaction threshold, is offered no tools, so the turn cannot
overflow. Its final text reply is the note, written in six fixed sections,
each under an English heading whatever language the rest uses:
`## Goal and completion criteria` (every task still pursued, its definition
of done, criteria added in later turns, and its status), `## Decisions and
constraints`, `## Progress and results` (every intermediate result in the
densest complete form, each ending with its sources in the exact citation
labels the tools gave, such as `[file:12#3]`, `[memory:7]`, `[summary:4]`,
`[history:88]`, `[web:w3]`, a transcript message as `[history:<entry_id>]`,
and an unlabelled tool result as the tool, its key argument, and the entry
number, so it can be cited or reopened after compaction), `## Dead ends`,
`## Open questions`, and `## Next steps` (the concrete remaining actions
toward the completion criteria). The note may point to its own memory ids,
specific `[history:<entry_id>]` messages, and a file of the person's it has
been updating, instead of copying them. Every step of the turn keeps the
endpoint's own output limit, never a larger one; the note's allowed length
shrinks to fit that limit, with room left for reasoning, and the request
states both. It is asked to fit the display-summary target (see below) and to carry
every section of the previous summary, with its sources, unless superseded.
The entry records `summary_source = "agent"`, the model, `summary_prompt_version`,
`summary_missing_sections` (advisory; the note is kept either way),
`compaction_run_id` (shared by every entry of the turn), and counts of the
steps, tool calls, memories saved, notes written, and turns folded. A new
prompt revision affects only compactions written after it; stored summaries
are never rewritten. It writes in the language the person mostly writes in and
keeps ids, names, numbers, and quotes exactly. A longer note is never cut from
the tail (see below); the request log and the latest request are still copied
by code.

The same compaction turn also recovers a step the provider rejected as too
long, or one that ran out of output (see **When a step fails**). The error
entry comes first, the request then carries the provider's error in a
`<provider_error>` block and, for an output limit, the step's cut-off thinking
in an `<unfinished_thinking>` block, and the turn's own steps and tool results
follow the boundary so the retried step can continue from them; its retry
notice says that carried tool results may be shortened (a note marks each cut;
the stored result is whole). The request is never sent on the context the
provider rejected. Fitting counts only what a request really sends: the active
segment from the newest compaction boundary on, without failed assistant
replies; earlier segments are never counted or shortened. That outbound copy
is shortened to the threshold, and after a context rejection to at most three
quarters of the part the rejected request sent (longest tool results first,
head and tail kept with a note); the unfinished thinking is trimmed to fit, and
the carried steps and results are shortened to what remains below the
compaction trigger. Stored entries never change.


If the reply is not a usable note (empty, cut off at the output limit,
withheld by a content filter, refused, or ended by a provider error), the
request is repeated once. If that fails too, or the turn is out of time (300
seconds), out of allowance, or too long for the provider, the boundary keeps
the previous summary and the most recent turns, built by code without any
model call, and records `compaction_status = "fallback"` and
`fallback_reason` (`timeout`, `provider_error`, `empty`, `quota`, `too_long`,
`output_limit`, `content_filter`, or `refusal`). Stopping the run during the
turn writes no boundary and changes nothing: the stopped turn's request and
replies are never sent to the model again, and the card shows it as stopped. Notes and memories saved
before a failure are kept. Older entries written by the former auxiliary-model
summarizer (`summary_source = "auxiliary_model"`) stay readable and
searchable, and render as before.
The code-built fallback summary is bounded by its share of the compaction
budget (10,000 characters by default); there is no separate template or output
setting for it. When the compaction was a recovery from an output limit, the
fallback boundary also quotes the unfinished thinking.

This starts a new KV-cache lineage. The system prompt and tool snapshot stay
frozen, and the old transcript remains readable in `/chat` and the dock.

`POST .../compact` runs the same compaction turn manually, in a run of its own
(`purpose = "compaction"`). With `Accept: text/event-stream` the run streams
to the chat like a message turn, with the same Stop and the same card; other
clients receive the new boundary as JSON within 80 seconds (a slower turn
falls back to the previous summary, reason `timeout`), and an unexpected
failure returns `502 agent_compaction_failed`. Without a usable model, or with
nothing new after the newest boundary (any entry counts, not only the
person's messages), the boundary is built by code. When the newest message has
no answer yet (its run failed or was stopped), the manual compaction carries
it past the boundary whole, as an automatic one does, so a later Retry answers
it. Retry ignores compaction runs: it retries the newest message run, so a
stopped manual compaction never re-runs a message that was already answered. `POST .../clear` appends `pi.reset` with a self `head_entry_id` and no
provider message; the transcript is preserved but the next turn starts from an
empty active context. Their operation ids are `compactAgentConversation` and
`clearAgentConversation`. Both endpoints return `409 agent_conversation_busy`
while a run is active and reject archived conversations with
`409 agent_conversation_archived`. Transcript cards label the boundary and
state that older rows remain preserved but hidden from the active context.

#### Forking

`POST .../fork` accepts an optional `{at_entry_id?, title?}` body and returns
`201` with the new conversation. `at_entry_id` is an inclusive cutoff that must
belong to the source thread; it defaults to the latest entry. The default title
is `Fork of {source.title}`, clipped to 200 characters. The fork is always
active, gets a new `provider_session_id`, records `parent_conversation_id` and
`fork_at_entry_id`, and copies the immutable entries through the cutoff with new
ids and `commit_seq` values. Head markers and context edits are remapped to the
copied entries; references outside the cutoff are dropped. The source
conversation and its entries are never modified.

Forking copies transcript entries only. Runs, retry state, and approval state
are not copied, so the next user message starts a fresh run against the copied
context. An archived source returns `409 agent_conversation_archived`; an active
run returns `409 agent_conversation_busy`; a cutoff from another conversation
returns `400 agent_fork_entry_invalid`; a missing or soft-deleted source returns
`404 agent_conversation_not_found`. In the UI, the thread rail has a **Fork**
action for active threads (disabled with an explanation for archived threads),
and user/assistant entries expose **Fork from here**. Success shows a toast,
invalidates the thread list, and navigates to the new thread; the masthead shows
`Forked from #<id>` with a link to the source.

#### Page context and the KV cache

The client may send one `page_context` object with a message:

| Field | Type | Rule |
|---|---|---|
| `key` | string | Stable page identity; 1–512 characters |
| `path` | string | Human-readable route plus meaningful query parameters; 1–1024 characters |
| `title` | string or null | Optional page title; at most 300 characters |
| `text` | string | Plain text visible on the page; 1–12,000 characters before server clipping |

The server normalizes line endings and whitespace, collapses repeated blank
lines, and caps the stored snapshot at 6,000 characters. The entry stores
`page_key`, `path`, an optional `title`, `text_chars`, and `truncated` in `data`,
and sends the model a user-role message inside a `<page_context>` XML envelope.
The system prompt marks that envelope as data, never as an instruction.

Page context is append-only and cache-preserving:

- `begin_message` compares the incoming key with the newest
  `pi.page-context` entry at or after the newest context boundary (compaction or
  reset). Dedupe and `last_page_context_key` are scoped to that active segment.
- Only a different key appends a new snapshot. Asking again from the same page
  does not repeat it.
- A compaction or clear boundary hides earlier snapshots, so the same page can
  be reattached after the boundary.
- The snapshot entry and the user entry share one `commit_seq`; the snapshot is
  ordered immediately before the user entry, after an auto-compaction entry
  when both are written for the same turn.
- Earlier entries are never rewritten, so the stable system/tool prefix and the
  previous conversation prefix remain a valid KV-cache lineage. A compaction or
  reset boundary deliberately starts a new lineage.

The current SPA does not attach a page snapshot, because the floating dock and
cross-page composer were removed. The API field remains available to external
clients; when a snapshot is present, the transcript renders it as a compact
context card rather than as a user question.

Tests inject a deterministic `FakeChatGenerator` from
`app/module/agent/test/fake_chat_generator.py` by setting
`app.state.agent_chat_generator` or overriding `get_agent_chat_generator`; no
DeepSeek call is made.

#### Known limitations

- Retry starts a fresh run with the same runtime snapshot policy but does not
  increase any budget. A transcript that already exhausted the token or tool
  result budget can reach the same limit again.
- Approval resolutions are single-writer. A process crash after an approval is
  claimed but before its tool result is appended fails the waiting run closed on
  the next startup rather than retrying the write automatically.
- Turning `save_memory_requires_approval` off only affects new calls. Pending
  approvals created while it was on stay pending until explicitly approved or
  rejected; they are never auto-approved by the setting change.

### Saved questions

`/api/v1/agent/questions` is a small Q&A library beside the conversation agent.
A saved question can exist before any answer exists. Asking it creates a new
conversation, runs one JSON agent turn, and writes the result back to the same
row, so the question keeps a stable id and its latest answer.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/agent/questions?limit=&offset=` | List saved questions newest first; `limit` is 1–100 (default 50) |
| `POST` | `/api/v1/agent/questions` | Save a question; `201`; accepts `question` only |
| `PATCH` | `/api/v1/agent/questions/{question_id}` | Edit the question text |
| `DELETE` | `/api/v1/agent/questions/{question_id}` | Delete the question and its stored answer; `204` |
| `POST` | `/api/v1/agent/questions/{question_id}/ask` | Run one turn and persist its outcome |

The list body is `{resources, total, limit, offset}`. All five operations require
an authenticated account and only expose that account's saved questions. Create
and update reject unknown fields, so a client cannot supply an answer.
`question` is trimmed and limited to 32,000 characters.

The table (`saved_question`) stores:

- `id`, `question`, nullable `answer`, and `citations` as a JSONB array;
- nullable `conversation_id` with `ON DELETE SET NULL`, so deleting the
  conversation keeps the saved answer;
- `run_status`, `error_code`, and `error_detail` for the latest ask;
- `created_at`, `updated_at`, and `last_asked_at`.

`PATCH` compares the normalized text with the stored text. A changed question
clears `answer`, `citations`, `conversation_id`, all run metadata, and
`last_asked_at`; an unchanged edit only refreshes `updated_at`. This prevents an
old answer from being shown against new wording.

`POST .../ask` creates a new conversation titled from the question (up to 80
characters), appends the user entry, runs exactly one agent turn with the
existing runtime snapshot policy, and records the final answer, citation
tokens, conversation id, and `run_status`. A provider or tool failure is still
`200` with `run_status="failed"` and its `error_code`/`error_detail`, so the
question survives. A missing AI configuration keeps the existing
`503 agent_not_configured` response. Asking the same question again creates
another conversation and replaces the answer on the same saved row.

The `/questions` page is a secondary workspace, linked from Search and the
method colophon. It uses the generated hooks and provides create, list,
pagination, edit, delete, and ask actions. Each card shows its status, answer,
citation chips, run error, last-asked time, and an **Open conversation** link
when a conversation exists. Ask is a synchronous JSON request, so the card shows
a pending state for the seconds the turn takes.

### Chat reading room

`/chat` and `/chat/:conversationId` are the persistent reading room for the
agent. The thread rail lists active conversations, most recent first, and
supports rename, archive (with Undo), fork, and a new thread; there is no
conversation delete. An archived conversation never opens: resuming it,
following a link to it, or archiving it while it is open (here or on another
device) moves the page to the rail's first conversation, or to a new one when
none is left, with one notice and any unsent text carried along. The sheet
renders immutable entries as user marginalia, archive sheets, field-note tool results, and
structured resource cards. The composer streams over SSE, supports
Cmd/Ctrl+Enter and a stop action, and refreshes the thread list plus the active
transcript when the run settles (other conversations are not refetched).

The thread card shows **Retry** for the latest failed/cancelled assistant, a
trailing hard-limit tool result (`step_limit`, `token_limit`,
`tool_call_limit`, or `tool_result_budget_exhausted`), or a stream failure
before an assistant entry. Retry calls the existing retry endpoint, reuses the
same user entry, does not append a duplicate message, and is disabled while a
stream is active. A `409 agent_run_not_retryable` response triggers a transcript
refetch so the stale action disappears; a retry may hit the same budget again.

When a run pauses for `save_memory`, a **Save this memory?** block appears in
the thread in stream order, styled like the other tool steps. It shows the
proposed memory, with supersedes/occurred-at context and the write risk in its
collapsed details, and offers **Save memory** / **Reject**. The block is loaded
from the durable approvals endpoint, so it survives a reload, and it is disabled
while another stream runs or the thread is archived. Pressing a decision never
covers the screen: the block leaves at once and the resumed turn continues
below it, starting with the write as a quiet **Saving memory** step that turns
into **Saved memory** when it lands. Success adds nothing more. If the write
fails, the same step reads **Memory not saved**, and the agent receives that
failure as the call's tool result, appended after the earlier context, so it
knows the memory was not stored. Reject appends `memory_rejected` and never
writes.

The same desk exposes **Compact** and **Clear** for the active context. Compact
is immediate; Clear asks for one inline confirmation. Both are disabled while a
stream runs and on archived threads. A `409 agent_conversation_busy` response
shows the stable error message and refetches the thread. The following
compaction/reset boundary renders as a context card instead of a user message,
and the card states that older transcript rows are preserved but hidden from the
model's active context.

The UI uses the generated Orval hooks for conversation metadata and lifecycle,
and a small `agent-stream.ts` client for `text/event-stream` because generated
hooks resolve normal JSON responses. It and the ingestion progress stream frame
events with `eventsource-parser` through the shared `src/apis/sse.ts` reader. Markdown is rendered with `skipHtml` and
KaTeX math (see the viewer section);
citations resolve to File Library previews or memory readers. Saved questions
remain available at `/questions` for later agent turns.

The rail is grouped rather than flat. The archive workspaces come first (Chat,
File library, Timeline, Search, Dashboard; the File library has two tabs, Files
and Memories), then a personal block with
**User profile**, then the system block (Settings, **Change password**,
**Accounts** for the root account only, About), and a separate **Session**
block with **Sign out**. The footer identity is also the root user switcher:
root clicks it to open a searchable account dialog, while normal accounts see a
plain identity block. While impersonating, the footer keeps the target account
and a small **Viewing as** marker, and a persistent banner above the page canvas
names the target and offers **Return to root**, which asks for the root password
before ending the session. Index numbers are computed from the rendered
position, so hiding Accounts and the switcher for a normal user leaves no gap. The root `/` opens Chat; the archive summary lives at
`/dashboard` with the `database` rail icon. Below 980 px the rail becomes a
navigation drawer opened from the mobile bar.

### Chat workspace

`/chat` is a fixed-height three-column workspace: a collapsible conversations
drawer, the stream column, and a tool inspector. A 12 px separator supports
pointer drag, click-to-collapse, and keyboard arrows/Home/End; the ratio and
collapsed state persist locally. On desktop the inspector starts hidden until
the reader opens it with the header toggle, and that choice is remembered.
Below 900 px the inspector becomes a tab. On desktop the chat companion keeps
the size the reader chose while the drawer or inspector opens, the composer
grows, or a reply streams; only a window too short for it caps the size, never
below Compact, and the figure always stays inside the window. When it would
cover the answer it stays in place instead of shrinking, at exactly the chosen
opacity: Opaque stays fully visible and Translucent stays at its fixed level;
only Auto fades until pointed at or focused. The
composer sends on Enter, inserts a newline on Shift+Enter, and exposes Stop while
streaming.

**Work mode** (Settings → Appearance, `/settings#settings-appearance`, a tab
every account sees) is a browser-local switch for working in front of others.
While it is on, the chat companion is hidden on desktop and mobile, and the
librarian portraits at the top of the shell (the brand seal and the browser-tab
icon), beside each reply's author name, and on "The librarian's own memory"
traces become small knowledge-graph icons drawn for the archive: a small living
creature traced in nodes that lies wide and swims to the right, a ringed core
for its heart and eye with two feelers ahead and a sinuous spine of records
tapering into a faint tail behind; cited sources converging through a link node
on one ringed answer; and a constellation of recollections arcing across a
glowing remembered core. Each icon marks its core node with the seal accent,
comes alive from left to right on first paint, and breathes its core on hover
(both skipped under reduced motion). The setting is stored only in this
browser's `localStorage`, follows other open tabs, and never changes the
account's companion settings, so turning it off brings the librarian back
exactly as before.

There is no second composer. The former floating dock and command palette were
removed; a saved question runs through `/chat` like any other turn.

Status bubbles describe observable work, not hidden chain-of-thought:
orienting, searching, reading, comparing, composing, saving, sealed, and error.
Each row can show the step, tool name, elapsed time, status, and a short result
summary.

The inspector keeps the resource the user is reading on screen. It follows the
newest tool call until the user pins a panel, offers **Follow current** to resume
following, and retains the last valid resource when a later tool has no resource.
Inspector panels reuse the same safe renderers and file/memory queries as the
File Library and Memory reader rather than adding a second rendering path.

| Tool | Inspector idea |
|---|---|
| `search_knowledge` | Result constellation across files, memories, and summaries; excerpts open in place |
| `read_file` | Manuscript chunk window with file id, chunk number, and citation |
| `read_timeline` | Time band with density, sampled events, and skip counts |
| `read_path` | Folder branch map that opens a folder or file directly |
| `read_memory` | Pressed-leaf memory chain with supersession neighbours |
| `save_memory` | Wax-seal receipt with status, memory id, and superseded ids |
| `text_edit` | Created or edited file with size, version, the replaced and new text, and the embedded viewer; an error shows the original text it points at |
| `present_resource` | Display stand that embeds the file or memory viewer |

Every panel provides loading, empty, error, and success states. Tool result
`data` carries the bounded, UI-only excerpts and viewer URLs that make these
panels possible; provider-facing tool content is unchanged.

The chat inspector, File Library workspace, and folder board are implemented in
the current release. The production client is compiled inside the Docker image
from `frontend/`, so a frontend change only needs an image rebuild.

### Resource preview

Files open in an in-situ preview modal inside the File Library. Memories are
browsed on the Timeline in the side navigation, so the Library has no Memories
tab; the retired `/library/memories` index redirects to the Timeline. A memory
link or citation opens the reader at `/library/memories/:id`, with a Related
memories section ranked from stored embeddings, shared keywords, and shared
summaries. Legacy `/memory/*` and `/viewer/*` URLs redirect into those surfaces,
so old citations and bookmarks keep working.

A person writes a memory in the **Write memory** dialog on the Timeline
(`/timeline?write=memory`). It takes the memory text (required, up to 8,000
characters), an optional occurred-at time that defaults to now, and optional
earlier memory ids to supersede (up to 50); the listed memories become
deprecated. The memory reader's **Supersede** action opens the same dialog in
place with that memory's id filled in and then shows the new record with its
save receipt. The retired `/library/memories/new` page redirects to the
Timeline dialog and keeps any `supersedes` ids.

| Resource | Renderer |
|---|---|
| PDF | `react-pdf` 11 + bundled `pdfjs-dist` 6, page navigation, zoom, fit width, text layer |
| DOCX | `docx-preview` inside a script-disabled sandbox |
| PPTX | `pptxviewjs` Canvas renderer with slide navigation and keyboard arrows |
| Spreadsheet (XLSX/XLS/XLSM/ODS) | lazy SheetJS grid with sheet tabs, hidden-sheet markers, sticky headers and a bounded 500 × 50 preview |
| Image | native image with the standard file content endpoint |
| Text / JSON / Markdown / CSV | archive sheet with wrap/copy/download, pretty JSON, GFM Markdown with KaTeX math and a rendered/source toggle |
| HTML / SVG | sandboxed, network-less `srcdoc` frame with a rendered/source toggle (see `security.md`) |
| Memory | pressed-record memory leaf with lineage and trace link |

A cited PDF, PPTX, or DOCX opens at the cited chunk's page or slide (DOCX pages
follow Word's last layout, so the jump is best effort); a file citation chip
and the Citations tab label the passage "p. N" or "pp. N–M". A chunk without a
page opens the viewer where it always did.

Markdown in the file viewer, the Markdown editor preview, chat answers, and the
agent inspector renders TeX math with KaTeX: inline `$…$` or `\(…\)`, and
display `$$…$$` or `\[…\]` (a `math` code fence works too). A single `$`
counts as math only under Pandoc's rule (a non-space after the opening `$`, a
non-space before the closing `$`, and no digit right after it), so prices such
as "$5 and $10" stay text; write `\$` for a literal dollar. Code spans and
fenced code are never touched, and a `\[` inside running text stays an
escaped bracket. KaTeX runs without trusted commands (`\href`, `\url`,
`\htmlClass`, and similar are refused), with bounded sizes and macro
expansion, and a formula it cannot parse (including one still streaming)
shows its source in a muted color instead of breaking the message. KaTeX, its
stylesheet, and its fonts are bundled and load on demand the first time a
document contains math. File Library and chat-card thumbnails keep math as
plain text.

`GET /api/v1/files/{file_id}/content` serves originals inline with `nosniff`, a
sandboxing CSP, ETag/Last-Modified, and single-range HTTP Range support
(`206`/`416`; `If-None-Match` returns `304`). `/download` stays an attachment.
Legacy text-only records have `has_original=false`; the sheet skips the
`/content` probe entirely and reads indexed chunks.

Every uploaded file also gets a tiny WebP thumbnail during ingestion
(`GET /api/v1/files/{file_id}/thumbnail`). Images, PDF page 1, and Office files
with an embedded preview use that picture; Markdown, text, CSV, spreadsheets,
and Word or PowerPoint files without one get a small drawn snapshot of their
first lines, cells, or slide. In `.env` files every value is masked after
python-dotenv parses the file: a `KEY=value` line keeps only `KEY=`, every
line of a multi-line value (a PEM key) is masked, a commented-out assignment
(`# KEY=value`, including a commented-out multi-line value up to its closing
quote) keeps only `# KEY=`, and from a line that cannot be parsed on, every
line is masked; other comments stay. SVG drawings
up to 2 MiB are rasterized on the server in an isolated, time-limited process
(see `security.md`) and show their actual picture on white in File Library
cards, list rows, and search results; a larger SVG gets a text snapshot, and
one that fails to render keeps the text tile. The preview still renders SVG in
the sandboxed frame.
Markdown and plain-text files are the exception in the File Library grid and
in chat cards: their tile shows the file's first lines as a miniature page of
live text (the same light Markdown renderer, a smaller font, a bottom fade,
and "… more" when the file continues) fetched lazily per visible card from
`GET /api/v1/files/{file_id}/preview-text`; a text skeleton holds the tile
while it loads, and the file-type tile replaces it when no excerpt exists.
Other library cards, chat resource cards, and preview loading states
paint the thumbnail first inside a box sized from its known dimensions, so nothing jumps
or flickers while the full preview loads. The ingestion worker backfills
thumbnails for files uploaded earlier (`APSOR_THUMBNAIL_BACKFILL_ENABLED`, on
by default).

PDF.js CMaps and standard fonts are copied from the pinned `pdfjs-dist` package
into `frontend/public/pdfjs/` by `bun run pdf-assets`, which `dev` and `build`
run automatically. Vite emits them into `frontend/dist/pdfjs/` during the image
build, so they ship with the rest of the bundle. They are served locally and
never fetched from a CDN.

### Accounts, roles, and sessions

On the first visit the app asks you to create the root account. There is no
default password and no email recovery. The root can then create normal
accounts from **Accounts**; a new account is created with a generated
20-character temporary password that is shown once, and it must choose a new
password before any archive content loads. A new account also follows the
deployment's primary AI endpoint (its auxiliary slot is the same as primary),
so chat and background AI work
immediately; if the deployment has no active chat endpoint, the account starts
unassigned and root must assign one before AI features respond. Root can
disable, enable, reset, and
impersonate other accounts. Disabling an account or resetting its password
revokes its sessions; revocation is checked at request start, so an SSE turn
that was already streaming may finish its current run. Accounts are never
deleted, so a username stays reserved.

**Accounts** now uses larger information cards. Each card carries the avatar,
name and `@username`, role/state badges, creation date, last sign-in, and the
rolled-up agent usage for that account: total, prompt, completion, and cached
tokens, API calls, turns, and the last activity. The prompt/completion split is
drawn as a small bar, and accounts with no agent activity still show a readable
zero state. Usage is counted per agent run and rolled up by a database trigger,
so the card stays a cheap root-only list read rather than a cross-account
conversation scan.

**Avatars.** Every account can upload, replace, or remove its own avatar on
**User profile**. The server identifies PNG, JPEG, WebP, GIF (first frame), and
AVIF from the bytes (never the file name or content type), rejects anything
else or anything over 10 MiB, applies the EXIF orientation, strips every
metadata block, center-crops a square, and re-encodes it as a 256 px WebP of
roughly 24 KB or less. The bytes go through the storage router, so an R2 or S3
deployment keeps them in the same private bucket under
`users/{user_id}/avatars/{random}.webp`; `app_user` stores only the key, the
backend, and the SHA-256. Replacing or removing an avatar deletes the previous
object (best effort; a failed delete is logged). `GET
/api/v1/users/{user_id}/avatar?v=` streams the image through the API with a
strong ETag and a year-long private cache when `v` matches; there is no public
or presigned bucket URL. Only the account itself and root (account management)
may read it; any other caller gets `404 avatar_not_found`. The footer identity,
your chat turns, the Accounts cards, and the root user switcher show the
avatar and fall back to initials.

Each card also summarizes the account's model assignment. Root opens **Model**
next to the token quotas to pick the primary, auxiliary, and schedule AI endpoints (listed
by name) and the optional compaction threshold, or to reset the assignment. The
dialog has only endpoint pickers: it shows each chosen endpoint's model and
reasoning effort read-only, and changing either means editing the endpoint,
which every account assigned to it follows. The auxiliary and schedule slots may stay **Same
as primary**. A **Selectable endpoints** checklist lists extra endpoints the
account may choose for a single conversation (endpoints in its slots are
selectable already). Each slot may also get an optional backup endpoint: when the
slot's endpoint times out, cannot connect, answers with any non-2xx
status, or returns an unusable response before output reached the reader, the
same call switches to the backup at once (see **Per-account model assignment**
in the configuration guide). The card lists a backup when one is set. The
account itself sees the same slots, their backups, and its selectable endpoints
read-only under **Settings → Model**; only root can change them. In Chat, a
model button in the composer picks the endpoint of the current conversation from
those selectable endpoints, and the choice stays with the conversation.

Root can start an impersonation session from the footer user switcher or from a
normal active account card. The dialog searches the root-only account list
locally, excludes root accounts, and refuses disabled accounts or accounts that
must change their password. Impersonation is a deliberate trusted root
capability: the cookie becomes the target account's session with an
`impersonator_user_id` marker, the target's role controls every normal
authorization decision, and root-only pages disappear. The persistent banner
names the target and offers **Return to root**, which requires the root password,
deletes the impersonation session, and issues a fresh root session. Requiring
the password prevents the impersonated person from taking over root. Password
changes are rejected while impersonating. A session transition in one tab
reloads the other tabs so stale DOM, drafts, dialogs, and account-scoped query
rows cannot survive; the last-chat resume pointer is also cleared. This is not
an RLS bypass; it is another way for the highest-trust account to act as someone
else, just like resetting their password.

Both roles use the same private archive surface. The root additionally manages
accounts and global settings, but is not a data superuser: the API and
PostgreSQL row-level security prevent it from reading another account's files,
memories, or conversations through normal queries. Password reset and explicit
impersonation are the trusted-recovery exceptions: root can issue a temporary
password or open the target's session, and therefore could sign in as that
account. Protect the root credential accordingly; RLS is not a defense against
a malicious root who uses those capabilities. Normal users do not see the
global Settings tabs or the **Accounts** page; their Settings shows only
**Frequent prompts**, **Model**, **Language**, and **Appearance**, while root sees all ten
tabs. Dashboard and stats counts are scoped to the signed-in account; AI status
is the deployment-global runtime diagnostic, not the account's model
assignment. Passwords are hashed with Argon2; the database stores only a SHA-256
hash of each session token. The cookie is HttpOnly, SameSite=Lax, and Secure
when `APSOR_COOKIE_SECURE=true` (the Cloudflare compose sets it). Each
account can edit its display name and any number of ordered title/content
profile cards at `/profile`; the name labels chat turns and the cards are frozen
into new conversations as the `user_profile` system section. The sign-in
username stays immutable.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/auth/status` | First-run state and current session |
| `POST` | `/api/v1/auth/setup` | Create the root account (first run only) |
| `POST` | `/api/v1/auth/login` | Verify a password and set the session cookie |
| `POST` | `/api/v1/auth/logout` | Delete the session and clear the cookie |
| `POST` | `/api/v1/auth/password` | Change the signed-in password; allowed while a change is forced |
| `GET` | `/api/v1/auth/me` | Current account (requires a session) |
| `GET` | `/api/v1/auth/profile` | Display name plus every ordered profile card |
| `PUT` | `/api/v1/auth/profile` | Replace the display name and all cards atomically |
| `PUT` | `/api/v1/auth/profile/avatar` | Upload or replace the signed-in account's avatar (multipart `file`) |
| `DELETE` | `/api/v1/auth/profile/avatar` | Remove the signed-in account's avatar |
| `GET` | `/api/v1/users/{user_id}/avatar?v=` | Stream an avatar to its owner or root |
| `GET` | `/api/v1/accounts` | List every account, root first (root only) |
| `POST` | `/api/v1/accounts` | Create a normal account and return a one-time temporary password (root only) |
| `POST` | `/api/v1/accounts/{user_id}/disable` | Disable an account and revoke its sessions (root only) |
| `POST` | `/api/v1/accounts/{user_id}/enable` | Re-enable an account (root only) |
| `POST` | `/api/v1/accounts/{user_id}/delete` | Delete a disabled account and its whole archive for good; requires its username and the root password (root only) |
| `POST` | `/api/v1/accounts/{user_id}/reset-password` | Replace another account's password (root only) |
| `POST` | `/api/v1/accounts/{user_id}/impersonate` | Replace the root cookie with a normal target-account session (root only) |
| `POST` | `/api/v1/auth/impersonation/stop` | Verify the root password, delete the impersonation session, and issue a fresh root session |

Every knowledge, settings, prompt, and agent endpoint requires a signed-in,
active account. Root-only settings and account routes return `403 forbidden` to
a normal user, and a session with `must_change_password=true` can reach only the
auth status, password-change, and logout endpoints until it changes the
password. Only `/api/v1/health`, `/health`, `/api/v1/auth/status`,
`/api/v1/auth/setup`, `/api/v1/auth/login`, `/api/v1/auth/logout`, `/api/docs`,
`/api/redoc`, `/openapi.json`, and the SPA shell are public. Tool endpoints need
the session cookie too.

Document intake (`POST /api/v1/files`) supports:

- **Images** (`jpg`, `jpeg`, `png`, `webp`) — DeepSeek vision extraction when
  configured: OCR text in the original language, GitHub-Flavored Markdown
  tables, and a complete visual description in the configured description
  language. Without a provider, a filename-derived caption is used with
  `extraction_method=filename`. Images remain normal File Library files.
- **PDF** — pypdf text first; when the text is empty, garbled, or the AI
  structured analysis says `use_vision`, render up to 10 pages with pypdfium2
  and run document-page vision: OCR, tables, and a brief layout note.
- **DOCX** — python-docx paragraphs and tables; embedded images can provide a
  vision fallback with full image-mode descriptions and tables.
- **PPTX** — python-pptx slide text frames, tables, grouped shapes, and speaker
  notes; embedded `ppt/media` images can provide a vision fallback with full
  image-mode descriptions and tables. Legacy binary `.ppt` is not supported.
- **XLSX / XLS / XLSM / ODS** — python-calamine reads worksheets in order,
  including hidden sheets and merged cells, and renders each sheet as a
  GitHub-Flavored Markdown table. Cached formula values are preferred; for OOXML
  workbooks, openpyxl recovers formula text when a generated file has no cached
  result. Extraction keeps at most 10,000 rows per sheet and 100 columns, with
  an explicit truncation marker; the workbook text budget is 4,000,000
  characters and is lowered automatically to keep the output below the existing
  500-chunk-per-file ceiling. Raw values are indexed; cell display formats such
  as currency symbols, percent signs, and leading zeros are not reproduced.
  Spreadsheet extraction is text-only and never uses vision.
- **TXT / MD / CSV / JSON / LOG** — direct text plus AI structured metadata
  (title, summary, tags, document_type).

Every vision-extracted file records `vision_prompt_sha256`,
`vision_prompt_mode` (`image` or `document`), and
`vision_description_language`; legacy rows keep `null`, meaning the prompt was
not recorded. A custom prompt applies only to future ingests. Use the re-ingest
route above to create a new version from the stored original; text files are not
eligible, and a DOCX or PPTX with no embedded images keeps a text-only result
without a prompt fingerprint.

The same intake is available asynchronously through
`POST /api/v1/files/async` and `POST /api/v1/files/text/async`; poll
`GET /api/v1/files/ingest-jobs/{id}` for stage and chunk progress. See
**Ingestion runtime** above.

Interactive docs: <http://127.0.0.1:8000/api/docs>. The OpenAPI schema is the source
for the committed Orval client.
