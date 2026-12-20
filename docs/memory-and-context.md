# Memories and Conversation Context

This page explains two related things: how Apsor Archive remembers (the person's
memories, the agent's own memories, and the librarians' shared story) and how a
long conversation with the agent stays within what the AI model can read at one
time. Both are visible to the account owner and nothing here is secret.

Related reading: [architecture](./architecture.md), [features](./features.md),
[security](./security.md).

## 1. In plain words

**Three kinds of memory.** Think of three notebooks.

- **Your notebook** holds what you want kept: "Grandma's recipe came from
  Tainan", "We moved in March 2019". You decide what goes in. The agent writes
  in it only when you explicitly ask and confirm the wording.
- **The agent's own notebook** holds what the assistant or a librarian wants to
  remember about the work: "this person prefers short answers", "the 2019 photos
  are in /Trips". The agent writes here freely, without asking. It is private to
  your account and is shared by every librarian and the plain assistant of that
  account. It is never mixed into your archive search.
- **The librarians' story** is a shared, read-only library of background lore
  for the librarian characters. Only the root account edits it, and every
  account reads the copy in its own story language (English, Traditional
  Chinese, or Simplified Chinese). Nobody else can change it.

All three live in one database table (`memory`) and are told apart by a column,
`subject`. Because they are the same kind of thing, the agent's memory works
exactly like yours: titles, replacing old notes with new ones, retiring notes
that are no longer true, and search.

**Why a conversation needs compaction.** An AI model can only read a limited
amount of text at once (its "context window"). A long chat, with tool results
and documents the agent has read, eventually would not fit. Rather than
silently cutting off the oldest part, Apsor Archive asks the agent to write
itself a short handoff note, like a shift-change note, and then continues from
that note. The full conversation is never deleted: the earlier messages stay
stored and searchable, and the agent can reopen any of them by number.

Example: after two hours of research the chat holds 60,000 "tokens" (a token is
roughly three to four English characters, or about one Chinese character).
The agent writes a note: goals, decisions, results with their sources, dead
ends, next steps. The next request sees the note, a list of your earlier
requests, and your latest request word for word, instead of the entire two
hours.

## 2. The memory table

### 2.1 Subjects

`memory.subject` is one of four values (`backend/app/module/knowledge/model/memory_model.py`).

| `subject` | Whose | `user_id` | `locale` | Written by |
|---|---|---|---|---|
| `user` | The person's archive | the owner | `NULL` | The person (Memory page), or the agent on explicit request with approval |
| `agent` | The account's own agent memories | the owner | `NULL` | The agent, via `save_memory` with `subject="agent"`, no approval |
| `story` | The librarians' shared story | `NULL` (global) | `en`, `zh-TW`, or `zh-CN` | Root only, through the central story editor |
| `life_story` | A life story a librarian wrote for this account | the owner | `en`, `zh-TW`, or `zh-CN` | The life story worker; root may edit it under the companion admin scope |

Database constraints keep these rules honest: `subject_valid`, `story_global`
(a story row has no owner and every other row has one) and `story_locale` (a
story or life-story row has a locale and no other row does). A partial unique index allows one
live story memory per title and locale.

