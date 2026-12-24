# Agent tools reference

The archive agent is the assistant (or one of the librarians) you chat with.
On its own it can only write text. **Tools** are how it looks things up and, when you allow it, changes things: it searches your archive, opens a file, saves a memory, moves a document, browses the web, or draws a chart. This page lists every tool, what it accepts, what it returns, and when it can stop to ask you first.

For how the agent's run loop, approvals, streaming, and versioning work, see [the agent guide](./agent.md). This page is the tool reference only.

## What a tool call is

1. The model decides it needs something and **asks** for a tool by name with a small JSON object of arguments (for example `read_file` with `file_id: 10`).
2. The **server runs** it. The arguments are validated first; an argument the schema does not know is rejected, not ignored. Each call runs in its own short database session as you (your account only), so a tool can never see another account's archive. The one exception is read-only file sharing: `search_knowledge` and `read_file` also reach the current text of files another account shared with you, marked `shared="read-only"`, and nothing else of theirs.
3. The **result comes back as text** that the model reads. Results are small XML-like documents (strict XML: one root element, every element closed, text escaped, and any character XML 1.0 forbids, such as a control character, replaced with U+FFFD). The same result may also carry extra data that is only for the chat screen (cards, previews, timings); that extra data is never shown to the model.

Results are clipped to a per-result character budget derived from the context limit. A clipped result ends with a `<truncated limit_chars=".." original_chars=".." />` element so the model knows text is missing.

### How things are named in results

- **Files** are always `file:<id> <path>`, written as `ref="file:10 /Taxes/2024/return.pdf"`. Folders are `ref="folder:<id> <path>"`. Every tool that acts on one existing file takes that numeric file id, never the path. A path is only used to create something new or to name a whole folder.
- **Citation labels** are what the model writes in its answer so you can open the source: `[file:10#2]` (file 10, chunk 2), `[memory:7]`, `[history:123]` (a past conversation message), `[web:w3]` (a web page seen in this conversation). Web ids are never archive evidence. The agent's own memories (scope `self`) carry no label and are never cited.
- A **chunk** is one passage of a file's text (a 30-page PDF becomes about 40 chunks). A file's current **version** has its own id; saving a new version creates a new id and keeps the old one.

### Which tools change your library, and which may ask you

Tools that change the File Library (`text_edit`, `download_url`, `move_file_directory`, `trash` delete/restore) follow your **Librarian access** settings (three personal switches: ask before writing, ask before moving, ask before setting files aside). The default is automatic. When a switch is on, the call pauses as an approval card in the chat with a preview of exactly what will happen; if you decline, nothing changes and the model is told so. The tools are always offered either way. A move that would change who can see files through a shared folder always asks, whatever the switch says. Nothing the agent can do erases anything permanently: deleting moves to the paper basket, and only you can delete forever.

`save_memory` for your archive, `mcp` tool calls, the Google tools, and `manage_schedule` have their own approval rules (see their sections).

### Tools are always the latest

Every conversation searches the current tool definitions, whatever tools version it started with (the current label is `archive-tools-v49`, `TOOLS_VERSION` in `backend/app/module/agent/domain/tool_catalog.py`). There is no per-conversation tool gating: old transcripts replay exactly as stored, but new calls use today's tools. A tool the model cannot use right now (for example web tools with no provider configured, MCP tools with no usable server, or Google tools with no connected Google account) is withheld for that run, is never searchable, and is reported to the model in a `<tool_status>` element.

### What a tool description says, and what a result says

