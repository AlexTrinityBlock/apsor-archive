# Storage: how files, folders, and bytes are kept

**English** · [繁體中文](zh-TW/storage.md) · [简体中文](zh-CN/storage.md)

This document explains, in plain terms, how the library you see in the app (folders, files, versions, the paper basket) maps to rows in PostgreSQL and to objects in storage. Nothing here is secret: the mapping is deliberately simple so anyone can check where their data lives.

Related documents: [Architecture](./architecture.md), [Security](./security.md), [Configuration](./configuration.md), [Features](./features.md).

## The idea in one minute

The library is a **catalogue plus a warehouse**.

- The **catalogue** is PostgreSQL. It records the visible path (`/Trips/2024/kyoto.pdf`), the version, the size, the chunks used for search, and the paper basket. Moving or renaming something only edits the catalogue.
- The **warehouse** is object storage (a folder on local disk, a private Cloudflare R2 bucket, or any S3-compatible bucket such as the bundled RustFS). It holds the original bytes of each file under an **opaque key** that looks like `users/42/files/ab/3f9c...e1.pdf`. The key contains the account id, a random shard (`ab`) and a random name. It never contains the visible path or the file name.

Because the warehouse key never mentions the visible path, renaming or moving a file, or an entire folder, never touches a single stored byte.

```text
 What you see              PostgreSQL (catalogue)                 Object storage (warehouse)
 ------------              ----------------------                 --------------------------
 /Trips/2024/kyoto.pdf --> file.raw_file_path = /Trips/2024/kyoto.pdf
                           file.storage_key   = users/42/files/ab/3f9c...e1.pdf  ---> users/42/files/ab/3f9c...e1.pdf
                           file.storage_backend = s3 | r2 | local                     (the original PDF bytes)
                           folder rows: /Trips (depth 1), /Trips/2024 (depth 2)
                           chunk rows, file_thumbnail row, file_ingest_job row
```

## Worked example: one file through its whole life

Say account number 42 uploads `kyoto.pdf` (a 12-page itinerary) into `/Trips/2024/`.

### 1. Upload