Row-level security (RLS, the database's per-row permission filter) applies as
usual. Normal rows are owner-only. Story rows are the second documented shared
read in the project: `memory_story_read` lets every signed-in account `SELECT`
only ownerless story rows, and `memory_story_root_write` lets only root write
them. An account reads the story rows of its own `app_user.story_locale`. Life
stories are owner rows; the third documented exception, **the companion admin
scope, `subject='life_story'` only, read and update, logged**, lets root read
and edit their text (`memory_life_story_admin_read`,
`memory_life_story_admin_update`), never their windows, never another subject.
See [security](./security.md) for the full account boundary.

### 2.2 Who may write what

The `save_memory` tool (`backend/app/module/agent/domain/tool_catalog.py`,
`SaveMemoryArgs` in `tool_args.py`) takes `content` (up to 8,000 characters),
`supersedes` (up to 50 ids), `reason` (up to 500 characters), `occurred_at`, and
`subject` (`"user"` by default, or `"agent"`).

- **`subject="user"`** needs the person's explicit request and confirmed
  wording. The tool requires confirmation: with `save_memory_requires_approval`
  on, the run pauses (`waiting`) and creates an `agent_approval` row; nothing is
  written until the person approves or rejects. A model-supplied
  `user_confirmed` flag never authorizes a write.
- **`subject="agent"`** needs no approval. `AgentToolRegistry.requires_confirmation`
  exempts it (`_writes_agent_memory`). The seeded Instructions tell the agent to
  save its own memories at once whenever it learns or decides something, and to
  keep them current by superseding or retiring them.
- **Story memories** are read-only for everyone except root. Any attempt by a
  user or the agent to write or retire one fails with `story_memory_read_only`
  (`StoryMemoryReadOnlyError`). Root edits them through `StoryMemoryService`.
- **Life stories** are read-only for the person and the agent: a write or a
  retirement fails with `life_story_read_only` (`LifeStoryReadOnlyError`), and
  the Memory page never lists one. The worker writes them in the owner's
  session; root edits or deletes one on the companion admin pages, and the
  worker then re-cuts its windows (a `sync` job).

### 2.3 Titles

Every memory has a title of 1 to 120 characters (`title_length`). On save, the
service asks the account's auxiliary text model for a concise title (2 to 10
words, at most 80 characters) before the single insert, so a memory is never
stored without one. If no model is configured or the call fails, a
deterministic fallback uses the first 80 characters of the content. Editing a
memory regenerates its title so it never goes stale
(`MemoryService._generate_title`, `backend/app/module/knowledge/service/memory_service.py`).

### 2.4 Replacing and retiring: the supersession chain

Memories form a linear timeline ordered by `memory_time` (when the remembered
event happened; it defaults to now). Nothing is deleted when a fact changes.

- **Supersede.** Saving a memory with `supersedes=[3, 5]` creates the new row
  with `supersedes_ids = [3, 5]`. Memories 3 and 5 become `deprecated`, get
  `superseded_by_id` pointing at the new row, and their search chunks are marked
  non-current (`is_current = false`). The text of the old rows stays readable.
- **Retire without a replacement.** Calling `save_memory` with no `content`,
  only `supersedes` (and optionally `reason`), deprecates those rows directly:
  `deprecated_at` and `deprecated_reason` are stamped, no new row is written.
  The whole batch is validated first, so one stale id leaves every row active.
- **Provenance rule.** A deprecated row must have either a successor or a
  `deprecated_at` (`deprecated_has_provenance`).
- **Reading history.** `read_memory` with `trace_history` walks the chain in
  both directions (at most 20 memories); `memory_walk` adds up to 10 neighbours
  in time on one side (negative earlier, positive newer). Each memory is read
  at most 4,000 characters at a time, the asked-for one from `offset`.
  Deprecated memories are
  never returned by ordinary search but can always be opened by id.
- **Editing in place** (the Memory page) replaces the content, marks every
  old window non-current and writes the new text's windows, in one
  transaction. A deprecated memory stays
  deprecated and out of search.
- Other `source` values record where a memory came from: `manual`, `ai`, or
  `import`.

```text
before:  memory 3 (active)      memory 5 (active)
after:   memory 3 (deprecated)  memory 5 (deprecated)   memory 9 (active)
         superseded_by_id = 9   superseded_by_id = 9    supersedes_ids = [3, 5]
```

### 2.5 How each subject is indexed and kept apart in search

Every memory is cut into the archive's 256-character windows (32 overlapping,
the same `text_windows` rule files and conversation history use) and embedded
by the same `IndexerService` used for files (only `chunk` rows are written;
there is no stored keyword index). A memory of at most 256 characters is one
window. The `chunk.source_kind` records which pool a window belongs to:

| Memory subject | `chunk.source_kind` | Chunk owner |
|---|---|---|
| `user` | `memory` | the owner |
| `agent` | `agent_memory` | the owner |
| `story` | `story_memory` | none (ownerless windows, one set per story memory) |
| `life_story` | `life_story` | the owner (published stories only) |