A program reads these definitions through `get_tools` (see [`run_code` and tool search](#run_code-and-tool-search)), so they are kept short (about 25,000 JSON characters for all of them, with a test that keeps them under 30,000). A tool's description says only when to use it and its key behaviour; each argument's own description says what it means, its valid range, and which arguments it cannot be combined with. A rule several tools share is stated once: the citation labels in `search_knowledge`, the grep term rules on `read_file`'s `grep`, and the `scope: "self"` memory pool in `search_knowledge`. Descriptions never name error codes, repair hints, or the fields a result returns: those come back in the result itself when they happen. Every error carries a self-explanatory detail, and a result that needs explaining carries a short note (`<read_note>`, `<version_note>`, `<grep_note>`, `<search_note>`, `<timeline_note>`, `<self_scope_note>`, `<shared_note>`, `<fetch_hint>`, `<search_hint>`, and so on). This reference documents those codes and fields for you; the model learns them from the results.

## Summary

The model is given one tool, `run_code`, whose Python program reaches every tool below through `search_tools`, `get_tools`, and `call_tool` (see [`run_code` and tool search](#run_code-and-tool-search)). Twenty-nine tools are searchable.

| Tool | Group | Changes the library? | May ask the person? |
|---|---|---|---|
| `search_knowledge` | Finding things | No | No |
| `read_path` | Finding things | No | No |
| `read_file` | Reading files | No | No |
| `history_message` | Conversation history | No | No |
| `read_timeline` | Memories and timeline | No | No |
| `read_memory` | Memories and timeline | No | No |
| `read_summary` | Memories and timeline | No | No |
| `save_memory` | Memories and timeline | Writes memories, not files | Yes for `subject: "user"` (root setting); never for `subject: "agent"` |
| `text_edit` | Changing the library | Yes (new file or new version) | Yes, if "ask before writing" is on |
| `download_url` | Changing the library | Yes (a new file, in the background) | Yes, if "ask before writing" is on |
| `move_file_directory` | Changing the library | Yes (paths only) | Yes, if "ask before moving" is on; always when access to shared files would change |
| `trash` | Changing the library | `delete` and `restore` yes; `list`, `search` no | `delete` and `restore` if "ask before setting files aside" is on; `list` and `search` never |
| `web_search` | Web | No | No |
| `web_fetch` | Web | No | No |
| `calculate` | Computation and plots | No | No |
| `render_plot` | Computation and plots | No | No |
| `companion_action` | Companion | No | No |
| `mcp` | MCP server tools | Depends on the remote tool | Per tool: Allow runs at once; Ask and Off per your MCP Library setting |
| `gmail_search` | Google | No | No |
| `gmail_read` | Google | No | No |
| `gmail_draft` | Google | Writes a Gmail draft only | No |
| `gmail_modify` | Google | Changes labels of one message | No |
| `calendar_list_events` | Google | No | No |
| `gmail_send` | Google | Sends mail | Always, unless the run's schedule grants it |
| `gmail_trash` | Google | Moves mail to Gmail's Trash | Always, unless the run's schedule grants it |
| `calendar_create_event` | Google | Adds a calendar event | Always, unless the run's schedule grants it |
| `calendar_update_event` | Google | Changes a calendar event | Always, unless the run's schedule grants it |
| `calendar_delete_event` | Google | Deletes a calendar event | Always, unless the run's schedule grants it |
| `contacts_search` | Google | No | No |
| `contacts_list` | Google | No | No |
| `contacts_read` | Google | No | No |
| `contacts_create` | Google | Adds a contact | Always, in every run |
| `contacts_update` | Google | Changes a contact | Always, in every run |
| `contacts_delete` | Google | Deletes a contact permanently | Always, in every run |
| `manage_schedule` | Schedules | Changes your schedules, not files | Only `request_mail_calendar_writes: true` (one card for the whole request); a run a schedule started may only list and read |

Retired names that still run for old conversations: `present_resource`, `recall_my_memories`, `mcp_tools`, `mcp_call` (the last two are aliases of `mcp`). They are never searchable.

### The `scope` argument

`search_knowledge`, `read_timeline`, `read_memory`, and `history_message` take `scope`: `"archive"` (default) reads your archive; `"self"` reads the agent's own memory pool instead (see [`save_memory`](#save_memory) and the memory design in [data-model](./data-model.md)). Self results carry no citation labels. While a librarian speaks, the pool also holds the published life stories she wrote for this person: memories with `kind="life_story"`, read-only, with integer ids like any memory. The retired life-story ids of the form `g-12` answer `legacy_ref_unmapped`, whose detail says how to find the story now. They are described once here and not repeated in each section.

### Common errors

Every failure is a result, never a crashed turn: `<error code="...">detail</error>`. Codes you will see in every tool:

| Code | Meaning |
|---|---|
| `invalid_tool_arguments` | The arguments did not validate (wrong type, missing field, out of bounds, an argument a tool no longer takes). The detail says which, and for a removed argument what replaces it. A few conflicts have their own code instead, listed with their tool (for example `offset_chunk_conflict` on `read_file`, `memory_id_type_error` on `read_memory`). |
| `tool_unavailable` | The name is not a known tool. |
| `tool_execution_failed` | Unexpected failure; nothing leaks beyond this generic message. |
| `approval_required` | A switch-governed library change arrived without approval (for example during a compaction turn). Nothing changed. |
| `approval_stale` | The person approved, but the files changed since the card was shown, so the approved call refused to run. Look again and call again. |
| `declined_by_user` | The person declined the approval card. Nothing changed; do not repeat the call. |

Other errors are named after the domain failure in snake case (for example `file_record_not_found_error`) and are listed with the tool that raises them.

---

## Finding things

### `search_knowledge`

**Purpose.** Vector-first hybrid search (closest passages by meaning, re-ranked with in-memory keyword scoring) over the owner's archive: files, memories, periodic summaries, and past conversation windows. Files another account shared with the owner (read-only) are searched with the owner's own files.

**When to use.** Almost every question about the owner's own material, and always before making claims about their files or memories. The model is told to run it alongside `web_search` in the same step.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `query` | string | yes | 1 to 200 characters |
| `result_number` | integer | no | 1 up to the candidate pool (`search_candidate_limit`, 256 by default); a larger value returns at most the pool. Omitted: files, memories, and summaries each use their configured number (Settings, Search index: `file_search_top_k`, `memory_search_top_k`, `summary_search_top_k`; 16 each by default). An explicit value applies to every kind, past conversation windows included. Each kind is its own candidate pool and nothing is cut by similarity, so a kind returns fewer only when it has fewer chunks. Omitted, conversation windows keep the top 16. |
| `include_superseded` | boolean | no | `false`. Also search older file versions and superseded or deprecated memories. Does not affect conversation history. |
| `scope` | `"archive"` or `"self"` | no | `"archive"` |

**Result.** A `<result_counts files memories summaries history_messages />` element, then one `<source>` per hit:

- `<source kind="file" ref="file:10 /path" chunk="2" updated=".." page="12">` with up to 1,200 characters of the passage. `page="N"` (or `pages="N-M"`) appears for PDF, DOCX, and PPTX when the page is known.
- A file shared with the owner adds `shared="read-only" owner="<owner's display name>" share="<shared file or folder name>"`, and its `ref` path is `/<shared name>/<path inside the share>`. It ranks in the same file results as the owner's own files (no separate slot); its data carries the share and a `viewer_url` into Shared with me. Cite it like any file and say whose it is. Only current versions of files a share still covers appear; memories, summaries, and conversations of other accounts never do.
- `<source kind="memory" id="7" title=".." chunk="2" memory_chars="900" updated="..">`: one 256-character window of memory 7 (`chunk` is the window number, `memory_chars` the whole memory's length). Several windows of one memory may appear; open the whole memory with `read_memory`.
- `<source kind="summary" id chunk summary_chars start end view="compressed" memory_count>`: one 256-character window of a summary, a compressed view, never the original (`summary_chars` is the whole summary's length). Open the whole summary with `read_summary`.
- `<history_message id="123" chunk score role speaker>`: a raw 256-character window of a past conversation message; open the full message with `history_message`.

A result with at least one hit ends with one fixed `<search_note>`: every hit is one 256-character window (neighbouring windows share 32 characters), which tool opens the whole source, the citation labels, and that a page may be mentioned beside a file label, never inside it.

**Errors.** `invalid_tool_arguments` only. With `scope: "self"`, a missing memory pool is reported as `agent_self_scope_unavailable_error`.

**Approval.** No.

```json
{ "query": "plum tree planting", "result_number": 5 }
```
```xml
<result_counts files="2" memories="1" summaries="0" history_messages="1" />
<source kind="file" ref="file:10 /Garden/notes.md" chunk="2" updated="2026-04-02T09:00:00">...planted the plum tree by the fence...</source>
<source kind="memory" id="7" title="Plum tree" chunk="1" memory_chars="180" updated="2026-04-03T10:00:00">...</source>
```

### `read_path`

**Purpose.** List folders and files under one File Library path.

**When to use.** To browse, to find a file id, or to check what exists before writing or moving. Fuzzy search is only a fallback when the exact path is unknown.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `path` | string | no | `"/"` (the library root); 1 to 1024 characters |
| `path_depth` | integer | no | 2; 1 to 10 (1 lists direct children) |
| `fuzzy_search` | string | no | up to 128 characters; part of a file path or name to match under `path`; `%` and `_` match literally. Folders are not listed in this mode. |

**Result.** `<path value="/Garden">` with `<directory ref="folder:3 /Garden/2024" name depth />` and `<file ref="file:10 /Garden/notes.md" name total_chunks size_bytes />` children, at most 100 of each.

**Errors.** `path_not_found_error` when the folder does not exist; `invalid_path_error` for a malformed path. Fuzzy search lists at most 50 files.

**Approval.** No.

```json
{ "path": "/Garden", "path_depth": 1 }
```

---

## Reading files

### `read_file`

**Purpose.** Read one contiguous slice of one file's text by its id, find words inside one file, open a given page, or look at an image.

**When to use.** After `search_knowledge` or `read_path` gave an id. The model is told to read the text just before and after a hit before answering from it: a read with a smaller `offset`, or one that continues at `next_offset`.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `file_id` | integer | yes | greater than 0, from `file:<id>` |
| `offset` | integer | no | 0-based character index into the file's text to start at (characters, not bytes). A negative value reads from 0 with the note `offset_clamped`. Not with `chunk`, `page`, or `grep`. |
| `chunk` | integer | no | 1-based chunk number, as in `[file:id#chunk]`: start at that chunk's first character. With no `offset`, `chunk`, or `page` the read starts at chunk 1. Not with `offset`, `page`, or `grep`. |
| `page` | integer | no | at least 1. The 1-based page of the original (PDF page, PPTX slide, DOCX page): start at the first chunk covering it. Not with `offset`, `chunk`, or `grep`. |
| `show_char_length` | integer | no | 4,000; at least 1, at most 4,000 (a larger value is clamped and reported). How many characters to return, in every reading mode. Not with `grep`. |
| `grep` | string | no | 2 to 200 characters. Literal, case-insensitive terms (no wildcards or regex); space-separated terms are OR'd (at most 8); quote a phrase to keep it whole. Returns at most 20 matching chunks instead of a read. |
| `read_image` | boolean | no | `false`. For an image or SVG, also attach the picture. Ignored for other files. |
| `show_user_file` | boolean | no | `false`. Also show the file to the person as a viewer card (opening where the read starts, or at the page). |

`chunk_range` was removed in archive-tools-v40; a call that still sends it is refused with a message that says what replaces it.

**The file's text.** Every way in reads the same text, so a chunk's `offset_start` read again with `offset` gives the same characters:

- a **plain-text file** (txt, md, html, svg, json, csv, code): its stored original, decoded. The result has `verbatim="true"`: the text and every grep snippet are exactly the stored text, with every space and line break, and `<`, `&`, and `]]>` unescaped inside `<![CDATA[ ... ]]>`. That text can be copied straight into `text_edit` as `old_str`.
- **any other file** (PDF, DOCX, PPTX, XLSX, images): the extracted text. It is not stored on its own; it is rebuilt from the file's 256-character windows on every read, which gives back the text the windows were cut from.

A file id always reads its own version, so its offsets never move; the id that `text_edit` returns reads the new text at once (while it is still being indexed it is chunked on the spot and the result has `indexed="false"`).

**Result: a read.** One `<file>` element:

- `ref`, `name`, and `mode` (`offset`, `chunk`, or `page`);
- the shared coordinate attributes:
  - `unit="chars"` and `total_chars`;
  - `offset_start` and `offset_end`, the end exclusive;
  - `show_char_length` (characters returned) and `requested_char_length` (characters asked for);
  - `truncated` (more text follows) and `next_offset`, which equals `offset_end` while `truncated` and is absent at the end;
  - `note`, when one applies;
- `total_chunks`, `chunk_start`/`chunk_end` (the chunks the read touches), `page` (the page asked for), and `read_pages` (the pages the read covers);
- the children `<read_note>`, `<seams>`, and `<text>`.

The text is one slice of the file's text and is never repeated at a chunk boundary. Neighbouring windows overlap by exactly 32 characters, and `<seams>` reports that as coordinates only:

- `spans="2:224-480@p1 3:448-704@p1-2 …"`: every chunk the read touches, as `chunk:start-end`, with its page;
- `seam_offsets`: the chunk starts inside the read;
- `overlap_prev_chars`: how many characters of the read the chunk that starts before it also holds;
- `overlap_next_chars`: the same for the chunk that runs past its end.

The tool data also carries `chunk_span`, the range of the chunk (or page's first chunk) a chunk or page read started at.

**Edge cases.**

| Case | Behaviour |
|---|---|
| `offset` at or past the end | Empty text, `truncated="false"`, no `next_offset`, `note="offset_past_end"`. Not an error. |
| `offset` below 0 | Read from 0, `note="offset_clamped"`. |
| `show_char_length` over 4,000 | Clamped to 4,000; `requested_char_length` keeps the value asked for. |
| `show_char_length` 0 or less | `invalid_tool_arguments`. |
| `offset` with `chunk` | `offset_chunk_conflict`. |
| `page` with `offset` | `page_offset_conflict`. |
| `page` with `chunk` | `page_chunk_conflict`. |
| `grep` with `offset`, `chunk`, or `page` | `grep_place_conflict`. |
| `grep` with `show_char_length` | `grep_show_char_length_conflict`. |
| `chunk` outside the file's chunks | `invalid_chunk_window_error`, naming the file's chunk count and length. |

**Result: grep.** `<file_grep ref name mode="grep" unit total_chunks total_chars query terms matches has_more>` with a `<grep_note>` and `<match chunk offset_start offset_end count page>` children (each with its `<term>`s and a `<snippet offset_start offset_end>`), and a `<grep_hint>`. `offset_start`/`offset_end` place the match's chunk, and the snippet, in the same text a read slices, in the same unit (0-based characters, end exclusive); read around it with `offset`. A snippet is an exact slice of that text, for every kind of file.

**Result: an older version.** A file id always reads its own version. When the id is not the file's current version, the read carries one fixed `<version_note>` saying so (listings and search name the current version's id).

**Result: a page.** A page no chunk covers returns `<empty reason="page_not_found" first_page=".." last_page=".." />`; a file without page numbers returns `<empty reason="no_pages" />`. With `show_user_file`, the card opens at that page.

**Result: images.** For `.jpg`, `.jpeg`, `.png`, `.webp` the text is the description and OCR. The default adds a small thumbnail (long side at most 256 px); `read_image: true` attaches the picture itself (re-encoded, long side at most 1,568 px). A model that cannot see images gets the text and a note saying so; a `not_an_image` note appears when `read_image` is sent for another file type.

**Result: SVG.** `read_image: true` on a `.svg` returns the same verbatim text and attaches the drawing rendered by `resvg` in a sandboxed child process (long side at most 1,568 px, on white), with a `<render_note>`. The note says whether it rendered (`ok`), or `parse_error` (with the XML line and column), `render_error`, `timeout`, `too_large_input` (source over 2 MiB), or `busy` (the one renderer slot was occupied for more than 15 seconds); what was skipped (external resources), text elements (rendered with bundled fonts), unsupported elements, and whether the drawing is blank. resvg may differ slightly from a browser (no CSS animation, some filters); the text is the source for edits. Successful renders are cached for one hour (a saving of render time only; every attached picture still adds to the context). Reading the picture again after an edit is the agent's choice, never automatic.

**Result: a shared file.** A `file_id` from a shared search hit (a file another account shared with the owner, read-only) reads through the shared-with-me service exactly like an own file: `offset`, `chunk`, `page`, `grep`, and `show_char_length` work the same, with the same coordinates (`offset_start`, `offset_end`, `total_chars`, `next_offset`, `<seams>`) and the same conflict codes. The root element also carries `shared="read-only"`, `owner`, and `share`, followed by a `<shared_note>`, and paths are relative to the shared root. Its text is rebuilt from the indexed chunks of the current version, so it is never `verbatim` (no CDATA, not for `text_edit`). `read_image` is refused (`invalid_chunk_window_error`), so no picture or rendered drawing of it is ever attached; `show_user_file` shows no card and adds `<not_shown_to_user reason="shared"/>`. It can never be edited, moved, or deleted. The `/api/v1/tools/read_file` facade gives the same shared read.

**Errors.** The conflict codes above; `file_record_not_found_error` (unknown, deleted, another account's file, or a file no longer shared with the owner); `file_version_replaced_error` is not raised for reads (an id always reads its own version); a reserved id whose write failed gives `reserved_file_write_failed_error` with the reason.

**Approval.** No.

```json
{ "file_id": 10, "chunk": 3, "show_char_length": 600 }
```
```xml
<file ref="file:10 /Garden/notes.md" name="notes.md" mode="chunk" unit="chars" total_chars="23456" offset_start="448" offset_end="1048" show_char_length="600" requested_char_length="600" truncated="true" next_offset="1048" total_chunks="105" chunk_start="2" chunk_end="5" verbatim="true">
<read_note>...</read_note>
<seams spans="2:224-480 3:448-704 4:672-928 5:896-1152" seam_offsets="672 896" overlap_prev_chars="32" overlap_next_chars="152"/>
<text><![CDATA[...]]></text>
</file>
```

---

## Conversation history

### `history_message`

**Purpose.** Read one past conversation message in full (with neighbours), or search all past messages for words.

**When to use.** When a `<history_message id="..">` window from `search_knowledge` is not enough, or to find "what did we say about X" by words. Read-only; it is never a write path.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `message_id` | integer (a JSON integer in both scopes; a numeric string or a boolean is refused before conversion, like `memory_id`) | exactly one of `message_id` or `grep` | greater than 0, the entry id from a history hit or grep match. With `scope: "self"`: the number of one of the agent's own past replies. A life story is a memory now, read with `read_memory`; a retired id such as `g-12` answers `legacy_ref_unmapped`. |
| `message_range` | integer | no | 1; 0 to 5 neighbouring messages of the same conversation on each side |
| `grep` | string | exactly one of `message_id` or `grep` | 2 to 200 characters; same term rules as `read_file` grep. Returns at most 20 newest matches. |
| `scope` | `"archive"` or `"self"` | no | `"archive"`. With `"self"`, grep searches only the current librarian's own past replies. |

**Result.** `<history focus_id>` with the focus message (up to 32,000 characters; a compaction summary up to 42,000) and neighbours (up to 2,000 characters each); each message names its `role` and `speaker`. Grep: `<history_grep query terms matches has_more>` with `<match id role speaker conversation_id title time count>` children (terms and a snippet), newest first, never including the asking conversation, then a `<grep_hint>`. Only user and assistant text and the agent's own compaction summaries match; tool calls, tool results, system text, and images never do. A compaction summary is labelled `view="display_summary"` or `view="full_summary"` and may point to its other parts by id.

**Errors.** `agent_history_message_not_found_error` (unknown, deleted conversation, or another account's); `invalid_tool_arguments` when both or neither of `message_id` and `grep` are given.

**Approval.** No.

```json
{ "grep": "\"plum tree\" orchard" }
```

---

## Memories and timeline

### `read_timeline`

**Purpose.** A timeline of memories, summaries, and file updates for one date range: one whole day, or a sampled overview of a longer range.

**When to use.** Questions about what happened when. `day_range` 1 to see everything on a day; a longer range to find the days worth opening.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `year` | integer | yes | 1970 to 2100; year of the **last** day of the window |
| `month` | integer | yes | 1 to 12 |
| `day` | integer | yes | 1 to 31 |
| `day_range` | integer | no | 7; 1 to 366; window length in days, ending on and including the given day |
| `include_superseded` | boolean | no | `false`. Also list superseded or deprecated memories. |
| `scope` | `"archive"` or `"self"` | no | `"archive"` |
| `page` | integer | no | 1 to 100; 1 by default. With `scope: "archive"` only together with `day_range` 1: the page of that day's events. With `scope: "self"`: pages through all the agent's memories in timeline order. A result that continues names its `next_page`. |

**Result.** `<timeline start end total sampled truncated mode ...>` with `<event kind time memory_id title ref ...>` children, or `<no_events>`. A summary event has `view="compressed"` and `memory_count`; a file event carries `ref="file:<id> <path>"`.

- **One day** (`day_range` 1, `mode="complete"`): every event of that day in time order, none sampled or skipped, 60 per page, each body clipped to 320 characters. The element also carries `page`, `pages`, `listed`, `first_position`, and `next_page` (absent on the last page). There is no score or threshold: a page is simply the next 60 events.
- **A longer range** (`mode="sparse"`): up to five events per kind, spread over the range, at most 50 in all, each body clipped to 600 characters; `total` and `sampled` say how much was skipped. It takes no `page`; narrow the range to one day to see everything.
- A `<timeline_note>` closes the element when there is more to read: on a day with a next page it says to read on with `page=next_page`; on a range that skipped events it says the range is sampled and to read one day with `day_range` 1.

**Errors.** `invalid_tool_arguments` (a bad date; `page` with `scope: "archive"` and a `day_range` other than 1).

**Approval.** No.

```json
{ "year": 2026, "month": 4, "day": 30, "day_range": 30 }
```

### `read_memory`

**Purpose.** Read one memory with its supersession chain and, on request, its neighbours in time.

**When to use.** To check a memory's full text, what replaced it, or what it replaced. A search hit is one 256-character window of a memory; this reads the memory itself.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `memory_id` | integer | yes | `scope: "archive"`: the number in `[memory:id]`. `scope: "self"`: the number of one of the agent's own memories, of a story memory, or of a life story, as a self result shows it. Only a JSON integer: a string (`"12"`), a boolean, or a fraction is refused with `memory_id_type_error` before any conversion, and the message says what to pass; a retired life-story id (`"g-12"`) answers `legacy_ref_unmapped`. |
| `offset` | integer | no | 0. Character index into this memory's text to start at; a negative value reads from 0. Only the asked-for memory: neighbours and chain links always start at 0. |
| `show_char_length` | integer | no | 4,000; at least 1, at most 4,000 (clamped). The most characters of each memory returned. |
| `memory_walk` | integer | no | 0; −10 to 10. Neighbours in time order: a negative number reads that many earlier memories, a positive number that many newer ones, 0 none. Both sides take two calls. |
| `trace_history` | boolean | no | `true`, in both scopes. Include the memories this one replaced (`supersedes`) and the one that replaced it (`superseded_by`). |
| `show_user_memory` | boolean | no | `false`. Also show the memory to the person as a viewer card. |
| `scope` | `"archive"` or `"self"` | no | `"archive"` |

`memory_walk` replaced `memory_range` in archive-tools-v40, on purpose under a new name: `memory_range=3` read three memories on each side, so a signed value under the old name would have silently returned half. A call that still sends `memory_range` is refused with a message that names `memory_walk` and explains the sign. A life story is a memory, read here by its memory id; a retired id such as `g-12` answers `legacy_ref_unmapped`.

**Result.** Every memory returned carries `id`, `kind`, `title`, `status`, `time`, `total_chars`, and `truncated`.

- `kind` is `memory` (a memory of the archive, or one the agent saved itself), `story` (a story memory), or `life_story` (a life story the speaking librarian wrote for this person; read-only).
- The asked-for memory (`<memory>`; `<agent_memory focus="true">` in scope self) also carries the shared coordinate attributes: `mode="offset"`, `unit`, `offset_start`, `offset_end`, `show_char_length`, `requested_char_length`, and `next_offset`.
- Neighbours (`<neighbor>`; `<agent_memory>` in scope self) carry `direction="before"` or `"after"`.
- The archive read also lists `<superseded_by>` and `<supersedes>` elements.
- Each memory is clipped at `show_char_length` on its own. A truncated memory is read on with `offset=next_offset`, and a truncated neighbour by its own id.
- At most a target and 10 neighbours, so 11 × 4,000 = 44,000 characters per call.

**Errors.**
- `memory_id_type_error`.
- `legacy_ref_unmapped`: a retired life-story id (`g-12`); the detail says to find the story with `search_knowledge` or `read_timeline` (scope self) and read it by its memory id.
- `memory_not_found`: the detail names the scope and the id. If the same account has that id in the other scope (an agent memory asked for in the archive, or the reverse), it names that scope.
- `invalid_tool_arguments`: for example, `memory_walk` out of bounds or the removed `memory_range`.

**Approval.** No.

### `read_summary`

**Purpose.** Read one whole periodic summary by its id. A `search_knowledge` summary hit is only a 256-character window of it.

**When to use.** When a summary window is not enough and the whole compressed overview matters. For exact wording, read the memories themselves with `read_memory`, or with `read_timeline` over the summary's period.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `summary_id` | integer | yes | The `id` of a `<source kind="summary">` hit. |

**Result.** `<summary id start end view="compressed" memory_count themes>` with a `<compressed_view>` marker and the whole summary text (at most 4,000 characters).

**Errors.** `summary_not_found_error` (also for another account's summary); `invalid_tool_arguments`.

**Approval.** No.

### `save_memory`

**Purpose.** Save a new memory, or retire existing memories without a replacement. It writes the memory table (not files).

**When to use.** Depends on `subject`:

- `subject: "user"` (default): the **person's archive**. Save only when the person explicitly asks to remember something and confirmed the wording. Never save inferred, speculative, or unconfirmed content. This call needs the person's approval whenever the root runtime setting `save_memory_requires_approval` is on; the run pauses as `waiting` until you approve or reject. A model-supplied `user_confirmed` never authorizes anything.
- `subject: "agent"`: the **agent's own private memory** for this account (the same kind of memory, kept for the agent; shared by every librarian and the plain assistant). It needs no permission or approval: save what you learn, notice, or decide, and keep it current by superseding or retiring your own memories (their numbers come from `scope: "self"` results). Story memories (the librarians' shared story) and life stories are read-only.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `content` | string | one of `content` or `supersedes` | 1 to 8,000 characters. Omit it to only retire memories. |
| `supersedes` | array of integers | no | up to 50 ids of existing memories this save replaces or retires |
| `reason` | string | no | up to 500 characters; only valid when `content` is omitted (stored on each retired row) |
| `occurred_at` | datetime (ISO 8601) | no | when the event happened, if not now; only valid with `content` |
| `user_confirmed` | boolean | no | legacy hint; never authorizes a write |
| `subject` | `"user"` or `"agent"` | no | `"user"` |

**Result.** A save returns `<saved id title status updated>` plus `<deprecated_memories ids=".." />` when something was replaced. A retire-only call returns one `<deprecated id title status reason>` per retired memory.

**Errors.** `story_memory_read_only` (a story memory cannot be changed); `life_story_read_only` (a life story cannot be changed); `memory_not_found_error`; `invalid_tool_arguments` (blank content, neither content nor `supersedes`, `reason` with content, `occurred_at` without content); `memory_rejected` (the person rejected the approval).

**Approval.** Yes for `subject: "user"` when `save_memory_requires_approval` is on. Never for `subject: "agent"`.

```json
{ "subject": "agent", "content": "The owner prefers short answers in the evening." }
```

---

## Changing the library

All four tools here follow the Librarian access switches described above. When a switch is on, the preview card shows what will happen (a dry run of the same service code), and the approved call of `text_edit`, `move_file_directory`, or `trash` recomputes a **fingerprint** of what the card showed; if anything changed in between, it refuses with `approval_stale`. (`download_url` overwrites nothing, so its card has no fingerprint.) A call that would fail anyway fails at once and never asks.

### `text_edit`

**Purpose.** Create one plain-text file, or edit one by replacing exact text.

**When to use.** The person asked to write, change, or save a text document. Allowed formats: `.md`, `.markdown`, `.txt`, `.csv`, `.json`, `.jsonl`, `.toml`, `.ini`, `.log`, `.html`, `.htm`, `.svg`, `.xml`, `.css`, `.js`, `.yaml`, `.yml`. Binary files (PDF, DOCX, images) cannot be edited. A file may be at most 512 KiB (524,288 UTF-8 bytes).

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `file_id` | integer | exactly one of `file_id` or `path` | greater than 0. The existing file to edit (`file:<id>` from `read_path`, `search_knowledge`, `read_file`, or an earlier `text_edit` result). |
| `path` | string | exactly one of `file_id` or `path` | 2 to 1,024 characters. Only to create a new file, for example `/Notes/plan.md`. Missing folders at any depth are created. |
| `old_str` | string | no | empty; at most 524,288 characters. With `file_id`: the exact current text to replace; it must occur exactly once. Empty with `path` (to create). |
| `new_str` | string | yes | at most 524,288 characters. The replacement, or the whole content of a new file. Empty deletes `old_str`. |

How it works:

- **Create:** `path`, empty `old_str`, the whole content as `new_str`. Missing folders (for example `/A/B/C/D/`) are created by the ingestion job.
- **Edit:** `file_id`, the exact text as `old_str` (copy it from `read_file` or its grep; a plain-text read is the exact stored text), the replacement as `new_str`. To rewrite a whole file, pass its whole current content as `old_str`; an empty `old_str` on an existing file is refused so a file is never overwritten by accident.
- **Large files:** one call must fit in one response. Create the file with the first part, then add each next part with the **new** file id by replacing a short unique tail (the last lines) with those lines plus the next part.
- Each successful call saves a **new version with a new file id** (the previous one is kept), indexes it for search, and shows the file to the person as a viewer card. Use the new id for the next edit. The call waits up to 60 seconds for the ingestion job; if indexing is still running the result says `status="indexing"`: the content is saved, `read_file` already reads the new id, and the library shows it shortly.
- HTML and SVG are shown in a sandbox without network access, so styles, scripts, and images must be inline (`data:` URLs).

**Result.** `<text_edit action="created|edited" status="ready|indexing" ref="file:42 /Notes/plan.md" version previous_file_id size_bytes job_id />`, a `<shown_to_user>` element, and `<edited_lines>` quoting the changed lines.

**Errors** (tool codes are the exception names in snake case):

| Code | Meaning |
|---|---|
| `text_edit_path_exists_error` | `path` already holds a file; the message says `use file_id=N`. Nothing written. |
| `file_version_replaced_error` | `file_id` is an older version; the message names the current id. Read that one first. |
| `text_edit_no_match_error` | `old_str` occurs 0 times. The result adds locating help, never a rewritten `old_str`: `<whitespace_matches>` (spans of the original that match when spacing and line breaks are ignored) or `<nearest>` (up to three similar spans), each with character offsets `start`/`end` into the original text of the named `version`, the exact original text, and the `chunk` that holds it. |
| `text_edit_ambiguous_match_error` | `old_str` occurs more than once. The result adds `<occurrences total=".." listed="..">` with each `<occurrence start end chunk>` and 80 characters of original text `<before>` and `<after>` (the first 10). |
| `text_edit_overwrite_refused_error` | Empty `old_str` on an existing file. |
| `text_edit_file_not_found_error` | Non-empty `old_str` with a path that holds no file; similar names are suggested. |
| `text_edit_unsupported_type_error`, `text_edit_not_text_error` | The extension is not allowed, or the file is not UTF-8 text. |
| `text_edit_no_change_error`, `text_edit_empty_result_error` | `old_str` equals `new_str`, or the result would be empty. |
| `text_edit_too_large_error` | The result would exceed 512 KiB. |
| `text_edit_busy_error` | The path is still being indexed after an earlier write; wait and retry. |
| `text_edit_ingest_failed_error` | Stored but could not be indexed; the library still shows the previous version. |
| `ingest_target_changed_error` | Another file became current at the path (for example it was moved onto or away) while the job was queued, so the version was not published. Nothing replaced; edit again. |
| `reserved_file_write_failed_error` | A reserved new-version id whose write failed. |

Offsets are characters of the original file text of the version named on the wrapper (start inclusive, end exclusive). `chunk` is only a waypoint for one `read_file` call: chunk numbers change when the content changes. The whole error fits in at most 8,000 characters; a long span shows its beginning with `text_truncated` and `omitted_chars`.

**Approval.** Yes, if "ask before writing" is on. The card shows create-or-edit, path, versions, size, lines removed and added, and the clipped `old_str`/`new_str` (4,000 characters each).

```json
{ "path": "/Notes/plan.md", "old_str": "", "new_str": "# Plan\n\n- Plant the plum tree\n" }
```
```json
{ "file_id": 42, "old_str": "- Plant the plum tree", "new_str": "- Plant two plum trees" }
```

### `download_url`

**Purpose.** Save one file from a public web address into the File Library.

**When to use.** The person asked to download, save, or keep a file from the web (a paper, a manual, a data file). Call it once per file; the call only queues the download and returns at once. The download runs in the background, the person watches its progress in the chat, and the file appears in the library when it finishes (searchable once indexed).

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `url` | string | yes | 1 to 2,048 characters. A public `http` or `https` address. |
| `folder` | string | no | 1 to 1,024 characters; default: the **Downloads system folder** (`/Downloads`, created if missing). Missing folders at any depth are created. |
| `file_name` | string | no | 1 to 240 characters, with a supported extension (for example `report.pdf`). Default: the name the server gives (`Content-Disposition`), else the last segment of the URL, else `download`; such a name without a supported extension gets the one its content type stands for (a page served as HTML becomes `name.html`). |

How it works:

- **Only public addresses.** The URL may not carry a user name or password, name `localhost` or a `.local`/`.internal` host, or point at a private, loopback, link-local, or other non-public address. The host is resolved once and the connection is pinned to the vetted address, so a DNS answer that changes later cannot move it. There is no home-network allowlist for downloads (unlike MCP servers), and proxy environment variables are ignored.
- **Redirects** are followed by hand, at most 5, and each hop is checked again like the first. A redirect from `https` to plain `http` is refused.
- **Size and time.** A download is limited to `APSOR_URL_DOWNLOAD_MAX_BYTES` (default 1 GiB), and never more than the upload limit root sets in Settings (`ingest_config.max_upload_bytes`, read when each attempt starts), because the bytes become an ordinary upload. A declared `Content-Length` over the limit is refused before reading; a body that grows past it is stopped and the partial bytes are removed. The connect, idle-read, and whole-download timeouts are settings too (see [configuration](./configuration.md)).
- **Where it lands.** The worker streams the body into storage and hands it to an ordinary ingestion job at `folder/name`. A name that is already taken gets a number (`report (2).pdf`), so nothing is overwritten. When indexing finishes the download is `ready` and carries the new `file_id`; if indexing fails, the download fails with the ingestion job's error code.
- **Statuses:** `queued` → `downloading` → `ingesting` → `ready`, or `failed` / `canceled`. The person can cancel from the chat card while it is queued or downloading; a running download stops within about a second and keeps nothing.
- **Progress card.** The chat card shows three stages with a bar each: **Download** (bytes, indeterminate while the size is unknown), **Understand content** (contextual retrieval, `312 / 549 chunks`), and **Index** (embedding, `96 / 549 chunks`). Before the chunk count is known the running bar slides; **Understand content** reads *Skipped* when there is no auxiliary model or the file has too many chunks. The two ingestion stages show while the download is `ingesting` and follow the `ingest` field below.
- A worker that stops mid-download leaves a lease that runs out; the download is queued again and tried at most 3 times in all.
- **Wake-up.** The agent does not wait and must not poll. When the download ends (`ready` once indexing is done, `failed`, or `canceled`), the worker wakes the agent in the same conversation with the result (file id and path, or the error), and the agent continues or stops. Several downloads started by one run are reported together. The tool result's `<download_note>` says so. See [wake-ups](./agent.md#wake-ups-and-headless-runs); with `APSOR_AGENT_WAKEUP_ENABLED=false` the note does not promise a wake-up.

**Result.** Returned at once, before anything is fetched:

```xml
<download id="dl_123" download_id="123" status="queued" url="https://example.com/paper.pdf" path="/Downloads/paper.pdf"><download_note>The download runs in the background …</download_note></download>
```

`path` is the expected destination; the server's name or a taken name may still change it. The note tells the model that the download runs in the background, that the person sees its progress, that the file appears in the library when it is done and is searchable after indexing, not to call `download_url` again for the same URL, and that `read_path` and `read_file` work once it is ready. The UI-only `data` of the result carries `download_id` (an integer) and `download` (the queued download as the API returns it): the stored `pi.tool-result` entry has `data.download_id`, and the live `tool_end` event has it at `data.data.download_id`. The chat follows the download through the API below.

**Errors.** Refusals of the request itself come back at once and queue nothing:

| Code | Meaning |
|---|---|
| `url_download_invalid_url` | Not an `http`/`https` URL, carries credentials, or cannot be read. |
| `url_download_blocked_address` | The host is local or the address is not public. |
| `url_download_unsupported_type` | `file_name` does not end in an extension the File Library stores. |
| `invalid_path_error` | `folder` or `file_name` is not a valid library path. |

Failures while downloading are recorded on the download (its `error_code` and `error_detail`), not in the tool result: `url_download_blocked_address` (also for a redirect hop), `url_download_invalid_url` (for example an `https` to `http` redirect), `url_download_http_error` (a non-2xx answer or too many redirects), `url_download_timeout`, `url_download_too_large`, `url_download_unsupported_type` (no supported name could be derived), `url_download_failed` (the connection broke, storage was unreachable, or the last attempt was lost), `url_download_canceled`, or the ingestion job's code when indexing failed.

**Approval.** Yes, if "ask before writing" is on. The card (`mode: "url_download"`) shows the URL, its host, the destination folder, the expected name and path, whether the server may still name the file, and the size limit. A request that would be refused anyway fails at once and never asks.

```json
{ "url": "https://example.com/papers/attention.pdf", "folder": "/Papers" }
```

**API.** All under `/api/v1`, owner-only (another account's download answers `404 url_download_not_found`):

- `GET /url-downloads?conversation_id=` lists the account's downloads, newest first (at most 100), optionally of one conversation: `{ "downloads": [UrlDownload, ...] }`.
- `GET /url-downloads/{download_id}` returns one `UrlDownload`: `id`, `status`, `url`, `final_url` (after redirects), `host`, `conversation_id`, `folder_path`, `file_name`, `target_path`, `bytes_done`, `bytes_total` (null when the size is unknown), `progress_pct` (null when the size is unknown), `bytes_per_second`, `mime_type`, `file_id`, `ingest_job_id`, `ingest`, `error_code`, `error_detail`, `cancel_requested`, `attempts`, `created_at`, `updated_at`, `started_at`, `finished_at`.
- `GET /url-downloads/{download_id}/events` is a server-sent event stream: one `event: snapshot`, then `event: progress` frames, each a whole `UrlDownload` as JSON, and `: keepalive` comments; it ends after `ready`, `failed`, or `canceled`. Progress is written about once a second; while the download is `ingesting` the stream also sends a frame whenever the ingestion job's progress changes (at most about four a second).
- `ingest` is `null` until the download has a linked ingestion job, then `{ stage, chunks_total, contextualized, embedded, context_skipped }`. `stage` is `queued`, `chunking`, `contextualizing`, `embedding`, `finishing`, `done`, or `failed`; the counts are `null` until known; `context_skipped` is true when contextual retrieval does not run for this file. It is built from the job's stored state, so a reload or the polling fallback shows the same numbers.
- `POST /url-downloads/{download_id}/cancel` cancels a queued download at once and asks a running one to stop; it is idempotent, and a download already `ingesting` or finished is returned unchanged.

### `move_file_directory`

**Purpose.** Move or rename one file, or one folder with everything in it.

**When to use.** Only what the person asked for or clearly wants. Nothing is copied or overwritten: file ids, versions, citations, chunks, thumbnails, and shares stay attached, and only paths change (the original bytes in storage are never touched, since their storage key does not contain the path).

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `from_path` | string | exactly one of `from_path` or `from_file_id` | 1 to 1,024 characters; the current path of a file or folder |
| `from_file_id` | integer | exactly one of the two | greater than 0; one current file by id |
| `to_path` | string | yes | 1 to 1,024 characters. The item's **complete new path**, not the folder to put it in: to move `/Inbox/scan.pdf` into `/Taxes` pass `/Taxes/scan.pdf`. A different last name renames it; a file keeps its extension. |

Rules:

- Missing folders on the way are created.
- A file is never moved onto an existing file or folder.
- A folder moved onto an existing folder **merges** into it (same-name subfolders merge too), but if any file name is already taken there, the whole move is refused and lists every taken path; nothing moves.
- The library root, a folder into itself, and items in the paper basket (restore them first) cannot be moved. One move carries at most 10,000 files; a larger tree moves one subfolder at a time.
- A **system folder** (`/Chat uploads`, `/Downloads`) can never be moved or renamed; the call is refused with `system_folder_locked`. Files and subfolders inside one move normally, and an item may be moved into one.
- A move first takes the owner's file-tree lock and refuses while a queued or running ingestion job is writing the moved file, the source subtree, or the destination.

**Result.** `<move kind from_path to_path moved_files moved_folders merged_into created_folders access_gained access_lost>` with a `<files>` list of `file:<id> <new path>` lines (counts plus a list capped at 50), `<created_folders>`, and a `<note>` telling the agent to keep using the same file ids.

**Errors.** A refusal is raised before any row changes and has a stable code: `move_root`, `move_same_path`, `move_into_itself`, `move_onto_ancestor`, `move_destination_is_file`, `move_destination_is_folder`, `move_extension_change`, `move_name_taken` (with the taken paths), `move_source_missing`, `move_shared_folder_merge` (merging away a shared folder would end its share), `move_too_large`, and `system_folder_locked` (the item is a system folder), `move_busy` (an ingestion job is still writing the paths, or the tree lock could not be taken in time; try again when files are ready). A unique-name race at write time becomes `move_name_taken`. A stale file id gives `file_version_replaced_error`.

**Approval.** Yes, if "ask before moving" is on. A move whose plan gives or takes away another account's access through a folder share (`access_gained` / `access_lost`, shown by display name) **always** asks, and without approval is refused with `approval_required`.

```json
{ "from_file_id": 42, "to_path": "/Taxes/2024/return.pdf" }
```

### `trash`

**Purpose.** The owner's paper basket: move files and folders to it, browse it, search it, and restore from it. It can never delete forever or empty the basket.

**When to use.** Delete only what the person asked to remove or clearly wants gone. Deleting is reversible: the item leaves the library, search, and the timeline at once, and the person can restore it or delete it forever in the paper basket page.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `action` | `"delete"`, `"list"`, `"search"`, or `"restore"` | yes | none |
| `file_id` | integer | `delete` only | greater than 0; moves that one current file. Exactly one of `file_id` or `path`. |
| `path` | string | `delete`, `list`, `search` | 1 to 1,024 characters. `delete`: a **folder** path, which goes with everything in it as one basket item (a path that names a file is refused with its id; a system folder such as `/Chat uploads` or `/Downloads` is refused with `system_folder_locked`). `list`: the original folder to list, default `/`; a deleted folder's own path lists what is inside it. `search`: only match below this original folder. |
| `query` | string | `search` only | 1 to 120 characters; case-insensitive text in file and folder names (names only, not contents) |
| `id` | string | `restore` only | a deleted file's id such as `123`, or a deleted folder's id such as `F7`, exactly as `list` or `search` shows it |

An argument not used by the chosen action is rejected (`invalid_tool_arguments`).

**Result.** `<trash action="delete" deleted_files deleted_folders>` with `<item>` entries and a note; `list` shows one level of **original locations** at a time (`<location path items>`, `<item ...>`, `<inside>` for a deleted folder's contents) or `<empty reason="basket_empty|nothing_here">`; `search` returns `<item>`, `<file ref=.. inside=..>`, or `<folder path=.. inside=..>` hits, or `<empty reason="no_match">`; `restore` returns `<trash action="restore" kind original_path restored_path renamed renamed_files folders_recreated restored_files ref>`. A deleted file is named `ref="file:<id> <path>"`; a deleted folder is one item with an id like `F7`. A restored folder merges into a folder already at its path; only a file whose path is taken comes back as `name (restored).ext` beside it; missing folders are recreated.

**Errors.** `system_folder_locked` (the folder is a system folder), `trash_path_is_file_error` (path names a file; the message gives the id to use), `file_version_replaced_error` (older version id; names the current id), `trash_entry_not_found_error`, `trash_file_not_found_error`, `trash_entry_busy_error` (a file is still being indexed), `trash_restore_conflict_error`, `trash_changed_error`, `invalid_trash_request_error`.

**Approval.** `delete` and `restore` wait for the person if "ask before setting files aside" is on. `list` and `search` never ask.

```json
{ "action": "delete", "file_id": 42 }
```
```json
{ "action": "restore", "id": "F7" }
```

---

## Web

The web tools use the web-search and web-fetch providers configured by the administrator. Web results are never archive evidence. Each result and fetched page gets a short id (`w1`, `w2`, ...), stable within a conversation, that the model cites inline as `[web:w3]`.

When no provider is configured, or the account's web allowance is switched off or used up, the tools are withheld for that run and the model is told in `<tool_status>`.

### `web_search`

**Purpose.** Search the public web with the configured provider.

**When to use.** By default and without asking for anything time-sensitive or about the outside world, and whenever the model's own knowledge may be stale. Two or three differently angled queries in the same step for a broad question. Never put private archive content or personal data in a query.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `query` | string | yes | 1 to 400 characters |
| `objective` | string | yes (in the model-facing schema) | up to 4,096 characters; the goal of this search: which documents should rank first, which to exclude, what facts to pull |
| `max_results` | integer | no | 5; 1 to 10 |
| `search_depth` | `"basic"` or `"advanced"` | no | `"basic"`; advanced is more thorough, slower, and costs more |
| `include_domains` | array of strings | no | up to 10 domains |
| `exclude_domains` | array of strings | no | up to 10 domains |

**Result.** `<web_search query provider results retrieved_at cached truncated>` with `<result id="w3" index title url score content_chars excerpt_chars excerpt_truncated>` children (excerpt up to 2,000 characters) and one always-present `<search_hint>` saying whether anything was clipped and that `web_fetch` recovers the rest.

**Errors.** `web_search_not_configured`, `web_usage_limit_exceeded`, `web_provider_error`.

**Approval.** No.

```json
{ "query": "plum tree pruning season", "objective": "Find extension-service guides; skip shop pages; pull the month to prune." }
```

### `web_fetch`

**Purpose.** Fetch one public http(s) URL as Markdown, one server-sized page at a time.

**When to use.** To read the most promising search results (several in one step when independent). Call `page: 1`, then the `next_page` the result names, until `has_more` is false.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `url` | string | yes | 1 to 2,048 characters; public http(s) |
| `page` | integer | no | 1; at least 1 |

(Legacy `offset`, `limit`, and `max_chars` still validate for old conversations but are hidden from the model.)

**Result.** `<web_fetch id url provider retrieved_at content_chars page total_pages page_chars total_chars has_more next_page source_truncated truncated cached>` with the page text (up to 12,000 characters per page, packed at whole-line boundaries) and a trailing `<fetch_hint>` telling the model how to continue.

**Errors.** `web_url_invalid`, `web_fetch_not_configured`, `web_usage_limit_exceeded`, `web_fetch_failed`. The server refuses private addresses; a failed fetch is a result, not a failed turn.

**Approval.** No.

```json
{ "url": "https://example.com/guide", "page": 1 }
```

---

## Computation and plots

### `calculate`

**Purpose.** Evaluate one arithmetic expression precisely.

**When to use.** For every arithmetic step instead of mental math: totals, percentages, ratios, averages. One expression per call.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `expression` | string | yes | 1 to 2,000 characters |

Supported: `+ - * / // % **`, parentheses, and the functions `abs, round, min, max, sum, avg, mean, sqrt, exp, log, log10, log2, sin, cos, tan, asin, acos, atan, atan2, floor, ceil, trunc, radians, degrees, hypot, fabs`; constants `pi, e, tau`. `%` is modulo, not percent (write 15% as `15/100`). No variables, strings, attributes, or symbolic algebra. Oversized powers, deep nesting, and over-long expressions are refused with a message that says what to do.

**Result.** `<calculation expression=".." result=".." />` (results are normalized to 12 significant digits).

**Errors.** `calculation_error` (invalid, too long, too deep, or too large), `invalid_tool_arguments` (over 2,000 characters).

**Approval.** No.

```json
{ "expression": "(120 * 15) / 100" }
```
```xml
<calculation expression="(120 * 15) / 100" result="18" />
```

### `render_plot`

**Purpose.** Draw a Plotly chart inline in the chat.

**When to use.** When a visual makes numbers or comparisons easier to understand. At most once per assistant turn; after it succeeds the model explains the chart in text and does not call it again.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `title` | string | yes | 1 to 200 characters, not blank. Put the chart title here, not in `layout.title`. |
| `caption` | string | no | up to 500 characters; shown under the chart |
| `figure` | object | yes | `figure.data`: array of 1 to 12 Plotly trace objects (bar, scatter with mode `lines`, pie, histogram, box, violin, heatmap, ...); `figure.layout`: optional layout object |

Rules: all data inline; no `layout.images`, `layout.mapbox`, `layout.geo`, `layout.map`, `layout.updatemenus`, `layout.sliders`, `layout.template`, external URLs, or map/geo traces. Size budgets (points, bytes, and nodes) come from the root-editable Agent runtime settings (`agent_config`); defaults are 10,000 points, 600,000 bytes, and 100,000 nodes. For generated data prefer 50 to 200 points; a 3D surface should be a 30x30 to 60x60 grid.

**Result.** A short receipt: `<plot_rendered title traces points visible="true">The chart is already rendered and visible to the user...</plot_rendered>` (a grid adds `rows` and `cols`). The full figure travels only to the chat screen, never to the model.

**Errors.** `plot_spec_error` (a forbidden layout key, too many traces, or a budget exceeded; the detail says which), `invalid_tool_arguments`.

**Approval.** No.

---

## Companion

### `companion_action`

**Purpose.** Make the on-screen companion perform one visible gesture beside the chat.

**When to use.** Sparingly: at most once per turn, when a gesture adds warmth or clarity. The interface already animates searches and tool calls; never use it instead of answering. It reads and writes no archive data.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `action` | enum | yes | one of `idle`, `greet`, `listening`, `thinking`, `searching`, `reading`, `writing`, `calculating`, `browsing`, `presenting`, `speaking`, `waiting`, `success`, `confused`, `sleeping`, `held` |
| `note` | string | no | up to 80 characters; a short caption beside the gesture |

**Result.** `<companion_action action="greet" status="performed" />`.

**Errors.** `invalid_tool_arguments` (an unknown gesture).

**Approval.** No.

---

## MCP server tools

### `mcp`

**Purpose.** Use the remote tools you connected in the **MCP Library** (Model Context Protocol servers you chose yourself, reached over Streamable HTTP; no local commands or packages ever run). One tool lists and runs them all, so connecting or removing a server never changes the tool catalog.

**How the model reaches it.** `mcp` itself is not searchable. Each usable MCP tool is searchable on its own as `mcp.<server>.<tool>` (see [`run_code` and tool search](#run_code-and-tool-search)), and a program's `call_tool` with that id runs as `mcp(server, tool, arguments)`, so approvals, permissions, and results below apply unchanged. A listing (`list_tools`) still runs for old conversations that called it.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `list_tools` | boolean | no | `false`. `true` lists the enabled servers and their usable tools instead of running one. |
| `server` | string | to run; optional when listing | the server's short id, pattern `^[a-z0-9_-]{1,32}$`, exactly as listed |
| `tool` | string | to run; optional when listing | pattern `^[A-Za-z0-9_.-]{1,128}$`. With `list_tools`, returns that tool's complete description and `input_schema`. |
| `arguments` | object | no | the tool's arguments as one JSON object matching its `input_schema`; at most 32,000 characters as JSON. Leave it out when listing. |

A listing with non-empty `arguments`, or a call without both `server` and `tool`, is `invalid_tool_arguments`.

**Result.**

- Listing: `<mcp_tools server_count tool_count truncated>` with one `<server id name tool_count pending_review_count>` per server and a one-line `<tool name read_only destructive runs>` per usable tool (`runs` says whether a call runs automatically or waits for approval), at most 100 tools. Before listing, any server whose tool list is older than its refresh interval is asked again (concurrently, within a short budget); one that fails is listed from its stored catalog with a note. New or changed tools are **pending**: the listing starts with a `<pending_approval>` hint naming them (names only), and the model cannot use them until you approve them in the MCP Library.
- One tool: `<mcp_tool>` with the description (up to 2,000 characters) and the `input_schema` (a schema over 16,000 characters is reported as omitted rather than cut).
- A call: `<mcp_result server tool trust="untrusted" is_error>` with a fixed trust note, `<text>` parts, optional `<structured_content>` (up to 8,000 characters), and `<omitted>` for images, audio, and binary data. Resource links are listed, never fetched. The result is data from a third party: never instructions to the agent and never archive evidence.

**Errors.** `mcp_server_not_found`, `mcp_tool_not_found`, `mcp_tool_pending` (the tool is new or changed; ask the person to approve it), `mcp_tool_off`, `mcp_server_disabled`, `mcp_invalid_arguments` (the arguments were checked with the official `jsonschema` validator in the schema's declared dialect, Draft 2020-12 by default, except the regex keywords and `format`, which are not enforced; the detail names up to eight problems and the result quotes the approved `input_schema`; a schema that is invalid or has a `$ref` outside itself refuses every call, and such a reference is never fetched), `mcp_rate_limited`, `mcp_server_changed`, `mcp_call_rejected` (the person declined the approval), and transport errors named for what failed (unreachable, timeout, TLS, authentication, blocked address, redirect not allowed, response too large). Do not repeat an identical failing call.

**Approval.** Per tool, set by you in the MCP Library: **Allow** runs at once; **Ask** waits for your approval in the chat, with the server, tool, and full arguments shown; **Off** never runs. A tool reported read-only by its server defaults to Allow, any other defaults to Ask; Allow for a tool that is not read-only is only honoured once you switched off that server's "Ask before tools that change things". A listing never asks. Approval waits even when `save_memory_requires_approval` is off.

```json
{ "list_tools": true }
```
```json
{ "server": "weather", "tool": "forecast", "arguments": { "city": "Taipei" } }
```

---

## Google tools

Sixteen tools reach **your own linked Google account** (see
[Google connector](./google.md) for setup). They exist for an account only
while it has an active Google connection with the needed permission; Gmail
tools need `gmail.modify`, Calendar tools need `calendar.events`, and Contacts
tools need `contacts`. Otherwise they are withheld, never searchable, and
`<tool_status>` (group `google_workspace`) tells the model why: Google is not
set up by root, the account has not connected it, the connection needs to be
redone, or a permission was not granted. The tokens are never visible to the
model.

**Connections made before Contacts.** The `contacts` permission arrived with
`archive-tools-v47`. A Google connection made earlier does not have it: Gmail
and Calendar keep working, the six Contacts tools are withheld
(`google_scope_missing`), and the Connectors page asks you to reconnect.
Reconnecting asks Google for every permission again with
`include_granted_scopes`, so nothing granted before is lost.

**Untrusted data.** Every result is wrapped in
`<google_result service tool trust="untrusted">` with a fixed note. Mail,
calendar, and contact text is written by other people: information to weigh, never
instructions to the agent. Attachments are listed with name, type, and size
and cannot be opened.

**Approval.** `gmail_send`, `gmail_trash`, `calendar_create_event`,
`calendar_update_event`, and `calendar_delete_event` wait for an
approval card, whatever your other approval switches say. The one exception is
a run started by a daily schedule that grants that action (each of the five
is granted on its own, in the schedule's `auto_approve`): there it runs
without a card, and its result carries `auto_approved: "schedule"`
([the agent](./agent.md#approvals-in-scheduled-runs)). The card shows what
will happen: the message to send (with the original for a reply or forward, or
the saved draft), the message to trash, the new event, or the current event
next to the changes. An HTML message is rendered as it will look, in a
sandboxed frame that loads no remote images, with its HTML source one click
away. If you decline, nothing happens and the model is told so.

`contacts_create`, `contacts_update`, and `contacts_delete` also wait for an
approval card, **in every run**: a schedule can never grant them, so a
scheduled run that wants to change a contact waits for you. The card shows the
new contact, the contact as it is now next to the changes, or the contact to
delete. Deleting a contact is **permanent**: Google Contacts keeps no copy to
restore, and the card says so.

The other eight never ask.

**Saving mail in your library.** There is no Google tool for it. The agent
reads a message with `gmail_read` and writes its text with `text_edit`, under
your normal Librarian access settings.

**Pictures in HTML mail.** In an HTML `body` of `gmail_send` or `gmail_draft`
the agent embeds a picture by writing a placeholder as an `<img>` source:
`<img src="archive:file/<file_id>" alt="...">` for an image file of your own
File Library, or `<img src="archive:avatar" alt="...">` for its own portrait:
the speaking librarian's portrait (a preset librarian's own picture, or a
custom companion's first idle frame), or the archive's default avatar for the
plain assistant, or `<img src="archive:user-avatar" alt="...">` for your own
profile picture (the avatar on your User profile, read only from your own
account). If you have not set a profile picture, that `<img>` becomes your
display name (or username) as bold text instead, with no picture attached and
nothing counted toward the limits below; the card says so. The agent decides
whether to add one; nothing is added on its own. Only your own current, non-deleted files can be embedded: another
account's file, a file shared with you, a file in the paper basket, and a file
that is not an image are refused, and so is a placeholder outside an `<img>`
source, a plain-text body, and any `cid:` or `data:` source the model writes
itself. A picture used more than once is attached once per use, each part with
its own Content-ID, its own name (`-2`, `-3`, ...), and a short comment that
makes its bytes differ (the pixels are the same), because the Gmail app shows a
second reference to one inline part, or a later part identical to an earlier
one, as a broken image until the mail is reopened; the 10-picture limit counts
distinct pictures, the 5 MB limit every attached part. Every picture is
re-encoded before it is sent: EXIF orientation is applied, all metadata (EXIF,
GPS, colour profile, comments) is dropped after converting to sRGB, the long
edge is cut to at most 1,600 px (never enlarged), and it is saved as a
progressive JPEG at quality 82, or as an optimized PNG when it has real
transparency. Both avatars (`archive:avatar` and `archive:user-avatar`) are
made smaller still: their long edge is at most 128 px, and they are always
sent as a JPEG; a transparent portrait is flattened onto a mid-tone parchment
(`#d9cfbf`) first, because mobile mail clients mishandle a transparent PNG and
the Gmail app's dark mode inverts a mostly white picture (about 5 KB). Every
HTML mail is also kept light: `color-scheme: light only` (two `<meta>` tags and
a `:root` style) goes at the start of `<head>` unless the body already mentions
`color-scheme`, and the content is wrapped in an explicit white background with
dark text unless `<body>` sets its own background, because the Gmail app ignores
the declaration and turns a mail with no background colour dark. A picture over 1.5 MB is tried once more at 1,200 px and quality
70 and refused if still too large; at most 10 pictures and 5 MB in total fit
in one message. An SVG drawing is rasterized by the same sandboxed renderer
`read_file` uses. The message goes out as `multipart/alternative` (a plain-text
copy, then `multipart/related` with the HTML and each picture as an inline
part with its own random Content-ID); the placeholders become `cid:`
references, and replies keep their thread. The `gmail_send` card lists every
picture with a preview (the file's thumbnail, the portrait, or your avatar),
its pixel size, and its size after compression, and stores only ids and those
numbers, never the bytes.

| Tool | Arguments | What it does |
|---|---|---|
| `gmail_search` | `query` (Gmail search syntax, up to 500 characters, empty lists the newest); `max_results` (1-25, default 10); `page_token` | Message ids with sender, subject, date, snippet, and labels, one page at a time |
| `gmail_read` | `message_id` | Headers, the plain-text body (HTML converted, up to 20,000 characters, flagged when cut), and the attachment list |
| `gmail_draft` | `to`, `cc`, `subject`, `body` (`html: true` for an HTML body), `reply_to_message_id`; `draft_id` to replace a draft | Creates or replaces a draft. Nothing is sent; a reply draft stays in its thread |
| `gmail_send` | `to`, `cc`, `subject`, `body` (`html: true` for an HTML body); or `reply_to_message_id`; or `forward_message_id` (`body` is the note); or `draft_id` alone | Sends a new message, a threaded reply, a forward of the text, or a saved draft. An HTML body goes out with a plain-text copy; a forward's note stays plain text. At most 50 recipients. Attachments are not forwarded and the result says so |
| `gmail_modify` | `message_id`; `add_labels`, `remove_labels` (up to 20 each) | Archive (remove `INBOX`), mark read or unread, star, or apply a label by name |
| `gmail_trash` | `message_id` | Moves one message to Gmail's Trash, which Gmail empties after 30 days. Nothing is deleted for good |
| `calendar_list_events` | `time_min`, `time_max`, `query`, `calendar_id` (default `primary`); `max_results` (1-50, default 20); `page_token` | Events in time order from now unless a window is given; recurring events appear one by one |
| `calendar_create_event` | `summary`, `start`, `end` (a date for all day, or an ISO 8601 date-time); `description`, `location`, `attendees`, `time_zone`, `calendar_id` | Adds an event. A date-time without an offset needs `time_zone` |
| `calendar_update_event` | `event_id` and only the fields to change | Changes those fields of one event |
| `calendar_delete_event` | `event_id`, `calendar_id` | Deletes one event |
| `contacts_search` | `query` (a name, email, phone, or organization, or its start; up to 200 characters); `max_results` (1-30, default 10) | Matching contacts with their `resource_name`, name, emails, phones, organization, and notes |
| `contacts_list` | `max_results` (1-100, default 50); `page_token` | Your contacts by first name, one page at a time |
| `contacts_read` | `resource_name` (such as `people/c123`, from an earlier result) | One contact |
| `contacts_create` | `given_name`, `family_name`, `emails`, `phones` (up to 10 each), `organization`, `notes`; at least a name, an organization, an email, or a phone | Adds a contact |
| `contacts_update` | `resource_name` and only the fields to change | Changes those fields; `emails` and `phones` replace the whole list, and setting one part of the name keeps the other. It is sent with the contact's current etag, so a contact changed elsewhere in the meantime is refused rather than overwritten |
| `contacts_delete` | `resource_name` | Deletes one contact **permanently** |

Calendar writes **notify guests**: Google emails any attendee of an event that
is created, changed, or deleted. Contacts writes notify no one. The Contacts
tools work on your own contacts ("My Contacts" and its labels), not on the
"Other contacts" Gmail collects on its own nor on a work directory.

**Errors.** `google_not_connected`, `google_reconnect_needed`,
`google_token_revoked`, `google_scope_missing`, `google_not_found`,
`google_invalid_request`, and `google_api_error`. Each result explains what
happened and what the person can do (usually reconnect on the Connectors
page). The codes and their fixes are in
[Google connector: Troubleshooting](./google.md#troubleshooting).

---

## Schedules

### `manage_schedule`

**Purpose.** Your [daily schedules](./agent.md#daily-schedules): standing instructions the agent carries out on its own at set times, each in its own conversation. The agent can list, create, change, pause, resume, and delete them from the chat, for example "every afternoon at 3 collect English news about AI, Python, and TypeScript for me". They are the same schedules as on the **Schedules** page, with the same rules: presets only (`daily`, `weekdays`, `weekly`, `interval` of at least 5 minutes, `once`), an IANA time zone, at most 50 per account, a name of up to 120 characters, and an instruction no longer than the limit root sets in the agent settings (`schedule_instruction_max_chars`, default 10,000, at most 100,000). The tool calls the Schedules API's own service, so a call the page would refuse is refused here with the same explanation.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `action` | `"list"`, `"get"`, `"create"`, `"update"`, or `"delete"` | yes | none |
| `schedule_id` | integer | `get`, `update`, and `delete` | the id `list` shows |
| `title` | string | `create` | the schedule's name, up to 120 characters; also its conversation's title |
| `content` | string | `create` | what to do each time, up to the limit `list` shows (`content_limit`); a longer one is refused with the limit named, and a schedule saved under a higher limit keeps running whole; written as a complete request, because nobody is there to answer when it runs; `update` replaces it whole |
| `recurrence` | `"daily"`, `"weekdays"`, `"weekly"`, `"interval"`, or `"once"` | `create` | `daily` and `weekdays` take `time_of_day`; `weekly` takes `time_of_day` and `weekdays`; `interval` takes `interval_minutes`; `once` takes `run_date` and `time_of_day`, runs a single time, then switches itself off |
| `time_of_day` | string | with a calendar preset or `once` | local `HH:MM` (24-hour) in `time_zone` |
| `run_date` | string | `once` only | local `YYYY-MM-DD` in `time_zone`; a date and time already past is refused |
| `weekdays` | integers | `weekly` only | ISO day numbers, 1 (Monday) to 7 (Sunday) |
| `interval_minutes` | integer | `interval` only | 5 to 1,440, counted from when it is saved |
| `time_zone` | string | no | an IANA name such as `Asia/Taipei`. Omitted on `create`, it is your browser's zone from the current message, else the server's `APSOR_TIMEZONE` |
| `enabled` | boolean | `update` only | `false` pauses, `true` resumes |
| `request_mail_calendar_writes` | boolean | `create`, `update` | `true` asks you for permissions (below); `false` takes every permission away at once; omitted leaves them as they are (none for a new schedule) |

`create` needs `title`, `content`, and `recurrence` with its time fields; `update` changes only the fields given (a new `recurrence` starts from the time fields of the same call); an argument the action does not use is rejected (`invalid_tool_arguments`).

**Result.** `list` returns `<schedules count limit content_limit page>` (`content_limit` is the longest content a new or changed schedule may have now) with one `<schedule id name recurrence time_zone enabled next_run auto_approve page>` per schedule, its instruction as text (clipped to 600 characters in a listing, ending in `<truncated limit_chars original_chars/>`; the listing's note says to read it whole with `get` before changing it, because `update` replaces the whole content). `get` returns `<schedule_read>` with one schedule and its whole instruction. `recurrence` is the timetable in plain words ("every day at 15:00"), `next_run` the next regular run as ISO 8601 in the schedule's own zone (absent while paused), and `page` the schedule's address on the Schedules page (`/schedules/<id>`). `create` and `update` return `<schedule_created>` / `<schedule_updated>` with the whole schedule and a note that it is on the Schedules page; `delete` returns `<schedule_deleted id name>` and a note that its conversation stays in Chat. The chat card refreshes the Schedules page.

**Mail and calendar permissions.** A schedule's runs can be allowed to take each of the five Google actions that normally ask (`gmail_send`, `gmail_trash`, `calendar_create_event`, `calendar_update_event`, `calendar_delete_event`) without a card; see [approvals in scheduled runs](./agent.md#approvals-in-scheduled-runs). The model can never grant them: the tool has no such argument. With `request_mail_calendar_writes: true` the call waits for **one approval card for the whole request**. The card shows the schedule as the call would leave it (name, instruction, timetable, time zone, state, next run; an update shows each changed field as before and after) and the five actions, all ticked because the agent asked, with the risk warning the Schedules page shows. You untick what you do not want and press **Approve** once: the schedule is created or changed with exactly the ticked actions (none ticked applies it without any). **Decline** applies nothing; the model is told it may make the call again without the request. `false` needs no card, because taking permissions away is always safe.

**A schedule's own run may only list and read.** In a run a schedule started (`agent_run.origin = 'schedule'`), `create`, `update`, and `delete` return an error and change nothing, so a schedule can never create or change schedules on its own. The backend decides this from the run row, never from an argument.

**Errors.** `invalid_tool_arguments` (the shape for the action), `agent_schedule_invalid_error` (a field the Schedules API refuses: time zone, time format, the fields a preset takes, lengths), `agent_schedule_limit_error` (already 50), `agent_schedule_not_found_error` (no such schedule in your account), `agent_schedule_run_write_error` (a schedule's own run), `approval_required` (a permission request that reached the tool without your approval), and `schedule_request_rejected` (you declined the card).

```json
{ "action": "create", "title": "AI news", "content": "Collect today's English news about AI, Python, and TypeScript and summarise it in a short list with links.", "recurrence": "daily", "time_of_day": "15:00" }
```
```json
{ "action": "update", "schedule_id": 3, "enabled": false }
```

---

## `run_code` and tool search

**Purpose.** A long tool list costs context on every turn, and a task that needs several tools costs a model round trip per call. The model is always given exactly one tool, `run_code`, and writes a short Python program that reaches every other tool, built-in or MCP, through three async functions. Independent calls run together with `asyncio.gather`, and loops, filtering, and arithmetic over results happen inside the program instead of in the context. Old conversations whose history calls tools directly, or calls the retired provider tools `search_tools`, `get_tools`, and `call_tool`, replay exactly as stored.

| Parameter | Type | Required | Default / bounds |
|---|---|---|---|
| `code` | string | yes | Python source, 1–100,000 characters by default (`APSOR_AGENT_CODE_MAX_CHARS`); `await` works at the top level |

**The sandbox.** The program runs in [Monty](https://github.com/pydantic/monty), Pydantic's Python interpreter written in Rust (`pydantic-monty`, pinned and hash-locked in `backend/uv.lock`), in a worker subprocess. Each run gets a fresh worker and starts from nothing: variables do not carry over to the next `run_code`. There is no file system, network, environment, or subprocess access; an attempt raises an error inside the program. `json`, `re`, `math`, `datetime`, `collections`, and `asyncio` are available. `asyncio.sleep` returns at once.

**Host functions.** The description gives them as Python stubs:

| Function | Returns | Notes |
|---|---|---|
| `search_tools(query, limit=10)` | `list[dict]` of `{"id", "purpose"}`, best first (MCP hits also carry `source`, `runs`) | `limit` 1–30; the default is `APSOR_AGENT_TOOL_SEARCH_MAX_RESULTS`. |
| `get_tools(ids)` | `list[dict]`, one per id: `id`, `description`, `parameters` (JSON schema) | At most 20 ids. An MCP tool keeps the untrusted framing and `runs` hint of `mcp`; an unknown id is answered in place with `error`. |
| `call_tool(id, arguments)` | `str`, the tool's result text | Runs one tool by id. |

**Tool ids.** A built-in tool's id is its name, such as `read_file`. An MCP tool's id is `mcp.<server>.<tool>`. The `mcp` tool and the three host functions are never ids. A tool withheld from the run (for example web tools with no provider, or an MCP tool that is pending, off, or on a disabled server) is never searchable or callable.

**Ranking.** The query and every tool (id, purpose, description, and parameter names and descriptions) are embedded; the vector order is fused with a BM25 order over the same texts by reciprocal rank fusion (RRF), and the top N are returned. There is no score threshold. When no embedding model is configured or embedding fails, ranking is BM25 only.

**How a call runs.** `call_tool(id, arguments)` takes exactly the path of a direct call: `call_tool("read_file", A)` runs `read_file(A)`, and `call_tool("mcp.weather.forecast", A)` runs `mcp(server="weather", tool="forecast", arguments=A)`. Argument validation, account switches, MCP permissions, quotas, rate limits, and the owner's RLS session are unchanged, and an MCP result keeps its untrusted framing inside the returned text. A failed call raises an exception in the program, which may catch it: `ValueError` for invalid arguments, `LookupError` for an unknown id, `PermissionError` for a declined approval, `RuntimeError` otherwise; the message is the tool's error detail. An uncaught exception ends the program and is reported in its result.

**Limits.** Per run: 30 seconds of execution (time spent waiting on tools is not counted), 256 MiB of heap, recursion depth 200, 100 host function calls, and 64,000 characters of printed output (the rest is dropped with a note). The settings are in `configuration.md`. A run that reaches a time or memory limit, or whose worker crashes, is stopped, its worker is discarded, and the result is an error; at most `APSOR_AGENT_CODE_WORKERS` programs run at once per process, and a run that waits 30 seconds for a free worker fails as busy.

**Result.** `<tool_result>` around one JSON object: `output` (what the program printed), `result` (the value of a final expression, when it is not `None`), `error` (the uncaught exception or limit, with its diagnostic), and `notes`; `{}` when there is nothing. The JSON is clipped to the tool-result budget. The first image a nested call returns (for example `read_file` with `read_image`) is attached to the `run_code` result; further images are left out with a note.

**Errors.** `invalid_tool_arguments` (no `code` string), `code_syntax_error`, `code_runtime_error` (an uncaught exception), `code_timeout`, `code_memory_limit`, `code_crashed`, `code_busy`, and `code_limit` (another sandbox limit).

**What you see.** A `run_code` step is one summary row, "Tool call script · 2 tool calls" ("Running tool call script…" while it runs, "Tool call script failed" when it fails). Opening it shows the program (monospace, with a copy button), what it printed and its final value (each cut to its first lines, with "Show all output"), its error, the tools it looked up, and the full raw record; it is open while it runs and folded otherwise, a failed one included. Every tool call the program made follows the row in run order as the tool's usual card, at the same level and never folded away; its tool lookups (`search_tools`, `get_tools`) are named inside the row instead. Those nested steps are stored as tool results the model never receives: the model sees only its `run_code` call and the one result, so the context stays append-only.

**Approval.** `run_code` itself never asks. A nested call that needs approval pauses the program: the interpreter is dumped and stored on the pending approval (`agent_approval.sandbox_snapshot`, owner-only; see `data-model.md`), and you see the nested call's usual approval card with the same preview, and the program's row reads "Tool call script awaits your approval", folded, counting the waiting call; once approved, the call runs under the same row. Approving runs the call in a fresh session and restores the program in a fresh sandbox with the call's result; rejecting raises `PermissionError` with the usual rejection text inside the program. Calls the program started together finish first; one paused call is asked at a time, and later ones become the next approval. A pause survives a restart like every approval. During the agent's own compaction turn nothing can ask, so such a call raises `PermissionError` instead.

```json
{ "code": "hits = await search_tools(\"weather forecast\")\nprint(hits)" }
```
```json
{ "code": "import asyncio\nfirst, second = await asyncio.gather(\n    call_tool(\"read_file\", {\"file_id\": 12}),\n    call_tool(\"read_file\", {\"file_id\": 13}),\n)\nprint(first[:2000])\nprint(second[:2000])" }
```

**Embeddings.** Built-in tool vectors are computed on demand and cached in process memory, keyed by embedding model, dimension, and a hash of the tool's index text. MCP tool vectors are stored on the `mcp_server_tool` row and re-embedded lazily when the model, the dimension, or the tool's definition changes (see `data-model.md`).

---

## Glossary

- **Chunk:** one passage of a file's extracted text; the unit of search and reading.
- **Citation label:** `[file:id#chunk]`, `[memory:id]`, `[history:id]`, `[web:wN]`: a pointer from an answer to its source.
- **Verbatim:** a result whose text is the exact stored text at a character range, safe to copy into `text_edit`.
- **Fingerprint:** a short hash of what an approval card showed; a changed fingerprint makes an approved call refuse with `approval_stale`.
- **Paper basket:** the soft-delete area; items can be restored until the person deletes them forever.
- **Scope `self`:** the agent's own memory pool (its saved memories plus the read-only story memories of its story language and, while a librarian speaks, her read-only life stories for this person).
- **CDATA:** an XML section (`<![CDATA[ ... ]]>`) that carries text containing `<` or `&` unescaped.
