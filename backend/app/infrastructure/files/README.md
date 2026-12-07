# File storage

Original uploads are stored behind `FileStorageProtocol`, which only moves
bytes in chunks: `save_stream`, `open_stream`, `size`, and `delete`. The
infrastructure package's `storage_protocol.py` additionally keeps the
whole-buffer `save` and `read` for the few callers listed below, so adapters and
the router never import a module package.

- `local_storage.py` keeps bytes under `APSOR_DATA_DIR`.
- `s3_storage.py` stores bytes in any private S3-compatible bucket (the bundled
  RustFS service, AWS S3, MinIO, ...). boto3 runs in a worker thread, the
  client is created lazily once per process, and the constructor performs no
  network I/O. `create_bucket_if_missing` lets the first write create the
  bucket on a fresh RustFS volume.
- `r2_storage.py` keeps the Cloudflare R2 adapter: the same implementation with
  R2 defaults (`auto` region, path-style addressing, no bucket creation).
- `storage_router.py` chooses an adapter. New writes use
  `Settings.storage_backend`; reads use the row's `storage_backend`, falling
  back to the configured backend when the row value is null.
- `storage_factory.py` builds the router for both the API lifespan and the
  ingestion worker.

## Streaming

Every adapter also implements chunked transfers, with types from
`app/shared/byte_stream.py`:

- `save_stream(key, chunks)` consumes an async iterator of bytes and returns a
  `SavedObject` (key, size, SHA-256). The local adapter writes a same-directory
  temporary file and renames it into place after the last chunk. The S3/R2
  adapter buffers one part (`MULTIPART_PART_BYTES`, 8 MiB; S3 requires at least
  5 MiB for every part but the last): a stream shorter than one part becomes a
  single `put_object`, a longer one a multipart upload
  (`create_multipart_upload` / `upload_part` / `complete_multipart_upload`).
  Any exception or cancellation, including a size-limit error raised by the
  source stream, aborts the multipart upload or removes the temporary file
  before it propagates.
- `open_stream(key, start=None, end=None)` resolves the object immediately (a
  missing key fails before a response starts) and returns a `ByteStream` that
  reads 1 MiB chunks lazily. Ranges are inclusive and use a seek on disk or a
  native `Range` header on object storage. `size(key)` returns the stored size.
  A range outside the object raises `StorageRangeNotSatisfiableError` (S3
  `InvalidRange` / HTTP 416, or an out-of-bounds seek on disk) carrying the
  object size when the backend reported it.
- `save`/`read` remain only for callers that need a whole buffer: the
  one-time chat-upload backfill, which reads each retired chat image once, and
  the one-off storage migration scripts. `save` uses the streaming path internally,
  so a large buffer is also uploaded in parts.

Whole-file parsers never call `read`. `app/shared/spooled_file.py` provides
`spool_stream`, which writes an `open_stream` (or an upload) chunk by chunk to a
private temporary file, computes its size and SHA-256 on the way, optionally
enforces a byte limit, and deletes the file when its context exits. Parsers
take a `BinarySource` (a path or small `bytes`), so PDFium, pypdf,
python-docx, python-pptx, calamine, openpyxl, `zipfile`, and Pillow open the
spooled path directly.

Peak memory per transfer is one chunk on local disk and about one part (plus
one chunk) on object storage, independent of the file size.

Callers that have a database row use the row value explicitly:

```python
storage = router.take(file.storage_backend)
stream = await storage.open_stream(file.storage_key)
```

`router.default_backend` is the value to persist with a new `storage_key`.

## Configuration

`APSOR_STORAGE_BACKEND` selects the backend for new writes: `local`, `r2`,
`s3` (`rustfs` is an alias), or `auto`. `auto` resolves to `r2` when R2 is fully
configured, else `s3` when S3 is, else `local`; the production Compose file
uses it so an existing R2 deployment keeps R2 without an `.env` change. Rows
persist the canonical name (`local`, `r2`, or `s3`), and every adapter whose
settings are complete is built, so rows on a previous backend keep reading.

Non-secret settings use `APSOR_R2_*` and `APSOR_S3_*`. Credentials are
`SecretStr` values and are never logged. The app reads `.secrets/r2.env` and
`.secrets/s3.env` (and their `../` variants) through the normal Settings
env-file list. The local secret file may keep its
legacy `R2_ACCOUNT_ENDPOINT`, `R2_BUCKET`, `R2_ACCESS_KEY_ID`, and
`R2_SECRET_ACCESS_KEY` names. Container deployments mount `.secrets` read-only;
`r2.env` must be readable by uid 10001 (mode 644 or matching ownership).

The deployment bucket is the private `apsor-archive` bucket. The app never
issues presigned or public URLs, and the bucket must not have a lifecycle expiry
rule on `files/`. Back up the bucket with versioning or an object-sync job
alongside PostgreSQL, the data directory, and the separate Fernet key.

## Errors

`storage_errors.py` exposes provider-safe errors:

- `StorageObjectMissingError` for `NoSuchKey` / HTTP 404.
- `StorageRangeNotSatisfiableError` for `InvalidRange` / HTTP 416; the
  knowledge slice turns it into `416 range_not_satisfiable` with
  `Content-Range: bytes */size`.
- `StorageUnavailableError` for credentials, permissions, missing buckets,
  timeouts, throttling, and every other botocore failure.
- `StorageConfigurationError` when a requested backend is not configured.

Provider messages are discarded, so API responses can never contain AWS
diagnostics, endpoint details, or credentials.

## Migration

See `backend/script/migrate_storage_to_r2.py` (local disk to R2 only). Run it from `backend/` with
`--dry-run`, then `--copy`, `--verify`, and finally `--delete-local`. When the
host shell has no `APSOR_R2_BUCKET`, pass the non-secret value explicitly:

```bash
cd backend
APSOR_R2_BUCKET=apsor-archive uv run python -m script.migrate_storage_to_r2 --dry-run
```

Stop the API and worker first, and never run `--delete-local` without a
verified PostgreSQL and data-directory backup.
