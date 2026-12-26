# The archive agent

The agent is the part of Apsor Archive you talk to. You type a question or a request; a language model reads it, looks things up in your archive (and, if you allow it, on the web), and writes an answer. It can also make changes, such as editing a text file or moving a folder, but only through a small set of named tools, and risky changes can wait for your approval.

This page explains how a conversation turn runs, what the agent can do, how it names files, how approvals work, and how tool and prompt versions are handled. Memory and context compaction are covered in [memory-and-context.md](./memory-and-context.md). The exact parameters of every tool are in [agent-tools.md](./agent-tools.md); the product-level feature list is in [features.md](./features.md).

## What happens when you send a message

1. Your message is stored as a new entry in an append-only conversation transcript (nothing is ever edited or deleted in it).
2. The backend builds the model's context: the frozen system prompt, the one tool `run_code`, whose short Python program reaches every other tool through `search_tools`, `get_tools`, and `call_tool`, the earlier entries, and your new message with the current time attached.
3. The model replies either with an answer or with one or more **tool calls** (for example "search the archive for 'passport'").
4. The backend validates each call, runs it as you (inside your account's database context, so it can only see your own archive), and appends the **tool result**.
5. The model reads the results and either calls more tools or writes the final answer, which streams to your browser.

The central safety idea: **the model never touches your data directly.** It only sees tool calls and tool results, and every call goes through the backend, which validates it, applies your account's rules, and for risky changes waits for a person to approve. The model cannot approve its own change: a model-supplied "user_confirmed" flag is ignored.

### Plain assistant and librarians

The **plain assistant** is the default persona: precise and quiet. A **librarian** is a companion persona (see [features.md](./features.md)): the same agent, the same tools and the same archive, but with a persona section added to the system prompt, a relationship status line, and her own lore and memories. A conversation is frozen with whichever persona was active when it started; switching speaker later is recorded with the next message. Librarians do not get extra powers over your files: what a librarian may do is governed by the same account switches described under [Approvals and librarian access](#approvals-and-librarian-access).

```text
 you ──message──▶ backend ──context──▶ model
                    ▲                    │ tool calls
                    │                    ▼
              tool results ◀── validate / authorise / run as you
                    │                    │ risky? ──▶ wait for your approval
                    ▼
                 answer (SSE stream)
```

## The run loop

### Records

| Table | Role |
|---|---|
| `agent_conversation` | One chat: title, archive state, the frozen persona reference. |
| `agent_entry` | Immutable transcript rows. `model` is exactly what the provider sees; `data` is UI and telemetry that is never sent to the provider. Kinds: `pi.system`, `pi.user`, `pi.assistant`, `pi.tool-result`, `pi.page-context`, `pi.compaction`, `pi.full-summary`, `pi.reset`, `ui.notice`. |
| `agent_run` | One execution of a turn. |
| `agent_approval` | A pending human decision (see below). |
| `chat_upload_backfill` | Ledger of the one-time move of retired chat images into the archive. |
| `agent_config` | The singleton row of root-editable runtime limits. |

Corrections are always new rows (a boundary entry, an `edits` list, or a new `head_entry_id`); one transaction reserves one `agent_commit_seq` shared by everything written together. Details: `backend/app/module/agent/AGENTS.md`.

### Run states

An `agent_run` is `running`, `waiting`, `completed`, `failed`, or `cancelled`. Only one run per conversation may be `running` or `waiting`. Request ids are idempotent, so a retried POST does not create a second turn.

```mermaid
stateDiagram-v2
    [*] --> running: begin_message
    running --> waiting: tool needs approval
    waiting --> running: approve or reject
    running --> completed: final answer
    running --> failed: provider or tool failure
    running --> cancelled: user stops
    failed --> running: retry (new run)
    cancelled --> running: retry (new run)
```

A retry creates a new run for the latest failed or cancelled user entry; it does not duplicate your message, and a completed run is not retryable.

### The model and tool loop

`AgentService._run_loop` (`backend/app/module/agent/service/agent_service.py`) repeats: call the model, persist its reply, run its tool calls, append results, until the model answers without tool calls. There is **no step cap, no tool-call cap, and no cumulative per-turn token ceiling**. A turn ends on a final answer, a user cancellation, or a provider failure that recovery could not fix.

- **`run_code`.** The model's one tool runs a Python program in a Monty sandbox (a fresh worker subprocess per run, no file system, network, or environment). Each tool call the program makes runs on the path of a direct call and is stored as a nested step the model never receives; the model sees only the `run_code` call and its one result. Limits and errors are in [agent-tools.md](./agent-tools.md#run_code-and-tool-search).
- **Parallel tools.** Independent calls in one reply run together (`asyncio.gather` with a semaphore). The runtime default is 6 at a time (`max_parallel_tools`, 1 to 24, `agent_config`), and parallel mode can be switched off. Results are persisted and `tool_end` events emitted in the order the model called them, whatever order they finished.
- **The one context limit.** The compaction threshold (the account's value, else the `agent_config` default of 75,000 tokens) is the only context limit. The agent is asked to write its own handoff note when the transcript passes a trigger percentage of it; see [memory-and-context.md](./memory-and-context.md).
- **Tool result limits.** One tool result may put at most a quarter of the threshold into the context, never less than 4,000 characters; the calls of one parallel batch split that share evenly (each keeping at least 4,000). A longer result is clipped with a visible `<truncated>` marker. The model is told these limits through a trailing `<agent_status>` block on every call (limits, withheld tools, and context-budget numbers), which never enters the cached prefix.
- **Withheld tools.** A tool that cannot work this run (no web provider, web switched off or allowance used up, no MCP server) is not offered, and the status block says why, so the model does not pretend to have used it.
- **Retries and recovery.** Transient provider errors (rate limit, overload, 5xx, timeout, network) are retried up to 3 times, one second apart, honouring a `Retry-After` of up to 5 seconds. A context-length rejection, or an output limit with no answer, triggers one compaction recovery for that step. A cut-off tool call is retried once; a cut-off answer is continued once and marked `continued`. Balance, auth, permission, model-not-found, and invalid-request errors are not retried. Every provider string is redacted before it is stored or sent to the browser.
- **Escalation.** With `model_escalation_enabled` (default on), a run may move **once** to the next catalog tier of the same model family on the same endpoint, but only when the loop is stuck: three invalid-argument tool calls in a row, an unusable completion, or a refusal. A context-window rejection, output limit, 5xx, timeout, auth, or balance failure never escalates. A model unknown to the catalog is never escalated.

### Opening a conversation

The chat page opens a conversation with one request, `GET /api/v1/agent/conversations/{id}/view` (`getAgentConversationView`, optional `limit` for the entry page, default 50). Its fields are exactly what the single-resource endpoints return: `conversation` (`GET /conversations/{id}`, the detail with the newest entry page), `active_run` (`GET .../active-run`), `pending_approvals` and `expired_approvals` (`GET .../approvals?status=pending` and `?status=expired`, the latter for approvals a schedule's newer run expired), and `web_sources` (`GET .../web-sources`). The service composes the same reads those endpoints use, inside one owner-scoped read transaction; another account's conversation answers `404 agent_conversation_not_found`. The page seeds each per-resource cache from the response, and the single-resource endpoints stay for targeted refreshes: after a turn, after an approval, and the idle active-run poll. A conversation the browser has just created is known to be empty, so its page reads nothing before sending the first message: the message request leaves as soon as the conversation exists, and the person's message is shown while the conversation is being created.

### Streaming (SSE) or JSON

The `messages` and `retry` endpoints return `text/event-stream` unless the request sends `Accept: application/json`, in which case the client gets the finished result. Events: `run_start`, `message_start`, `message_delta`, `reasoning_delta`, `tool_call_delta`, `message_end`, `tool_start`, `tool_end`, `approval_required`, `step_retry`, `run_end`, `error` (compaction turns add `compaction_start`, `compaction_progress`, and `compaction_end`; see [Memories and Conversation Context](memory-and-context.md#46-watching-a-compaction-happen)). Assistant deltas are transport-only: the assistant entry is stored at `message_end`. `reasoning_delta` carries the provider's thinking text when it returns any; it is display-only, stored bounded in `data`, and never sent back to the provider. `tool_call_delta` (`call_index`, `name`, `arguments_delta`) streams a raw JSON fragment of a tool call's arguments while the model writes it, from every provider (OpenAI-format `tool_calls` deltas, Anthropic `input_json_delta`, Gemini Interactions `arguments_delta`); the chat uses it to show a `run_code` program as it is written. `call_index` matches the call's later `parallel_index`, `name` arrives on a call's first fragment, and the fragments of one index concatenate to the arguments. It is display only and never stored; the call runs only from the complete, validated arguments, and a `step_retry` with `discarded: true` drops it. Each provider client reports text, reasoning, and argument fragments to one stream listener (the Observer pattern); a fragment counts as streamed output, so after one the slot's backup endpoint no longer takes over. The response disables proxy buffering.

### Recovery of interrupted runs

The loop never holds a request database session; it opens short sessions for each append and each tool call, so a run is a durable record, not an in-memory chat. At startup, stale `running` runs are failed as `interrupted`. A `waiting` run survives a restart only while a valid pending approval exists; otherwise it is failed as `approval_orphaned`, and pending approvals on finished runs or deleted conversations are expired.

### Model endpoints per account

An account names AI **endpoints**, not models. `app_user` stores six slots: primary, auxiliary, schedule, and a backup for each, each a `chat_provider_config` row id. The endpoint row owns the model, the reasoning effort and the (encrypted) key; editing an endpoint changes every account assigned to it. Resolution is by exact row id, with no hidden global fallback. The only fallback is the slot's explicit backup, which `FallbackTextGenerator` switches to immediately on a timeout, transport error, non-2xx status or malformed response before any streamed output (never on context-window or output-limit errors). An empty auxiliary or schedule slot inherits the primary endpoint (and, while it inherits, an empty backup inherits the primary backup). A conversation may also choose one **selectable** endpoint (one a slot already names, or one root listed in `account_chat_endpoint_grant`) with `chat_endpoint_id` on create or PATCH, or on a schedule for its conversation; an endpoint that is not selectable is `422 endpoint_not_selectable`. Resolution per conversation: the chosen endpoint if selectable and usable, else the schedule slot when a schedule owns the conversation, else the primary. The choice replaces only the endpoint, the slot's backup stays, a fork keeps the choice, and a revoked or unusable choice silently falls back. The lookup is keyed on the conversation, so an approval resume or a retry uses the endpoint the worker used. A step's label names the provider of the endpoint that answered. Assignment and endpoint administration are documented in [features.md](./features.md) and `backend/README.md`.

## Wake-ups and headless runs

A normal run lives inside the browser's request: the answer streams over one SSE connection. Some work finishes long after that, such as a `download_url` download. A **wake-up** lets the agent continue the conversation on its own when that work ends, in a **headless run** that the worker executes with no browser attached.

### How a wake-up happens

1. `download_url` queues a download and returns at once; the download remembers which run asked for it (`origin_run_id`). The tool result tells the model that it will be woken when the download finishes, so it should not poll.
2. When the download reaches a terminal state (`ready` only after its ingestion job has finished, so the file is searchable; or `failed`; or `canceled`), a database trigger records one `agent_wakeup` row in the same transaction. A repeated transition inserts nothing (`UNIQUE (user_id, wakeup_key)`).
3. The worker's **dispatcher** ([background work](./background-work.md#413-agent-wake-ups-and-headless-runs)) picks the row up and delivers it. It first **waits at a barrier** until every download the same run started is done, so one run's downloads are delivered together, once. A TTL (the download's total timeout plus `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS`) ends the wait: what finished is delivered and the rest is reported as `timed_out`.
4. It then **waits while the conversation has an active run** of any kind (retrying every `APSOR_AGENT_WAKEUP_RETRY_SECONDS`, never a busy loop). If you wrote a message after the work started, the delivery is marked `merged` and tells the agent that you have written since.
5. It checks the account's chat allowance (below). Otherwise it appends one notification entry and starts a headless run with `origin = wakeup`.

The notification is a new `pi.user` entry, appended like every other entry; earlier context is never rewritten. Its `model` is a provider-facing `<background_work_finished>` block holding one `<background_task_result>` per download (status, file `ref`, path, size, or the error) and one trusted instruction line: continue the original request if anything is left, or stop. Its `data.wakeup` marks it as a notification rather than something you wrote, so the chat shows a divider ("Background work finished — continuing") instead of a message bubble, and the "last real user message" rules ignore it.

### The headless run

A headless run is an ordinary `agent_run` with `headless = true`. The worker's executor claims it once, builds the account's agent outside any HTTP request, and drives the same loop as a browser turn: the same tools, approvals, usage quotas, MCP, compaction and append-only transcript. The agent stops the usual way, by replying without tool calls; it can also start new background work, which wakes it again.

- **Attach.** While the run is going, the chat page attaches to it with `GET /api/v1/agent/conversations/{id}/runs/{run_id}/events` (SSE). The first frame is a `snapshot` (the run, the entries it has appended so far, its pending approvals); then come the live events, with the same names as a message turn, `: keepalive` comments every 15 seconds, and a final `run_end`. The executor publishes the events to a Valkey channel per run on a best-effort basis; a reconnect gets a fresh snapshot. If the live channel is unavailable the stream says `live_unavailable` and the page falls back to polling the entries and `GET /api/v1/agent/conversations/{id}/active-run`. A conversation's detail also carries its `active_run`.
- **Stop.** The normal stop button calls `POST /api/v1/agent/conversations/{id}/runs/{run_id}/cancel`. It sets `abort_requested`; the executor checks it about once a second and settles the run as `cancelled`. Cancelling a `waiting` run is immediate and expires its approvals. Cancelling a finished run changes nothing.
- **Unread.** A conversation gains `background_activity_at` when a headless run settles or a wake-up notice is appended, and `seen_at` when you open it (`POST /api/v1/agent/conversations/{id}/seen`). `unread` is true while the activity is newer than the last time you saw it, and the conversation list shows a marker.

### Limits on automatic continuation

There is no cap on how many times the agent is woken: it keeps searching and downloading until its goal is reached. What bounds it is the account's chat quota, the Stop button on a background run, and the download size and timeout limits.

An account that is out of its chat allowance gets a `ui.notice` with the reason `wakeup_failed` (`usage_limit_exceeded`) and the wake-up becomes `failed`; no run starts.

### Approvals and worker loss

- **Approval.** A headless run that needs an approval pauses exactly as a browser run does: it becomes `waiting`, the attach stream ends with `run_end` `waiting`, and the approval card appears in the chat. The existing approve and reject endpoints resume it as an ordinary request-bound run (`headless` becomes `false`, `origin` stays `wakeup`) streamed over that request, so nothing about approvals is special for wake-ups.
- **Worker loss.** The executor renews a lease (`APSOR_AGENT_HEADLESS_LEASE_SECONDS`) every few seconds, fenced by an attempt token. If the worker dies, the lease runs out and the run is failed as `interrupted`, the same rule as for any interrupted run. A headless run is never re-run, because a step may have half happened. The wake-up itself is already `delivered` by then; send a message or use retry to continue.
- **Switching it off.** With `APSOR_AGENT_WAKEUP_ENABLED=false` `download_url` records no interest, no wake-up rows are written, and no dispatcher runs; the tool result no longer promises a wake-up.

## Daily schedules

A **schedule** is a standing instruction the agent carries out on its own at set times, such as "summarise new mail every weekday at 08:00". Schedules live on the **Schedules** page (`/api/v1/agent/schedules`); each account keeps at most 50. An instruction may be as long as root's `schedule_instruction_max_chars` agent setting (default 10,000, at most 100,000; [configuration](./configuration.md#agent-schedules)); lowering it never touches an existing schedule, which keeps firing whole. A schedule fires the agent with its full toolset through the same wake-up path: one notification entry and one headless run.

### When a schedule fires

Recurrence presets only, never cron syntax: `daily` (a time), `weekdays` (Monday to Friday, a time), `weekly` (one or more days and a time), `interval` (every N minutes, at least 5 and at most 1,440, counted from when the schedule was created or its timing was last changed), and `once` (a single run at a local date and time). A one-time schedule can be saved switched on only while its date and time are still ahead; after its run it switches itself off and stays on the page with its conversation and history, and choosing a later date switches it on again. Each schedule stores an IANA `time_zone`, and its times are wall-clock times in that zone: a time a daylight-saving change skips moves forward by the gap (02:30 on a spring-forward night fires at 03:30), and a time the change repeats fires once.

- **Exactly once.** The worker's schedule dispatcher claims a due schedule with `FOR UPDATE SKIP LOCKED` and a fenced lease, and appends the notification, creates the run, and advances `next_run_at` in one transaction.
- **Missed firings coalesce.** If the worker was down, the schedule fires once for all the occurrences it missed (`merged_count`), and `next_run_at` jumps to the next occurrence after now.
- **One conversation per schedule.** The first firing creates a conversation titled with the schedule's name; every firing appends to it, and renaming the schedule renames it. If you delete the conversation, the next firing starts a new one. Deleting the schedule keeps the conversation.
- **A run still going.** While the conversation's run is `running`, the firing waits (`APSOR_AGENT_SCHEDULE_RETRY_SECONDS` at a time) and then fires once; the timetable does not move. A run `waiting` for an approval is settled as `cancelled` and its approvals expire with the reason `newer_run`: the new firing wins.
- **Run now** fires the schedule once as soon as the worker sees it, even while it is paused, and never moves the next regular run.
- **Unread.** Every firing marks the conversation unread, even when the agent finds nothing new; there is no silent mode.
- **Chat allowance.** An account out of chat allowance gets a visible `ui.notice` (reason `schedule_failed`, `usage_limit_exceeded`) and no run. A disabled account's schedules do not fire; deleting the account deletes them.
- The agent manages schedules too, from any conversation, with `manage_schedule` ([below](#the-agent-manages-schedules)).

The notification is a new `pi.user` entry, appended like every other entry. Its `model` is one strict `<scheduled_task name=... scheduled_for=... time_zone=...>` block holding the instruction (escaped), plus one trusted instruction line: do the task now and reply with the result even if nothing changed. Its time context uses the schedule's time zone. Its `data.schedule` (`schedule_id`, `name`, `scheduled_for`, `time_zone`, `manual`, `merged_count`, `expired_run_id`, `expired_approval_ids`) marks it as not written by you, so the chat shows a divider instead of a message bubble and every "last real user message" rule ignores it, like `data.wakeup`.

### Approvals in scheduled runs

By default every approval rule applies unchanged: a scheduled run that needs a decision waits with its card. Per-action opt-ins per schedule change that: **`auto_approve`**, a list naming each of the five Google actions that normally ask (`gmail_send`, `gmail_trash`, `calendar_create_event`, `calendar_update_event`, `calendar_delete_event`), empty by default. In runs that schedule started (`origin = schedule`, its `schedule_id`) and in runs you start by typing in the conversation that schedule owns (owner decision 2026-12-26), an action the list names runs without a card; every other one still asks. The Schedules page sets them with one checkbox per action under the risk warning; the agent can only ask for them ([below](#the-agent-manages-schedules)). The backend decides from the run row and the schedule row, never from a model argument; wake-ups and every other conversation still ask, and so does a run whose schedule was deleted (a deleted schedule grants nothing). Each such call's stored result carries `auto_approved: "schedule"` so the transcript shows it ran without asking. Other approvals (library changes, `save_memory`, MCP) are unaffected.

Deleting a schedule expires the pending approvals of its waiting run with the reason `schedule_deleted`. An expired approval carries `expired_reason` (`newer_run` or `schedule_deleted`) so its card can say why.

### The agent manages schedules

The `manage_schedule` tool ([reference](./agent-tools.md#manage_schedule)) lists, reads, creates, changes, pauses, resumes, and deletes the account's schedules by id, through the same `AgentScheduleService` and schemas as `/api/v1/agent/schedules`, so presets, time zone, limits, and the 50-per-account cap are identical. A new schedule without a `time_zone` takes the browser zone stored on the current turn's message (`data.client_timezone`), else `APSOR_TIMEZONE`. Results show each schedule's id, name, plain timetable, time zone, state, and next run in its own zone, with its `/schedules/<id>` address. Two rules hold:

- **The model never grants mail and calendar actions.** The tool has no `auto_approve` argument. `request_mail_calendar_writes: true` makes the whole create or update wait for one approval card: the schedule as it would be (an update shows each changed field as before and after) and the five actions, pre-ticked. The person unticks what they do not want and approves once; the backend applies the schedule with exactly the ticked actions, sent as `grants` in the body of `POST /api/v1/agent/approvals/{id}/approve` and accepted only for this kind of approval (`400 invalid_request` otherwise). Declining applies nothing (`schedule_request_rejected`). `request_mail_calendar_writes: false` clears every action at once, without a card.
- **A schedule's own run may only list and read.** In a run with `origin = 'schedule'`, read from the run row, `create`, `update`, and `delete` fail with `agent_schedule_run_write_error` and change nothing, so a schedule can never create or change schedules by itself.

Any other call runs at once, without a card. A chat that ran the tool refreshes the Schedules page.

## The tool catalog

The agent reaches these tools through `run_code` (`backend/app/module/agent/domain/tool_catalog.py` holds the catalog). One line each; parameters, results and error codes are in [agent-tools.md](./agent-tools.md).

**Archive reading**

- `search_knowledge` - vector-first hybrid search (meaning, re-ranked with keywords) over files, memories, summaries and past conversation windows; `scope="self"` searches the agent's own memories.
- `read_path` - lists one library folder; every entry shows its id.
- `read_file` - reads one file by `file_id`: chunk windows, `grep`, page numbers, `show_user_file` (viewer card), and `read_image` (attaches a picture; see [SVG rendering](#svg-rendering-for-read_image)).
- `read_timeline` - reads memories and file events by period.
- `read_memory` - opens one memory by number, or shows it as a card (`show_user_memory`).
- `read_summary` - opens one whole periodic summary by id (a compressed view).
- `history_message` - reads or greps earlier conversation messages.

**Writing and organising** (the three switch-governed tools are in [Approvals](#approvals-and-librarian-access))

- `save_memory` - writes a memory, or retires memories. `subject="agent"` is the agent's own memory (no approval); `subject="user"` writes the person's archive and needs approval by default.
- `text_edit` - edits or creates a plain-text file.
- `move_file_directory` - moves or renames a file or folder subtree.
- `trash` - sends a file or folder to the paper basket, lists, searches and restores. It can never delete forever or empty the basket.
- `manage_schedule` - lists, creates, changes, and deletes the person's [schedules](#the-agent-manages-schedules) by id; asking for mail and calendar permissions waits for one approval card.

**Computing and presenting**

- `calculate` - exact arithmetic (expression up to 2,000 characters).
- `render_plot` - an inline Plotly chart, bounded in points, bytes and nodes.
- `companion_action` - a visible gesture of the on-screen companion; reads and writes nothing.

**Outside the archive**

- `web_search`, `web_fetch` - public web research, if a provider is configured and the account allows it.
- `mcp` - tools on remote MCP servers the account connected.

Retired names (`present_resource`, `recall_my_memories`, `mcp_tools`, `mcp_call`, and the former provider tools `search_tools`, `get_tools`, and `call_tool`) are offered to no one, but a call of one still runs, so old history and pending approvals keep working.

## File addressing

Every tool that acts on one existing file takes its `file_id`: `read_file(file_id)`, `text_edit(file_id)`, `trash` delete (`file_id`), and `move_file_directory(from_file_id)`. Ids are numbers the model copies from listings, never guesses.

- **Listings name items by id.** `read_path`, `search_knowledge` sources, `read_file`, `read_timeline` file events, `trash` listings and move results all print `ref="file:<id> <path>"` for files and `ref="folder:<id> <path>"` for folders.
- **A path only creates.** `text_edit` takes `path` only to create a new file (empty `old_str`); missing folders are created recursively. A `path` that already holds a file is refused with that file's id (`text_edit_path_exists_error`). `trash` takes `path` only for a folder; a path that names a file is refused with its id (`trash_path_is_file_error`).
- **A stale version id is refused.** Editing a file saves a new version with a new id and keeps the old one. Using an older version's id is refused with `file_version_replaced_error`, naming the current id (`FileService.require_current_file` finds it by following `supersedes_file_id`). A file moved after its id was resolved is followed.
- **Reserved ids.** A text file the agent just wrote is indexed by a background job. That job reserves the `file.id` it will publish (`file_ingest_job.target_file_id`), so `text_edit` can return the new id at once and `read_file` can read it immediately (`indexed="false"`, chunked on the spot with the numbers indexing will store). If the job fails, that id answers `file_not_found`.
- **`text_edit` match errors locate, never write.** `old_str` must occur exactly once in the file. When it matches several times or not at all, the error gives character **offsets into the original text** with the surrounding text, plus whitespace-insensitive matches or the nearest similar windows. It never invents an `old_str` for the model. For plain-text files `read_file` returns the exact stored text (`verbatim="true"`, unescaped inside CDATA), so copied text works as `old_str`. A file may be at most `TEXT_EDIT_MAX_BYTES` bytes of UTF-8; binary files cannot be edited.

## Approvals and librarian access

### The approval flow

When a call needs a person's decision, the backend creates an `agent_approval` row (`status`: `pending`, `approved`, `rejected`, `expired`; with the validated `arguments`, a safe `preview` card, and the `resume_state` needed to continue the loop), moves the run to `waiting`, sends an `approval_required` event, and ends the stream with `run_end {status: "waiting"}`. No tool result exists yet.

- **Approve** (`POST /api/v1/agent/approvals/{id}/approve`) claims the row once, runs the call with backend authorisation, appends the real result, and resumes the loop at the next model step.
- **Reject** appends a rejection result (`memory_rejected`, `declined_by_user`, `mcp_call_rejected`, `google_action_rejected`, `schedule_request_rejected`) and resumes without changing anything; the model sees it was declined and continues.
- Approvals resolve earliest first (`409 agent_approval_out_of_order`); a repeated, expired or orphaned resolution is `409 agent_approval_not_pending`.
- **Stale approvals.** Every file-change preview carries a `fingerprint` of what the dry run saw. On approval the backend recomputes it in the same transaction before running; if the file or tree changed meanwhile, the call is refused with `approval_stale` and nothing is written.

Which calls ask:

| Call | Asks when |
|---|---|
| `save_memory` with `subject="user"` | `save_memory_requires_approval` is on (default) |
| `save_memory` with `subject="agent"` | never |
| `text_edit` | the account's `ask_before_write` is on |
| `move_file_directory` | `ask_before_move` is on, or the move changes who can see a shared file (always) |
| `trash` `delete` / `restore` | `ask_before_trash` is on (`list` and `search` never ask) |
| `mcp` call | the MCP Library does not set that tool to Allow |
| `gmail_send`, `gmail_trash`, `calendar_create_event`, `calendar_update_event`, `calendar_delete_event` | always, except in a run started by a schedule whose `auto_approve` names that action ([daily schedules](#approvals-in-scheduled-runs)) |
| `contacts_create`, `contacts_update`, `contacts_delete` | always, in every run (a schedule can never grant them) |
| `manage_schedule` | only with `request_mail_calendar_writes: true` (one card for the whole request; the person ticks the granted actions) |

**Inside `run_code`.** A program's call that needs approval pauses the whole program. Its interpreter dump is stored on the approval row (`sandbox_snapshot`, owner-only, cleared when the approval is resolved or expires), and the card shows the nested call with its usual preview. Approving runs the call and restores the program in a fresh sandbox with the result; rejecting raises `PermissionError` in the program with the usual rejection text. The program then runs on until it ends, which stores its `run_code` result, or pauses on another call, which becomes the next approval in the same place. The pause survives a restart.

Before an approval row is created for a file change, the call is dry-run (a rolled-back SAVEPOINT). A call that would fail is returned as its error and never asks you.

### Librarian access switches

Three personal switches in `librarian_access` (`GET`/`PUT /api/v1/agent/librarian-access`, owner-only): `ask_before_write`, `ask_before_move`, `ask_before_trash`. Each chooses between **ask the person** (the approval flow above) and **automatic**. The default, also when no row exists, is automatic. **The librarian can always do all three**: the tools are always offered, and the switches only decide whether you are asked first. Nothing the paper basket does is irreversible, which is why trash needs no approval unless you turn its switch on. If the switch read fails, the backend asks.

### Moves and who can see a file

A move that changes access always asks, whatever the switches say. `FileMoveService` plans the move and reports `access_gained` and `access_lost` (display names of recipients of folder shares around the source or destination). Nothing is copied: file ids, versions, chunks and file shares stay attached; a folder share's path follows through a trigger; merging away a shared folder is refused.

Move safety:

- Every refusal has a stable code and happens before any row changes (`move_root`, `move_same_path`, `move_into_itself`, `move_onto_ancestor`, `move_destination_is_file`, `move_destination_is_folder`, `move_extension_change`, `move_name_taken` with all collisions, `move_source_missing`, `move_shared_folder_merge`, `move_too_large`).
- **Per-account tree lock.** A move takes the owner's file-tree advisory lock exclusively (a PostgreSQL lock held for the transaction) before touching rows; every upload, retry and re-index holds it shared. If it cannot get it in time the result is `move_busy`.
- **Publish fence.** A move is refused (`move_busy`) while a queued or running ingestion job writes the moved file, the source subtree or the destination. Upload and text jobs record the file that was current at enqueue (`base_file_id`) and fail with `ingest_target_changed` if another file became current at the path before publish.
- An approved move re-checks its fingerprint under the tree lock, before it locks the rows its preview read.

## Tool versions and the system prompt

### Tools are always the latest

`TOOLS_VERSION` is `archive-tools-v38`. There is **no per-conversation tool gating**: every outbound request makes the whole current tool set searchable, whatever version the conversation was created at. The stored `pi.system` entry and every stored call and result replay unchanged (the context must grow append-only so the provider's prefix cache, its KV cache, stays valid; see [memory-and-context.md](./memory-and-context.md)). For an old conversation the cached prefix changes once, then stays append-only. Replay of old, now-retired calls still works.

### Prompt version and the guidance refresh

`PROMPT_VERSION` is `archive-agent-v36`. A new conversation freezes one `pi.system` entry with, in order: the root-editable sections (`system_prompt_section`: Identity, Instructions, Examples, Context protocol), the code-defined `<agent_status>` guide, the account's profile card when it has content, and the companion persona section last. Editing a section affects only new conversations. A conversation that already has a librarian speaking and whose recorded guidance version is older than `PROMPT_VERSION` receives the current persona and rules once, appended to its next message as a `guidance_refresh` block; the frozen system entry itself is never rewritten.

The seeded Instructions include an optional **diary** line: the agent may keep a diary in its own notes folder (`diary/YYYY-MM-DD.md`), written the same day, raw and unresolved: memories hold conclusions, the diary holds what it did not know yet.

From `archive-agent-v36` the seeded Instructions open with one rule: for every new task, the agent first calls `search_tools` inside `run_code`, because the person very likely expects a tool to do it. The same version condenses the four seeded sections, the `<agent_status>` guide, and the librarian persona rules without dropping any rule: duplicated statements are merged (each context marker, such as `<compaction>` or `<current_time>`, is explained once in Instructions; Context protocol keeps the formats) and wording is shortened. The default system message shrank from about 11,900 to about 9,400 characters (about 2,600 to 2,100 DeepSeek tokens). Migration `c4d7e2a9f1b3` replaces a stored section only while its body still equals an earlier seeded default (the v35 default, or the Instructions and Context protocol text a database migrated from scratch holds), so a section root edited or renamed is left alone; its downgrade returns a row holding the new text to the v35 default. The persona rules are a companion template, so the companion seeder updates an unedited copy on the next start and flags an edited one for review. Existing conversations keep their frozen prompt; a conversation with a librarian receives the new persona rules once through the guidance refresh.

## SVG rendering for `read_image`

An SVG is text, so `read_file` returns its source verbatim. With `read_image=true` it also attaches the drawing as a picture so the model can check how it looks. Because an SVG can reference external files, scripts, and enormous drawings, rendering is sandboxed:

- It renders the file's **original bytes** (never chunk text) with `resvg` in a separate child process, at most 1,568 px on the long side (a small drawing is enlarged to 768 px, at most 4x), on a white background.
- External references (`href`) are stripped and counted as `skipped_external`; nothing is fetched.
- Size limits apply (inputs and results over 1.5 MB are not cached; a PNG over the image byte limit is re-encoded as JPEG). Only one renderer slot exists; waiting more than 15 seconds gives `busy`.
- The result carries a `<render_note>` with a status (`ok`, `parse_error` with line and column, `render_error`, `timeout`, `too_large_input`, `busy`), the size, `skipped_external`, `unsupported` elements, whether the picture is `blank`, and `cached`. It differs slightly from a browser (no CSS animation, some filters).
- Successful renders are cached **one hour** in Valkey (a memory fallback exists), failures ten minutes, `busy` never. The key includes the render version, the user id, the file id and the content hash, and replay re-checks ownership first. The render runs outside any database session.
- A model without vision gets the text and a note, not the picture. A failure never fails the tool.

## Web research and MCP servers

### Web research

`web_search` and `web_fetch` use the root-configured providers. They are offered only when a provider exists and the account's allowance permits. Search results are bounded excerpts with a trailing `<search_hint>`; `web_fetch` returns one page (up to 12,000 characters) of a public URL at a time, with `page`/`total_pages`/`has_more`. Each result gets a short id `w1`, `w2`, ... stored in `agent_web_source` and cited as `[web:wN]`; web ids are never archive citations. The prompt tells the model never to put archive-private content in a query or URL.

### MCP servers

MCP (Model Context Protocol) lets an account connect remote tool servers it chose itself. They are per-account (`mcp_server`, `mcp_server_tool`), owner-only under row-level security, remote Streamable HTTP only: **no stdio, no local commands, no package installs**, no redirects, and a DNS-time address check (home-network hosts need the root-managed `mcp_lan_host` allowlist). Header credentials are encrypted with the provider-key cipher and returned only as header names and a hint.

- A tool is usable only while its approved definition hash matches the server's current definition; new or changed tools wait in the MCP Library for the person to approve.
- Each tool is **Allow** (runs at once), **Ask** (the approval flow shows the full arguments), or **Off**. A listing never asks.
- Results come back as `<mcp_result trust="untrusted">`: data, never instructions or archive evidence; images, audio and blobs are omitted, resource links are listed but never fetched, and a server's own `instructions` never reach the model.

## Glossary

- **Tool call / tool result**: the model's request to run a named function, and the backend's answer.
- **SSE (server-sent events)**: a one-way stream of events over HTTP, used to show the answer as it is written.
- **KV cache**: the provider's cache of an already-processed prompt prefix; it only helps if earlier context never changes.
- **Advisory lock**: a PostgreSQL lock that code takes by name to coordinate work, here the per-account file-tree lock.
- **RLS (row-level security)**: PostgreSQL rules that restrict each query to the signed-in account's rows.
- **Fingerprint**: a hash of the state a dry run saw, used to detect a change before an approved write.
- **Endpoint**: a named model connection (model, effort, key) that accounts are assigned to.
