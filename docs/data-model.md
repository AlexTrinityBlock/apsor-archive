# Data Model

This page describes every table in Apsor Archive's PostgreSQL database: what it
holds, who may read or write it, and how it connects to the others. It is
written for curious readers as much as for developers, so each section starts
with the idea and then gives the exact names. The tables are defined by the
SQLAlchemy models in `backend/app/module/*/model/` and created by the Alembic
revisions in `backend/alembic/versions/`.

Related reading: [Architecture](./architecture.md) (how the pieces fit
together), [Security](./security.md) (the threat model), and
[Features](./features.md) (what the product does).

## Contents

1. [Overview](#overview)
2. [Access classes](#access-classes)
3. [How schema changes are made](#how-schema-changes-are-made)
4. [Identity and settings](#1-identity-and-settings)
5. [Archive files and folders](#2-archive-files-and-folders)
6. [Retrieval index](#3-retrieval-index)
7. [Memories and summaries](#4-memories-and-summaries)
8. [Ingestion and maintenance jobs](#5-ingestion-and-maintenance-jobs)
9. [Paper basket, sharing, and cleanup](#6-paper-basket-sharing-and-cleanup)
10. [Agent conversations](#7-agent-conversations)
11. [Agent tools and integrations](#8-agent-tools-and-integrations)
12. [Companions and librarians](#9-companions-and-librarians)
13. [Providers and global configuration](#10-providers-and-global-configuration)
14. [Glossary](#glossary)

## Overview

**What lives in the database.** PostgreSQL 17 is the single source of truth for
everything the system knows: accounts, the list of files and folders, the
searchable text pieces cut from those files, memories, the agent's
conversations, background job state, and the settings. It does **not** hold
your original files. A PDF, a photo, or a spreadsheet you upload is stored as
bytes on local disk, in a private Cloudflare R2 bucket, or in an S3-compatible
bucket (chosen per file by `file.storage_backend`). The database keeps only a
pointer to those bytes (`file.storage_key`) plus everything derived from them.
The only binary data in PostgreSQL is small: file thumbnails (at most 32 KiB
each, in `file_thumbnail.data`) and the encrypted provider keys. Valkey (a cache
and progress bus) and RabbitMQ (an optional wake-up hint for workers) are
disposable and hold no truth; see [Architecture](./architecture.md).

**One owner per private row.** Apsor Archive is built for a family or a small
team where every person has a private archive. So almost every table carries a
`user_id` column that names the single account the row belongs to. PostgreSQL
itself enforces this boundary with row-level security (RLS, explained below),
not only the application code.

**An example.** You upload `/Trips/Italy/itinerary.pdf` (30 pages). The original
bytes go to object storage under an opaque key such as
`users/<user_id>/files/ab/<32 hex characters>.pdf`. The database gets:

- one `file` row (the version, its path, size, hash, and storage key),
- one `file_ingest_job` row while a worker reads and indexes it,
- about 40 `chunk` rows (searchable passages, each with a vector embedding),
- one `file_thumbnail` row (a tiny preview).

Everything is tagged with your `user_id`, so no other account can see any of it.

**How the tables group.** The 61 application tables fall into ten groups, which
are the numbered sections below. The 62nd table, `alembic_version`, belongs to
the migration tool.

| # | Group | Tables |
|---|-------|--------|
| 1 | Identity and settings | `app_user`, `user_session`, `user_profile_card`, `frequently_used_prompt`, `librarian_access` |
| 2 | Archive files and folders | `file`, `folder`, `file_thumbnail` |
| 3 | Retrieval index | `chunk` |
| 4 | Memories and summaries | `memory`, `memory_summary` |
| 5 | Ingestion and maintenance jobs | `file_ingest_job`, `file_index_rebuild_job`, `url_download` |
| 6 | Paper basket, sharing, and cleanup | `trash_entry`, `file_share`, `storage_cleanup_run`, `storage_cleanup_notice`, `storage_cleanup_tombstone` |
| 7 | Agent conversations | `account_chat_endpoint_grant`, `agent_conversation`, `agent_entry`, `agent_run`, `agent_approval`, `chat_upload_backfill`, `agent_web_source`, `saved_question`, `agent_schedule` |
| 8 | Agent tools and integrations | `mcp_server`, `mcp_server_tool`, `mcp_lan_host`, `connector_oauth_client`, `connector_connection`, `auth_identity`, `connector_oauth_state` |
| 9 | Companions and librarians | 19 `companion*` tables |
| 10 | Providers and global configuration | `chat_provider_config`, `embedding_provider_config`, `web_search_provider_config`, `web_fetch_provider_config`, `provider_error_notice`, `agent_config`, `ingest_config`, `file_index_config`, `vector_search_config`, `system_prompt_section` |

The big picture, in one diagram:

```text
                         app_user (identity, outside RLS)
                              |  user_id on nearly every row below
   +--------------+-----------+-------------+------------------+
   |              |                         |                  |
 file/folder   memory/summary        agent_conversation    companion*
   |              |                         |
   +----> chunk <-+----- history windows ---+   (the one retrieval table,
            |                                     polymorphic by source_kind)

 Global configuration (read by all, written by root): providers, limits,
 prompt sections, companion world content, MCP LAN allowlist.
```

## Access classes

Every table belongs to exactly one access class. The class decides who can read
and write it. The classification is checked on every test run by the schema
fixture in `backend/tests/conftest.py` (`PRIVATE_TABLES`, `GLOBAL_TABLES`, and
the other lists), so a new table cannot ship without a deliberate choice.

**Row-level security in plain words.** Row-level security (RLS) is a PostgreSQL
feature that attaches a filter to a table: a query only ever sees (or can
change) the rows the filter allows, no matter what SQL the application sends.
Here the filter compares a row's `user_id` with a setting called `app.user_id`
that the application sets at the start of each database transaction. Requests
and scoped worker work run as a low-privilege, non-login database role called
`apsor_app`, and the private tables use `FORCE ROW LEVEL SECURITY` with a
default-deny stance: with no matching policy, no row is visible. Transaction-
local settings vanish at commit or rollback, so a pooled connection cannot carry
one user's identity into the next request. The session helpers live in
`backend/app/infrastructure/database/session.py`.

| Class | Tables | Who can read | Who can write |
|-------|--------|--------------|---------------|
| **Private, owner-only** | most archive, memory, job, agent, MCP, Google connection (`connector_connection`), and companion tables | the owning account | the owning account |
| **Authentication** | `app_user`, `user_session`, `auth_identity`, `connector_oauth_state` | outside RLS (see below) | the auth service and root account management |
| **Owner-read, root-write** | `account_chat_endpoint_grant` | the owning account | root only |
| **Global configuration** | provider tables, `agent_config`, `ingest_config`, `file_index_config`, `vector_search_config`, `system_prompt_section`, `provider_error_notice`, `mcp_lan_host`, `connector_oauth_client`, and the companion world tables | every signed-in request | root only |
| **Root-only** | `storage_cleanup_run` | root only | root only |
| **Admin-managed private** | `companion_account_policy`, `companion_user_config`, `companion_admin_story_override` | the owning account (read-only) | root, under the companion admin scope |
| **Audit** | `companion_admin_access_log` | root, under the companion admin scope | append-only insert by root, under the companion admin scope |

### Private owner-only tables

Every row carries `user_id bigint NOT NULL` (one exception, story memories,
below). The policy named `<table>_owner` allows `ALL` commands only when
`user_id` equals the transaction's `app.user_id`, in both the `USING` and the
`WITH CHECK` clause, so an account can neither see nor create a row for someone
else.

Parents and children are linked with **composite `(id, user_id)` foreign keys**.
For example `chunk.rebuild_job_id` is paired with `user_id` against
`file_index_rebuild_job(id, user_id)`, and `file.supersedes_file_id` is paired with `user_id` against `file(id, user_id)`.
Because the owner is part of the key, a row cannot even reference a parent that
belongs to another account, independent of RLS. Each parent therefore declares a
unique constraint such as `uq_file_id_user_id`. Deletions that should only
clear a link use PostgreSQL's column-list form, for example
`ON DELETE SET NULL (supersedes_file_id)`, so the owner column is never nulled.

An account is first disabled (`app_user.disabled_at`). Root can then delete a
disabled normal account for good (`POST /api/v1/accounts/{user_id}/delete`,
with the account's username and root's password typed again). Every foreign key
from an account's private rows to `app_user` is `ON DELETE CASCADE`, so
deleting the `app_user` row removes the whole archive in one transaction; the
stored objects (file bytes, companion frames, the avatar) are listed in that
transaction and deleted after it commits. A deletion is refused while a worker
still holds a job of the account. The two keys that name root
(`app_user.created_by_user_id` and `companion_admin_access_log.actor_user_id`)
stay `ON DELETE RESTRICT`, and the root account cannot be deleted.

### Authentication tables outside RLS

`app_user`, `user_session`, `auth_identity`, and `connector_oauth_state` deliberately have no RLS. Signing in has to look up
a username and then a session cookie before any user context exists, so the
database cannot yet know "who is asking". These tables hold identity rather than
archive content. A session stores only the SHA-256 hash of its cookie token, and a pending Google sign-in stores only the hash of its `state`. The
code paths that touch these tables are small and live in the auth module.

### Global configuration tables

Settings shared by the whole deployment (provider endpoints, runtime limits,
prompt sections, companion world text) are not owned by an account. Each table
has two policies: `<table>_read` lets any request read, and `<table>_root_write`
lets only a transaction whose `app.user_role` is `root` write. Normal accounts
can therefore read the settings that shape their own experience but never change
them. API keys in these tables are encrypted at rest and never returned in
plaintext.

### The root-only table

`storage_cleanup_run` has a single `storage_cleanup_run_root` policy that
requires `app.user_role = 'root'` for every command. It is the audit ledger of
administrator storage cleanups and holds per-account counts only, never a file
name, path, or content. See [section 6](#6-paper-basket-sharing-and-cleanup).

### Shared story-memory rows (`user_id IS NULL`)

The librarians have a shared story that every account can read. Those rows live
in the same `memory` and `chunk` tables but have **no owner**:
`user_id IS NULL`. Check constraints tie the two facts together
(`memory.story_global`: `(subject = 'story') = (user_id IS NULL)`, and the same
rule on `chunk` for `source_kind = 'story_memory'`). Extra policies
(`memory_story_read`, `chunk_story_read`) let any
signed-in account `SELECT` only ownerless rows, and `*_story_root_write` lets
only root write them. The owner policies still cover everything else, so an
account's own rows never become ownerless and a story row is never writable by
a normal account.

### Life stories and the companion admin scope (`subject = 'life_story'`)

A life story a librarian wrote for an account is that account's own `memory`
row with `subject = 'life_story'`: it always has an owner, so the owner policy
covers it like any private row. This is the third owner-approved shared
exception, after `file_share` and the story memories: **the companion admin
scope, `subject='life_story'` only, read and update, logged**. Two extra
policies on `memory`, `memory_life_story_admin_read` (`SELECT`) and
`memory_life_story_admin_update` (`UPDATE`, the same clause in `USING` and
`WITH CHECK`), apply only when `app.user_role = 'root'`,
`app.admin_scope = 'companion'`, and `subject = 'life_story'`. They never match
a `user`, `agent`, or `story` row, there is no insert or delete policy (root's
delete is a soft delete that sets `deleted_at`), and there is none on `chunk`:
root can read and edit a life story's text but never its windows or
embeddings. Two row triggers hold in every session, the migration role's
included. `memory_identity_fixed` (BEFORE UPDATE) refuses any change of
`user_id` or `subject`, so no memory moves to another owner or subject.
`memory_life_story_guard` (BEFORE INSERT, UPDATE, DELETE) refuses every write
to a life story except by the companion pipeline's writer, which sets the
transaction-local `app.life_story_writer = 'worker'` (only
`LifeStoryMemoryRepository`, in the owner's session), and except an update
under the companion admin scope that changes only `title`, `content`,
`updated_at`, and `deleted_at`. The owner, the agent, and root outside that
scope are refused (`life_story_read_only`). Removing a soft-deleted story's
memory and re-cutting its windows after an edit run as `sync`
jobs in `companion_story_job`, which the worker carries out in the owner's own
session. Every full-text read and every edit is appended to
`companion_admin_access_log`.

### Read-only file sharing (`file_share` and the recipient scope)

An owner may share one file or one folder subtree, read-only, with a named
account. The grant is a `file_share` row. A recipient reads the shared rows only
through the shared-with-me service, which sets the transaction setting
`app.share_scope = 'recipient'` for its own statements
(`share_recipient_scope` in `session.py`). Only then do three `SELECT`-only
policies apply: `file_share_read` on `file`, `folder_share_read` on `folder`,
and `chunk_share_read` on `chunk`. The last one (owner decision, 2026-12-07)
makes shared files searchable by their recipient: it admits only current,
non-staged `source_kind = 'file'` chunks of a current, non-deleted file that an
active share covers, and it and `file_share_read` share the one predicate
function `file_share_covers(owner, file_id, path)`. Embeddings live on `chunk`,
so no other table is involved. No other table has a share policy, so the
timeline, memories, summaries, conversation history, and conversations never
expose another account's rows.
`file_share` itself has an owner policy plus `file_share_recipient_read` so a
recipient can see the grants addressed to them.

### The companion admin scope

Root may configure the companion feature for each account, which needs to touch
rows that belong to those accounts. Under `/api/v1/admin/companions` the root
transaction also carries `app.admin_scope = 'companion'`
(`apply_admin_scope`, which refuses unless the role is already `root`, so an
impersonated session can never open it). That scope opens extra policies named
`<table>_companion_admin` on the companion tables only: `companion_bond`,
`companion_story`, `companion_story_job`, `companion_generated_story` (all
commands), `companion` and `companion_preference` (read, so root can see custom
companion names), and the admin-managed tables. On `memory` it opens only the
life-story rows (read and update, see above); it opens no other archive table
and no chunk. Every full-text read of a life story and every per-account companion
change is appended to `companion_admin_access_log`, and the account's Companion
page says so.

### Impersonation

Root can deliberately sign in as another account to help with a problem. That is
a trusted-recovery feature, not an RLS exception: root starts a *marked* session
(`user_session.impersonator_user_id` is set to root's id), and from then on the
**target's role and `user_id`** drive every authorization decision, so the
session sees exactly what that account sees and cannot open admin scopes.
Returning to root requires root's password again. Impersonation is visible to
the person using it. Root is the highest-trust credential in the deployment;
RLS describes how accounts are separated from each other in normal operation,
and it should not be read as protection against a malicious root.

### Worker sessions

Background workers need to find work across all accounts (the next queued job,
a job whose lease expired). They do that with a privileged maintenance session
that returns only ids, then switch to the job owner's scoped session to do the
real work. The maintenance session never reads or changes another owner's
private content. See `maintenance_session` in `session.py`.

## How schema changes are made

The schema is versioned with **Alembic**. The migration tool creates one extra
table, `alembic_version`, holding a single row with the id of the latest
applied revision; it is bookkeeping, not application data. A change to a model
is incomplete until a revision in `backend/alembic/versions/` makes the same
change (there are about 90 revisions today, applied in a single chain).
Revisions carry the row-level-security roles, grants, and policies as well as
columns and indexes. A new private table needs `user_id`, owner-safe composite
foreign keys, an RLS policy, grants for `apsor_app`, and an entry in the test
fixture's table classification; a new global configuration table needs
read-all and root-write policies. The test suite runs the whole Alembic chain
against a disposable database and verifies the policies, but upgrade and
downgrade should also be tried against a development database. See
[Development](./development.md).

---

## 1. Identity and settings

*Who the accounts are, how they sign in, and each person's own preferences.*

```text
app_user 1 ---- * user_session          (cookie sessions, optional impersonator)
   |  1 ---- * user_profile_card
   |  1 ---- * frequently_used_prompt
   |  1 ---- 0..1 librarian_access
   *----> chat_provider_config           (four endpoint slots, see section 10)
```

### `app_user`

- **Purpose:** one row per account; also the account's quotas, usage counters, AI
  endpoint assignments, and avatar reference.
- **Access:** authentication table, outside RLS. Root manages accounts through
  the API.
- **Important columns:**
  - `username` (unique, up to 64 characters, immutable), `display_name`
    (1 to 80 characters), `password_hash`, `role` (`root` or `user`).
  - Lifecycle: `is_active`, `disabled_at` (a check ties them together: active
    means no `disabled_at`), `must_change_password`, `password_changed_at`,
    `created_by_user_id`, `last_login_at`.
  - `story_locale` (`en`, `zh-TW`, or `zh-CN`): the language of the librarians'
    story this account reads.
  - Usage counters: `prompt_tokens`, `completion_tokens`, `total_tokens`,
    `cached_tokens`, `api_calls`, `agent_turns`, `embedding_characters`,
    `web_search_calls`, `web_fetch_calls`, `last_agent_activity_at` (all
    non-negative).
  - Quotas per category (`chat`, `embedding`, `web_search`, `web_fetch`):
    `*_enabled`, `*_granted` (NULL means unlimited), and
    `*_used_before_reset`, the lifetime counter captured at the last admin
    reset, so the current cycle is lifetime minus that value.
  - AI endpoint slots: `chat_provider_config_id` (primary),
    `aux_provider_config_id` (auxiliary), `chat_backup_provider_config_id`,
    `aux_backup_provider_config_id`, `schedule_provider_config_id` (the
    schedule slot), and `schedule_backup_provider_config_id`, plus `chat_compaction_threshold_tokens`
    (1,000 to 1,000,000). An account stores endpoint ids only, never a model, an
    effort, or a key. A NULL auxiliary or schedule slot inherits the primary (a NULL
    schedule backup inherits the primary backup only while the schedule slot
    inherits); deleting an
    endpoint sets the slots that named it to NULL (`ON DELETE SET NULL`).
  - Avatar: `avatar_storage_backend`, `avatar_storage_key`, `avatar_sha256`,
    `avatar_updated_at`, all set together or all NULL.
- **Invariants:** exactly one root, enforced by the partial unique index
  `uq_app_user_single_root` (`role` where `role = 'root'`). Accounts are disabled,
  not deleted.
- **Links:** parent of nearly every other table through `user_id`; it references
  `chat_provider_config` (the one schema edge from the auth slice into the
  knowledge slice) and itself (`created_by_user_id`).

### `user_session`

- **Purpose:** one browser sign-in.
- **Access:** authentication table, outside RLS.
- **Columns:** `token_hash` (SHA-256 of the cookie token, unique; the token itself
  is never stored), `user_id`, `impersonator_user_id` (set only on a marked
  impersonation session), `created_at`, `expires_at`, `last_seen_at`.
- **Links:** `user_id` and `impersonator_user_id` both reference `app_user`
  (`ON DELETE CASCADE`).

### `user_profile_card`

- **Purpose:** short ordered cards ("About me", "How I like answers") that
  describe the account to the agent. The full set is frozen into a new
  conversation as the `user_profile` section.
- **Access:** owner only.
- **Columns:** `title` (1 to 120 characters), `content` (1 to 2000), `sort_order`
  (non-negative).
- **Links:** `user_id` references `app_user` (`CASCADE`).

### `frequently_used_prompt`

- **Purpose:** the account's shortcuts shown on the empty chat page.
- **Access:** owner only.
- **Columns:** `title` (1 to 80), `prompt_text` (1 to 4000), `sort_order`. The
  service caps an account at 20 rows (`MAX_FREQUENT_PROMPTS`). The id is a
  `GENERATED BY DEFAULT AS IDENTITY` value that PostgreSQL never reuses, so a
  stale browser tab cannot edit a newly created prompt by accident.

### `librarian_access`

- **Purpose:** the account's "ask me first" switches for the librarian's library
  changes.
- **Access:** owner only; root has no cross-account view.
- **Columns:** `user_id` (primary key, so at most one row per account),
  `ask_before_write`, `ask_before_move`, `ask_before_trash` (all default false).
  A missing row means every switch is off. The switches decide only whether the
  librarian asks the person first or acts automatically; the librarian can do
  all three kinds of change either way.

---

## 2. Archive files and folders

*The library: which files exist, where they sit, and where their bytes are.*

```text
folder (tree, parent_id)         file (one row per version)
   path "/Trips/Italy"   ...     raw_file_path "/Trips/Italy/itinerary.pdf"
                                    |  supersedes_file_id -> older version
                                    |  1 ---- 0..1 file_thumbnail
                                    |  trash_entry_id -> trash_entry (section 6)
```

### `file`

- **Purpose:** one row per stored **version** of a file in the library.
- **Access:** owner only, plus a read-only `file_share_read` policy for share
  recipients under the recipient scope (only current, non-deleted shared rows).
- **Important columns:**
  - Identity and place: `raw_file_path` (the visible path), `file_name`,
    `extension`, `mime_type`, `size_bytes`, `content_hash` (SHA-256 hex).
  - Bytes: `storage_key` and `storage_backend` (`local`, `r2`, or `s3`). The key is
    opaque (`users/<user_id>/files/<2 hex>/<32 hex><ext>`, built by
    `FileService.new_storage_key`), so moving or renaming a file changes only
    `raw_file_path`, never the bytes. A check requires `storage_key` and
    `storage_backend` to be both set or both NULL.
  - Versioning: `version` (at least 1), `supersedes_file_id` (previous version),
    `is_current`, `deleted_at` (soft delete), `trash_entry_id`.
  - Derived: `ai_summary`, `ai_tags`, `document_type`, `extraction_method`,
    `total_chunks`.
  - Indexing state: `chunk_profile` (the shape the current chunks were cut
    with: `windows:256:32:w1`; any other value marks a file cut before the
    windows, out of date until a rebuild re-cuts it), `page_index_version` (NULL means the chunks predate page
    numbers), `staging_token` (set while a worker's not-yet-published version
    waits; it fences retries and stale workers).
  - Vision: `vision_prompt_sha256`, `vision_prompt_mode` (`image` or
    `document`), `vision_description_language`, recording how an image or scanned
    document was described.
- **Invariants:** a partial unique index `uq_file_current_path` allows **only one
  current, non-deleted version per `(user_id, raw_file_path)`**. Re-uploading a
  path inserts a new row and marks the old one non-current; ids are never reused,
  even after soft deletion. `trash_entry_id` may be set only while `deleted_at`
  is set. A trigram index on `raw_file_path` supports path search.
- **Links:** `supersedes_file_id` to another `file` (`SET NULL`);
  `trash_entry_id` to `trash_entry`; children are `file_thumbnail`, `chunk` (by
  `source_kind = 'file'`), `file_ingest_job`, and `file_share`.

### `folder`

- **Purpose:** explicit folder records so empty folders, folder identity, and
  folder moves do not depend on a file existing. File leaves are not stored
  here; their place is `file.raw_file_path`.
- **Access:** owner only, plus `folder_share_read` for recipients of a folder
  share.
- **Columns:** `parent_id`, `path`, `name`, `depth` (at least 1),
  `system_role` (NULL, `chat_upload` for the account's chat-upload folder, or
  `downloads` for its Downloads folder).
- **Invariants:** `(user_id, path)` is unique. The parent link is the composite
  `(parent_id, user_id)` and cascades on delete. At most one folder per account
  has a given `system_role` (partial unique index); a system folder is
  found by its role, never by its name. Both sit at the root with a fixed
  canonical `path` (`/Chat uploads`, `/Downloads`) and cannot be renamed,
  moved, or deleted (`409 system_folder_locked`); the interface shows their
  names in the reader's language.

### `file_thumbnail`

- **Purpose:** one tiny preview image per file version.
- **Access:** owner only.
- **Columns:** `file_id` (primary key), `status` (`ready`, `none`, or `failed`),
  `data` (WebP bytes, at most 32,768, loaded only on demand), `width` and
  `height` (1 to 512), `sha256`, `generator_version`, `error_code`, `attempts`.
  A check requires data, hash, and size to be present exactly when the status is
  `ready`.
- **Links:** composite `(file_id, user_id)` to `file`, `ON DELETE CASCADE`, so
  discarding a staged file removes its thumbnail.

---

## 3. Retrieval index

*How the system finds the right passage: one table of text pieces, each with a
vector.*

A **chunk** is a short passage cut from a source (a 30-page PDF becomes roughly
40 chunks), stored with a **vector embedding** (a list of numbers capturing its
meaning) for similarity search. **BM25** is a classic keyword ranking formula; it is not
stored anywhere: a search first takes the closest chunks by vector, then scores
only those candidates with BM25 in memory and fuses the two orders. The
mechanics are explained in [Architecture](./architecture.md).

```text
file ------------\
memory ----------+--> chunk (source_kind, source_id, chunk_index)
memory_summary --/        ^
agent_entry (history) ----+     ownerless rows (user_id NULL) = story memories
```

### `chunk`

- **Purpose:** the single, polymorphic table of everything searchable. Source
  details stay in the source's own table and are joined by
  `(source_kind, source_id)`.
- **Access:** owner only; ownerless `story_memory` rows are readable by every
  signed-in account and writable only by root. No admin scope opens a chunk;
  under the recipient share scope, `chunk_share_read` lets a share recipient
  read (never write) the current file chunks of files shared with them.
- **Important columns:**
  - `source_kind`: `file`, `memory`, `summary`, `history` (a past conversation
    message; `source_id` is the immutable `agent_entry` id and the content is one
    256-character window), `agent_memory`, `story_memory`, or `life_story`
    (the windows of a published life story, written by the worker in the
    owner's session). Archive searches
    list their kinds and filter their owner, so the agent's own pool never leaks
    into archive results.
  - `chunk_index` (at least 1), `content` (never rewritten), `context` (file
    chunks only: a short model-written note that situates the passage in its
    document; the embedding and the index terms are built from context plus content),
    `char_count`, `token_count` (the number of index terms; it is no longer a BM25
    statistic, because BM25 is computed in memory over the vector candidates).
  - `char_start` and `char_end`: the half-open range of the file's normalized
    text the chunk covers, used for verbatim reads. Both NULL for chunks written
    before ranges were recorded; a backfill (`chunk_range_backfill`) fills them
    in.
  - `page_start` and `page_end`: the 1-based page span (PDF page, slide, or
    DOCX page) or both NULL.
  - `embedding` (pgvector `halfvec`, untyped dimension because a provider
    change can leave rows of several sizes; the only vector column, holding the
    L2-normalized embedding rounded to fp16 by the `UnitHalfVector` column type on
    every write, about 2 bytes per dimension), `embedding_model`, `embedding_failures`
    (per-chunk failures only; a NULL embedding below the retry limit is still
    pending).
  - `is_current` (older versions' chunks are non-current), `rebuild_job_id`
    (set only while a file-index rebuild stages the row).
- **Invariants:** unique `(user_id, source_kind, source_id, chunk_index)` among
  current rows; `context` only on file chunks; `(source_kind = 'story_memory') =
  (user_id IS NULL)`; a staged rebuild row must be a non-current file chunk.
  Vector reads compare only rows of the active `embedding_model` and its
  dimension.
- **Links:** `rebuild_job_id` (with `user_id`) to `file_index_rebuild_job`
  (`CASCADE`).
- **Indexes:** `ix_chunk_user_current_kind_cover` serves the owner's
  current-chunk count. The former `chunk_ngram` inverted table (BM25 term
  frequencies) was dropped by migration `f3a8c1e6b2d9`; its downgrade
  recreates it empty. In `hnsw` mode the worker keeps one partial HNSW
  expression index `ix_chunk_embedding_hnsw_<dimension>_<hash>` on
  `(embedding::halfvec(N)) halfvec_ip_ops` `WHERE embedding_model = '<model>'
  AND vector_dims(embedding) = N`; the name hashes the model, dimension, `m`,
  and `ef_construction`. It is created and dropped only by the worker, never by
  a migration (the downgrade of `bff9e9e9f736` drops any that exist).

---

## 4. Memories and summaries

*What the person (and the librarians) remember, in a timeline.*

A **memory** is a short note about something that happened or matters, with a
time. Memories are never silently overwritten: a change creates a new memory
that *supersedes* the old one, and the old one is deprecated but kept.

```text
memory (subject = user | agent | story | life_story)
   |  supersedes_ids[] / superseded_by_id  (linear history)
   +--> chunk (source_kind = memory | agent_memory | story_memory | life_story)
memory_summary --source_memory_ids[]--> memory ... --> chunk (source_kind = summary)
```

### `memory`

- **Purpose:** the one memory table. `subject` says whose memory a row is:
  `user` (the person's archive memories), `agent` (the account's own agent
  memories, private, shared by every librarian and the plain assistant of that
  account), and `story` (the librarians' central story: global rows with a
  `locale`, readable by every account of that story language, written only by
  root), and `life_story` (a life story a librarian wrote for this account:
  an owner row with a `locale`, its metadata in `companion_generated_story`).
- **Access:** owner only for `user`, `agent`, and `life_story` rows. `story`
  rows are ownerless (`user_id IS NULL`): readable by every signed-in account
  (`memory_story_read`), writable only by root (`memory_story_root_write`).
  Root under the companion admin scope may also read and update `life_story`
  rows (`memory_life_story_admin_read`, `memory_life_story_admin_update`).
  Users and the agent can never change a story memory or a life story
  (`story_memory_read_only`, `life_story_read_only`); the agent reads a life
  story only while the librarian who wrote it speaks, and only while it is
  published.
- **Columns:** `title` (1 to 120), `content`, `memory_time` (when it happened),
  `source` (`manual`, `ai`, or `import`), `status` (`active` or `deprecated`),
  `supersedes_ids` (array), `superseded_by_id`, `deprecated_at`,
  `deprecated_reason` (up to 500 characters), `subject`, `locale` (story and
  life-story rows only), `deleted_at` (soft delete).
- **Invariants:** a deprecated row needs a successor or a `deprecated_at`
  (`deprecated_has_provenance`); `locale` is set exactly for story and
  life-story rows; a story
  row has no owner; one live story memory per `(locale, title)`. Only the
  deprecated memory's search chunk goes non-current, the row and its text stay,
  so the whole chain can still be read.
- **Links:** `(superseded_by_id, user_id)` to `memory` (`SET NULL
  (superseded_by_id)`); its text is indexed in `chunk` with `source_kind`
  `memory`, `agent_memory`, `story_memory`, or `life_story`. A partial index,
  `ix_memory_life_story_user`, serves an account's live life stories.

### `memory_summary`

- **Purpose:** a narrative summary of a stretch of the memory timeline.
- **Access:** owner only.
- **Columns:** `content`, `period_start`, `period_end`, `memory_count`,
  `source_memory_ids` (array), `themes` (array), `generator` (default
  `extractive`), `model`.
- **Links:** its text is indexed in `chunk` with `source_kind = 'summary'`.
  `source_memory_ids` is a plain array (GIN-indexed), not a foreign key.

---

## 5. Ingestion and maintenance jobs

*Durable, restartable background work, so a crash never loses an upload.*

A job row is a queue entry, a progress ledger, and a crash-recovery record in
one. RabbitMQ may nudge a worker awake, but these tables are the only ledger.
Large payloads are never stored in them: an upload's bytes stay in object
storage, and a re-ingest job points at the existing file.

```text
file_ingest_job --file_id--> file (the staged/published version)
              \--source_file_id--> file (re-ingest source)
file_index_rebuild_job <--rebuild_job_id-- chunk (staged chunks, not current)
```

### `file_ingest_job`

- **Purpose:** one durable ingestion attempt for a path: parse, chunk, embed,
  summarize, publish.
- **Access:** owner only.
- **Important columns:**
  - `source_kind`: `upload`, `text` (direct text written by the agent or API),
    or `reingest` (re-extract an existing file); `reingest_mode` (`vision` or
    `pages`, re-ingest jobs only; NULL means `vision`).
  - `path`, `file_name`, `mime_type`, `size_bytes`, `storage_key` and
    `storage_backend` (both NULL for re-ingest), `occurred_at`.
  - `status`: `queued`, `parsing`, `chunking`, `embedding`, `summarizing`, `ready`,
    or `failed`; `stage` (the sentence shown beside the progress bar),
    `progress_pct` (0 to 100), `stage_done`/`stage_total`/`stage_unit`,
    `chunks_total`, `chunks_contextualized` (NULL when contextual retrieval never runs), `chunks_embedded`, bounded `error_code`/`error_detail`.
  - `attempts` (incremented per claim, so retries stay bounded), `started_at`,
    `finished_at`.
  - Fences: `attempt_token` (a fresh value per claim; every write of a running
    attempt must still carry it, so a worker that lost its lease cannot change
    the job or its file), `base_file_id` and `base_known` (the current file at
    the path when the job was queued; the job publishes only if that is still
    true), `target_file_id` (the file id a text job reserved so the agent can read the
    new file before the worker creates its row).
- **Invariants:** only **one active job per `(user_id, path)`** (a partial unique
  index over the five in-progress statuses); at most one active re-ingest per
  source file; a re-ingest job must have a source file and no storage key.
- **Links:** `(file_id, user_id)` to `file` (`CASCADE`); `(source_file_id,
  user_id)` to `file` (`RESTRICT`). The file and its chunks become current only
  when the job publishes them.

### `file_index_rebuild_job`

- **Purpose:** re-cut an account's current files into the archive's windows,
  run by the worker, for example for files cut before the windows existed.
- **Access:** owner only (a request may be made by the owner, by root on the
  owner's behalf, or by the worker's automatic re-index, recorded in
  `requested_by`: `self`, `root`, or `system`; a `system` job carries the old
  contexts and makes no model calls).
- **Columns:** `status` (`queued`, `running`, `paused`, `cancelling`, `cancelled`,
  `completed`, `failed`), `scope` (`outdated` or `all`),
  `cancel_requested`, `cursor_file_id` (resume point), counters (`files_total`,
  `files_done`, `files_skipped`, `chunks_written`, `contexts_generated`,
  `contexts_missing`), `estimate` (JSON), `error_code`, `attempts`,
  `lease_until`, and timestamps.
- **Invariants:** one active rebuild (`queued`, `running`, `paused`, or
  `cancelling`) per account. While running, new chunks are staged with
  `is_current = false` and this job's id so searches ignore them.
- **Links:** parent of staged `chunk` rows through `(rebuild_job_id, user_id)`.

### `url_download`

- **Purpose:** one download the agent's `download_url` tool queued: the worker
  fetches a public URL, streams it into storage, and hands it to an ordinary
  upload ingest job.
- **Access:** owner only (`url_download_owner`). The worker claims and recovers
  rows in the maintenance session (ids and a fence token only) and does all
  other work in the owner's session.
- **Columns:** `url` (as requested, at most 2,048 characters), `final_url`
  (after redirects), `folder_path`, `requested_file_name`, `file_name`,
  `target_path`, `status` (`queued`, `downloading`, `ingesting`, `ready`,
  `failed`, `canceled`), `bytes_done`, `bytes_total` (NULL when the size is
  unknown), `bytes_per_second`, `mime_type`, `storage_key` / `storage_backend`
  (set together, only while a partial object exists; cleared when the ingest
  job takes the bytes over), `ingest_job_id` and `file_id` (plain ids of the
  ingest job and the reserved file, without foreign keys, so a later delete
  never blocks), `error_code` / `error_detail`, `cancel_requested`,
  `attempts`, `attempt_token` and `lease_expires_at` (the fence of a running
  attempt), `wake_agent` and `origin_run_id` (the agent run whose tool call
  queued it, a plain id without a foreign key; set only while wake-ups are on),
  and timestamps.
- **Invariants:** every write of a running attempt carries its
  `attempt_token`; an expired lease is requeued at most three claims in all,
  then failed. A failed or canceled download keeps no stored object.
- **Links:** `user_id` to `app_user` and `(conversation_id, user_id)` to
  `agent_conversation`, both `ON DELETE CASCADE`. Account deletion lists
  `storage_key` with the other stored objects and waits while a download holds
  a live lease.

---

## 6. Paper basket, sharing, and cleanup

*Safe deletion, read-only sharing, and administrator storage housekeeping.*

Deleting from the library is a **soft delete**: the file keeps its bytes, chunks,
and history and goes to the paper basket (`trash_entry`), so it can be restored.
The administrator can later empty baskets or prune old versions, but only
through a tightly limited process that leaves a notice behind.

```text
file.trash_entry_id --> trash_entry
file_share (owner -> recipient) --> file | folder
storage_cleanup_run (root only) --run_id--> storage_cleanup_notice, storage_cleanup_tombstone
```

### `trash_entry`

- **Purpose:** one item in the paper basket: a deleted file, or a deleted folder
  with everything inside it. The same path deleted twice is two entries.
- **Access:** owner only.
- **Columns:** `kind` (`file` or `folder`), `name`, `original_path`, `parent_path`,
  `folder_paths` (folder entries only: every subfolder below the root, including
  empty ones, so restore can recreate them), `file_count`, `folder_count`,
  `size_bytes` (what the entry still holds; restoring one file from a folder
  entry lowers these), `deleted_by` (`user` or `agent`), `conversation_id` (the
  conversation whose agent moved it, agent deletions only), `deleted_at`,
  `modified_at` (required: the "Date modified" the Library showed just before
  the deletion, the file's `updated_at`, or for a folder the newest `updated_at`
  among its files; rows that existed before the column carry a backfilled
  approximation, never later than `deleted_at`).
- **Indexes:** `(user_id, deleted_at, id)` and `(user_id, lower(name), id)` serve
  the paper basket table's default and name sorts with the keyset cursor.
- **Links:** the entry's files point back through `file.trash_entry_id`;
  `(conversation_id, user_id)` to `agent_conversation` (`SET NULL`, added by the
  migration so the knowledge models do not depend on the agent slice).

### `file_share`

- **Purpose:** a read-only grant of one file or one folder subtree from an owner
  to another account.
- **Access:** the owner manages it (`file_share_owner`); the recipient may read
  rows addressed to them (`file_share_recipient_read`). The recipient reads the
  shared files and folders themselves only through the recipient scope described
  above.
- **Columns:** `user_id` (the owner), `recipient_user_id`, `item_kind` (`file` or
  `folder`), `file_id` or `folder_id` (exactly the one that matches the kind),
  `folder_path` (mirrors the shared folder's path, kept current by the
  `trg_folder_share_path` trigger so the folder policy never reads `folder`
  itself), `permission` (the only value is `read`). A file share follows the file
  to its newest version through the `trg_file_share_version` trigger.
- **Invariants:** an account cannot share with itself; unique per owner, item, and
  recipient.
- **Links:** `(file_id, user_id)` to `file` and `(folder_id, user_id)` to
  `folder` (`CASCADE`); `recipient_user_id` to `app_user`.

### `storage_cleanup_run`

- **Purpose:** the root-requested cleanup job and its audit record: empty paper
  baskets, or prune old non-current file versions, for one account or all.
- **Access:** root only. The worker claims it in a root system session.
- **Columns:** `requested_by_user_id`, `requested_by_username`, `action`
  (`empty_basket` or `prune_versions`), `target_user_id` (NULL means every
  account), `older_than_days` (0 to 36,500), `keep_versions` (0 to 1,000, prune
  only), `as_of`, `cutoff_at`, `status` (`queued`, `running`, `completed`,
  `failed`), `preview` and `results` (JSON lists of per-account counts only),
  `targets` (the entry or file ids counted when the run started, keyed by
  account; the worker removes only these, so a run never removes more than it
  showed), progress counters, `error_code`, `attempts`, `lease_until`.
- **Invariants:** one queued or running cleanup at a time. A run whose worker
  vanished three times is failed, not requeued. It never stores a file name,
  path, or content.
- **Links:** `requested_by_user_id` and `target_user_id` to `app_user` (`SET
  NULL`); referenced by the notice and tombstone tables.

### `storage_cleanup_notice`

- **Purpose:** tells an account what an administrator's cleanup removed from its
  archive ("An administrator cleared N items on a date").
- **Access:** owner only.
- **Columns:** `run_id`, `action`, `items`, `files`, `bytes`, `dismissed_at`.
- **Invariants:** one notice per run and account, accumulated in the same
  transaction as each purge batch; unique `(run_id, user_id)`.
- **Links:** `run_id` to `storage_cleanup_run` (`SET NULL`).

### `storage_cleanup_tombstone`

- **Purpose:** one row per file version a prune removed, so an old link answers
  "this version was cleaned up" (`file_version_cleaned_up`) instead of a plain
  not-found.
- **Access:** owner only.
- **Columns:** `(user_id, file_id)` primary key, `run_id`, `created_at`. It is
  written in the same transaction as the removal.
- **Links:** `run_id` to `storage_cleanup_run` (`SET NULL`). A prune never
  touches a current version, a basket item, or a story memory.

---

## 7. Agent conversations

*The persistent agent's transcript, its runs, and the approvals it waits for.*

A conversation is an **append-only log**: entries are never edited. A correction
is a new entry that points back at the one it replaces. This keeps the history
auditable and keeps the model's context stable (see
[Architecture](./architecture.md) on the KV cache). A *run* is one submission
of a user message and the model work that answers it. It is stored separately
from the request, so a run survives a closed browser tab and a process restart.

```text
agent_conversation 1 --- * agent_entry (immutable log)
        |  1 --- * agent_run  --user_entry_id--> agent_entry
        |  1 --- * agent_approval (pending decisions, resume a waiting run)
        |  1 --- * agent_web_source (cited web pages)
        *<-- saved_question.conversation_id
        *<-- agent_schedule.conversation_id (one schedule's conversation)
agent_schedule 1 --- * agent_run.schedule_id (runs the schedule started)
```

### `agent_conversation`

- **Purpose:** the scope of one conversation plus its editable metadata. The
  prompt and tools live in the entries, not here.
- **Access:** owner only.
- **Columns:** `title`, `provider` and `model` (what answered), `provider_session_id`
  (a UUID, unique per account), `status` (`active` or `archived`),
  `parent_conversation_id` and `fork_at_entry_id` (set when a conversation is
  forked from another), `last_entry_at`, `archived_at`, `deleted_at` (soft), `seen_at` (when the
  person last opened it) and `background_activity_at` (a headless run settled
  or a wake-up notice was appended; the API's `unread` is true while it is newer
  than `seen_at`), and `chat_provider_config_id` (the chosen AI endpoint, nullable;
  NULL follows the slot; a schedule's conversation reads its choice from
  `agent_schedule`, and `ON DELETE SET NULL` clears it with the endpoint).
- **Links:** the parent link and the fork entry link are composite
  `(id, user_id)` references that use `SET NULL (column)`.

### `agent_entry`

- **Purpose:** one immutable transcript event.
- **Access:** owner only.
- **Columns:** `conversation_id`, `kind` (one of `pi.user`, `pi.assistant`,
  `pi.tool-result`, `pi.page-context`, `pi.system`, `pi.reset`,
  `pi.compaction`, `pi.full-summary`, `pi.compaction-request`, `ui.notice`),
  `model` (JSON: exactly what the provider sees; required for the message
  kinds), `data` (JSON for the interface and diagnostics, never sent to the
  provider), `head_entry_id` and `edits` (how a correction points at what it
  corrects), `by_run_id`, and `commit_seq` (from the `agent_commit_seq` sequence;
  entries written in one transaction share a value). Page snapshots are
  `pi.page-context` entries in this same log, not a separate table.
- **Invariants:** a `pi.tool-result` must carry a `tool_call_id`, except a
  step of a `run_code` program: its `model` is empty (the provider never
  receives it) and its `data` names the `run_code` call (`parent_call_id`)
  and its own id (`call_id`, `<parent>#<n>`).
- **Links:** composite `(conversation_id, user_id)` to `agent_conversation`
  (`CASCADE`); `by_run_id` to `agent_run` (`SET NULL`). `chunk` rows with
  `source_kind = 'history'` index its text.

### `agent_run`

- **Purpose:** durable operational state of one submission.
- **Access:** owner only.
- **Columns:** `conversation_id`, `request_id` (idempotency key per conversation),
  `user_entry_id`, `purpose` (`message` or `compaction`), `status` (`running`,
  `waiting`, `completed`, `failed`, or `cancelled`), `abort_requested`,
  `last_entry_id`, `error_code`, `error_detail`, token usage counters
  (`prompt_tokens`, `completion_tokens`, `total_tokens`, `cached_tokens`,
  `api_calls`), `origin` (`user`, `wakeup`, or `schedule`), `schedule_id` (the
  schedule that started a `schedule` run; NULL once it is deleted), `headless` (the worker runs it,
  no browser attached; a resumed approval makes it `false` again),
  `attempt_token` and `lease_expires_at` (the fence and lease of the headless
  executor), and timestamps.
- **Invariants:** a conversation has at most one `running` run
  (`uq_agent_run_running`), and a request id is unique within it.
- **Invariants (continued):** `schedule_id` is set only on a run whose
  `origin` is `schedule` (`ck_agent_run_schedule_origin`).
- **Links:** composite keys to `agent_conversation` (`CASCADE`) and `agent_entry`;
  `(schedule_id, user_id)` to `agent_schedule` (`SET NULL (schedule_id)`).

### `agent_approval`

- **Purpose:** a durable human decision for a tool call that needs confirmation
  (for example a write while the account asked to be asked first). The run
  waits; approving or rejecting resumes it.
- **Access:** owner only.
- **Columns:** `conversation_id`, `run_id`, `tool_call_id`, `tool_name`, `status`
  (`pending`, `approved`, `rejected`, or `expired`), `arguments` (validated JSON),
  `preview` (safe to show), `resume_state` (the loop snapshot needed to continue
  the same run), `resolved_by_entry_id`, `requested_at`, `resolved_at`, and
  `sandbox_snapshot` (bytea, nullable). When the call waits inside a
  `run_code` program, `tool_call_id` is the `run_code` call, `tool_name`,
  `arguments`, and `preview` describe the nested call, `resume_state.run_code`
  holds the program's state (code, output so far, the waiting call, calls
  still to ask), and `sandbox_snapshot` is the Monty interpreter dump
  (at most 16 MiB). The dump is cleared when the approval is resolved or
  expires (migration `d4b8e1f6a2c3`). `expired_reason` says why an approval
  expired when a schedule caused it: `newer_run` (the schedule fired again) or
  `schedule_deleted`; otherwise NULL.
- **Invariants:** at most one pending approval per `(run_id, tool_call_id)`. The
  transcript stays append-only: the assistant's tool call is already stored, and
  the real tool result is appended only when the approval is resolved. A
  paused program's approvals are ordered by their place in the step
  (`resume_state.parallel_index`), so a program that pauses again keeps its
  turn. The dump is not authenticated, so it lives only in this owner-only row
  and is loaded only into a fresh sandbox, which has no host access beyond
  the three host functions.

### `chat_upload_backfill`

- **Purpose:** the ledger of migration `e3c9a7d1f5b8`, which retired the
  temporary chat images (`agent_chat_attachment`). Each row is one image that
  was still stored; the worker's backfill moves it into its owner's chat-upload
  folder as an ordinary file and keeps the row as the attachment-id to file-id
  map.
- **Access:** owner only.
- **Columns:** `id` (the old attachment id), `conversation_id`, `entry_id`, the
  old `storage_key` and `storage_backend`, `file_name`, `mime_type`,
  `size_bytes`, `width`, `height`, `content_hash`, `created_at`, `status`
  (`pending`, `moved`, `done`, `missing`, `failed`), `file_id` (the new file),
  `attempts`, `error_code`, `updated_at`.
- **Links:** composite keys to `agent_conversation` and `agent_entry`
  (`SET NULL` on the id column only).

A user entry names the files sent with it in `data.attachments`: one
`{file_id, file_name, mime_type, size_bytes, image_ref?}` per file, where
`image_ref` describes the image rendition the model saw. An item of a retired
image that could not be moved keeps its old `{id, ...}` shape.

### `agent_wakeup`

- **Purpose:** the ledger of background work that should wake the agent. One
  row per finished job, written by the trigger `trg_url_download_wakeup` in the
  same transaction as a download's terminal transition (`ready` only after its
  ingest job finished, `failed`, `canceled`); the dispatcher in the worker
  delivers it ([agent](./agent.md#wake-ups-and-headless-runs)).
- **Access:** owner only (`agent_wakeup_owner`, forced RLS). The dispatcher
  claims rows in the maintenance session (ids and a fence token only) and does
  the rest in the owner's session.
- **Columns:** `conversation_id`, `origin_run_id` (the run whose tool call
  started the work; rows sharing it are delivered together), `source_kind`
  (`url_download`), `source_id`, `wakeup_key` (`url_download:<id>`), `status`
  (`pending`, `waiting_barrier`, `delivered`, `merged`, `canceled`,
  or `failed`), `payload` (JSON: the terminal status, file id, path, size and
  error as the agent is told them), `reason` (why a row ended without a run),
  `created_at`, `deliver_after` (when the dispatcher looks again),
  `delivered_at`, `delivered_run_id`, `attempt_token` and `lease_expires_at`.
- **Invariants:** `UNIQUE (user_id, wakeup_key)` makes a repeated terminal
  transition insert nothing (idempotency). The trigger also moves
  `deliver_after` of the run's `waiting_barrier` rows to now, so the barrier
  looks again when the next download ends.
- **Links:** `user_id` to `app_user` (`ON DELETE CASCADE`, so account hard
  delete removes it), and owner-safe composite keys to `agent_conversation`
  (`CASCADE`) and `agent_run` (`origin_run_id` `CASCADE`; `delivered_run_id`
  `SET NULL`).

### `agent_schedule`

- **Purpose:** one account's daily schedule: a standing instruction the agent
  carries out at set times in the schedule's own conversation
  ([agent](./agent.md#daily-schedules)). At most 50 per account.
- **Access:** owner only (`agent_schedule_owner`, forced RLS). The worker's
  schedule dispatcher claims due rows in the maintenance session (ids and a
  fence token only) and fires them in the owner's session.
- **Columns:** `name` (1 to 120 characters, also the conversation's title),
  `instruction` (1 to 100,000 characters in the database; a new or changed one
  must fit `agent_config.schedule_instruction_max_chars`), `recurrence` (`daily`, `weekdays`,
  `weekly`, `interval`, or `once`), `time_of_day` (local time, calendar
  presets and `once`), `run_date` (`once` only: the local date; the firing
  switches the schedule off), `weekdays` (`weekly` only: a bitmask, bit 0 is
  Monday), `interval_minutes` (`interval` only, 5 to 1,440), `time_zone` (IANA name), `locale` (the
  interface language a new conversation uses), `enabled`,
  `auto_approve` (text array: the Google actions, by tool name, this
  schedule's runs take without a card; empty by default),
  `chat_provider_config_id` (the chosen AI endpoint, nullable, mirrored onto
  the schedule's conversation because that may not exist before the first
  firing), `conversation_id`, `next_run_at` (the next regular occurrence; NULL while
  paused), `anchor_at` (where an interval counts from), `run_now_requested_at`
  (a pending "Run now"), `retry_after` (a postponed firing looks again then),
  `history` (JSON: the last 10 firings, `{at, scheduled_for, manual,
  merged_count, entry_id, conversation_id, run_id, error_code}`),
  `attempt_token`, `lease_expires_at`, `created_at`, `updated_at`.
- **Invariants:** CHECK constraints fix the recurrence values and which fields
  each preset uses, the text lengths, `enabled = (next_run_at IS NOT NULL)`, and
  `auto_approve` naming only `gmail_send`, `gmail_trash`,
  `calendar_create_event`, `calendar_update_event`, or `calendar_delete_event`
  (migration `c3f7a2e9d5b1` replaced the single `allow_mail_calendar_writes`
  switch: true became all five).
  The partial indexes `ix_agent_schedule_due` (`next_run_at WHERE enabled`) and
  `ix_agent_schedule_run_now` serve the claim.
- **Links:** `user_id` to `app_user` (`ON DELETE CASCADE`, so account hard
  delete removes it); `(conversation_id, user_id)` to `agent_conversation`
  (`SET NULL (conversation_id)`). Deleting a schedule keeps its conversation
  and runs.

The notification a firing appends is a `pi.user` entry whose `data.schedule`
(`schedule_id`, `name`, `scheduled_for`, `time_zone`, `manual`,
`merged_count`, `expired_run_id`, `expired_approval_ids`) marks it as not
written by the person. A Google tool result a schedule's `auto_approve` ran
without a card carries `data.auto_approved = "schedule"`. Only the person sets
`auto_approve`: on the Schedules page, or by approving the agent's
`manage_schedule` request card with the actions ticked there.

### `agent_web_source`

- **Purpose:** gives each public web page the agent saw a short, stable number, so
  a `[web:w3]` citation keeps pointing at the same page for the whole
  conversation.
- **Access:** owner only.
- **Columns:** `conversation_id`, `ref_no` (the N in `wN`, assigned in order of
  first appearance and reused for the same URL), `url` (1 to 2048 characters),
  `title`.
- **Invariants:** unique `(user_id, conversation_id, url)` and unique
  `(user_id, conversation_id, ref_no)`.

### `saved_question`

- **Purpose:** the account's Q&A library: a question, its latest answer, and the
  conversation that produced it.
- **Access:** owner only.
- **Columns:** `question` (1 to 32,000 characters, user-authored), `answer`,
  `citations` (JSON array of tokens such as `file:12#1`), `conversation_id`,
  `run_status` (the outcome of the last ask), `error_code`, `error_detail`,
  `last_asked_at`. A failed attempt stays visible instead of resetting the
  question.
- **Links:** composite `(conversation_id, user_id)` to `agent_conversation`
  (`SET NULL (conversation_id)`).

---

## 8. Agent tools and integrations

*Remote tool servers (MCP) and the Google account that an account connected for its agent.*

**MCP** (Model Context Protocol) is a standard way for an assistant to call
tools on an outside server. Each account may connect remote Streamable HTTP MCP
servers of its own choosing. The system never installs or runs MCP packages and
never starts local commands.

```text
mcp_server 1 --- * mcp_server_tool        mcp_lan_host (global allowlist)
  (per account, composite (server_id, user_id) key)
```

### `mcp_server`

- **Purpose:** one remote MCP server an account connected, with its credentials.
- **Access:** owner only. Credentials are encrypted and never shared or used for
  the archive's own model calls.
- **Columns:** `slug` (`^[a-z0-9_-]{1,32}$`, unique per account), `display_name`,
  `url`, `transport` (only `streamable_http`), `auth_kind` (`none`, `bearer`,
  `api_key_header`, `custom`), `headers_encrypted` (the whole header map,
  encrypted with the provider-key cipher), `header_names` and `key_hint` (the only
  parts ever returned), `enabled`, `ask_before_changes`, `protocol_era`
  (`modern` or `legacy`) and `protocol_version`, `server_info`, `instructions`
  (what the server says about itself; shown to the owner, never sent to the
  model), the last test result (`last_tested_at`, `last_test_status`,
  `last_error_code`), `tools_refreshed_at`, `ttl_seconds`.
- **Links:** parent of `mcp_server_tool`.

### `mcp_server_tool`

- **Purpose:** one tool a server listed, with the account's approval and
  permission.
- **Access:** owner only.
- **Columns:** `server_id`, `name`, `title`, `description`, `input_schema`,
  `output_schema`, `annotations`, `position`, `definition_hash` (SHA-256 of the
  canonical definition last seen), `approved_hash` (the one the account
  approved), `permission` (`allow`, `ask`, or `off`), `state` (`active` or
  `pending`).
- **Invariants:** unique `(server_id, name)`. A tool that is new or whose hash
  changed is `pending`: the model never sees it and `mcp_call` refuses it until
  the account approves it again, so a server cannot quietly change what a tool
  does.
- **Links:** composite `(server_id, user_id)` to `mcp_server`.
- **Tool search columns:** `embedding` (halfvec unit vector, nullable),
  `embedding_model` (nullable), and `embedding_hash` (nullable; the
  `definition_hash` the vector was computed from). They are used only by the
  agent's tool search and are filled lazily: a vector is stale, and
  re-embedded, when it is missing or its model, dimension, or hash no longer
  matches the current embedding model and `definition_hash`. A write is
  skipped if the definition changed meanwhile.

### `mcp_lan_host`

- **Purpose:** the home-network allowlist: hosts an MCP server may use even though
  they resolve to private addresses or use plain `http`.
- **Access:** global; read by all, written by root. Loopback, link-local, and
  metadata addresses stay blocked regardless.
- **Columns:** `pattern` (a host name, IP address, or CIDR network, unique, up to
  253 characters), `note` (up to 200).

### Google connector tables

Four tables back the [Google connector](./google.md): root's OAuth client, each
account's linked Google account, the sign-in identity, and the pending
authorization requests.

```text
connector_oauth_client (global, one row)
app_user 1 --- 0..1 connector_connection   (owner-only, refresh token encrypted)
app_user 1 --- 0..1 auth_identity          (outside RLS, Google sign-in lookup)
app_user 1 --- * connector_oauth_state     (outside RLS, ten-minute pending requests)
```

### `connector_oauth_client`

- **Purpose:** the deployment's Google OAuth client, set up by root in the wizard.
- **Access:** global; read by all (the login page needs to know whether to offer
  Google), written only by root (`connector_oauth_client_read`,
  `connector_oauth_client_root_write`).
- **Columns:** `provider` (`google`, unique), `client_id`, `client_secret_encrypted`
  (the provider-key cipher; never returned), `redirect_uri` (up to 2048
  characters), `enabled`, `verified_at` (when the credential test last passed).

### `connector_connection`

- **Purpose:** one account's linked Google account.
- **Access:** owner only, forced RLS (`connector_connection_owner`).
- **Columns:** `provider` (`google`), `external_account_id` (the Google subject),
  `account_label` (the address), `scopes` (text array), `refresh_token_encrypted`
  (never returned or logged), `status` (`active`, `revoked`, or `error`),
  `last_error_code`, `connected_at`.
- **Invariants:** unique `(user_id, provider)`. `user_id` references `app_user`
  with `ON DELETE CASCADE`, so deleting the account deletes the token.

### `auth_identity`

- **Purpose:** binds a Google subject to one account so sign-in can find the
  account before a user context exists.
- **Access:** outside RLS, like `app_user` and `user_session`; touched only by the
  connector and auth code paths.
- **Columns:** `user_id` (`ON DELETE CASCADE`), `provider`, `subject`.
- **Invariants:** unique `(provider, subject)` and unique `(user_id, provider)`:
  one Google account belongs to at most one archive account, and an account has
  at most one.

### `connector_oauth_state`

- **Purpose:** the pending authorization requests of a link or a sign-in.
- **Access:** outside RLS, like `user_session`, because a sign-in starts before
  any user context exists.
- **Columns:** `state_hash` (SHA-256 of the state, unique; the state itself is
  never stored), `provider`, `purpose` (`link` or `login`), `user_id` (required
  for `link`, `ON DELETE CASCADE`), `code_verifier_encrypted` (the PKCE
  verifier), `nonce`, `expires_at` (ten minutes after creation), `consumed_at`.
- **Invariants:** a row is single use. Consumed or expired rows older than an
  hour are removed opportunistically.

---

## 9. Companions and librarians

*The animated librarians, their personalities, and the stories they tell.*

A **companion** is the character shown beside the chat. Presets ship with the
product (the librarians); an account may also create custom companions. Each has
a persona and can recall bits of a shared world story. Root can configure the
feature globally and per account. This is the largest group (19 tables), so it
is split into four parts.

```text
Global content (root-write):
  companion_preset 1-* companion_preset_text            companion_config
  companion_world_doc 1-* companion_world_doc_revision  companion_canon_entity
  companion_prompt_template   companion_seed_state

Private per account:
  companion 1-* companion_frame     companion_preference (one row)
  companion_story   companion_bond
  companion_story_job 1-* companion_generated_story 1-1 memory (subject = life_story)
  life_story_ref_map   life_story_ref_rewrite   (migration ledgers)

Root-managed per account (account reads only):
  companion_account_policy   companion_user_config
  companion_admin_story_override    + companion_admin_access_log (audit)
```

### 9a. An account's own companions

#### `companion`

- **Purpose:** a custom companion an account created.
- **Access:** owner only; root may also read it under the companion admin scope
  (`companion_companion_admin_read`) to see custom names.
- **Columns:** `name` (1 to 40), `gender` (`female`, `male`, `other`, or NULL).
- **Links:** parent of `companion_frame` and of custom `companion_story` rows.

#### `companion_frame`

- **Purpose:** one encoded image frame of a companion's animation for one action.
  Bytes are in object storage; the row holds metadata.
- **Access:** owner only.
- **Columns:** `companion_id`, `action` (one of `idle`, `greet`, `listening`,
  `thinking`, `searching`, `reading`, `writing`, `calculating`, `browsing`,
  `presenting`, `speaking`, `waiting`, `success`, `confused`, `sleeping`,
  `held`), `position` (frame order within the action), `storage_backend`,
  `storage_key` (unique), `mime_type` (`image/avif` or `image/webp`), `width`
  (1 to 384), `height` (1 to 576), `size_bytes`, `sha256` (both the ETag and the
  cache-busting version; a frame never changes after upload).
- **Links:** composite `(companion_id, user_id)` to `companion`.

#### `companion_preference`

- **Purpose:** one account's companion choice and look.
- **Access:** owner only, plus root read under the companion admin scope.
- **Columns:** `user_id` (primary key), `selected` (a companion reference; NULL for
  none), `enabled`, `motion` (`full`, `reduced`, `off`), `size` (`compact`,
  `medium`, `full`), `opacity_mode` (`opaque`, `translucent`, `auto`), `scale`
  (0 to 1, NULL means use `size`), `position_x` and `position_y` (both NULL or
  both within 0 to 1).

### 9b. An account's story state

#### `companion_story`

- **Purpose:** an account's copy-on-write persona override for one companion in one
  locale.
- **Access:** owner only, plus root under the companion admin scope.
- **Columns:** `preset_id` **or** `companion_id` (exactly one is set: a preset's
  story or a custom companion's), `locale` (`en`, `zh-TW`, `zh-CN`), `persona`
  (1 to 4000 characters, or NULL).
- **Links:** `(companion_id, user_id)` to `companion` (a custom companion's story
  cascades with it). Unique per account, companion or preset, and locale.

#### `companion_bond`

- **Purpose:** how long an account has known a companion: completed runs,
  distinct conversations, and when they first met. It drives how often a story
  moment or life story happens.
- **Access:** owner only, plus root under the companion admin scope.
- **Columns:** `(user_id, companion_ref)` primary key (the reference is a string,
  so it is independent of locale; the service clears it when a custom companion is
  deleted), `completed_runs`, `first_met_at`, `last_story_run`, `conversations`,
  `last_conversation_id`, `last_life_story_conversations`, `admin_adjusted_at`.

#### `companion_story_job`

- **Purpose:** one durable job that writes a *life story* (a short in-character
  recollection built from the account's memories).
- **Access:** owner only, plus root under the companion admin scope.
- **Columns:** `companion_ref`, `locale`, `trigger` and `trigger_key` (what
  caused the job, and a key unique per account, so the same trigger cannot queue twice; `sync` re-cuts the account's life-story windows, or removes a deleted story's memory, after root changed one, and is never counted as a story job), `replaces_story_id`, `status`
  (starts `queued`, then `running`, then a terminal state), `skip_reason`,
  `attempts`, `not_before`, `lease_until`, `error_code`, `finished_at`.

#### `companion_generated_story`

- **Purpose:** the metadata of one life story a job wrote for an account and
  companion. Its text is the `memory` row `memory_id` (`subject =
  'life_story'`), so it is read, searched, and opened like any of the
  librarian's memories while she speaks. Drafts are memories too; only a
  published story is visible to the agent.
- **Access:** owner only, plus root under the companion admin scope; every
  full-text read by root is logged.
- **Columns:** `companion_ref`, `locale`, `fragment_key` (internal), `title`
  (up to 120), `memory_id`, `weight` (`everyday`, `past`, or `heart`),
  `themes`, `status` (default `published`), `source_refs` (JSON with memory and
  file ids and counts, never content), `job_id`, `model`,
  `provider_config_id`, token counts, `template_version`, `admin_edited_at`.
- **Links:** composite `(job_id, user_id)` to `companion_story_job`;
  composite `(memory_id, user_id)` to `memory`
  (`fk_companion_generated_story_memory_user`), unique `memory_id`.

#### `life_story_ref_map` and `life_story_ref_rewrite`

- **Purpose:** the ledgers of migration `a7d3e9c1f5b2`, which moved life
  stories into `memory`. `life_story_ref_map` maps each retired `g-<id>` ref to
  its memory id; `life_story_ref_rewrite` keeps the before-image of every
  transcript value the migration rewrote, so the downgrade restores it byte for
  byte. A retired ref the agent still passes answers `legacy_ref_unmapped`.
- **Access:** owner only.
- **Columns:** map: `user_id`, `story_id`, `old_ref`, `memory_id`,
  `created_at` (primary key `(user_id, old_ref)`); rewrite: `user_id`,
  `table_name`, `row_id`, `column_name`, `before_value`, `created_at` (primary
  key `(table_name, row_id, column_name)`).

### 9c. Root-managed per-account settings

The account may read these rows (`<table>_owner_read`) so its Companion page can
resolve what root configured, but only root, under the companion admin scope
(`<table>_companion_admin`), may write them. The database therefore guarantees
that an account cannot alter what root set for it.

#### `companion_account_policy`

- **Purpose:** root's companion policy for one account.
- **Columns:** `user_id` (primary key), `default_ref`, `allowed_refs` (JSON list;
  NULL means every enabled preset plus the account's own companions),
  `allow_custom`, `pinned_ref`, `pin_enabled`.

#### `companion_user_config`

- **Purpose:** per-account overrides of the global story tunables. A NULL column
  inherits the value in `companion_config`.
- **Columns:** `user_id` (primary key), `max_recalled_fragments`,
  `topical_min_similarity`, `untold_bonus`, `told_penalty`, `told_penalty_cap`,
  `story_moment_every_runs`, `self_query_window`, `max_contributions_per_run`,
  and the life-story overrides `life_story_enabled`,
  `life_story_every_conversations`, `life_story_weight`, `life_story_max_per_30d`,
  `life_story_require_review`.

#### `companion_admin_story_override`

- **Purpose:** root's persona for one account, companion, and locale. It sits
  below the account's own edits.
- **Columns:** `(user_id, companion_ref, locale)` primary key, `persona`.

#### `companion_admin_access_log`

- **Purpose:** an append-only audit of root reading or changing a person's
  companion story, shown to that person on their Companion page.
- **Access:** root reads and inserts under the companion admin scope
  (`companion_admin_access_log_root_read`, `..._root_insert`); there is no update
  or delete policy.
- **Columns:** `actor_user_id`, `target_user_id`, `story_id`, `companion_ref`,
  `action`, `at`.

### 9d. Global companion world content

These tables hold the live copy of the librarians' world. The files shipped in
`backend/app/module/companion/lore/` are seed data; root can edit the live rows
and read-all/root-write policies apply. Seeded rows record `seed_hash` (the
shipped text), `upstream_seed_hash` (a newer shipped text waiting for review when
root has edited the row), `admin_modified`, and `updated_by_user_id`.

#### `companion_preset`

- **Purpose:** a preset librarian: `id` (a string key), `position`, `enabled`,
  and `is_global_default`.

#### `companion_preset_text`

- **Purpose:** a preset's localized `name` and `persona`, keyed by
  `(preset_id, locale)`.

#### `companion_canon_entity`

- **Purpose:** a canon entity's localized `name` and `summary`, keyed by
  `(entity_id, locale)`.

#### `companion_world_doc` and `companion_world_doc_revision`

- **Purpose:** a world document (bible, glossary, world, terms, or character) in
  one locale (`doc_key`, `locale`, `kind`, `title`, `body_md`, `version`), and the
  previous versions of its body (`doc_key`, `locale`, `version`, `body_md`,
  `created_by_user_id`) so edits can be reviewed.
- **Links:** each revision references its document by `(doc_key, locale)`.

#### `companion_config`

- **Purpose:** the singleton (`id = 1`) of every companion-story tunable and the
  defaults the per-account table overrides: recall (`max_recalled_fragments`,
  `topical_min_similarity`), told/untold weighting, how often a story moment
  occurs (`story_moment_every_runs`), word lists (`self_query_phrases`,
  `self_canon_terms`, `banned_address_terms`), and all life-story limits
  (`life_story_enabled`, `life_story_every_conversations`, `life_story_weight`,
  `life_story_max_per_30d`, memory and canon character limits, output tokens,
  maximum characters, review requirement, poll seconds, attempts),
  `said_memory_since`, and `version`.

#### `companion_prompt_template`

- **Purpose:** a guidance string or prompt template in one locale
  (`template_key`, `locale`, `body`, `required_placeholders`, `version`).

#### `companion_seed_state`

- **Purpose:** which seed bundle has been applied and the live content version
  (`bundle`, `seed_version`, `content_hash`, `content_version`, `applied_at`), so
  startup knows whether shipped content changed.

---

## 10. Providers and global configuration

*Which AI services the deployment may call, and the shared runtime limits.*

All tables here are global: any request may read them, only root writes them.
Four tables share one column layout, one per capability: chat, embedding, web
search, and web fetch. There is deliberately no fifth shared table.

```text
chat_provider_config <--6 slots-- app_user        (an account names endpoints only)
chat_provider_config <-- account_chat_endpoint_grant, agent_conversation, agent_schedule
embedding_provider_config, web_search_provider_config, web_fetch_provider_config
          each: an ordered chain; priority 0 is primary, 1.. are backups
agent_config, ingest_config, file_index_config, vector_search_config,
system_prompt_section: settings
provider_error_notice: operational outage log
```

### `account_chat_endpoint_grant`

- **Purpose:** the extra chat endpoints root lets one account choose for a
  single conversation. An endpoint assigned to any of the account's slots is
  selectable without a row.
- **Access:** the owner may read their own rows (`account_chat_endpoint_grant_owner_read`);
  only root writes (`account_chat_endpoint_grant_root_write`), and root's own
  transactions read every row.
- **Columns:** `user_id`, `chat_provider_config_id`, `created_at`; primary key
  `(user_id, chat_provider_config_id)`.
- **Links:** `user_id` to `app_user` and `chat_provider_config_id` to
  `chat_provider_config`, both `ON DELETE CASCADE` (migration `b6d2e8f4a1c9`).

### The four provider tables

`chat_provider_config`, `embedding_provider_config`, `web_search_provider_config`,
and `web_fetch_provider_config` store one saved provider per row.

- **Shared columns:** `provider`, `label` (up to 80 characters), `model`,
  `base_url`, `api_key_ciphertext` (the key, encrypted at rest and never returned
  in plaintext), `api_key_hint` (a short safe hint), `dimension`, `is_active`,
  `priority` (0 or more).
- **Allowed `provider` values:** chat: `anthropic`, `deepseek`,
  `gemini`, `openai`, `openai-compatible`, `openai-responses`, `none`; embedding: `hashing`, `openai`,
  `openai-compatible`, `none`; web search and web fetch: `tavily`, `exa`,
  `deepseek`, `none`. `web_search` and `web_fetch` keep independent credentials.
- **Ordered chain, one position each:** a partial unique index over `priority`
  where `is_active` guarantees that two active rows of one capability never share
  a position. `is_active` means "is in this chain"; priority 0 is the primary and
  the rest are backups; inactive rows keep a saved configuration but are never
  called. There is no separate "enabled" flag or active-pointer table.
- **Per-capability rules:** the embedding `model` is required and `dimension` is
  16 to 4096; web rows have no `model` and no `dimension`; chat rows require a
  `model` and have no `dimension`.
- **Chat rows are "AI endpoints".** A chat row additionally stores
  `max_output_tokens` (256 to 131,072, NULL for the deployment default),
  `supports_vision` (NULL means automatic), `reasoning_effort` (NULL omits the
  field; on a `deepseek` endpoint that turns thinking off), `model_version` (a
  free-text note that is never sent to a provider), and `verified_at` (the last
  passing connection test; every save runs a short test (up to 1,024 output tokens; a natural greeting or the
  unstored `test_prompt`) with the row's own
  model, effort, and key). A chat row must have a non-blank `label`. Accounts
  point at chat rows through the four `app_user` slots; the model and effort
  always come from the endpoint, so editing an endpoint changes every account
  assigned to it. The only fallback is a slot's explicit backup row.

### `provider_error_notice`

- **Purpose:** a deduplicated record of a whole-chain provider failure, shown to
  root on the Accounts page.
- **Columns:** `capability` (`chat`, `embedding`, `web_search`, `web_fetch`),
  `operation`, `error_code`, `status_code`, `detail` (sanitized), `attempts`
  (JSON list of the ordered attempts), `count`, `first_seen_at`, `last_seen_at`,
  `resolved_at`, `resolved_by_user_id`.

### `agent_config`

- **Purpose:** the singleton (`id = 1`) of the agent's runtime limits. It holds no
  model, context window, or output cap; those come from the model catalog or the
  endpoint row.
- **Columns:** `compaction_threshold_tokens` (1,000 to 1,000,000),
  `compaction_trigger_percent` (50 to 95; the share of the threshold at which the
  agent is asked to write its own handoff note), `compaction_budget_chars`,
  `compaction_last_user_percent`, `compaction_display_summary_chars`,
  `max_parallel_tools` (1 to 24), `max_page_context_chars`,
  plot limits (`max_plot_points`, `max_plot_bytes`, `max_plot_nodes`),
  `schedule_instruction_max_chars` (1,000 to 100,000, default 10,000; the
  longest instruction a schedule may be saved with), and the
  switches `model_escalation_enabled`, `auto_compaction_enabled`,
  `parallel_tools_enabled`, and `save_memory_requires_approval`.

### `ingest_config`

- **Purpose:** the singleton (`id = 1`) of worker settings: `poll_seconds`
  (0.25 to 30), `extract_workers` (1 to 8), `max_inflight_jobs` (1 to 4),
  `embedding_concurrency` (1 to 32), `vision_description_language`,
  `max_upload_bytes` (the per-file upload limit, 1 MiB to 1 GiB, default
  100 MiB; every upload, share copy, and URL download reads it when it starts),
  and the optional `vision_image_prompt` and `vision_document_prompt` templates
  (NULL means the built-in default).

### `file_index_config`

- **Purpose:** the singleton (`id = 1`) that sets how many results of each kind
  a search returns: `file_search_top_k`, `memory_search_top_k`, and
  `summary_search_top_k` (1 up to the candidate pool, default 16 each); the
  check constraints require only a value of at least 1, and the API enforces the
  upper bound, the candidate pool (`search_candidate_limit`, 256 by default).
  The chunk shape is not stored here: every text is cut into the same
  256-character windows.

### `vector_search_config`

- **Purpose:** the singleton (`id = 1`) that chooses how the vector lane
  recalls: `mode` (`exact` or `hnsw`), the HNSW build parameters `m` and
  `ef_construction`, and the query settings `ef_search`, `iterative_scan`,
  `max_scan_tuples`, and `scan_mem_multiplier`. Check constraints hold
  pgvector's ranges and `ef_construction >= 2 * m`. Read by every signed-in
  request and the worker; written only by root.

### `system_prompt_section`

- **Purpose:** ordered sections of the system prompt that are frozen into each new
  conversation. Seeded defaults and edited sections are the same kind of row; all
  can be edited, deleted, and reordered.
- **Columns:** `title` (1 to 200), `body` (1 to 32,000), `sort_order`. The id is a
  never-reused identity, so a stale page cannot hit a new section.

---

## Glossary

- **Alembic:** the tool that versions and applies database schema changes.
- **BM25:** a keyword ranking formula, computed in memory over the vector
  candidates of one search; nothing is stored for it.
- **Chunk:** a short searchable passage cut from a file, memory, summary, or
  conversation message.
- **Composite foreign key:** a link on two columns, here `(id, user_id)`, which
  makes a cross-account reference impossible.
- **Embedding:** a list of numbers capturing a text's meaning, used for
  similarity search (stored with pgvector).
- **MCP:** Model Context Protocol, a standard for an assistant to call tools on an
  outside server.
- **RLS (row-level security):** a PostgreSQL feature that filters which rows a
  query may see or change.
- **Soft delete:** marking a row deleted (`deleted_at`) instead of removing it.
- **Story memory:** a global, ownerless `memory` row in the librarians' shared
  story.