1. The API validates and normalizes the path (see [Safety](#safety)) and **streams** the bytes straight into storage under a fresh key such as `users/42/files/ab/3f9c...e1.pdf`, counting size and SHA-256 on the way. An upload larger than the limit (`ingest_config.max_upload_bytes`, default 100 MiB, set by root in Settings and read when the upload starts) is stopped at the first byte over it and answered with `413`.
2. It inserts one `file_ingest_job` row (the durable queue) that remembers the path, the storage key, and the backend. The request is answered with `202`; nothing is searchable yet.
3. The dedicated worker picks the job up, copies the object to a private temporary file for the parsers, and extracts the text.
4. The worker then writes, as a **staged** (not yet visible) version:
   - one `file` row: `raw_file_path = /Trips/2024/kyoto.pdf`, `file_name`, `extension`, `mime_type`, `size_bytes`, `content_hash` (SHA-256 of the bytes), `storage_key`, `storage_backend`, `version = 1`, `is_current = false` until published;
   - the missing **folder rows**: `/Trips` (depth 1, no parent) and `/Trips/2024` (depth 2, parent `/Trips`); folders that already exist are left alone;
   - a set of **chunk** rows (256-character windows of the text, each overlapping the previous by 32 characters, see [Chunks and retrieval](./chunks-and-retrieval.md)) with their embeddings; their `source_kind` is `file` and `source_id` is the file row id;
   - one `file_thumbnail` row holding a tiny WebP picture of page 1 (it lives in PostgreSQL, not in object storage).
5. When everything succeeded, the worker **publishes**: the row becomes `is_current = true`, and its chunks become current in one step. A crash before this point leaves nothing visible. The upload's object **is** the file's original: the same key is reused, the bytes are never copied.

### 2. Editing

Re-uploading to the same path, editing a Markdown/text file in the app, or a `text_edit` by the librarian all make a **new version**:

- a new object with a new key is written (the old object is kept);
- a new `file` row with `version = 2` and `supersedes_file_id` pointing at the old row;
- the old row gets `is_current = false`, and its chunks stop being current, so search sees only the new text;
- the new row gets its own chunks and thumbnail.

Only one row per path can be current (a partial unique index on `user_id, raw_file_path` where `is_current AND deleted_at IS NULL`). Old versions stay as history until someone purges them (see [Root storage cleanup](#root-storage-cleanup)).

### 3. Moving or renaming

Moving `/Trips/2024/kyoto.pdf` to `/Archive/kyoto-itinerary.pdf` (or renaming a whole folder) is a **catalogue-only** change:

- `file.raw_file_path` and `file.file_name` are updated on the same row; missing parent folder rows are created; a folder move or rename rewrites the `path`, `depth`, and `name` of the folder rows and the paths of the current files below it;
- the file id, version, chunks, embeddings, thumbnail, `storage_key`, and `storage_backend` do not change;
- **no object is read, written, or renamed in storage.**

A moved file must keep its extension, and the target must be free (a current file or folder there answers `409 tree_path_conflict`). A move is refused while an ingestion job is writing at the old or new path.

### 4. Copying

Copying is the one operation that creates a **new object**: the original is streamed object to object into a new key (one 1 MiB chunk at a time), hashing the bytes as they pass, and a new `file` row (`version = 1`) is added with its own `storage_key`. A single-file copy re-chunks and re-embeds the text; a folder copy copies the chunk rows (and their embeddings) without re-embedding. The thumbnail of byte-identical content is reused rather than rendered again.

### 5. Deleting (to the paper basket)

Delete is a **soft delete**; no bytes are touched:

- the file row gets `deleted_at`, `is_current = false`, and `trash_entry_id`; its chunks stop being current, so it disappears from search;
- one `trash_entry` row groups what was deleted (`kind` `file` or `folder`, `original_path`, counts, `size_bytes`, whether `deleted_by` was the person or the librarian). Deleting a folder is one entry: the folder rows are removed and the entry remembers every relative subfolder path in `folder_paths`, so empty folders can be recreated;
- the object stays in storage and still counts toward used space.

### 6. Restoring

Restore flips the same row back: `deleted_at` and `trash_entry_id` cleared, `is_current = true`, chunks current again, missing parent folders recreated. The file keeps its id. If the original path has meanwhile been taken by a current file or folder, the file comes back as `name (restored).pdf`, then `(restored 2)`, and so on, in the same folder (shortened to fit the path limit). A restored folder merges into a folder that already exists at its path. Again nothing changes in storage.

### 7. Delete forever

Only a person can do this (never a librarian tool): from the basket, "Delete forever" for one entry or "Empty". Inside one database transaction the service removes every version of the file (the whole `supersedes_file_id` chain), their chunks, thumbnails, shares, and finished jobs, and the `trash_entry`. It collects the storage keys that no remaining row still references. **Only after the transaction commits** are those objects deleted from storage, one by one. If deleting an object fails, it is logged and skipped: the rows are already gone, and a stray object is harmless (and no row can reach it).

## The mapping in detail

### The `file` table: one row per version

| Column | Meaning |
| --- | --- |
| `id` | Never reused. Agent tools and links address files by this id. |
| `user_id` | Owner; every private row carries it (row-level security, RLS, filters on it). |
| `raw_file_path` | The visible path, for example `/Trips/2024/kyoto.pdf`. Normalized (below), at most 1,024 characters. |
| `file_name`, `extension`, `mime_type` | Derived from the path and the content. |
| `size_bytes`, `content_hash` | Size and SHA-256 of the stored original. The hash is used for ETags, thumbnail reuse, and copy verification. It is **not** used to de-duplicate: uploading the same bytes twice stores two objects. |
| `storage_key` | Opaque object key: `users/{user_id}/files/{2 hex}/{32 hex}{ext}` (`FileService.new_storage_key`). Never contains the path. |
| `storage_backend` | `local`, `r2`, or `s3`. Null exactly when `storage_key` is null (check constraint `storage_backend_key_pair`); a legacy text-only row may have no stored original. |
| `version`, `supersedes_file_id`, `is_current` | Version number (starts at 1), the previous version's id, and whether this row is the live one. |
| `deleted_at`, `trash_entry_id` | Paper basket state (`trash_entry_id` requires `deleted_at`). |
| `staging_token` | Set only while a worker's version is staged and not yet published. |
| `total_chunks`, `chunk_profile`, `page_index_version` | How the version was chunked. |

Two consequences worth knowing:

- Several `file` rows may legitimately share one `storage_key`. A **re-ingest** (the owner's vision re-ingest, or a page re-index) creates a new version row that points at the same stored original instead of copying it. That is why a permanent delete only removes an object that **no remaining row references**.
- The path and the key are independent. The same object can be shown under a different path tomorrow.

### The `folder` table: folders are real rows

Files are leaves identified by `raw_file_path`; folders are explicit rows (`folder`: `id`, `user_id`, `parent_id`, `path`, `name`, `depth`), unique per account on `(user_id, path)`. This is what lets **empty folders** exist and keeps folder identity independent of files.

- Creation is **idempotent and recursive**. `ensure_folder_chain` (`backend/app/module/knowledge/service/folder_chain.py`) walks `/Trips`, then `/Trips/2024`, and adds each missing level (`add_if_absent`), so creating an existing folder succeeds and creating a deep path creates every missing ancestor. The librarian relies on this when it writes a file into a folder that does not exist yet.
- A path cannot be both: if a current file already sits at a folder path (or a folder at a file path) the answer is `409 tree_path_conflict`.
- The root `/` has no row; top-level folders have `depth = 1` and no parent.

### Paths versus ids

Humans think in paths; the system keys on ids. Paths change (moves, renames, restores that add "(restored)"), ids do not. Therefore the librarian's tools address a single file by **`file_id`**: listings print `file:<id> <path>` and `folder:<id> <path>`, and a path is used only when something new is being created. A version id always refers to its own version, so reading `file:7` always gives that version's text.

### Normalization

Every path is normalized before use: Unicode NFC, must start with `/`, at most 1,024 characters, no backslashes, no control characters, no empty segments (`//`), and no `.` or `..` segment. A file path may not end with `/`. These rules (`backend/app/module/knowledge/domain/path_domain.py`) are why a path can never climb out of the library, and the storage key (which is generated, not derived from input) cannot be influenced by it at all.

## Storage backends

The adapters live in `backend/app/infrastructure/files/` and all implement the same small protocol: `save_stream`, `open_stream`, `size`, and `delete` (plus whole-buffer `save` and `read` for the few callers listed below).

| Backend | Where bytes live | Notes |
| --- | --- | --- |
| `local` | Files under the data directory (`APSOR_DATA_DIR`), at the key as a relative path, for example `<data dir>/users/42/files/ab/3f9c...e1.pdf`. | A key that would escape the data directory is rejected. |
| `r2` | A private Cloudflare R2 bucket. | S3 API with R2 defaults (`auto` region, path-style addressing, no bucket creation). |
| `s3` | Any private S3-compatible bucket: the bundled RustFS service (Compose profile `rustfs`), MinIO, AWS S3. `rustfs` is accepted as an alias in settings; rows always store `s3`. | An optional prefix (`APSOR_R2_PREFIX` / `APSOR_S3_PREFIX`) can be added in front of every key. |

The app never creates presigned or public URLs: every byte goes through the API after the permission check. Credentials are secret files, never environment variables for R2 ([Configuration](./configuration.md)).

### Choosing and mixing backends

`APSOR_STORAGE_BACKEND` (`local`, `r2`, `s3`, or `auto`) chooses where **new** writes go. `auto` picks R2 if it is fully configured, else S3, else local. Reads follow the **row**: the storage router (`storage_router.py`) uses `file.storage_backend` to find the object, and only a null value falls back to the configured default. So an archive can be mixed during a migration, and every adapter whose settings are complete is built so old rows keep reading.

### Writing: streaming, atomic, abortable

- **Local disk**: each write goes to a temporary file (`.<name>.<random>.part`) in the destination folder, is flushed and `fsync`ed after the last chunk, and is then renamed into place (`os.replace`). A reader never sees a partial original, and a failed or cancelled upload leaves nothing behind.
- **R2 / S3**: the adapter buffers one part. A stream shorter than one 8 MiB part becomes a single `PUT`; a longer one becomes an S3 **multipart upload** with 8 MiB parts. Any error, size-limit rejection, or cancelled request **aborts** the multipart upload so no orphaned parts remain.
- Uploads (`POST /files/async`, chat uploads, companion frames) are read chunk by chunk and the limit is enforced while streaming.
- Peak memory per transfer is about one chunk on disk and one part plus one chunk on object storage, regardless of file size.

### Reading: 1 MiB chunks and Range requests

Downloads, inline views, shared-file downloads, and folder ZIPs stream from storage in 1 MiB chunks. The object is opened before the response starts, so a missing object fails cleanly rather than half-way. HTTP `Range` requests are served with the backend's own range reads (a seek on disk, a ranged `GET` on object storage); this is how PDF viewers and media players jump around. A range the store rejects is answered with `416` and `Content-Range: bytes */size`, never as a storage outage.

### What is read whole, and why

Streaming is the rule. These are the exceptions, each bounded:

- **Parsers that need random access** (PDF, DOCX, PPTX, spreadsheets, thumbnails, image decoding) never get an in-memory file. The original is streamed into a private temporary file whose path is handed to the parser; the file is deleted afterwards, even on failure.
- A **plain-text original** is decoded as one string (bounded by the upload limit); the verbatim chunk reads and the chunk-range backfill read a stored object whole only if it is no larger than the upload limit.
- An **image sent inline** to a vision provider, and the downscaled rendition of an **image sent with a chat message**, need one buffer each.

### Errors

Storage failures are translated into safe errors (`StorageObjectMissingError`, `StorageRangeNotSatisfiableError`, `StorageUnavailableError`, `StorageConfigurationError`); provider messages are discarded so an API response can never contain endpoint details or credentials.

### Migrating between backends

Because rows record their own backend, moving is a copy-verify-update job, run with the API and worker stopped (`backend/script/`):

- `migrate_storage_to_r2.py`: local disk to R2 (`--dry-run`, `--copy`, `--verify`, then `--delete-local`). It updates a row only after the remote bytes match the content hash and never deletes local data unless asked.
- `migrate_storage_user_prefix.py`: moves legacy keys that predate the `users/{user_id}/` prefix under it (read, write, verify, update every `file` and `file_ingest_job` row sharing the key, delete the old object).

Always take a verified PostgreSQL and storage backup first. The bucket must not have a lifecycle expiry rule that deletes stored objects.

## Other stored things

| Thing | Where it lives | Notes |
| --- | --- | --- |
| Library originals | Object storage, `users/{user_id}/files/{2 hex}/{32 hex}{ext}` | Described above. |
| Thumbnails | PostgreSQL table `file_thumbnail` (a tiny WebP, 320 px long edge, usually under 12 KiB, in a `bytea` column) | One per file version, written in the same transaction as the file row, cascades with it. `status` is `ready`, `none` (nothing to draw), or `failed`. SVG is rasterized in a locked-down child process. **Not in object storage.** |
| Companion frames | Object storage, `users/{user_id}/companions/{companion_id}/{token}.avif` or `.webp` | Only for an account's own custom companions; `companion_frame` keeps `storage_key`, `storage_backend`, size, and SHA-256. The built-in companions' pictures ship with the frontend and are not stored per account. |

### Chat uploads

A file sent with a chat message is an ordinary Library file. It is uploaded through the normal path (streamed, staged, then a durable ingest job; same size limit and accepted types) into the account's **chat-upload folder**, so its original lives under `users/{user_id}/files/...` like any other.

- The folder is a `folder` row with `system_role = 'chat_upload'` (one per account, enforced by a partial unique index), always at the fixed root path `/Chat uploads`; the app shows its name in the reader's language. It is a system folder: it can't be renamed, moved, or deleted (`409 system_folder_locked`), while its contents stay fully manageable. It is created on demand by role; an ordinary folder already at that path becomes the system folder. The `downloads` role marks the `/Downloads` folder that `download_url` saves into by default, with the same rules.
- Each upload is a new file; a taken name gets " (2)", " (3)", and so on. Nothing is deduplicated or versioned in place.
- The ingest job reserves the file id when it is queued, so a message can name the file before indexing finishes. Removing a chip in the composer, or leaving the chat, aborts an upload in flight but never deletes a stored file.
- The temporary chat images of earlier releases (`chat-temp/`, `chat-images/`) were moved into each owner's chat-upload folder by a one-time worker backfill; see [background work](./background-work.md).

### What is NOT in object storage

Chunks, embeddings, memories, summaries, conversations, thumbnails, settings, and the ingestion queue are PostgreSQL rows. Valkey holds only disposable cache and progress data. RabbitMQ holds only wake-up hints. Provider API keys are encrypted in PostgreSQL. The paper basket has no separate storage: basket files stay exactly where they were.

## Lifecycle and safety

### Paper basket rules

- Deleting is always a move to the basket first. The librarian's `trash` tool is the same soft delete and can be restored; only a person can delete forever.
- The same path deleted twice makes two entries.
- Restore rules are in [Restoring](#6-restoring). Restoring a single file out of a folder entry lowers the entry's counts and removes the entry when it becomes empty.
- Basket items still count toward storage. "Empty" removes only the entries that existed when the confirmation opened; if more were added since, nothing is deleted and the person reviews again.
- Delete forever refuses an entry whose file still has an active ingestion job.

### Root storage cleanup

Root can free space without being able to look inside accounts. Under `/api/v1/admin/storage-cleanup`:

- Root sees only **aggregates per account**: basket entry, file, and byte counts, and counts and bytes of old non-current versions. Never names, paths, or content.
- Two actions: `empty_basket` (basket entries older than a cutoff) and `prune_versions` (historical versions beyond the newest `keep_versions`, replaced before the cutoff). Current versions, basket items, and story memories are never touched.
- The counts and the deletions run in **each owner's own session** (their `user_id`), through the same purge code as the person's own Delete forever. No RLS policy is widened.
- A run needs a fresh **preview** (at most 24 hours old), repeats that preview's options, removes only the ids it counted at the start, and needs the root **password again**. The run is a durable `storage_cleanup_run` row (the audit record) claimed by the worker; a run that loses its lease three times is marked failed.
- Each affected account gets one owner-only `storage_cleanup_notice` per run (items, files, bytes) it can dismiss, and a `storage_cleanup_tombstone` per pruned version so that an old link answers `404 file_version_cleaned_up` instead of "not found".
- Bytes are deleted after the database commit, like any purge, and only if no remaining row references the key.

### Read-only sharing

An owner can share **one file or one folder subtree** with named accounts (`file_share`: `item_kind` file or folder, `file_id` or `folder_id` with `folder_path`, `recipient_user_id`, `permission = 'read'`; at most 100 shares per item, never to yourself). Nothing is copied: the recipient's "Shared with me" service reads the owner's rows through narrow SELECT-only policies and streams the owner's object. Shared files are searchable by the recipient: one more SELECT-only policy exposes, under the same recipient scope, only the current file chunks (and so their embeddings) of files a share covers, and search marks those hits as shared. Memories, summaries, conversation history, and conversations have no share policy, so nothing else of the owner's is ever seen.

A recipient can **copy** a shared item into their own library. That streams the bytes into a **new object under the recipient's own prefix** and queues ordinary ingestion jobs (up to 200 files and 256 MiB per copy), so the copy is fully independent. Permanently deleting a file removes the shares that point at it.

### Safety

- **Path normalization** keeps every path inside the library (see [Normalization](#normalization)). Storage keys are generated server-side from the account id and random values, and the local adapter rejects any key that resolves outside the data directory.
- **Account prefix**: every key starts with `users/{user_id}/`, so objects of different accounts never share a directory, and access is always decided in PostgreSQL (RLS) before a key is opened.
- **Nothing runs on the app origin.** Originals are served with `X-Content-Type-Options: nosniff`, a `Content-Disposition` header, and a restrictive Content-Security-Policy: `default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox` for everything except PDF, so an uploaded HTML or SVG file cannot run scripts or reach the app's cookies. PDFs get `default-src 'none'; frame-ancestors 'self'` so the browser's PDF viewer can open them. Thumbnails are served with `default-src 'none'; sandbox`. SVG files are rasterized only in a separate sandboxed child process.
- **No credentials in bytes' path**: R2 credentials are mounted read-only as files, and storage errors never carry provider messages.

## Glossary

- **Object storage**: a flat store of named blobs (objects) addressed by key; no real folders. R2 and S3 are object stores.
- **Key**: the name of an object, here `users/{user_id}/files/{2 hex}/{32 hex}{ext}`.
- **Opaque**: carrying no meaning that can be read back (the key says nothing about the file's path or name).
- **Multipart upload**: the S3 way to upload a large object in parts and assemble it at the end; it can be aborted.
- **Range request**: an HTTP request for only part of a file's bytes.
- **Chunk**: a short, overlapping window of a file's text, the unit of search.
- **RLS**: PostgreSQL row-level security, which restricts each query to the rows of the current account.
- **Soft delete**: marking a row deleted without removing it.
- **Tombstone**: a small record that something was deliberately removed.