Other kinds that share the table are `file`, `summary` and `history`
(`backend/app/module/knowledge/model/chunk_model.py`). Separation is done in
SQL, before any limit:

- Every archive read (search, timeline, summaries, stats, related memories)
  filters `subject = 'user'` and lists only the archive source kinds, so agent
  and story memories never appear in the person's archive search.
- The agent's `scope="self"` reads go through `AgentMemoryPoolService`, which
  returns the account's `agent` rows plus the `story` rows of its story
  language. While a librarian speaks, it also includes the published life
  stories she wrote for the account (`life_story` memories, `kind="life_story"`)
  and her own past replies. It ranks them like archive search: exact dot-product top-256
  candidate windows, in-memory BM25 over those candidates, and reciprocal rank
  fusion, keeping the top `limit` windows with no similarity gate (there is no
  separate lexical SQL lane).
- A search hit, in the archive and in `scope="self"`, is one window: several
  windows of one memory may appear, each naming its memory and window number.
  The agent reads the whole memory with `read_memory`. The librarian's
  involuntary recall surfaces whole memories, each ranked by its best window.
- The embedding backfill and provider reindex treat the ownerless story chunks
  as one more "owner", processed in a root system session.

### 2.6 Summaries, the timeline, and related memories

- **Summaries** (`memory_summary`) are derived views over a run of the person's
  memories, indexed as `summary` windows like every other text (a search hit is
  one window; the agent reads the whole summary with `read_summary`). A summary is created automatically
  once enough memories are unsummarized (default threshold 10, the
  `auto_summary_threshold` setting) or on request. It records its period,
  `memory_count`, `source_memory_ids`, `themes`, and the `generator`:
  `extractive` (deterministic, evenly spaced excerpts) or an AI model, with
  extractive as the fallback. The text is capped at 4,000 characters. Only
  `subject="user"` saves trigger automatic summaries. When the agent sees a
  summary it is rendered with `view="compressed"` and a `<compressed_view>`
  element stating the coverage and how many memories it compresses; the seeded
  Instructions tell the model never to quote it as the original, and to use
  `read_memory` or `read_timeline` when exact wording matters.
- **The timeline** (`TimelineService`) merges memories, summaries and current
  file updates. A **sparse** read (the agent's `read_timeline` tool over more
  than one day, and the default API) samples up to five anchors per kind and
  reports how many items were skipped. The agent's `read_timeline` with
  `day_range=1` reads the day complete instead, 60 events per page. A **complete** read (`complete=true`, used by the human Timeline
  page) returns the whole window with no sampling.
- **Related memories** (`RelatedMemoryService`) suggest memories related to a
  memory or file by reusing what ingestion already stored: vector similarity
  against the stored embedding (the "similar" lane: the top 40 of the 256
  vector candidates, with no similarity filter) and BM25 computed in memory
  over 256 vector memory candidates using the source's 12 most frequent terms
  (the "keyword" lane), fused with reciprocal rank fusion, plus a bonus when both appear in a
  summary. No AI provider is called and no embedding quota is spent. The
  source and its supersession chain are excluded.

## 3. The agent transcript

### 3.1 Tables

A conversation is stored, not held in memory (`backend/app/module/agent/model/agent_model.py`).

- `agent_conversation` is one chat for one account.
- `agent_entry` is the **immutable, append-only entry log**. Each row has a
  `kind` (`pi.system`, `pi.user`, `pi.assistant`, `pi.tool-result`,
  `pi.page-context`, `pi.compaction`, `pi.compaction-request`,
  `pi.full-summary`, `pi.reset`, `ui.notice`), a `model` payload that is exactly
  what the provider is sent, and a `data` payload for the interface and
  telemetry that is never sent to the provider. Entries are never updated or
  deleted; a correction is a new boundary entry or a changed `head_entry_id`.
  One transaction reserves one `agent_commit_seq` for all entries written
  together.
- `agent_run` is the operational state of one turn (`running`, `waiting`,
  `completed`, `failed`, `cancelled`). Only one `running` or `waiting` run may
  exist per conversation, and request ids make retries idempotent. A run never
  holds a database session open for its whole life.

### 3.2 The frozen system entry

When a conversation is created it receives exactly one `pi.system` entry
(`backend/app/module/agent/domain/system_entry_domain.py`, `build_system_data`).
It freezes, in order:

1. The ordered rows of `system_prompt_section` (seeded as Identity,
   Instructions, Examples and Context protocol; the owner may edit, reorder or
   delete them). From `archive-agent-v36` the seeded Instructions start by
   telling the agent to search its tools (`search_tools` inside `run_code`)
   for every new task, and each context marker is explained once.
2. The explanation of the per-request `<agent_status>` block, rendered from
   code so it always matches what the program sends.
3. An optional **user profile** section built from the account's display name
   and its `user_profile_card` cards (title and content pairs).
4. For a librarian conversation, the **companion persona** as the last section
   (the persona, then the rules that outrank it).
5. The tool snapshot and the `prompt_version` and `tools_version` strings.

**Why it is frozen.** The model provider caches the beginning of every request
(the KV cache, the stored attention state of text it has already processed).
If the beginning of a request is byte-identical to the previous one, the
provider can skip reprocessing it, which is faster and cheaper. Editing a
prompt section therefore affects only new conversations; an existing one keeps
the exact text it started with.

### 3.3 The append-only context rule

The context sent to the model must only ever grow at the end.

- Earlier context is **never re-rendered**. Text that is rendered at write time
  (tool results, `<current_time>`, `<page_context>`, the companion hand-off) is
  stored in the entry and may differ only for new entries.
- New guidance is **appended**. When a librarian is switched, or the seeded
  guidance version is newer than the conversation's, a one-time
  `companion_handoff` block is appended to the next user message instead of
  editing the frozen system entry.
- A trailing `<agent_status>` system message carries changing numbers (context
  used, remaining, tokens until auto-compaction). It is added last and never
  enters the cache prefix.
- The tool definitions are always the current ones (`TOOLS_VERSION`
  `archive-tools-v38`), reached through tool search: the request carries only
  `run_code`, whose programs call `search_tools`, `get_tools`, and
  `call_tool`, so the cached prefix does not grow with the catalog. A
  program's own tool calls are stored as nested steps the provider never
  receives. The stored snapshot and every stored tool call replay
  verbatim; the prefix changes once for an old conversation and then stays
  stable.

The trade-off, accepted deliberately, is some repeated text such as persona
wording that appears again in appended blocks.

## 4. Compaction

### 4.1 Limits

There is **one** context limit, the **compaction threshold**
(`agent_config.compaction_threshold_tokens`, default 75,000 tokens,
range 1,000 to 1,000,000). An account can override it with
`app_user.chat_compaction_threshold_tokens`. Root can also edit the
**trigger percent** (`compaction_trigger_percent`, 50 to 95, default 80): the
agent is asked to write its handoff note when the measured context passes that
share of the threshold (60,000 tokens by default), so the note has room to be
written. The model's own window comes from the model catalog and is only
reported in the status block; the threshold is never silently lowered.

The context is measured from what the provider itself reports
(`backend/app/module/agent/service/context_token_meter.py`):

- **Baseline.** The input tokens the provider reported for the newest
  completed model call in the current context segment: `prompt_tokens` in that
  reply's `data.usage`, which for Anthropic already adds the cache-read and
  cache-creation tokens to the uncached input. It is used only when the same
  endpoint and the same model will answer next: each reply records which
  endpoint and model served it, so after a switch to the backup endpoint, a
  model escalation, or a reassignment the whole request is counted instead.
- **Delta.** Only what was appended since that call (its own reply, tool
  results, new messages) is counted on top, with the provider's official
  counter. An Anthropic endpoint uses the Messages API's token counting
  endpoint through the official SDK (`messages.count_tokens`, a free call with
  a 5-second limit, sent with the same key, no redirects, and no SDK telemetry
  headers). A `deepseek` endpoint serving a `deepseek-*` model uses the
  `tokenizer.json` DeepSeek publishes with its open weights, read by Hugging
  Face's official `tokenizers` library off the event loop (about 0.5 ms per
  1,000 characters). The image build downloads that file from a pinned
  revision and checks its SHA-256; it is never committed and never fetched at
  runtime. Every image added since that call (an image sent with a message or
  an image the agent opened) is charged by its pixel size.
- **No official counter.** An OpenAI-compatible gateway or an unknown model
  keeps the deterministic offline estimate for the delta only: non-CJK text
  uses the model's characters-per-token ratio, CJK text is charged at 1.6
  characters per token, and an image is charged by its pixel size, never its
  base64 length. Such a gateway may report only its uncached input, so this
  total is never below the estimate of the whole request. The official
  providers' reported counts are trusted as they are.
- **No baseline yet** (the first call, the first call after a compaction
  rewrote the context, or another endpoint or model answered last): the whole
  request is counted with the official counter, or estimated without one.

If a counter fails (network, timeout, a primary endpoint that is down, or a
tokenizer file missing outside the image), the estimate is used for the rest
of that run, one warning names only the error type, and the turn continues. Counting never changes what is sent, so
the append-only context and its cache are untouched. The growth required
before another compaction (see 4.5) is counted the same way, as one slice of
what joined after the boundary. A single tool result is capped at a quarter of
the threshold (at least 4,000 characters).

### 4.2 The agent writes its own handoff note (self-compaction)

Compaction is performed by the main agent itself on its own model, never by a
separate summarizing model (`backend/app/module/agent/domain/self_compaction_domain.py`,
`AgentService._self_compaction`). Before a provider step, when the measured context
passes the trigger, the run:

1. Appends a `pi.compaction-request` entry, a system-authored message in the
   user role that reads as one ordinary turn of the conversation. It has the
   same shape as the other system-authored messages the agent sees (one
   `<compaction_request>` element around a plain, second-person body) and
   opens with why the note is asked for now: "Before we go on: this
   conversation has nearly filled your context, so please pause here and
   write yourself a handoff note." A manual compaction says the person asked
   for it, and a recovery says the last step did not fit. It states that it
   comes from the system, not from the person, and if the person's message is
   waiting, it asks the agent not to answer it yet.
2. Lets the agent use its tools for at most four steps (`SELF_COMPACTION_MAX_TOOL_STEPS`),
   for example `save_memory` with `subject="agent"` to keep a durable fact,
   `history_message` to find exact entry numbers, or `text_edit` for work that
   already lives in the person's files. After the limit no tools are offered.
3. Takes the agent's final plain-text reply, an ordinary assistant reply, as
   the note.

The wording is a request revision (`self-compaction-v2`, recorded in the
request's `data.prompt_version` and the boundary's `data.summary_prompt_version`).
It changes only the phrasing, never the instructions, and only requests written
after it use it: under the append-only rule a stored request replays exactly as
it was stored.

The note has six fixed English headings: Goal and completion criteria,
Decisions and constraints, Progress and results (each result ends with its
exact citation labels such as `[file:12#3]`, `[memory:7]`, `[history:88]`),
Dead ends, Open questions, and Next steps. The agent aims for a display size
(15,000 characters by default, at most a quarter of the trigger); a longer note
is kept whole in linked `pi.full-summary` parts while the display version keeps
the four protected sections and the first results that fit.

If the first attempt gives no usable note, the request is repeated once. If it
still fails, or the turn times out (300 seconds), the quota is spent, or the
provider rejects the context, a **deterministic fallback summary** is stored
without any model call: the previous summary plus the most recent turns, marked
`compaction_status = "fallback"` with a reason. Pressing stop writes no
boundary and changes nothing.

### 4.3 The `<compaction>` message

Everything after the note is assembled by code, copied from the stored
transcript:

```text
<compaction>
  <user_requests count="N">
    <request n="1" entry_id="..">first earlier request</request>
    <request n="2" entry_id="..">...</request>
  </user_requests>
  <summary>the agent's handoff note</summary>
  <last_user_input label="Latest user request (verbatim)" entry_id="..">
    the person's latest message, word for word
  </last_user_input>
</compaction>
```

A shared character budget (`compaction_budget_chars`, default 25,000, with
`compaction_last_user_percent` 40 percent reserved for the latest request) sizes
the log and the verbatim copy. A clipped request carries `truncated="true"` and
its `entry_id`, and the Instructions tell the model to open the original with
`history_message` when the meaning is unclear. The compaction starts a new
context segment; earlier rows are not rewritten.

### 4.4 Context-fit

A compaction that follows a provider rejection ("context too long") cannot be
sent on the same oversized context. `context_fit_domain.py` builds a shortened
copy of the outgoing request only: the longest texts (tool results first) are
trimmed to a common length, keeping their head and tail with a note in between,
until the request fits the budget (at most three quarters of what the provider
rejected). The stored transcript never changes. There is no trimming ladder
during normal conversation; earlier context is never clipped to make a request
fit.

### 4.5 Continuation, manual compact and clear

- **Continuation.** Compaction runs before the provider step, after the
  person's message is saved, so the same run continues on the compacted context.
  The waiting message is not folded; a copy of it follows the boundary, then the
  newest page context. Another compaction needs about a quarter of the trigger
  in new context first.
- **Recovery.** A provider context-window rejection, or an output limit with no
  answer, is recovered by the same compaction turn, then the step is retried
  once with a retry notice. Failures leave a permanent `ui.notice` record.
- **Manual compact.** `POST /api/v1/agent/conversations/{id}/compact` runs the
  same turn (streamed, or returned within 80 seconds as JSON).
- **Clear.** `.../clear` appends a `pi.reset` boundary. Both boundaries keep the
  full transcript.
- **Fork** copies entries up to a chosen point into a new conversation.

### 4.6 Watching a compaction happen

A compaction can take a while: the model reads a nearly full context, may
think, may use its tools, and then writes a note of up to 15,000 characters.
The chat shows the whole turn live over the same stream as the person's
message, so it never looks frozen.

The stream carries the turn between `compaction_start` and `compaction_end`.
Inside it, each step streams like any reply (`message_start`,
`reasoning_delta`, `message_delta`, `tool_start`, `tool_end`, `message_end`),
and one more transport-only event says where the turn stands. Nothing of it
is stored.

| Event | Fields |
| --- | --- |
| `compaction_start` | `compaction_run_id`, `reason`, `auto`, and the turn's limits: `max_attempts` (2), `max_tool_steps` (4), `timeout_s` (300), `estimated_tokens`, `trigger_tokens` |
| `compaction_progress` | `compaction_run_id`, `phase`, `attempt`, `max_attempts`, `step` (1-based within the attempt, `null` while saving), `max_tool_steps`, `tools_offered`, `remaining_s`, `retry_reason` (why the previous attempt was unusable, on the first step of a second attempt), `fallback`, `fallback_reason` |
| `compaction_end` | `compaction_run_id`, `entry_id`, `status` (`agent_summary`, `fallback`, `stopped`, or `ended`), `fallback_reason` |

`compaction_progress` is sent before each step's `message_start` and once
more before the boundary is written. Its `phase` is `working` (a step that may
still use tools, or write the note at once), `writing_note` (a step offered no
tools that must write the note), or `saving` (the boundary is being written:
the note, or the code-built fallback when `fallback` is true). A code-only
boundary (no model usable, or nothing new) sends only `compaction_start` and
`compaction_end`, with a null run id. Older clients ignore the event.

In the chat the turn is one card in the reply, in the same quiet boundary
style as a stored compaction:

- **While it runs** the card is open. Its header reads "Summarizing the
  conversation…" with the small pulse, and a status line says what the agent
  is doing (reading the conversation, thinking, saving a memory, looking back
  through the conversation, writing the handoff note, saving it), the step
  against the budget ("Step 2 of 4") while tools are offered, the try ("Try 2
  of 2") when the note is asked for again, how many characters of the note are
  written, and the elapsed time. Below it are the steps in the usual tool step
  cards, the current thinking in the usual thinking panel, and the note itself
  as it streams, in a scroll box that follows its end with the live caret
  unless the reader scrolls up in it.
- **When it is done** the card closes into the ordinary compaction card ("Summarized the
  conversation", with the steps and how long it took), and the reply
  continues below it. A reader who opened or closed the card keeps that
  choice, also after the stream ends and the stored card takes over.
- **A fallback** says "Couldn't summarize the conversation" with the
  "Fell back" badge, that the previous summary and the recent turns are kept,
  and why (for example "Because it ran out of time"). **Stop** says "Stopped
  summarizing" and that nothing changed. A turn that ended before its boundary
  says so the same way.

The pulse and the caret stop moving when the reader asks for reduced motion;
the note box jumps to its end instead of scrolling smoothly.

## 5. History and retrieval of earlier context

A boundary hides earlier entries from the active context, so Apsor Archive makes
them searchable again.

- **The indexer** (`backend/app/module/agent/service/history_indexer.py`) runs in
  the worker. Every 30 seconds it takes a batch of up to 100 new entries,
  discovers owners with a privileged session that returns ids only, then reads
  each owner's entries in that owner's context.
- It writes **256-character windows** (32 characters of overlap, stride 224)
  of raw text into `chunk` with `source_kind = 'history'`, through the same
  `IndexerService`. The id is the immutable `agent_entry` id; the XML envelope is
  added only at retrieval, never stored.
- It indexes user and assistant text and the `<summary>` of model-written
  compactions. It never indexes tool results, page context, system prompts, the
  bytes of files sent with a message, the copied request log, or fallback summaries. A soft-deleted
  conversation's windows are marked non-current.
- **Search.** `search_knowledge` returns up to 16 history windows (vector recall
  of the shared candidate pool, 256 by default, in-memory BM25, reciprocal rank fusion, with no similarity gate), each as `<history_message id="...">`;
  an explicit `result_number` caps them like every other kind.
- **Reads.** The read-only `history_message` tool opens one entry in full (with
  a few neighbours), or finds literal text across entries with `grep`. A
  `[history:id]` citation can be opened in the interface.

So the active context is small, but nothing is lost: the note points to
entries by number and the agent can read the original message or any part of a
long earlier summary.

## 6. The optional librarian diary

The seeded Instructions include one optional line (added by migration `e7c2a9d4f1b6`; `PROMPT_VERSION` was not bumped, so librarian conversations get no extra guidance refresh):
the agent may keep a diary in its own notes folder (`diary/YYYY-MM-DD.md`),
written the same day, raw and unresolved, and read the latest entry to pick up
a thread. It is an ordinary text file written with `text_edit`, so it follows
the normal file rules and the librarian-access switches.

How it relates to memories: **memories hold conclusions; the diary holds what
was not known yet.** A memory is a settled statement that can be superseded or
retired. A diary entry is a working note, such as an open question or a
half-formed idea. A migration adds the line only to a seeded Instructions row
that was not edited by root; edited rows are untouched. New conversations freeze
the new text, and existing ones keep theirs.

## Glossary

- **Token**: the unit a model reads, roughly three to four English characters or
  about one Chinese character.
- **Context window**: how many tokens the model can read in one request.
- **KV cache**: the provider's cache of already-processed text at the start of
  a request, reused only when that start is byte-identical.
- **RLS (row-level security)**: PostgreSQL filtering that decides which rows a
  database role may see.
- **BM25**: a keyword-ranking formula that scores how well a text matches search
  terms; here it is computed in memory over the vector candidates of one search.
- **RRF (reciprocal rank fusion)**: a way of merging several ranked lists.
- **Supersede**: replace a memory with a newer one while keeping the old one
  readable.
- **Handoff note**: the summary the agent writes for itself at compaction.
