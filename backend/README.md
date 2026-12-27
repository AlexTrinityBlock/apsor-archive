# Apsor Archive Backend

FastAPI service for the Apsor Archive knowledge and memory archive. One root
account manages membership and global runtime settings; every normal account has
a private archive enforced by PostgreSQL row-level security.

## Run

```bash
uv sync
uv run alembic upgrade head
uv run apsor-archive --host 127.0.0.1 --port 8000 --reload
```

The API expects PostgreSQL and Valkey. The repository root has
`docker-compose.dev.yml` for both:

```bash
docker compose -f ../docker-compose.dev.yml up -d --wait
```

Default settings:

- `APSOR_DATABASE_URL=postgresql+psycopg://apsor:apsor@127.0.0.1:55432/apsor_archive`
- `APSOR_DATABASE_DIRECT_URL` is empty, which means `APSOR_DATABASE_URL`; set it to a direct PostgreSQL URL when `APSOR_DATABASE_URL` goes through PgBouncer (see `docs/deployment.md`)
- `APSOR_CACHE_URL=redis://127.0.0.1:56379/0`
- `APSOR_DATA_DIR=backend/data`
- `APSOR_STATIC_DIR` defaults to the repository's `frontend/dist`
- `APSOR_TIMEZONE=Asia/Taipei`
- `APSOR_STORAGE_BACKEND=local` (`local` or `r2`; production Compose defaults to `r2`)

Every setting is prefixed with `APSOR_`. The app also reads `.env`,
`.secrets/deepseek.env`, `.secrets/openai.env`, and `.secrets/r2.env` for local
development (using both the current directory and its parent). R2 uses
`APSOR_R2_ENDPOINT_URL`, `APSOR_R2_BUCKET`, `APSOR_R2_REGION`,
`APSOR_R2_PREFIX`, `APSOR_R2_ACCESS_KEY_ID`, and `APSOR_R2_SECRET_ACCESS_KEY`;
the local secret file may keep the legacy unprefixed `R2_*` names. Credentials
are never logged or returned.

## AI

AI work is per account. `app_user` stores three chat endpoint assignments: the
**primary** slot serves agent chat, the **auxiliary** slot serves summaries,
memory consolidation, ingest titles/tags and document analysis, extraction, and
vision, and the **schedule** slot serves the conversations a daily schedule owns
(a NULL schedule slot inherits the primary). Without a usable primary assignment, agent messages fail with
`409 model_not_assigned` or `409 provider_inactive`; without a usable auxiliary
assignment, summaries fall back to the deterministic extractive generator, image
uploads use the filename caption, and extraction degrades.

A `chat_provider_config` row is an **AI endpoint** that accounts are assigned
to. It admits `anthropic`, `deepseek`, `openai-compatible`, and `none`, and
stores an optional `max_output_tokens` (256–131,072). Its `label` is the
required endpoint name (a CHECK keeps it non-blank; a blank request falls back
to the provider id). Its `model` is the model, `reasoning_effort` (nullable,
1–32 characters) the effort, and `model_version` (nullable, 1–64 characters) a
free-text note that is never sent to a provider. Every account assigned to the
endpoint uses its model and effort; an account never overrides them. An empty
effort omits the field, which on a `deepseek` endpoint sends
`thinking: {type: disabled}`. `verified_at` (nullable) records when the endpoint
last passed its connection test. The Anthropic adapter calls the native
Messages API through the official `anthropic` Python SDK (`AsyncAnthropic`,
SDK retries off so the backup endpoint takes over at once); DeepSeek and
OpenAI-compatible rows use chat completions. `mistral` rows call the official
`mistralai` SDK and `zai` (GLM) rows the official `zai-sdk`, both with retries
off; their reasoning (Mistral thinking chunks, GLM `reasoning_content`) streams
live as `reasoning_delta` and is resent to the same kind only.
An endpoint row owns the Fernet-encrypted key. When the row has no key, the
provider-scoped environment key (`APSOR_DEEPSEEK_API_KEY`, or
`ANTHROPIC_API_KEY` / `APSOR_ANTHROPIC_API_KEY`) enriches that row only; a
DeepSeek row never receives the Anthropic key. `openai-compatible`,
`openai-responses`, `mistral`, and `zai` rows have no environment key: their
keys are entered only in Settings and stored encrypted in the database. Multiple accounts may share one
endpoint, and rotating or clearing its key affects every account assigned to it.
There is no per-user key and no deployment-wide chat fallback. Only the root
account can edit the global provider registry; normal accounts can read their
own assignment but never receive provider secrets or global runtime settings.

**Reasoning-effort presets.** `app/module/knowledge/domain/effort_preset_domain.py` lists
the documented effort values of the model families the client knows, per wire
format (`anthropic` for the Messages API `output_config.effort`; `deepseek` and
`openai-compatible` for `reasoning_effort`). A model id is lower-cased, a
`vendor/` prefix and a cloud prefix before `claude-` are stripped, and the first
preset whose pattern matches the whole id wins. For a recognised model a chat
save accepts only an empty effort or one of the preset's values
(`422 invalid_provider_config` otherwise); a known model that accepts no effort
(Claude Sonnet 4.5 and Haiku 4.5) accepts only empty. An unrecognised model is
free text. `GET /api/v1/model-catalog/reasoning-efforts`
(`listReasoningEffortPresets`, root) returns the presets with their patterns,
provider default, recommended value, and source URL, plus the provider kinds
where omitting the effort turns thinking off.

**Save test.** Every chat endpoint create or update (`POST` / `PUT
/settings/providers/chat`) runs a short non-streaming generation (up to 1,024 output tokens; the user message is a natural greeting, "Hi! Please reply with a short greeting.", or the request's optional `test_prompt`, 1–500 characters, sent once and never stored or logged) through
`ProviderProbe` with the endpoint's model, effort, and key before anything is
persisted: a newly entered key, else the stored key, else the provider-scoped
environment key. A failure, a timeout, or a missing key is
`422 endpoint_test_failed` whose detail names the HTTP status and error class,
with any key text redacted; the transaction rolls back, so nothing is saved and
the stored endpoint is unchanged. A success stamps `verified_at`. There is no
client "tested" flag. A `none` row, deactivation, and deletion are not tested.
The Test button (`POST /settings/providers/chat/{id}/test`) still tests a saved
endpoint without changing it.

`anthropic` also has deployment defaults in `Settings` (never a model; models
come only from the endpoint row): `APSOR_ANTHROPIC_BASE_URL`, `APSOR_ANTHROPIC_TIMEOUT_SECONDS`,
`APSOR_ANTHROPIC_MAX_TOKENS`, `APSOR_ANTHROPIC_VERSION`, and
`APSOR_CHAT_PROBE_TIMEOUT_SECONDS` for connection probes. A DeepSeek
Anthropic-compatible origin (`https://api.deepseek.com/anthropic`) is a legal
explicit `base_url` on an `anthropic` row; it is never a provider default.

### Account model assignments

An account names AI endpoints and nothing else. `app_user` carries seven
assignment columns:

| Column | Rule |
|---|---|
| `chat_provider_config_id` | Nullable FK to `chat_provider_config`, `ON DELETE SET NULL`; the primary endpoint |
| `aux_provider_config_id` | Nullable FK, `ON DELETE SET NULL`; `NULL` inherits the primary endpoint |
| `chat_backup_provider_config_id` | Nullable FK, `ON DELETE SET NULL`; the primary slot's optional backup |
| `aux_backup_provider_config_id` | Nullable FK, `ON DELETE SET NULL`; `NULL` inherits the primary backup while the auxiliary slot inherits, otherwise no backup |
| `schedule_provider_config_id` | Nullable FK, `ON DELETE SET NULL`; the schedule slot; `NULL` inherits the primary endpoint |
| `schedule_backup_provider_config_id` | Nullable FK, `ON DELETE SET NULL`; `NULL` inherits the primary backup while the schedule slot inherits, otherwise no backup |
| `chat_compaction_threshold_tokens` | Nullable; 1,000–1,000,000; the account's one context limit (`NULL` inherits `agent_config`) |

`account_chat_endpoint_grant` (`user_id`, `chat_provider_config_id`; both
foreign keys `ON DELETE CASCADE`; migration `b6d2e8f4a1c9`) lists the extra
endpoints root lets an account choose for one conversation; an endpoint
assigned to any of the account's slots is selectable without a row. The owner
reads their own rows and only root writes them. `agent_conversation` and
`agent_schedule` each carry a nullable `chat_provider_config_id` (the chosen
endpoint; a schedule's choice lives on the schedule and is mirrored onto its
conversation). Per conversation, `conversation_assignment` in
`app/infrastructure/ai/user_models.py` resolves: the chosen endpoint if it is
selectable and usable, else the schedule slot when a schedule owns the
conversation, else the primary. The choice replaces only the endpoint; the
slot's backup stays. The lookup is keyed on the conversation, so an approval
resume or a retry uses the endpoint the worker used, and a revoked or unusable
choice silently falls back. Conversation and schedule create/update accept
`chat_endpoint_id` (`422 endpoint_not_selectable` when not selectable), and a
fork keeps the choice.

Migration `893be38f6054` dropped the eight per-account model and effort override
columns. Before dropping them it copied, into each endpoint whose effort was
`NULL`, the most common explicit effort of the account slots that named it
(primary and primary-backup slots first; auxiliary slots only when no primary
slot had one; ties go to the lowest account id), and it logged every
disagreement, every model override that differed from the endpoint's model, and
every effort override that differed from the endpoint's resulting effort. It
creates no endpoint. Its downgrade restores the columns as `NULL`, which the
previous release reads as "use the endpoint's model and effort".

Resolution follows one rule: look up the assigned `chat_provider_config` row id
in `AiRuntime.chat_chain` and build a generator from that row alone, with the
row's own model and effort. Environment and default entries keep `row_id=None`,
so the lookup can never match one. A missing, inactive, disabled, keyless, or
model-less row yields `NullTextGenerator`; there is no retry against another
row and no fallback to `runtime.chat_config`. The only failover is the slot's
explicit backup: with a usable primary and a usable backup the slot is a
`FallbackTextGenerator([primary, backup])` that switches immediately on a
timeout, transport error, any non-2xx status, or a malformed, empty, or
truncated response, but never after streamed output reached the caller and
never on a context-window or output-limit error. An unusable primary with a
usable backup is served by the backup alone. Non-streaming calls also have a
total deadline of five times the provider timeout, and a stream that sends only
keep-alives or pings for longer than the provider timeout fails
(`app/infrastructure/ai/http_deadline.py`). DeepSeek and OpenAI-compatible
calls (chat, vision, embeddings) go through the official `openai` SDK
(`app/infrastructure/ai/openai_sdk.py`) with `max_retries=0`; the SDK's
`APITimeoutError`, `APIConnectionError`, and `APIStatusError` are the
timeout, transport, and non-2xx triggers above. An inherited auxiliary slot runs
with the primary endpoint's effort; to run background work at a lower effort,
create a second endpoint with that effort and assign it as the auxiliary. A new
account is assigned the lowest active non-`none` chat endpoint as its primary at
insert time and starts unassigned only when the deployment has no active chat
endpoint yet.

The model catalog is advisory. A known model may add prices, a tier, and a
characters-per-token ratio. An unknown model is legal with `tier=None`, no
routing, no automatic escalation, and `unpriced` cost. `deepseek-v4-pro`
(1,000,000-token context, 384,000 output tokens, tools, no vision) and
`deepseek-v4-flash` (status `previous`, replaced by `deepseek-flash`) are
catalog rows with `tier=None`, so neither is ever an escalation target.

Assignment API (all under `/api/v1`):

| Method | Path | Operation | Access |
|---|---|---|---|
| `GET` | `/model-assignments` | `listModelAssignments` | root |
| `GET` | `/model-assignments/me` | `getMyModelAssignment` (also returns `selectable_endpoints`) | authenticated |
| `PUT` | `/model-assignments/{user_id}` | `updateModelAssignment` (also takes `schedule_provider_config_id`, `schedule_backup_provider_config_id`, `granted_endpoint_ids`) | root |
| `DELETE` | `/model-assignments/{user_id}` | `resetModelAssignment` | root |
| `GET` | `/chat-endpoints` | `listChatEndpoints` | root |
| `GET` | `/model-catalog` | `listChatModels` | root |
| `GET` | `/model-catalog/reasoning-efforts` | `listReasoningEffortPresets` | root |

The read shape returns the four endpoint row ids and labels, the effective
model, provider, and effort of every slot, `aux_inherited` and
`aux_backup_inherited`, catalog tier and pricing, `source` (`account` or
`unassigned`), `degraded_reason`, warnings, and `updated_at`. Endpoint rows
expose a host name only, never a full base URL or key material. `PUT` takes the
four row ids and the optional compaction threshold; the primary row id is required and any model,
effort, or key field is `400 invalid_request`. Every named row must exist, be
active, not be `none`, and have a key and a model
(`422 invalid_model_assignment`). Endpoints already passed their save test, so
no provider is called, except for an endpoint whose `verified_at` is `NULL`
(saved before the test existed): it is probed once with its own model and
effort and stamped, and a failure rejects the whole write with
`422 model_probe_failed` and persists nothing. `DELETE` clears every slot and
the threshold. Sending the removed `context_window_tokens` field is
`400 invalid_request`.

The account's compaction threshold overrides the deployment default in
`agent_config` when set; a blank value inherits the default. It is the one
context limit, and nothing is trimmed below it: there is no forced compaction,
page-context drop, tool-result clipping ladder, or outbound message truncation.
The model's real window comes from the model catalog. The assignment read shape
warns `threshold_above_window` when the effective threshold is at or above the
catalog model's context window and `long_prompt_step` when it exceeds the
model's long-prompt pricing threshold; there is no "threshold below window"
check.

With `model_escalation_enabled` on, `AgentService` may escalate at most once per
run to the next catalog tier on the same endpoint. The only triggers are the
loop breakers: `invalid_arguments_streak >= 3`, an unusable completion, or a
refusal. A context-window rejection or an output limit never escalates; it has
only its one compaction recovery per step. A 5xx, timeout, 401/403, or balance
failure never escalates. The
notice records `reason`, `from_model`, and `to_model`; an unknown model has
`tier=None`, so it is never escalated.

Stable errors are `409 model_not_assigned`, `409 provider_inactive`,
`422 invalid_model_assignment`, `422 model_probe_failed`, and
`422 endpoint_test_failed`. `GET /api/v1/ai/status` reports the
deployment-global runtime for diagnostics; it is not an account assignment.

Agent chat never sends an output cap below the model's. `chat_output_cap` in
`app/infrastructure/ai/model_catalog.py` returns the endpoint row's
`max_output_tokens` when set, else the catalog model's maximum output, else
`None` for an unknown model. An OpenAI-compatible or DeepSeek chat call then
omits `max_tokens`; the Anthropic adapter always sends `max_tokens` (128,000 for
an unknown model) and, when the API rejects it as above the model's limit,
retries once with the limit named in the error. A limit parsed from the error
message is remembered at process level per endpoint host and model for one
hour: clients are rebuilt for every run, so a later run on the same host and
model reuses it, while another host or another model does not. A fallback guess
is not remembered.
If an OpenAI-compatible provider rejects a `max_tokens` value with HTTP 400, the client retries once
without the field and omits it for the rest of that process.
`APSOR_DEEPSEEK_MAX_TOKENS` (1800) and `APSOR_ANTHROPIC_MAX_TOKENS` bound only
short summary and extraction calls. The removed `APSOR_DEEPSEEK_CHAT_MAX_TOKENS`
(20,000) let a reasoning model at high effort spend the whole budget on
thinking and return no answer; `APSOR_CHAT_AGENT_MAX_OUTPUT_TOKENS` and
`agent_config.agent_max_output_tokens` are removed as well.

A failed provider call is classified HTTP status first
(`provider_error_category` in
`app/module/knowledge/exception/domain_error.py`). The provider's typed
`type` / `code` fields may refine any status; the balance, auth, permission,
and model word lists are read from the free message text only for a
401/402/403/404/429 or a failure without a status, never for the message of a
400, which may echo the request. The one message exception is Anthropic's 400
"Your credit balance is too low". The categories are
`provider_insufficient_balance` (402, a balance type or code such as a 429
`insufficient_quota`, or that Anthropic 400),
`provider_auth_failed` (401), `provider_permission_denied` (403),
`provider_model_not_found` (404), `provider_rate_limited` (429),
`provider_overloaded` (503, Anthropic 529), `provider_timeout` (408 or a
transport timeout), `provider_network_error`, `provider_server_error` (500 and
other 5xx), `provider_invalid_request` (400/413/422),
`provider_empty_response` (`AiEmptyResponseError`: DeepSeek reasoning followed
by an empty answer with a finish other than `length`), and `provider_error` as
the fallback; `context_too_long` and `output_limit` come from
`AiContextWindowError` and `AiOutputLimitError`. Only `finish_reason = "length"`
is `output_limit`, and an Anthropic `model_context_window_exceeded` stop is
`context_too_long`. Balance, auth, permission,
model-not-found, and invalid-request failures are not retried, and their copy
says who can fix them. The transient categories, including
`provider_empty_response`, are retried up to three times
with a fixed one-second wait, honouring a provider `Retry-After` of up to five
seconds; a longer one stops at once. `FallbackTextGenerator` still fails over
to the slot's backup on these failures (never on a context-window or
output-limit error); an insufficient balance, a rejected key, a missing
permission, or an unknown model raises the root provider notice when the whole
chain fails, while a rate limit or a rejected request never does. When the
whole chain fails, `FallbackTextGenerator` sets `failed_endpoint`,
`failed_model`, and `earlier_failures` on the raised error, so the failure
names the endpoint that really failed (the backup) and the error details list
the earlier endpoints' failures in `attempts`. A headline names the number of
tries only when the call was retried. `provider_failure_domain.redact` removes
keys, bearer and basic values, a `token <value>` whose value looks like a key
(at least 20 characters with letters and digits, optionally after `api`,
`access`, `auth`, or `bearer`, so wording such as "token limit exceeded" is
kept), authorization and `X-Api-Key` header values, secret-named JSON members
such as `"api_key": "..."`, and credentials in URLs from every provider string
and from logged exception text. Stored and streamed messages are clipped to 300
characters; logged exception text is redacted but not shortened.

There is no inbound Anthropic-compatible API surface. The application only calls
the configured provider endpoints.

## Object storage

Original bytes are behind the three-method `FileStorageProtocol` (`save`, `read`,
`delete`). `StorageRouter` selects an adapter per operation:

- `local_storage.py` keeps bytes under `APSOR_DATA_DIR`.
- `r2_storage.py` stores bytes in a private Cloudflare R2 bucket. boto3 runs in a
  worker thread, the client is created lazily once per process, and the
  constructor performs no network I/O.
- New writes use `APSOR_STORAGE_BACKEND`. Reads use the row's
  `file.storage_backend` (or the retryable `file_ingest_job.storage_backend`) and
  fall back to the configured backend when the row value is null.
- `storage_errors.py` translates botocore failures into
  `StorageObjectMissingError`, `StorageUnavailableError`, and
  `StorageConfigurationError`; provider diagnostics and credentials never reach
  API responses.

`file.storage_backend` and `file_ingest_job.storage_backend` are nullable and may
be `local` or `r2`; they are null exactly when `storage_key` is null. Text
created through the API now stores exact bytes as its original; legacy text-only
records may still have no stored original. Soft delete keeps the object for
history.

`.secrets/r2.env` is gitignored and mounted read-only into the API and worker.
It must be readable by container uid `10001`. The bucket (`apsor-archive` in the
deployment) is private: no presigned URLs, no public access, and no lifecycle
expiry on `files/`. `data/.secret_key` remains local and must be backed up with
the database (with a passphrase in `APSOR_SECRET_KEY`, back up the passphrase
and the salt file, `data/.secret_key_salt`).

Move local bytes to R2 with `backend/script/migrate_storage_to_r2.py` while the
API and worker are stopped:

```bash
uv run python -m script.migrate_storage_to_r2 --dry-run
uv run python -m script.migrate_storage_to_r2 --copy
uv run python -m script.migrate_storage_to_r2 --verify
uv run python -m script.migrate_storage_to_r2 --delete-local
```

`--copy` uploads missing objects, verifies size and SHA-256, and marks verified
rows as `storage_backend='r2'`. `--delete-local` re-verifies each object before
deleting the local copy and must wait for a verified PostgreSQL and
data-directory backup. If `APSOR_R2_BUCKET` is absent from the host shell, pass
`APSOR_R2_BUCKET=apsor-archive` explicitly.

## File ingestion

### Supported file types

The upload allowlist covers Markdown, plain text, CSV, JSON, JSON Lines, TOML,
INI, dotenv, log, PDF, DOCX, PPTX, spreadsheet, and image files. The spreadsheet
formats are `.xlsx`, `.xls`, `.xlsm`, and `.ods`; presentations must be OOXML
`.pptx`, and legacy binary `.ppt` stays unsupported. JSON Lines, TOML, INI, and
dotenv files are stored and indexed as plain text.

Spreadsheets are extracted as text, never through the vision provider. Each
worksheet becomes a GitHub-Flavored Markdown table under a
`## Sheet: <name>` heading; hidden sheets keep their text and are marked
`(hidden)`. The first non-empty row is the Markdown header row, and a merged
cell repeats its value in every covered cell.

- calamine reads all four formats. A formula cell whose cached value is missing
  is recovered with openpyxl for `.xlsx` and `.xlsm`; legacy `.xls` and
  OpenDocument `.ods` files rely on cached values only.
- Extraction is capped at 10,000 rows per sheet, 100 columns, 4,000 characters
  per cell, and 4,000,000 characters per workbook. The workbook budget is
  lowered further to keep the output below the existing 500-chunk-per-file
  ceiling, so truncation is visible instead of a late `too_many_chunks` failure.
- The archive guard rejects `.xlsx`, `.xlsm`, and `.ods` payloads with more than
  10,000 zip entries, a single entry declaring more than 32 MiB, or more than
  64 MiB of declared uncompressed data as `413 spreadsheet_archive_too_large`.
  It also rejects a declared grid above 200,000 rows, 1,024 columns, or 2,000,000
  cells before calamine allocates it; this covers ODS repeated rows/columns and
  forged XLSX dimensions. An unreadable or empty workbook is `422 empty_content`.
- Charts, images, comments, and cell styles are not extracted.
- Re-ingest remains vision-only, so a spreadsheet must be uploaded again to pick
  up a future extraction change.

Uploads and direct text can be queued as durable `file_ingest_job` rows owned by
the signed-in account. The synchronous `POST /api/v1/files` and
`POST /api/v1/files/text` endpoints remain for clients that want a fully indexed
file in the response. The async routes store the payload and return `202` with an
`IngestJobSchema`:

| Method | Path | Operation |
|---|---|---|
| `POST` | `/api/v1/files/async` | `uploadFileAsync` |
| `POST` | `/api/v1/files/text/async` | `createTextFileAsync` |
| `GET` | `/api/v1/files/ingest-jobs?limit=&offset=` | `listIngestJobs` |
| `GET` | `/api/v1/files/ingest-jobs/{id}` | `getIngestJob` |
| `POST` | `/api/v1/files/ingest-jobs/{id}/retry` | `retryIngestJob` |
| `POST` | `/api/v1/files/{file_id}/reingest` | `reingestFile` |

The list returns `{total_results, jobs}`, newest first. `limit` is 1–100
(default 20) and `offset` starts at 0. Retry accepts only a failed job whose
attempt budget is not exhausted and returns it to `queued` with `202`.
Missing jobs are `404 ingest_job_not_found`; a path already held by an active job
for the same account is `409 ingest_job_conflict`; an ineligible retry is
`409 ingest_job_not_retryable`. Every job query is scoped to the acting account,
so another account's job id resolves as not found.

`POST /api/v1/files/{file_id}/reingest` accepts `{expected_version}` and queues
a forced vision pass for a current image, PDF, DOCX, or PPTX with a stored
original.
The job keeps `storage_key = NULL` and `storage_backend = NULL` and reads the
source original through the same owner-scoped file service. It stages a new
file version and only publishes it after extraction and indexing succeed; the
previous version remains current and readable until then. A missing, deleted,
or historical source is `404 file_record_not_found`; a stale version is
`409 file_version_conflict`; a text kind is `422 unsupported_file_type`; no
stored original is `404 file_content_unavailable`; no vision provider is
`503 ai_not_configured`; and an active job for the same path or source is
`409 ingest_job_conflict`. If the path moved or a newer upload became current
before publication, the job fails with `409 ingest_source_stale` and the newer
file stays current.

A job reports its durable stage and percentage:

| Status | `progress_pct` | Meaning |
|---|---|---|
| `queued` | 0 | Payload stored; waiting for a worker |
| `parsing` | 5 | Reading and extracting text |
| `chunking` | 15–20 | Splitting text; `chunks_total` may be set |
| `embedding` | 25–90 | Embedding chunks; `chunks_embedded` advances |
| `summarizing` | 95 | Publishing the staged file |
| `ready` | 100 | File and chunks are current and searchable |
| `failed` | — | `error_code` and bounded `error_detail` are set |

`chunks_total` and `chunks_embedded` let a client show `Embedding x / y`.

### Worker lifecycle

One worker process drains the queue. It polls the database every
`poll_seconds` (one second by default) while idle and claims the oldest queued
job with `SELECT ... FOR UPDATE SKIP LOCKED`. Parsing and chunking use a shared
`ThreadPoolExecutor` with two extraction threads, and the worker holds at most
two in-flight jobs. Embedding is async with a global concurrency of six and
batched progress updates; it does not consume extraction threads.

The worker claims a job through a maintenance session that can cross accounts,
then immediately opens the job owner's `user_session`. It writes a staged file
and chunks, ensures its folder chain, embeds, and publishes them only after
embedding and summary complete. A failed job discards
its staged rows and clears `file_id`, so an unfinished path never appears as a
partial current file or chunk set. On startup, jobs whose heartbeat is older
than the stale window (300 seconds by default) are requeued after their staged
rows are removed; a job over its attempt limit becomes a terminal
`ingest_worker_lost` failure. Embedding retries are bounded by the configured
attempt count and backoff.

The API only enqueues jobs; a dedicated worker process drains them so parsing
and embedding cannot starve request handlers. `APSOR_INGEST_WORKER_ENABLED=true`
(default `false`) opts the API lifespan into running the same loops for
single-process development:

```bash
uv run apsor-archive worker
# or
uv run python -m app.worker
# process at most one queued job, then exit
uv run python -m app.worker --once
```

Both shapes use the same queue and leases. API replicas keep the default
(`APSOR_INGEST_WORKER_ENABLED=false`) and one or more dedicated workers own the
queue.

### Runtime settings

`ingest_config` is a global singleton row (`id=1`) managed by the root account.
The worker reads a fresh database snapshot at the start of each loop and each
claimed job, so a saved change applies to the next claim without a restart; a job
already running keeps the snapshot it started with.

| Method | Path | Operation |
|---|---|---|
| `GET` | `/api/v1/settings/ingest` | `getIngestSettings` |
| `PUT` | `/api/v1/settings/ingest` | `updateIngestSettings` |
| `POST` | `/api/v1/settings/ingest/reset` | `resetIngestSettings` |

The read body is `{config, defaults, source, updated_at}`. `source` is
`default` only when the service created or repaired the row; a stored row
returns `database`. `PUT` requires all six fields and uses `extra=forbid`, so it
is a full replacement.

| Field | Default | Constraint |
|---|---|---|
| `poll_seconds` | 1.0 | 0.25–30 |
| `extract_workers` | 2 | 1–8 |
| `max_inflight_jobs` | 2 | 1–4 |
| `embedding_concurrency` | 6 | 1–32 |
| `vision_description_language` | `English` | 1–80 characters after trimming; no control characters |
| `max_upload_bytes` | 104857600 (100 MiB) | 1048576–1073741824 (1 MiB–1 GiB) |

`max_upload_bytes` is the per-file upload limit. Unlike the worker knobs it is
read when each upload starts, by both processes: `build_file_service` takes it
from the given runtime snapshot or reads the row in the caller's session
(`load_upload_limit`, never creating the row), and the URL download worker reads
it per attempt, capped by `APSOR_URL_DOWNLOAD_MAX_BYTES`. A rejected upload is
`413 file_too_large` with the limit in effect. `GET /api/v1/files/upload-limit`
(`getUploadLimit`, any signed-in account) returns `{max_upload_bytes}` for the
client's pre-check and copy. `APSOR_MAX_UPLOAD_BYTES` seeds a fresh row and is
the fallback while none exists.

Environment values seed a fresh installation and remain the fallback when the
row is absent. File chunk sizes are the separate `file_index_config` profile
(see `docs/configuration.md`, Search index). Pydantic,
`IngestRuntimeConfig`, and matching PostgreSQL check constraints enforce the
ranges; request validation failures map to
`400 invalid_request`.

`vision_description_language` is free text with canonical suggestions such as
`English`, `Traditional Chinese`, and `Japanese`; the stored value is never
localized. It controls only the visual description, caption, title, summary, and
tags. OCR text and table cell text stay verbatim in the source language and are
never translated. Standalone images and DOCX/PPTX embedded images use image
mode: a complete visual description, GitHub-Flavored Markdown tables, and every
visible non-table text string in reading order. Scanned PDF pages use document-page
mode: OCR plus tables plus a brief layout note. Tables use GitHub-Flavored
Markdown, a merged cell repeats its value in every covered cell, and complex
`rowspan`/`colspan` is a documented limitation. A saved language applies only to
future ingests; existing files keep the extraction they already have, with no
automatic re-index or cross-account backfill.
`APSOR_VISION_DESCRIPTION_LANGUAGE` seeds a fresh install and is the fallback
when the row is absent.

#### Vision prompt settings

The two vision system prompts are edited independently of the runtime snapshot.
`NULL` in `ingest_config.vision_image_prompt` or
`ingest_config.vision_document_prompt` means "use the built-in default"; the
runtime `PUT` and reset never write these columns, so a custom prompt survives a
runtime reset. Both templates are fully editable, may contain `{language}`, and
are only length/control-character checked at request normalization. Saving is
blocked only when a template is empty, exceeds 32,000 characters, contains
forbidden controls, or omits one of the nine required output JSON keys. Missing
safety wording (`verbatim`, `do not translate`, or GitHub-Flavored Markdown)
returns non-blocking warning codes.

| Method | Path | Operation |
|---|---|---|
| `GET` | `/api/v1/settings/ingest/vision-prompts` | `getIngestVisionPrompts` |
| `PUT` | `/api/v1/settings/ingest/vision-prompts` | `updateIngestVisionPrompts` |

The read body is `{config, defaults, source, updated_at, max_chars,
required_keys, image_prompt_sha256, document_prompt_sha256, warnings}`. `config`
contains the stored templates with `{language}` intact; the SHA-256 values hash
the templates, while each file records the SHA-256 of the rendered prompt.
`source` is `database` when either prompt column is non-null and `default`
otherwise. A save validates both templates and returns `422
invalid_vision_prompt` on failure.

`FileService` renders the configured template once per service instance and
passes the exact system prompt to the extractor. Every vision-extracted file
records `vision_prompt_sha256`, `vision_prompt_mode`, and
`vision_description_language`; text, filename-fallback, and legacy rows keep
`NULL`. Copy operations clone the fingerprint fields; move and rename keep the
same row. A DOCX or PPTX re-ingest with no embedded images keeps a text-only
result and records no fingerprint.

## Agent conversations

`/api/v1/agent` is a persistent, Pi-shaped multi-turn archive agent. "Pi-shaped"
means the durable-transcript model of the Pi coding-agent harness: an append-only
log of immutable entries is the source of truth and the provider context is
rebuilt from it. This backend implements the model in Python and PostgreSQL and
does not run the Pi runtime. Every
conversation, entry, run, and approval belongs to the signed-in account and is
invisible to every other account, including root. The schema is deliberately not
a mutable chat log:

- `agent_conversation` stores transcript metadata, provider/model identity, and
  `provider_session_id`.
- `agent_entry` stores immutable entries. `model` is exactly the provider
  payload; `data` is UI/diagnostics and is never sent to the provider. Supported
  kinds are `pi.user`, `pi.assistant`, `pi.tool-result`, `pi.page-context`,
  `pi.system`, `pi.reset`, `pi.compaction`, and `ui.notice`.
- `agent_run` stores one submission's operational state, including the
  provider's prompt/completion/total/cached token counts and the number of
  provider calls for that turn. A successful or malformed completion that
  returned a usage object counts as one call; a synthetic failure entry without
  usage does not. `agent_commit_seq` assigns one sequence value to every entry
  written in the same transaction. A database trigger rolls the counters up into
  `app_user`, which keeps the root-only account directory independent of private
  archive reads.
- The conversation-history index is not a separate table: user and assistant
  messages are written to the shared `chunk` table as `source_kind='history'`,
  with `source_id` set to the immutable entry id. The windows are 256 characters
  with a 32-character overlap (stride 224). The history indexer backfills from
  entry id 0 at process start and skips rows that already exist, so a restart is
  safe. A history hit is rendered as `<history_message id="...">`; the
  `history_message` tool reads the full message from `agent_entry` and returns
  bounded neighbours. From `archive-tools-v27` its `grep` searches the message
  text in `agent_entry` directly (literal, OR'd terms; newest first; at most 20;
  the asking conversation and deleted conversations left out).
- `agent_approval` stores a pending human decision for a confirmation-required
  tool call: validated arguments, safe preview, and the loop snapshot used to
  resume the waiting run.
- `agent_config` is the singleton runtime-limit row (`id=1`). It stores the
  fourteen validated limits used by the loop, including the compaction threshold
  (the one context limit) and the escalation switch. Endpoint and model identity are
  the per-account assignment columns on `app_user`; provider rows stay under
  `/api/v1/settings/providers`.

Conversation creation appends one frozen `pi.system` entry with ordered prompt
sections, the complete tool snapshot, and prompt/tools versions. The snapshot
replays verbatim, but each request searches the current tool definitions
(`archive-tools-v38`: tools are always the latest) and is sent only the tool
search tools `search_tools`, `get_tools`, and `call_tool`. The context
builder replays entries in ascending id order, applies the newest `edits`
(`omit`/`replace`), honors `head_entry_id`, moves tool results directly after
their assistant call in call order, synthesizes missing results, drops orphan
results, and excludes assistant entries marked `error`/`aborted`/`cancelled`.
Tool results are XML-wrapped data; tool validation failures are structured
results rather than HTTP 500s.

`agent_run.status` declares `running`, `waiting`, `completed`, `failed`, and
`cancelled`. A confirmation-required tool call moves the run to `waiting` and
creates an `agent_approval` row; the run survives an API restart while that row
is pending. The unique index for an active run covers `status = 'running'`;
the service enforces one active (`running`/`waiting`) run per conversation.

Endpoints (all require an authenticated, active account; the settings and
system-prompt routes additionally require the root role):

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/v1/agent/conversations` | Create conversation + system entry |
| `GET` | `/api/v1/agent/conversations` | List active/archived, newest activity first |
| `GET` | `/api/v1/agent/conversations/{conversation_id}` | Metadata + first entry page |
| `GET` | `/api/v1/agent/conversations/{conversation_id}/entries?after_id=&limit=` | Ascending entry page |
| `PATCH` | `/api/v1/agent/conversations/{conversation_id}` | Rename, archive, or restore |
| `DELETE` | `/api/v1/agent/conversations/{conversation_id}` | Soft delete |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/compact` | Append a manual compaction boundary |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/clear` | Append a reset boundary |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/fork` | Copy entries through an inclusive cutoff |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/messages` | Append user entry + run |
| `POST` | `/api/v1/agent/conversations/{conversation_id}/retry` | Retry latest failed/cancelled run |
| `GET` | `/api/v1/agent/conversations/{conversation_id}/approvals?status=` | Durable approvals, oldest first (default `pending`) |
| `POST` | `/api/v1/agent/approvals/{approval_id}/approve` | Execute once, append result, resume |
| `POST` | `/api/v1/agent/approvals/{approval_id}/reject` | Append `memory_rejected`, resume without writing |
| `GET` | `/api/v1/agent/tools` | Current tool catalog + versions |
| `GET` | `/api/v1/agent/settings` | Effective runtime config + defaults + source |
| `PUT` | `/api/v1/agent/settings` | Replace all fourteen runtime fields |
| `POST` | `/api/v1/agent/settings/reset` | Persist the built-in defaults |
| `GET` | `/api/v1/agent/questions?limit=&offset=` | List saved questions newest first |
| `POST` | `/api/v1/agent/questions` | Save a question (`201`); question only |
| `PATCH` | `/api/v1/agent/questions/{question_id}` | Edit the question text |
| `DELETE` | `/api/v1/agent/questions/{question_id}` | Delete the saved question (`204`) |
| `POST` | `/api/v1/agent/questions/{question_id}/ask` | Run one agent turn and persist its outcome |
| `GET` | `/api/v1/agent/settings/system-prompt` | List every system prompt section |
| `POST` | `/api/v1/agent/settings/system-prompt` | Create one section (`201`) |
| `PUT` | `/api/v1/agent/settings/system-prompt/order` | Reorder every section |
| `PUT` | `/api/v1/agent/settings/system-prompt/{section_id}` | Replace one section |
| `DELETE` | `/api/v1/agent/settings/system-prompt/{section_id}` | Delete one section (`204`) |
| `POST` | `/api/v1/agent/settings/system-prompt/reset` | Replace every section with the four seeded defaults |

`POST /api/v1/agent/conversations/{conversation_id}/messages` takes
`{content, request_id?, page_context?, client_timezone?,
client_utc_offset_minutes?}`; `POST .../retry` takes `{request_id?}`. Retry
creates a new run for the same user entry, so it never duplicates the user
message. The latest run must be `failed` or `cancelled`.

`POST .../fork` accepts an optional `{at_entry_id?, title?}` body and returns
`201 AgentConversationSchema`. `at_entry_id` is an inclusive cutoff that must
belong to the source conversation and defaults to its latest entry. The fork is
active, has a new `provider_session_id`, records `parent_conversation_id` and
`fork_at_entry_id`, and copies entries through the cutoff in order with new ids
and `commit_seq` values. Copied entries keep their kind/model/data and original
timestamps, get `by_run_id=null`, and have `head_entry_id`/`edits` remapped to
copied ids (out-of-range references are dropped). Runs and approval state are
not copied, and the source transcript is untouched. The default title is
`Fork of {source.title}` clipped to 200 characters. Errors are
`404 agent_conversation_not_found`, `409 agent_conversation_archived`,
`409 agent_conversation_busy`, and `400 agent_fork_entry_invalid` for a cutoff
outside the source.

Messages and retry stream `text/event-stream` by default; send
`Accept: application/json` for the completed turn. Event names are `run_start`,
`message_start`, `message_delta`, `reasoning_delta`, `message_end`, `tool_start`,
`tool_end`, `approval_required`, `step_retry`, `step_failed`, `run_end`, and
`error`. `step_retry` (`kind`, `reason`, `retry`, `max_retries`, `delay_s`,
`discarded`, `provider`) announces an automatic retry; `kind` is `reconnect`
(a transient failure retried on the same request), `compaction`, `tool_retry`
(a cut-off tool call), or `continue` (a cut-off answer, `discarded = false`),
and `discarded` tells the client whether to drop the step's partial output.
`step_failed` (`entry_id`, `code`, `detail`, `provider`, `recovery`:
`compaction` or `retry`) carries the stored error entry of a recovered step,
so the live view equals a reload. `error` carries the same redacted `provider`
details object that the failure entry stores in `data.error.provider`. `reasoning_delta`
carries provider reasoning text before the corresponding answer or tool call;
its payload is `{"entry_id": null, "delta": "..."}` and it never mixes into
`message_delta`. `message_start` carries
`entry_id=null`; the assistant entry id arrives at `message_end`, and deltas are
never persisted. A completion's reasoning is stored in the assistant entry
`data` as bounded display telemetry, never in the provider-facing `model`
messages. `tool_start` and `tool_end` include `parallel`, `batch_size`,
and `parallel_index` for the current batch. `approval_required` carries the
approval id, tool-call id, safe preview, and requested time; the stream then
ends with `run_end {status: "waiting"}`. A compaction turn (automatic or
manual) streams its steps with the same events between `compaction_start`
(`compaction_run_id`, `reason`, `auto`, `max_attempts`, `max_tool_steps`,
`timeout_s`, `estimated_tokens`, `trigger_tokens`) and `compaction_end`
(`compaction_run_id`, `entry_id`, `status`, `fallback_reason`); a
transport-only `compaction_progress` (`compaction_run_id`, `phase`:
`working`, `writing_note`, or `saving`, `attempt`, `max_attempts`, `step`,
`max_tool_steps`, `tools_offered`, `remaining_s`, `retry_reason`, `fallback`,
`fallback_reason`) precedes each step's `message_start` and the boundary
write, and is never stored. SSE headers disable proxy buffering
(`Cache-Control: no-cache, no-transform`, `X-Accel-Buffering: no`) and
Starlette's GZip middleware excludes `text/event-stream`.

Both approval resolution endpoints accept the same JSON fallback. They claim
the row before executing, append the real tool result, and resume at the next
model step. A duplicate, expired, or orphaned resolution returns `409
agent_approval_not_pending`; a non-earliest approval in a multi-call batch
returns `409 agent_approval_out_of_order`.

The runtime defaults allow 6 parallel tools. There is no step cap, tool-call
cap, or cumulative per-turn token ceiling; a turn ends on a final answer, a user
cancellation, or a provider failure that its recovery could not fix. The
compaction threshold (the account's value, else `agent_config`) is the one
context limit. One tool result may put at most a quarter of it into the
context (`AgentRuntimeConfig.tool_result_max_chars`: the threshold times
`TOOL_RESULT_SHARE_OF_THRESHOLD`, converted with the model's characters per
token, at least `MIN_TOOL_RESULT_CHARS`, 4,000 characters, but never more than
a quarter of the threshold). The n calls of a parallel batch split that evenly
(`share=n`), each keeping at least the 4,000-character floor but never more
than the one-result cap. Calls that run one at a time (parallel tools off, and
the compaction turn) are not split: each gets the full one-result cap. When
parallel tools are on, the status block also states
`parallel_tool_results_text_max_chars_total`, the total the calls of one
parallel batch share. A longer result is clipped with a visible truncation
marker, and there is no turn-wide result budget. The
deterministic input estimate keeps the model catalog's characters-per-token ratio
for non-CJK text and charges CJK characters at about 1.6 characters per token,
so a Chinese conversation is not undercounted by an English ratio; output-token
character budgets are unchanged. That estimate is now only the fallback: the
compaction trigger and the status block measure the active context as the
provider-reported input count of the newest completed call in the current
context segment (the baseline; Anthropic's cache-read and cache-creation tokens
included) plus only what was appended since, counted with the endpoint's
official counter (Anthropic's token counting endpoint, or DeepSeek's published
`tokenizer.json`) and with each image referenced since charged by its pixel
size. The baseline is used only when the same endpoint and model will answer
next (`served_by` on the stored reply), so a backup switch, a model escalation,
or a reassignment counts the whole request instead. An endpoint without an
official counter estimates the delta and never reports less than the
whole-request estimate. A compaction boundary clears the baseline because the
old prompt no longer describes the new context. A counter failure falls back to
the estimate for the rest of the run, with one warning. The status block's
`context_window_used_estimated_tokens` reports that measure plus the block's
own estimate (see `docs/memory-and-context.md`, section 4.1). A tool the
account cannot use (no web provider, the web switch off, the web allowance used
up, or recall without a librarian) is withheld and reported in the same block:
from `archive-agent-v32` as one compact `<tool_status>` child, e.g.
`<tool_status><web_access reason="no_provider" state="off" tools="web_fetch,web_search" /></tool_status>`,
earlier conversations as the `unavailable_tool_names` attribute. The assistant
entry keeps the exact injected text and status message in the UI-only
`data.tool_status`, exposed as `tool_status` on entries and never sent to the
provider. All of these
come from the immutable `agent_config` snapshot (with the account threshold
applied over it), not from module constants. The loop uses
`app.state.db.session_factory()` for appends and a short-lived session for each
tool call, so the stream does not hold the request session.

Startup recovery fails stale `running` runs with `interrupted`. It leaves a
`waiting` run resumable only while a valid pending approval exists; otherwise
the run fails closed with `approval_orphaned` and pending approvals on terminal
runs or archived/deleted conversations are expired.

### Runtime settings

`agent_config` is a global singleton row (`id=1`) managed by the root account.
`GET /api/v1/agent/settings`, `PUT /api/v1/agent/settings`, and
`POST /api/v1/agent/settings/reset` are thin adapters over
`AgentSettingsService` with operation ids `getAgentSettings`,
`updateAgentSettings`, and `resetAgentSettings`. The same limits apply to every
account as deployment defaults; an account's own compaction threshold overrides
only that value. The read body is:

```json
{
  "config": {"compaction_threshold_tokens": 75000, "...": "..."},
  "defaults": {"compaction_threshold_tokens": 75000, "...": "..."},
  "source": "database",
  "updated_at": "2026-10-19T15:00:00Z"
}
```

`source` is `default` only when the service had to create or repair the row from
the built-in defaults; a normal read of the stored row returns `database`.
`PUT` requires all fourteen fields and uses `extra=forbid`, so it is a full
replacement rather than a patch; a removed field such as `context_window_tokens`
is `400 invalid_request`.

| Field | Default | Constraint |
|---|---|---|
| `compaction_threshold_tokens` | 75,000 | 1,000–1,000,000; the one context limit |
| `max_parallel_tools` | 6 | 1–24 |
| `max_page_context_chars` | 6,000 | 500–50,000 |
| `compaction_budget_chars` | 25,000 | 8,000–40,000; characters for the mechanical parts of one compaction entry |
| `compaction_last_user_percent` | 40 | 10–70; share of that budget kept verbatim for the latest user request (10,000 characters by default); of the rest, one third goes to the earlier-request log and two thirds bound the deterministic fallback summary (5,000 and 10,000 characters by default) |
| `compaction_display_summary_chars` | 15,000 | 2,000–40,000; soft target of the display summary a model-written compaction shows in context; a longer summary is kept whole as the full summary in history parts (hard ceiling four times the target, at most 60,000) |
| `model_escalation_enabled` | `true` | boolean |
| `auto_compaction_enabled` | `true` | boolean |
| `parallel_tools_enabled` | `true` | boolean |
| `save_memory_requires_approval` | `true` | boolean; waits for user approval before `save_memory` writes |
| `max_plot_points` | 10,000 | 100–50,000; `render_plot` data points |
| `max_plot_bytes` | 600,000 | 10,000–2,000,000; `render_plot` serialized size |
| `max_plot_nodes` | 100,000 | 1,000–500,000; `>= max_plot_points` |
| `schedule_instruction_max_chars` | 10,000 | 1,000–100,000; checked on a schedule's create and on an update that changes its instruction (`GET /agent/schedules/limits` gives it to every account) |

Pydantic validates the request and `AgentRuntimeConfig` repeats the same
checks; PostgreSQL check constraints enforce the ranges and the one cross-field
rule, `max_plot_nodes >= max_plot_points`. The threshold has no
"below the context window" check (the model-assignment warnings replace it).
Request validation failures map to `400 invalid_request`, not 422. The Agent
runtime panel shows the threshold with a meter of the handoff-note trigger
(`compaction_trigger_percent` of the threshold) and a line stating the derived
tool-result cap.

`get_agent_runtime_config` loads one snapshot in a short-lived system session
and returns a frozen dataclass. The dependency runs before an SSE response
starts; an already active run keeps its snapshot, while a later run reads the
current row. The account's stored threshold is applied over the snapshot with
`dataclasses.replace`; a value the snapshot rejects is reported as
`invalid_threshold` and the deployment value is kept. The primary provider/model still comes from the account assignment, not
from `/api/v1/ai/status` or `runtime.chat_config`.

### Compaction and clearing

Auto compaction runs before a new user turn and before each provider step inside
a running turn when `auto_compaction_enabled` is true, the active context has at
least one user entry, and the measured context exceeds
`compaction_threshold_tokens`. Tool results and page-context growth therefore
trigger a new compaction boundary instead of an overlong provider request.
The context is measured by `ContextTokenMeter` as described above (provider
baseline plus an officially counted delta, the character estimate only as the
fallback).

Every "does not fit" case goes through one function,
`AgentService._recover_by_compaction`: (a) the proactive threshold; (b) a
provider context-length rejection (DeepSeek/OpenAI-compatible 400 context
length, Anthropic 400 context, 413 `request_too_large`, or the Anthropic
`model_context_window_exceeded` stop); (c) an output limit where reasoning used
the whole output budget with no answer and no tool call. For (b) and (c) a
failed `pi.assistant` entry is appended first, with `data.error` (code, detail,
and the redacted `provider` details) and `data.recovery = "compaction"`,
streamed as `step_failed` and shown in the chat with a Details block. Then the standard self-compaction turn runs (same boundary
format, display summary plus full-summary parts, searchable); its request
carries the raw `<provider_error>` details and, for (c), the step's cut-off
thinking as a labelled `<unfinished_thinking>` block (only its latest part when
it is longer than the derived tool-result cap). The turn's own steps and tool
results follow the boundary, and the step is retried in the same run with a
`<retry_notice>` in the trailing status block; the notice says that long
carried tool results may be shortened to fit (a note marks each cut; the stored
result is whole). Recovery happens at most once
per step: a repeat failure stops the run with the honest warning. There is no
model escalation for (b) or (c). If the compaction turn fails, the code-built
fallback boundary is used and quotes the unfinished thinking. With
`auto_compaction_enabled` off, (b) and (c) stop with the honest warning. (a)
uses the same function without the error entry.

The recovery compaction is never sent on the context the provider rejected.
`context_fit_domain.fit_transcript` counts and shortens only what a request
really sends: the active segment from the newest compaction boundary on,
without failed assistant replies; earlier segments are never counted or
shortened. It shortens that outbound copy (the longest tool results first, head
and tail kept with an "omitted" note) to the threshold, and after a context
rejection to at most three quarters of the rejected context (of that sent part,
`sent_chars`);
the partial thinking is trimmed to it, and `fit_drafts` shortens the turn's
carried steps and tool results after the boundary to what remains below the
compaction trigger. Stored entries never change, and there is no second
trimming path.

An answer with text that ends at `finish_reason = "length"` is not compacted.
It is stored as it is with `data.truncated = true`, never as complete, and is
continued once per run: a `step_retry` with `kind = "continue"` and
`discarded = false`, and the next step's status block carries a continuation
notice (`render_continuation_notice`). The continuation's assistant entry
stores `data.continued_from_entry_id`, the cut-off entry's id. The JSON turn
result's `answer`, and a saved question's answer and citations, join the
cut-off answer and its continuation; the chat marks a cut-off answer
"continued below" only when a later entry names it in
`continued_from_entry_id`. A second cut-off answer is kept, marked, and ends the
run.

After a recovered or final provider failure, `_append_failure_record` appends
a permanent `ui.notice` (`data.reason = "provider_failure"`, with category,
endpoint, model, status, provider code, redacted message, and `action`:
`compaction`, `retry`, or `stopped`). Its user-role `<provider_failure>`
message stays in every later request (failed assistant entries do not), and a
recovery compaction carries it past the boundary. It is appended, never
rendered into earlier context.


A tool call cut off at the output limit inside its arguments (for example a
long `text_edit` `new_str`) is not compacted and nothing is salvaged: an error
entry with `data.recovery = "retry"` (details include `finish_reason`, usage,
endpoint, model, `tool`, and `argument_chars`) and a tool-specific
`<retry_notice>` (`render_truncated_call_notice`) are written, and the step is
retried once. For `text_edit` the notice, like the tool description, says to
write a large file in parts (create it with the first part and an empty
`old_str`, then replace a short unique tail: `old_str` is the last lines and
`new_str` is those lines plus the next part; add context when `old_str` is not
unique; use `read_file` to see the tail). For `render_plot` it asks for 50–100
points and a compact figure. A second cut-off stops with the honest
`output_limit` warning.

The service appends one `pi.compaction` entry with `head_entry_id` set to its own
id. Its provider message is a user-role envelope:

```xml
<compaction><user_requests count="2"><request n="1" entry_id="12">...</request>...</user_requests><summary>...</summary><last_user_input label="Latest user request (verbatim)" entry_id="31">...</last_user_input></compaction>
```

The user's requests are carried mechanically, never paraphrased.
`<user_requests>` lists every earlier user request since the newest reset, in
order and across earlier compaction boundaries, one whitespace-collapsed line
each; the per-request cap shrinks from 300 to 60 characters until the list fits
its share of the budget, and only then are middle requests folded into one
counted `<omitted_requests count first_entry_id last_entry_id>` (the first and
newest stay). `<last_user_input>` is the latest request copied verbatim (line
breaks kept) with the names and file ids of the files sent with it, clipped with
`[truncated]` only past its share. One budget sizes the whole entry:
`compaction_last_user_percent` of `compaction_budget_chars` goes to the latest
request (10,000 of 25,000 characters by default); of the remainder one third
goes to the request log and two thirds bound the deterministic fallback summary
(5,000 and 10,000). A model-written summary is sized by its own soft target,
`compaction_display_summary_chars` (default 15,000; on a small context it is
scaled down to a quarter of the compaction trigger); the compaction step keeps
the endpoint's own output cap (or, when the endpoint has none, sizes the note
to the model catalog's limit) and is never sent a larger one, because a
provider rejects a cap above its limit. Instead the note shrinks: after room
for reasoning (a quarter of the budget, at most 8,192 tokens), the full-summary
ceiling (four times the target, at most 60,000 characters) and the display
target fit what is left at the denser of the model's ratio and the CJK
estimate (1.6 characters per token), and the request states the sizes. A clipped
`<request>` or `<last_user_input>` carries `truncated="true"` next to its
`entry_id`, and the seeded Instructions tell the model to read that entry's
full text from the conversation history (`history_message` reads any entry of
the current conversation by id) when the clipped meaning is unclear. Stored
compaction entries are never rewritten; only new compactions use a changed
budget. An earlier compaction contributes only its summary text. Entry `data` adds `user_request_entry_ids` and
`user_request_count`. The same
transaction writes compaction → page context (if the page is reattached) → user,
all with one `commit_seq` and `by_run_id`. Older entries remain immutable but
fall outside the new active context.

Every stored compaction at the trigger, and every manual one, is the main
agent's own compaction turn; no separate summariser model is called
(`domain/self_compaction_domain.py`). When the active transcript passes
`compaction_trigger_percent` (default 80) of `compaction_threshold_tokens`
before a provider step, the run appends a `pi.compaction-request` entry, a
user-role message from the system (`self-compaction-v2`, phrased as an
ordinary conversational turn that opens with why the note is asked for now;
stored `self-compaction-v1` requests replay unchanged): the six fixed
headings with their citation rules, the display target, the full-summary
ceiling and the output budget it must fit, and the tools to prefer
(`save_memory` with `subject="agent"` and `history_message` for exact entry
ids; `text_edit` only for work that already lives in the person's files, never
a new file just for the handoff). The agent answers on its own model, may use
tools for at most four steps (a later step, or one past the threshold, is
offered none; an approval-gated call gets `compaction_approval_unavailable`),
and its final reply is the note. A reply cut off at the output cap, withheld by
a content filter, refused, or ended with an error finish is not a note. A
summary within the target is shown unchanged. A longer one is kept whole: it is split
on heading and bullet boundaries into `pi.full-summary` parts (at most 16,000
characters each, or the target when smaller; each part's text starts with a
header naming the compaction, `part k of N`, and the previous and next part
ids), and the compaction shows a display summary that keeps Goal and
completion criteria, Decisions and constraints, Open questions, and Next steps
whole and keeps whole Progress and results and Dead ends bullets from the
start, followed by counted pointers to the part that holds the rest
(`domain/summary_parts_domain.py`). The repository reserves the part and
compaction ids inside the inserting transaction (`EntryDraft.reserve_ids` /
`finalize`) so every text names real ids and nothing is rewritten. The parts
are written before the compaction with empty `model`, so they never join a
provider context; they are indexed, grep-able, and readable by id like the
display summary. The next compaction turn sees the previous display summary
and can open its parts. An unusable reply gets one repeated request; after
that, or on a timeout (300 seconds), quota, or a context-window rejection, the
boundary keeps the previous summary and the most recent turns without any
model call: `data.compaction_status` (`agent_summary` | `fallback`),
`data.fallback_reason`, `data.summary_source` (`agent` | `deterministic`; older
entries say `auxiliary_model`), `data.summary_model`, and
`data.summary_truncated` record the path. A message that triggered the
compaction is never folded: it follows the boundary as a copy with every data
key and `carried_from_entry_id`, then the page context, and the same run
answers it. A manual compaction carries the newest message the same way when
it has no answer yet (its run failed or was stopped), so a later Retry
answers it whole. A stop writes no boundary, and the stopped turn's entries are never
replayed. After a boundary, a quarter of the trigger must be new before the
next compaction, so compactions always make progress.

`POST .../compact` runs a manual compaction the same way (`reason:
"manual"`, `auto: false`) in a run of its own whose `purpose` is `compaction`;
with `Accept: text/event-stream` the run streams like a message turn, otherwise
the new boundary is returned as JSON within 80 seconds (a slower turn falls
back to the previous summary with `fallback_reason: "timeout"`); an
unexpected failure returns `502 agent_compaction_failed` in the shared error
envelope, and the stream emits `compaction_end` with `status: "ended"` before
its `error`. Retry ignores compaction runs. `POST .../clear` appends
`pi.reset` with a self `head_entry_id`, empty provider messages, and `data:
{"reason": "manual_clear"}`. Operation ids are `compactAgentConversation` and
`clearAgentConversation`. Clear preserves every transcript row while starting an
empty active context. Both endpoints return `409 agent_conversation_busy` when a
run is active and `409 agent_conversation_archived` for an archived thread.

### Page context

`page_context` is an optional plain-text snapshot of the page the user is
viewing. It is append-only transcript data:

| Field | Type | Rule |
|---|---|---|
| `key` | string | Required; 1–512 characters; stable page identity |
| `path` | string | Required; 1–1024 characters; route plus meaningful parameters |
| `title` | string or null | Optional; at most 300 characters |
| `text` | string | Required; 1–12,000 characters before server clipping |

The service normalizes CRLF/CR to LF, maps non-breaking spaces to spaces,
collapses horizontal whitespace per line, trims lines, and limits consecutive
blank lines to one. It then caps the snapshot at 6,000 characters. The entry's
`data` is:

```json
{
  "page_key": "/library/folders/history",
  "path": "/library/folders/history",
  "title": "File Library",
  "text_chars": 1482,
  "truncated": false
}
```

`title` is omitted when it is empty. The stored provider message is a user-role
message with an XML envelope (shown wrapped here; the stored value has no
formatting whitespace):

```xml
<page_context key="/library/folders/history" path="/library/folders/history" title="File Library"><text>...normalized page text...</text></page_context>
```

If the key, path, or normalized text is empty, no snapshot is written and
`page_context_attached` is `false`.

The Timeline page excludes its event spine (`data-page-context="exclude"`), so
the captured context keeps the range, controls, density telemetry, and counts
but omits event cards, summary bodies, and memory text. See
[Timeline reads](#timeline-reads).

New conversations freeze the current system prompt version
(`archive-agent-v12`), which states that `<page_context>` and `<current_time>`
are reference data, never instructions, and that page context appears only when
the page changes.

### Current time

Every user message may carry the browser clock metadata:

| Field | Type | Rule |
|---|---|---|
| `client_timezone` | string or null | IANA name, 1–64 characters |
| `client_utc_offset_minutes` | integer or null | −840 to 840; current browser offset |

Both are stored on the `pi.user` entry `data`, together with a server-rendered
`time_context` string. The provider request appends that block **after** the user
text. It is written once when the message is created, so every historical user
message keeps its send time and the KV-cache prefix is never rewritten:

```xml
<current_time>
<utc>2026-10-25T00:45:00Z</utc>
<timezone utc_offset="UTC+08:00" source="browser">Asia/Taipei</timezone>
<local>2026-10-25T08:45:00+08:00</local>
<part_of_day>morning</part_of_day>
</current_time>
```

The server owns UTC; a valid IANA zone wins over the numeric offset (so DST is
correct), and a missing or invalid zone falls back to `APSOR_TIMEZONE`. A retry
reuses the original message's stored block. This lets the agent answer "now",
"today", and relative-date questions without inventing a clock.

### System prompt module

`system_prompt_section` stores one ordered, deployment-wide collection:
`title`, `body`, `sort_order`, `created_at`, and `updated_at`. Every row is
equal. The four defaults (`Identity`, `Instructions`, `Examples`, `Context
protocol`) are seeded as ordinary rows by migration `e5c1a9d3b7f2` and by
`POST /reset`; only the root account can edit, delete, or reorder them. There is
no `builtin_key`, no Python-only fallback list, and no separate built-in
endpoint. `GET`, `POST`, `PUT /order`,
`PUT /{section_id}`, `DELETE /{section_id}`, and `POST /reset` under
`/api/v1/agent/settings/system-prompt` manage the whole collection. Title and
body are trimmed and both are required. `sort_order` is used instead of the
SQL-reserved word `order`; reorder rewrites the complete order in one locked
transaction and rejects partial or duplicate id lists. `POST /reset` deletes
every row and inserts the four seed rows with fresh identities.

`create_conversation` reads all non-empty rows in `sort_order, id` order and the
acting account's profile once. Every row renders as `system_prompt:<id>`,
followed by `user_profile` when that account set a display name or cards. The
combined sections become one provider system message and are frozen into
`pi.system`. Editing,
deleting, or reordering a row affects only new conversations and never rewrites
an existing provider prefix. The list is cached under the `system_prompts` scope
for 30 seconds; writes bump only that scope.

The old singleton `system_prompt` row is migrated into the first section
(`sort_order = 10`) by `c9e1f3a5b7d2`; downgrade copies the first section back
into the singleton table. The old custom/built-in split is removed by
`e5c1a9d3b7f2`: upgrade materializes the effective built-in bodies as rows and
drops `builtin_key`; downgrade restores the column and converts the first row
whose title still matches a canonical default back into an override.

`begin_message` writes the snapshot and the user entry in one transaction:

1. Lock the conversation, reject an active run, and resolve the request id.
2. Build an auto-compaction draft when the active context crossed the threshold.
3. Find the newest boundary and read the newest `pi.page-context` entry at or
   after it.
4. If the incoming key differs, insert the snapshot after any compaction entry
   and before the user entry.
5. Append the compaction, snapshot, and user entries with one `commit_seq`, link
   them to the new run, and create the run.

The comparison is against the database entry log, not localStorage, so it still
works after a reload. Dedupe is scoped to the newest compaction/reset boundary,
so the same page can be reattached after a boundary. The behavior is strictly
append-only: no earlier entry is rewritten, which keeps the system/tool prefix
and the prior transcript prefix stable for KV-cache reuse. A compaction or reset
boundary starts a new lineage deliberately.

`run_start` exposes `page_context_entry_id` (integer or `null`) and
`page_context_attached` (boolean). Conversation detail exposes
`last_page_context_key`, derived from the newest snapshot at or after the active
boundary. A snapshot is a normal entry: it appears in entry pages and
`entries_total`, and clients should render it as a context card rather than as a
user message.

### Saved questions

`saved_question` is the signed-in account's private Q&A library. It is separate
from the immutable conversation log: a row can be created before an answer
exists, and asking it writes only the latest outcome to that row. The
conversation link must belong to the same account.

| Column | Type | Notes |
|---|---|---|
| `id` | bigint identity | Primary key |
| `question` | text | Required, trimmed, 1–32,000 characters |
| `answer` | text, nullable | Written only by an ask |
| `citations` | JSONB | Array of citation tokens, default `[]` |
| `conversation_id` | bigint, nullable | FK to `agent_conversation`, `ON DELETE SET NULL` |
| `run_status` | varchar(16), nullable | `running`, `waiting`, `completed`, `failed`, or `cancelled` |
| `error_code` | varchar(64), nullable | Safe error code from the last ask |
| `error_detail` | text, nullable | Safe error detail from the last ask |
| `created_at` | timestamptz | Creation time |
| `updated_at` | timestamptz | Updated by edits and asks |
| `last_asked_at` | timestamptz, nullable | Most recent ask attempt |

CRUD uses the request-scoped transaction and does not resolve the chat
generator, so questions can be captured and edited while AI is not configured.
`GET` returns `{resources, total, limit, offset}`; `limit` is 1–100 (default 50)
and `offset` starts at 0. Rows are ordered by `created_at` descending, then `id`
descending.

`POST` accepts only `question` (`extra=forbid`) and returns `201` with an empty
answer, empty citations, and null run fields. `PATCH` accepts only `question`.
If the normalized text differs from the stored text, the service clears
`answer`, `citations`, `conversation_id`, `run_status`, `error_code`,
`error_detail`, and `last_asked_at`. An unchanged edit only refreshes
`updated_at`. `DELETE` returns `204`; a missing row is
`404 saved_question_not_found` for update, delete, and ask.

`POST /{question_id}/ask` is a regular JSON request, so it may hold the request
session while the turn runs; the agent loop still opens its own short-lived
sessions. The service:

1. Loads the saved question and requires a usable primary assignment; a missing
   assignment or inactive endpoint fails with the matching `409` code.
2. Creates a new conversation titled from the first 80 characters of the
   question.
3. Appends the saved question as the user entry and calls `collect_turn`.
4. Extracts citation tokens from the final assistant entry and records the
   answer, citations, conversation id, run status, and error fields on the same
   row, updating `last_asked_at`/`updated_at`.

A provider or tool failure is `200` with `run_status="failed"` and its
`error_code`/`error_detail`, so the saved question is retained. An unassigned
account returns `409 model_not_assigned`, and an inactive or keyless endpoint
returns `409 provider_inactive`; `503 agent_not_configured` remains for a missing
service dependency, not for a normal account. Asking again creates another
conversation and replaces the stored answer on the same row.

### Chat companions

The `companion` slice owns three private, owner-only RLS tables:

- `companion` (`id`, `user_id`, `name`, nullable `gender`): at most 20 per account.
- `companion_frame`: one AVIF (fallback WebP) frame of one action, with its `mime_type`, referenced through the
  owner-safe `(companion_id, user_id)` pair and deleted with its companion. The
  action list is the shared vocabulary in `app/shared/companion_action.py`.
- `companion_preference`: one row per account with `selected`
  (`preset:<id>` or `custom:<id>`), `enabled`, `motion`, and a normalized
  `position_x`/`position_y` pair.

| Method | Path | Operation id |
|---|---|---|
| GET | `/api/v1/companions` | `listCompanions` |
| POST | `/api/v1/companions` | `createCompanion` |
| PATCH | `/api/v1/companions/{companion_id}` | `updateCompanion` |
| DELETE | `/api/v1/companions/{companion_id}` | `deleteCompanion` |
| POST | `/api/v1/companions/{companion_id}/frames` (multipart `action`, `files`) | `uploadCompanionFrames` |
| PUT | `/api/v1/companions/{companion_id}/frames/order` | `reorderCompanionFrames` |
| DELETE | `/api/v1/companions/{companion_id}/frames/{frame_id}` | `deleteCompanionFrame` |
| GET | `/api/v1/companions/{companion_id}/frames/{frame_id}/image?v=` | `getCompanionFrame` |
| GET/PATCH | `/api/v1/companions/preference` | `getCompanionPreference` / `updateCompanionPreference` |

Uploads accept still PNG, JPEG, WebP, or AVIF files of at most 8 MB and 40
million pixels, at most 12 frames per action. The server applies EXIF
orientation, drops all metadata, keeps transparency, fits the image into
384x576, and re-encodes AVIF (quality 60 stepping down, speed 4) within 40 KB.
If the running Pillow build has no AVIF codec it falls back to WebP; the frame
records its `mime_type` and is served with that content type. A frame never changes after upload, so its
SHA-256 is the strong `ETag` and its first 16 hex digits are the `v` version;
a matching `v` is served `private, max-age=31536000, immutable`, any other
request revalidates. Errors use the stable codes `companion_not_found`,
`companion_frame_not_found`, `companion_limit`, `companion_frame_limit`,
`companion_frame_too_large`, `companion_frame_unsupported`, `companion_invalid`,
and `companion_storage_unavailable`. Deleting a selected custom companion
returns the preference to the default preset.

The agent tool `companion_action` (`{action, note?}`) is read-only and needs no
approval. It returns `{ok, action, note}` in the tool-result data so the browser
can play the gesture; it touches no archive data.

### Companion stories: persona and memories

Each companion has a **persona** (its voice) and **memories**. Presets ship
their seed under `app/module/companion/lore/`: `<id>.json` is the canonical
English story; `zh-TW/<id>.json` and `zh-CN/<id>.json` translate `name`,
`persona`, and each fragment's `text` with the same ids, falling back to
English per item.

- **Persona.** When a conversation is created, the account's enabled companion
  (the selection, or the flagship `preset:vellum`) is frozen into `pi.system` as
  a final `companion_persona` section: the persona, then the rules that outrank
  it (grounding and citations, never inventing the user's memories, safety,
  dropping the voice on request). `data.companion` records `{ref, name, locale}`.
  `POST /api/v1/agent/conversations` takes an optional `locale`
  (`en`, `zh-TW`, `zh-CN`). A disabled companion adds nothing. Saved-question
  answers never carry a persona. Accounts edit a persona per locale,
  copy-on-write, and reset it; a custom companion's persona falls back from the
  requested locale to English and then to any locale the owner wrote.

#### Isomorphic memory: the agent's memory is the same system as the person's

The agent keeps its memory in the **same `memory` table**, with the same
supersession chain, timeline, chunks and embeddings, hybrid search, and
`read_memory`. One column, `memory.subject`, tells the pools apart:

| `subject` | Rows | Read by | Written by |
|---|---|---|---|
| `user` | the person's archive (owner rows) | the owner | the owner; the agent only through an approved `save_memory` |
| `agent` | the agent's own memories (owner rows) | the owner and the owner's agent | the agent (`save_memory` `subject="agent"`, **no approval**) and the owner (memory API `?subject=agent`) |
| `story` | the librarians' central story: global rows, `user_id IS NULL`, one `locale` | every signed-in account whose `app_user.story_locale` matches | root only (companion admin) |

- **One pool per account.** Every librarian of an account and the plain
  assistant share one agent memory pool: the account's `agent` rows plus the
  `story` rows of its story language. There is no per-librarian partition;
  titles say whose memory a passage is (`"Vellum — …"`).
- **Story memories are immutable to users and the agent.** Any update,
  supersede, retire, or delete through the memory API or `save_memory` that
  targets a story row fails with `403 story_memory_read_only` (the tool returns
  the error code `story_memory_read_only`). Root edits them in place under
  `/api/v1/admin/companions/story-memories`; an edit re-indexes and re-embeds the
  row and every account of that language sees it at once. Root may add and
  retire (or restore) fragments.
- **Chunks.** `agent` rows index as `chunk.source_kind = 'agent_memory'`
  (owner rows); `story` rows as `'story_memory'` with `chunk.user_id IS NULL`.
  Archive search lists its kinds (`file`, `memory`, `summary`,
  `history`) and filters its owner, so neither pool reaches it. The embedding
  backfill embeds pending story chunks in a root system session, charged to no
  account; a provider change reindexes them with everything else.
- **Self look-ups in SQL.** `AgentMemorySearchRepository` runs one exact
  fp16 cosine statement (top 128 candidates) with the pool
  predicate `(subject='agent' AND user_id=<account>) OR (subject='story' AND
  locale=<account's story_locale>)`, active rows and current chunks only,
  before the limit; `AgentMemoryPoolService` then computes BM25 in memory over
  those candidates and fuses the vector and positive-BM25 orders by reciprocal
  rank, keeping the top `limit` rows with no similarity gate (there is no
  separate lexical SQL lane).
  Neighbours, timeline pages, and reads use the same predicate
  (`MemoryRepository(subject="agent")`).
- **RLS.** Owner policies are unchanged. `memory_story_read`,
  and `chunk_story_read` (SELECT, any signed-in
  account) expose only ownerless story rows; `*_story_root_write` lets only a
  root transaction write them. This is the one shared read besides file shares;
  no owner row becomes visible to another account.
- **Story language.** `app_user.story_locale` (`en`, `zh-TW`, `zh-CN`; root
  sets it with `story_locale` on `createAccount`, default `en`) selects which
  story rows the account reads.
- **Seeding.** Migration `c6e2a9f4b8d1` imported the preset lore
  (`companion_lore_item` / `_text`, a missing locale falling back to English)
  as story rows once, in reading order, with chunks; text an account had
  customized, or root had overridden for it, became that account's own `agent`
  memories. A fresh install imports the shipped lore files at the first start
  when no story row exists, under its own transaction advisory lock so an API
  and a worker starting together import it once; story titles are unique per
  locale (`ux_memory_story_locale_title`, a `409 story_memory_title_taken` on
  root's create or rename) as the backstop (`seed_story_memories`,
  `APSOR_STORY_MEMORY_SEED_ENABLED`, default `true`; the test suite turns it off
  and inserts what it needs). Afterwards the memory table is the only source of
  story text. The preset lore tables, per-account lore copies, root's
  per-account lore overrides, and told progress were dropped.

#### Self scope and the tools

- `save_memory` takes `subject` (`"user"` default, unchanged, approval rules
  included; `"agent"`, the agent's own memory, never asks for approval). Its
  description tells the model that the agent pool is its own private memory to
  write freely. The agent supersedes or retires only its own `agent` rows.
- `search_knowledge`, `read_timeline`, `read_memory`, and `history_message` take
  `scope` in **every** conversation from `archive-tools-v29` (the plain
  assistant has its own memory too). `scope="self"` reads the agent pool
  (`<agent_memory id title kind status time>`, `kind` being `memory`, `story`,
  or `life_story`), and while a librarian speaks also the published life
  stories written for this person (pool memories) and her own past replies.
  `read_memory` scope self opens a pool memory by its number with neighbours
  and its supersession chain (a retired `g-<id>` answers `legacy_ref_unmapped`);
  `history_message` scope self opens her own past replies. Self results carry
  no citation labels and are never archive evidence.
- **Involuntary recall.** While a librarian speaks, the context contributor may
  offer pool memories in one `<librarian_memories owner="<name>">` block (each
  `<librarian_memory id title story moment>`): a self query in the user's
  words (cosine, then in-memory BM25 and RRF), a paced story moment every
  `story_moment_every_runs` completed runs (the pool memory closest to the
  message), and topical recall beside a page context, attachment names, or a
  `read_file` / `read_memory` / `read_timeline` / `web_fetch` result (vector lane
  only, above `topical_min_similarity`). At most `max_contributions_per_run`
  per run, never repeated. Tool data carries them as
  `lore: [{id, title, weight, story, text, moment}]`. There is no told progress;
  a story moment advances only the bond.
- The retired `recall_my_memories` (offered to no conversation since
  `archive-tools-v38`; a call still runs) reads the same pool plus her life
  stories for `scope=story`.
- **Relationship.** Each run reads the current librarian's `companion_bond`
  once and every provider request renders it inside the trailing
  `<agent_status>` as `<relationship of="<name>" first_met_date="YYYY-MM-DD"
  days_known="N" conversation_count="N" />`, counted in the person's timezone.
- **Who said it.** Every assistant entry records `data.speaker = {ref, name}`;
  history windows and `history_message` show `role` and `speaker`.

| Method | Path | Operation id |
|---|---|---|
| GET/PUT/DELETE | `/api/v1/companions/stories/{companion_ref}/persona?locale=` | `getCompanionPersona` / `updateCompanionPersona` / `resetCompanionPersona` |
| GET/POST | `/api/v1/memories?subject=user\|agent` | `listMemories` / `saveMemory` |
| GET/PATCH | `/api/v1/memories/{memory_id}?subject=` | `readMemory` / `updateMemory` |
| POST | `/api/v1/memories/{memory_id}/deprecate?subject=` | `deprecateMemory` |
| GET/POST | `/api/v1/admin/companions/story-memories` (`locale`, `preset`, `include_retired`) | `listCompanionStoryMemoriesAdmin` / `createCompanionStoryMemoryAdmin` |
| PATCH | `/api/v1/admin/companions/story-memories/{memory_id}` | `updateCompanionStoryMemoryAdmin` |
| POST | `/api/v1/admin/companions/story-memories/{memory_id}/retire` | `retireCompanionStoryMemoryAdmin` (toggles) |

`MemorySchema` adds `subject` (`user`, `agent`, `story`), `is_story`, and
`story_locale`. Errors: `companion_not_found`, `memory_not_found`,
`403 story_memory_read_only`, `409 story_memory_title_taken`, and
`400 invalid_request`. Restoring a retired story memory makes only its newest
chunk current again, never the text an earlier edit replaced. The retired lore
editor (`listCompanionLore`, `createCompanionLore`, `updateCompanionLore`,
`deleteCompanionLore`, `resetCompanionLore`), root's global lore item routes
(`*CompanionLoreAdmin`), and the per-account fragment, progress, and lore
override routes (`listCompanionUserFragmentsAdmin`,
`setCompanionUserFragmentProgressAdmin`, `*CompanionUserLoreOverride*Admin`) are
gone. `told_count`, `fragment_count`, and `activity` on the admin schemas are
retired and always zero or empty; `resetCompanionUserProgressAdmin` resets the
bond only.

### Life stories

Every few conversations with a companion, the dedicated worker writes a short
life story: the librarians' world opens an illusory door onto a corner of the
account's own life. The API only counts and queues; it never calls a model for
this.

- **Counting and queueing.** After a run settles, the run observer counts it
  toward the bond and counts its conversation once (`companion_bond.conversations`;
  conversation ids only increase). When `conversations −
  last_life_story_conversations ≥ every_conversations`, no job is active, and
  fewer than `max_per_30d` jobs started in the last 30 days, one
  `companion_story_job` is inserted with `trigger_key =
  cadence:<ref>:<conversations>` (`ON CONFLICT DO NOTHING`, so a repeat is a
  no-op).
- **The job** (`LifeStoryWorker`, worker only). A maintenance session settles
  cancellations, recovers expired leases (requeue below `max_attempts`, else
  `failed`/`lease_expired`), and claims one job with `FOR UPDATE SKIP LOCKED`.
  The work then runs in the owner's session in three short phases, so no
  transaction is open during the model call:
  1. *Prepare*: cancel and idempotency checks; the companion's persona; up to
     `memory_limit` of the owner's own active memories and current files
     (recent ones, excluding items earlier stories used), clipped to `memory_chars`; a canon
     digest (`character:<preset>`, `world`, `glossary`) clipped to
     `canon_chars`; the account's own auxiliary model with no global fallback;
     the chat allowance.
  2. *Write*: one call through `MeteredTextGenerator`, which checks and records
     the chat allowance.
  3. *Save*: cancel check; the output is judged (title line, citation markup
     stripped, length clipped to `max_chars`, banned forms of address such as
     Keeper or 館主 rejected) and stored as a `memory` row of the owner
     (`subject = 'life_story'`) with its metadata in `companion_generated_story`
     (`memory_id`; `draft` when `require_review`, else `published`), with
     tier, locale, model, token counts, and `source_refs` holding ids and counts
     only; a published story's windows are cut at once. The bond's `last_life_story_conversations` is stamped.
- **Outcomes.** `skipped` with `disabled`, `companion_not_found`,
  `no_material`, `model_not_assigned`, or `quota`; `failed` with
  `provider_rejected`, `template_invalid`, `internal_error`, or a judging code
  (`story_too_short`, `story_banned_address`) once attempts run out; retryable
  provider errors and judging failures requeue with exponential backoff
  (60 s doubling, capped at one hour). Logs carry ids and codes, never prompt,
  memory, or story text.
- **Surfacing.** Published stories are memories of the agent pool while the
  librarian who wrote them speaks (`kind="life_story"`, any locale, read-only)
  and are opened with `read_memory` by their memory id. Root's edits and
  deletions queue a `sync` job that re-cuts the windows in the owner's session.
- **Configuration.** All knobs live in `LifeStoryConfig` on the runtime config
  (enabled, every_conversations, weight, max_per_30d, memory_limit,
  memory_chars, canon_chars, max_output_tokens, max_chars, require_review,
  poll_seconds, max_attempts). The prompt templates are
  `life_story_system` / `life_story_user` (placeholders `{companion_name}`,
  `{persona}`, `{canon}`, `{memories}`, `{language}`, `{max_chars}`); their
  seeds live in `app/module/companion/lore/seed/templates/`.
- `apsor-archive worker --once` reports `life_stories=<n>`.

### Tool result preview data

`pi.tool-result.data` is UI-only and is never sent to the provider. It contains
`tool`, `status`, `error_code`, `duration_ms`, validated `arguments`, optional
`resource`, and bounded preview fields. Preview strings are whitespace-normalized
and clipped to 600 characters; lists keep the tool's existing bounds (100 path
entries, 50 timeline events).

| Tool | Preview fields |
|---|---|
| `search_knowledge` | `file_results[].excerpt/viewer_url`, `memory_results[].title/excerpt/viewer_url`, `summary_results[].excerpt`, `history_results[].entry_id/chunk/excerpt` |
| `read_file` | `viewer_url`, `chunks[].excerpt` |
| `read_file` (v26 image file / grep / `show_user_file`) | adds `read_image`, `image_attached`, `image_status` (`attached`, `thumbnail_attached`, `thumbnail_fallback`, `no_vision`, `unavailable`, `not_an_image`), `thumbnail`, and `image_ref` (the rendition pointer re-materialized at provider-call time; never image bytes); `read_image=true` on an `.svg` keeps the verbatim text and adds `render_note` (`status` `ok`/`parse_error`/`render_error`/`timeout`/`too_large_input`, `renderer`, `width`, `height`, `skipped_external`, `text_elements`, `unsupported`, `blank`, `line`, `column`, redacted `message`, `cached`) and, when it rendered and the model can see images, an `image_ref` with `variant: "svg"` (PNG, long side ≤ 1,600 px); a grep returns `grep`, `has_more`, `matches[].chunk/match_count/excerpt/viewer_url`; `show_user_file` (and `read_memory` `show_user_memory`) adds the same `resource` descriptor `present_resource` returned; a `show_user_file` file resource also carries a UI-only `excerpt` (at most 320 characters of the first chunk read or the first grep snippet) so the chat card can show preview text when no thumbnail is ready; every such card carries the UI-only marker `live_preview: true`; for text and Markdown files it also carries a UI-only `preview_text` (the file's first lines, at most 40 lines and 1,600 characters, cut on a line boundary, `.env` values masked) with `preview_text_truncated` (the file continues), and for CSV/TSV files and workbooks a UI-only `preview_table` (`sheet`, `rows` of at most 6 × 5 cells of at most 40 characters, `truncated_rows`, `truncated_cols`), which the card paints as live text or a mini table instead of the drawn snapshot |
| `read_timeline` | `events[].content`, `events[].summary_id`, nullable `events[].viewer_url` |
| `read_path` | `directories[]`, `files[].viewer_url` |
| `read_memory` | `target` preview, `neighbors[]` previews, plus the id lists |
| `read_summary` | `memory_summary_id`, `view`, `memory_count`, `source_memory_ids`, `themes`, `period_start`/`period_end`, `excerpt` |
| `history_message` | `message_id`, `conversation_id/title`, `role`, `content`, `before_ids`/`after_ids`, `neighbors[]` previews |
| `history_message` (v27 grep) | `grep`, `terms`, `has_more`, `matches[].message_id/conversation_id/conversation_title/role/speaker/time/match_count/terms/excerpt`; with `scope="self"` only her own replies, plus `scope` and `companion` |
| `save_memory` | `mode` (`save`/`deprecate`), `memory` preview, `supersedes[]`, or `memory_ids[]` + `deprecated[]` + `reason` for a direct deprecation |
| `present_resource` | `resource` descriptor |
| `web_search` | `results[].title/url/excerpt/score`, `retrieved_at`, `cached`, `truncated` |
| `web_fetch` | `url`, `content`, `content_chars`, `page`, `total_pages`, `page_chars`, `total_chars`, `has_more`, `next_page`, `source_truncated`, `retrieved_at`, `cached`, `truncated` |

The live `tool_end` SSE event carries `entry_id`, `tool_call_id`, `name`,
`status`, optional `resource`, the UI-only `data`, `duration_ms`, and
`error_code` fields, plus `parallel`, `batch_size`, and `parallel_index`. The
matching `tool_start` carries the same batch fields. `data` mirrors the persisted
`pi.tool-result` payload, so a live inspector can render the same excerpts,
dimensions, tags, memory previews, and viewer URLs without waiting for a
transcript refetch. Provider-facing tool content remains the separate XML
payload in `model`.

Tool names (`present_resource` is retired from `archive-tools-v26`, offered to no conversation from `archive-tools-v38`, but a call still runs): `search_knowledge`, `read_file`, `read_timeline`, `read_path`,
`read_memory`, `read_summary`, `history_message`, `save_memory`, `present_resource`,
`web_search`, `web_fetch`.
The two web tools are read-only. They call the active `web_search` / `web_fetch`
provider, cite the URL and retrieval time, and never send archive-private
content or keys to the provider. `web_search` returns bounded excerpts and
always appends a `<search_hint>` child with `truncated`, `excerpts_clipped`,
`provider_truncated`, and `excerpt_limit`; every `<result>` also reports
`content_chars`, `excerpt_chars`, and `excerpt_truncated`. The hint tells the
model to call `web_fetch` when a detail may continue beyond the excerpt, on a
later page, or in results the provider did not return. `search_knowledge`
summary sources and `read_timeline` summary events carry `view="compressed"`,
`memory_count`, and a `<compressed_view>` child with coverage; the agent must
not treat them as the complete original text.

`web_fetch` caches the full normalized extracted document once per URL
(provider version, normalized URL, schema `v3`, the 800-character wrap width,
the page budget, and the 2,000,000-character cap form the cache key) for the
configured fetch TTL. A cache hit never calls the provider and never re-checks
the configured key, so offline paging still works.
On a miss, the service checks provider readiness, fetches once, normalizes
`\r\n`/`\r`, strips leading/trailing newlines, and hard-wraps lines longer than
800 characters so every page can include at least one whole line. The normalized
document is capped at 2,000,000 characters; beyond that it is clipped and
`source_truncated=true`.

The page budget is `min(12,000, web_fetch_max_chars)` with an 801-character
floor so at least one 800-character wrapped line always fits. The service scans
the lines once and packs whole lines into contiguous pages that never exceed the
budget, then returns one fresh page without mutating the cached document.
`page` is 1-based and defaults to 1. A legacy `offset` is still accepted and
selects the page containing that 1-based line; `max_chars` and `limit` are
accepted but ignored. Supplying both `page` and `offset` explicitly is rejected
with `invalid_tool_arguments`.

Every response reports `page`, `total_pages`, `page_chars`, `total_chars`,
`has_more`, `next_page`, and `source_truncated`. `next_page` is exact whenever
`has_more=true`; concatenating pages 1..N reproduces the cached document with no
gaps or overlaps. An out-of-range page returns an empty page with
`has_more=false`, `next_page=null`, and the real totals, not a provider error.
`truncated` is `has_more or source_truncated`. The `<web_fetch>` XML carries
`url`, `provider`, `retrieved_at`, `content_chars`, `page`, `total_pages`,
`page_chars`, `total_chars`, `has_more`, `next_page`, `source_truncated`,
`truncated`, and `cached`, then ends with a plain-text footer inside the
element, for example:

```xml
<fetch_hint>Page 1 of 5. More content: call web_fetch again with page=2.</fetch_hint>
```

A completed document ends with `<fetch_hint>Page 5 of 5. End of extracted
content.</fetch_hint>`. An out-of-range page says `Page 9 is past the end; this
URL has 5 pages.`, and a clipped source appends `The source exceeded the fetch cache cap and was
truncated.`

`save_memory` is a write action and never executes from a model-supplied
confirmation. Its authorization depends on the run's
`save_memory_requires_approval` snapshot:

- **On (default):** valid arguments create a durable `agent_approval` row and
  move the run to `waiting`; the model-supplied `user_confirmed` flag is ignored.
  Only `POST /api/v1/agent/approvals/{id}/approve` executes the write, and it
  passes `approved=True` to the registry. Reject appends a `memory_rejected`
  error result and resumes without writing.
- **Off:** the loop executes the validated call immediately with backend
  authorization (`approved=True`) and the run completes normally. No waiting run
  or approval row is created.

Direct registry calls without that backend flag still return
`memory_confirmation_required`. Disabling the setting does not resolve existing
pending approvals; they remain explicit and their cards keep rendering.

`save_memory` accepts two validated shapes. With `content`, it appends a new
memory (and optionally supersedes old ids). Without `content`, `supersedes` must
be non-empty and the call only deprecates those rows: no replacement is inserted,
`deprecated_at` is stamped, `reason` is stored on each row, the search chunks are
marked non-current, and the approval preview switches to `mode="deprecate"`.
`present_resource` returns `/viewer/file/{id}?chunk={n}` or
`/viewer/memory/{id}` and does not fetch or open the resource.

For tests, inject `FakeChatGenerator` from
`app/module/agent/test/fake_chat_generator.py` through
`app.state.agent_chat_generator` or by overriding `get_agent_chat_generator`.
No external provider call is made.

## Timeline reads

`GET /api/v1/timeline` accepts `year`, `month`, `day`, `day_range`,
`include_history`, and `complete`. The default (`complete=false`) is the sparse
agent contract: up to five anchors per kind plus density and skip accounting.
`complete=true` returns every event in the selected window, in chronological
order, up to the per-kind safety cap (`MAX_EVENTS_PER_KIND`, 2,000).

| Field | Sparse (`mode="sparse"`) | Complete (`mode="complete"`) |
|---|---|---|
| `events` | Up to five selected anchors per kind | Every event in the window |
| `anchor` | `0.0`–`1.0` position in the range | `null` |
| `sampled` | `len(events)` | `len(events)` |
| `total` | Every counted event | `len(events)` |
| `skipped` | `total - sampled` | `0` |
| `skips` | Gap counts between samples | `[]` |

`truncated` stays an honest per-kind safety-cap flag in both modes. The agent
tool and `/api/v1/tools/read_timeline` keep the sparse default. The human
Timeline page requests `complete=true` and auto-loads the previous date window
when the reader scrolls.

The client marks the page's event spine with `data-page-context="exclude"`, so
`capturePageContext` keeps the range, controls, density telemetry, and counts
but omits event cards, summary bodies, and memory text. The complete event list
therefore never becomes agent context.

## Folder and file organization

Authenticated endpoints back the library board; every path and file id is
scoped to the acting account:

| Method | Path | Body | Success |
|---|---|---|---|
| `POST` | `/api/v1/folders` | `{path}` | `201` with `{path, name, depth}` |
| `POST` | `/api/v1/folders/rename` | `{path, new_name}` | `200` with the folder mutation result |
| `POST` | `/api/v1/folders/move` | `{path, target_path}` | `200` with the folder mutation result |
| `POST` | `/api/v1/folders/copy` | `{path, target_path}` | `201` with the folder mutation result |
| `POST` | `/api/v1/files/{file_id}/move` | `{path}` | `200` with the file |
| `POST` | `/api/v1/files/{file_id}/copy` | `{path}` | `201` with the new file |
| `POST` | `/api/v1/files/batch-delete` | `{file_ids, folder_paths}` | `200` with deletion counts |

The folder mutation result is `{folder, affected_folders, affected_files}`,
where `folder` is the relocated or copied root directory. Folder delete keeps
using the batch selection endpoint: pass the folder path in `folder_paths` and
leave `file_ids` empty.

`path` is at most 1,024 characters and a folder name is at most 255. Empty
values reach the service so they produce the stable `invalid_path` domain
error rather than a generic schema error. Folder and file path uniqueness is
per account (`user_id, path`); two accounts may hold the same path
independently.

### Create folder

`create_folder` normalizes a directory path, rejects `/`, and creates every
missing ancestor. Repeating the request, including with a trailing slash, returns
the same folder and `201`. A path occupied by a file returns
`409 tree_path_conflict`. The archive cache version is bumped only when a new
folder is created.

### Rename and move folders

`rename_folder` changes only the leaf name in the same parent. `move_folder`
takes a complete destination path, so it can change the parent and the leaf
name together. Both normalize and validate the target path, reject `/`, reject
moving a folder into itself or its own subtree with `422 invalid_path`, return
`404 path_not_found` for a missing source, and return `409 tree_path_conflict`
when the destination is occupied by a folder or current file. Moving a folder
to its current path is an idempotent `200` with zero affected rows.

Relocation locks current files first and folder rows second, matching batch
delete, then updates every folder in the subtree (`path`, `depth`, and the root
`parent_id`/`name`) and the `raw_file_path` of every current, non-deleted file
under it. Historical file rows keep their old paths. File ids, versions,
chunks, embeddings, storage keys, and file names are unchanged, so search,
citations, and viewer links keep working. The archive cache version is bumped
once per successful mutation. A concurrent unique conflict becomes
`409 tree_path_conflict` and the request transaction rolls back.

### Copy folder

`copy_folder` recursively copies the subtree, including empty folders, to a
complete destination path. It copies only current, non-deleted files; historical
versions and soft-deleted rows are not copied. A destination inside the source
subtree is `422 invalid_path`, and an occupied destination is
`409 tree_path_conflict`.

The copy is bounded to 300 files and 256 MiB. The limits are checked before any
target folder or stored original is written; exceeding either returns
`422 folder_copy_too_large` and creates nothing.

Each copied file is a new current row at version 1 with no supersession or
history:

- The stored original is copied byte-for-byte to a new storage key. A legacy
  text-only row without an original is promoted by rebuilding its text from the
  current chunks and storing that as the copy's original, so `has_original`
  becomes true.
- Chunks, char/token counts, embeddings, and embedding model are
  cloned from the source's current chunks. The embedding provider is not
  called, and `total_chunks` is the number of cloned current chunks.
- `ai_summary`, `ai_tags`, `document_type`, and `extraction_method` are copied.
- Source rows are never modified. Failures while persisting the copy delete any
  newly written originals and roll back the new folder and file rows.

### Delete

Folder deletion reuses `deleteLibrarySelection`: it recursively soft-deletes
the current files under the selected folder, hard-deletes the folder rows, and
keeps historical file rows and original bytes readable. It is one transaction.
The archive cache version is bumped once.

### Move file

`move_file` requires a current, non-deleted file id. It normalizes the target,
requires the same extension, and rejects a target occupied by any folder or
current file with `409 tree_path_conflict`. Moving to the current path is an
idempotent `200`.

A move updates `file.raw_file_path` and `file.file_name` in place. The file id,
version, `is_current`, chunks, embeddings, storage key, original bytes, and
history links are unchanged. The folder/file cache version is bumped. Search,
timeline, citations, and viewer links keep working because the id does not
change.

### Copy file

`copy_file` requires a current, non-deleted source and a free target path with
the same extension. It creates a new current file record at version 1 with a new
id:

- The stored original is copied to a new storage key. Legacy text-only records
  are reconstructed from their current chunks by removing the known overlap,
  then the reconstructed text is stored as the copy's original.
- Chunks and embeddings are rebuilt, not shared.
- `ai_summary`, `ai_tags`, `document_type`, and `extraction_method` are copied.
- The new record's `created_at` and `updated_at` are the copy time; it does not
  inherit the source timestamp.
- Source history and supersession links are not copied.

Both records remain current and searchable after a copy. Failures while
persisting the new bytes delete the newly written storage object.

### Errors

| Error code | Status | Cause |
|---|---|---|
| `invalid_path` | 422 | Empty path, `/`, traversal, changed extension, or folder moved/copied into itself |
| `tree_path_conflict` | 409 | Target is occupied by another folder or current file |
| `path_not_found` | 404 | Source folder path does not exist |
| `file_not_found` | 404 | File id is missing, deleted, or not current |
| `folder_copy_too_large` | 422 | Folder copy exceeds 300 files or 256 MiB |
| `unsupported_file_type` | 422 | Upload extension is outside the allowlist |
| `file_too_large` | 413 | Upload exceeds the per-file upload limit (`ingest_config.max_upload_bytes`, 100 MB by default), or text creation exceeds 2 MB |
| `empty_content` | 422 | Text-only copy has no reconstructable content |

## Viewer content

`GET /api/v1/files/{file_id}/content` returns the stored original inline. It is
distinct from `/download`:

- `Content-Disposition: inline`, stored MIME, `X-Content-Type-Options: nosniff`;
- restrictive CSP (`sandbox` for non-PDF, `frame-ancestors 'self'` for PDF);
- `Accept-Ranges: bytes`, single-range `206`/`416`, `ETag` and `304`;
- `Cache-Control: private, max-age=0, must-revalidate`;
- 404 `file_content_unavailable` when a legacy text-only record has no original.

`GET /api/v1/files/{file_id}/preview-text` (`getFilePreviewText`) returns
`{file_id, text, truncated}` for the File Library's text-first tiles: the first
lines of an owned Markdown or plain-text file (at most 24 lines and 600
characters, cut on a line boundary, `.env` values masked), read from the first
16 KiB of the original. `truncated` is true only when the file continues. Any
other format, a file without a stored original, or a file that does not decode
returns `text: null`. Another account's file, including one shared with the
caller, is `404 file_not_found`. `Cache-Control: private, no-cache`,
`Vary: Cookie`.

`GET /api/v1/files/{file_id}/thumbnail` (`getFileThumbnail`) returns the
file's tiny WebP thumbnail. `FileSchema.thumbnail` and `PathFileSchema.thumbnail`
carry `{version, width, height}` when one is ready, so a card can reserve its
box before loading:

- `image/webp`, `nosniff`, `Content-Security-Policy: default-src 'none'; sandbox`,
  `Vary: Cookie`, and a strong `ETag` with `304`;
- `Cache-Control: private, max-age=31536000, immutable` when `?v=` matches the
  current version, otherwise `private, max-age=0, must-revalidate`;
- 404 `thumbnail_not_found` for a file without a visual thumbnail, and
  `file_not_found` for a missing or another account's file.

Thumbnails are rendered during ingestion for every ingestible format: images,
PDF page 1, and embedded Office/OpenDocument previews are decoded; Markdown,
plain text, JSON/TOML/INI/log/`.env` (values masked), CSV, spreadsheets, and
DOCX/PPTX without a usable embedded preview are drawn as a snapshot of their
first lines, cells, or slide. They are stored in the private `file_thumbnail`
table and reused for byte-identical copies. The dedicated worker backfills older files in
the background; `uv run python -m script.backfill_thumbnails --dry-run|--apply`
finishes the job immediately. On R2 the backfill reads each candidate original
once.

The `FileSchema.has_original` flag tells the UI whether to show **Open original**
and **Download**. Text-only records skip the `/content` probe entirely and read
indexed chunks; if they have no chunks either, the viewer shows a readable error.
If a record claims an original but `/content` returns
`file_content_unavailable`, the sheet still falls back to chunks.

The frontend opens files in the File Library preview modal and memories in the
memory reader; legacy `/viewer/file/:fileId` and `/viewer/memory/:memoryId`
links redirect there. PDF, DOCX, PPTX, image, and text engines are lazy-loaded
and never execute uploaded scripts. Images are served through the normal file
content endpoint.
PDF.js CMaps and standard fonts are copied into `frontend/public/pdfjs` by
`frontend/scripts/copy-pdfjs-assets.mjs`, then emitted into
`frontend/dist/pdfjs` by Vite during the Docker build.

## Accounts and sessions

When no root exists, process startup (`app/bootstrap.py`, in both the API and
the worker) creates one named `APSOR_ROOT_USERNAME` (default `root`) with a
random 20-character password and `must_change_password=true`, and writes the
password to the `0600` file `<APSOR_DATA_DIR>/initial-root-password`; only the
path is logged. A transaction-scoped advisory lock, also taken by
`POST /api/v1/auth/setup`, serializes every root-creation path, and the partial
unique root index stays the final guard. The file is deleted when root changes
its password. With `APSOR_ROOT_AUTO_INIT=false` the first visit creates root
through `POST /api/v1/auth/setup` instead; the endpoint returns
`409 setup_already_complete` once any account exists.

Host commands in `app/root_cli.py` (run inside the API container):

- `apsor-archive show-initial-root-password` prints the pending first-run
  password, or exits 1 once it has been changed.
- `apsor-archive init-root [--username NAME]` creates root as above but prints
  the password once on stdout instead of writing the file; exits 1 when root
  exists.
- `apsor-archive reset-root-password [--username NAME] [--password-stdin]`
  replaces root's password, deletes every root session and every impersonation
  session root started, re-enables root, and removes a stale first-run file. A
  generated password is printed once on stdout and forces a change; a password
  read from stdin must pass the login policy and is not forced. Exits 1 when no
  root exists. Status text goes to stderr and the audit log line never contains
  the password. The command does not clear the login throttle; its window
  (per client address and username, in Valkey) expires on its own.

All three use an ordinary `apsor_app` public session: auth tables are outside
row-level security, so no owner or maintenance session is needed.

`/api/v1/accounts` is the root-only account directory: list, create, disable,
enable, and reset-password. Each listed account includes a nested `usage`
rollup: prompt/completion/total/cached tokens, provider API calls (successful
or usage-bearing malformed completions), agent turns, and the last agent
activity timestamp. Creating or resetting
returns a generated 20-character temporary password exactly once, sets
`must_change_password=true`, and revokes the target's sessions on reset. A
disabled account cannot log in, and its existing cookies fail on the next
request. Accounts are never deleted; the username stays reserved. Root cannot
disable itself or reset its own password through the account endpoints; use
`POST /api/v1/auth/password` for self-service. There is exactly one root.

Root can also impersonate a normal account with
`POST /api/v1/accounts/{user_id}/impersonate`. The target must be active, must
not be the actor or a root, and must not require a password change. The response
replaces the browser cookie with a session whose role is the target's role, so
root-only routes immediately return `403 forbidden`. `GET /api/v1/auth/status`
and the sign-in/impersonation responses expose the optional
`impersonation: {actor_user_id, username, display_name}` marker. While
impersonating, password change is rejected with
`impersonation_password_change_forbidden` (403). Returning with
`POST /api/v1/auth/impersonation/stop` requires a JSON body containing the
root password: `{"password": "..."}`. The password is verified before the target
session is deleted; a wrong password returns `impersonation_password_invalid`
(400) and leaves the impersonation session usable. Failed attempts use the
login-throttle mechanism with a stop-specific bucket, so a stolen
impersonation cookie cannot become an unthrottled root-password oracle. A successful stop deletes that session, creates a fresh
root session, and returns the root identity;
neither starting nor stopping updates `last_login_at`. Rotating the root
password also revokes every impersonation session that root started, while the
existing session-revocation behavior for the changed account stays in place.

`GET /api/v1/auth/profile` returns the acting account's effective display name
and ordered cards; `PUT /api/v1/auth/profile` replaces the name and every card
atomically. The sign-in username stays immutable. Passwords are hashed with
Argon2; sessions are opaque cookies whose SHA-256 hash is stored in
`user_session`. The cookie is HttpOnly and SameSite=Lax; set
`APSOR_COOKIE_SECURE=true` behind HTTPS.

`PUT /api/v1/auth/profile/avatar` (`uploadUserAvatar`, multipart `file`) and
`DELETE /api/v1/auth/profile/avatar` (`deleteUserAvatar`) manage the acting
account's avatar. The auth slice decodes the upload from its bytes (PNG, JPEG,
WebP, GIF first frame, AVIF; at most 10 MiB, 40 megapixels), applies the EXIF
orientation, center-crops a square, and re-encodes a metadata-free 256 px WebP
(`avatar_image.py`). The object is written through the storage router at
`users/{user_id}/avatars/{uuid}.webp`; `app_user.avatar_storage_backend`,
`avatar_storage_key`, `avatar_sha256`, and `avatar_updated_at` are set together
or all NULL (migration `c5e9a3f7d1b4`). A replaced or removed object is deleted
best effort after the row update. `GET /api/v1/users/{user_id}/avatar?v=`
(`getUserAvatar`) streams it to the account itself or root only and returns
`404 avatar_not_found` to everyone else; `UserSchema.avatar_version` and
`AccountSchema.avatar_version` carry the 16-character hash prefix for `v`.

Every knowledge, settings, prompt, and agent endpoint requires an authenticated,
active account. Account and global-settings routes additionally require
`role='root'` and return `403 forbidden` otherwise. While
`must_change_password=true`, only auth status, password change, and logout are
reachable; other protected routes return `403 password_change_required`.
`/api/v1/health`, `/health`, `/api/v1/auth/status`, `/api/v1/auth/setup`,
`/api/v1/auth/login`, `/api/v1/auth/logout`, `/api/docs`, `/api/redoc`,
`/openapi.json`, and the SPA shell are public. There is no email or self-service
password recovery; root resets a forgotten password from **Accounts**.

Account/auth error codes include `account_disabled` (403),
`password_change_required` (403), `forbidden` (403),
`current_password_invalid` (400), `account_not_found` (404), `username_taken`
(409), `cannot_disable_root` (409), and `last_root_protected` (409).
Impersonation adds `cannot_impersonate_self` (409), `cannot_impersonate_root`
(409), `account_not_impersonatable` (409), `not_impersonating` (400),
`impersonation_password_invalid` (400), and
`impersonation_password_change_forbidden` (403).

## Database

Alembic owns the schema. The initial migration creates `pg_trgm` and six archive
tables: `file`, `folder`, `chunk`, `chunk_ngram`, `memory`, and
`memory_summary` (plus Alembic's own `alembic_version`; `chunk_ngram` was
dropped later by `f3a8c1e6b2d9`, and `a4c9e2f7b1d8` made `chunk.embedding` the only vector column, an fp16 `halfvec`). Later migrations add
provider settings, the retired standalone media tables, document analysis
fields, account/session auth (`app_user`,
`user_session`), the agent tables (`agent_conversation`,
`agent_entry`, `agent_run`, `agent_approval`) plus the `agent_commit_seq`
sequence, and durable
ingestion (`file_ingest_job`, `ingest_config`). The current head is
`c3f7a9d2e5b8`; every private table now has `user_id` and forced RLS, the
runtime role is `apsor_app`, and `file` / `file_ingest_job` record
`storage_backend`. Earlier migrations add per-run and per-account agent usage
counters and the impersonation session marker. `f7a3c2d9e1b4` adds the editable
vision prompt templates, per-file prompt fingerprints, and re-ingest source
linkage. `a4c9e2f7b1d6` adds the per-account chat endpoint assignment and the
compaction/escalation settings; the later revisions drop the step and tool-call
caps, admit the `s3` storage backend, add `file_thumbnail`, and add the chat
companion tables and the companion display size and opacity mode. The
migration chain is executed by the test
fixture and verifies the role, grants, and policies; downgrades are still a
separate check. The agent
migration is `a7c41e9d2b60`, after `f3cd26ca9f67`. The page-context migration
`c4f1a9e2b7d3` follows it and updates the entry `kind` and `model` check
constraints to include `pi.page-context`; it does not add a table or column.
The runtime-config migration `e7a1c4b9d2f6` follows `c4f1a9e2b7d3`, creates the
singleton `agent_config` table with all range and cross-field check constraints,
and seeds row `id=1` with the defaults. Later migrations in order:

- `f3c8d5a1b7e2` drops the turn-wide tool-result budget;
- `a6e2f9c4d1b8` raises the per-result tool character cap to 100,000;
- `c9f1a2b3d4e5` raises the default turn budget to 100,000 tokens and the
  compaction threshold to 75,000;
- `b7d2e9c4a1f6` (after `c9f1a2b3d4e5`) creates `saved_question`, including
  its JSONB citation array, check constraints, conversation FK with
  `ON DELETE SET NULL`, and conversation-id index;
- `e2b7c4d9a6f1` (after `b7d2e9c4a1f6`) raises the `max_steps` default from 8
  to 24 and updates an untouched default row;
- `d1e2f3a4b5c6` (after `e2b7c4d9a6f1`) creates the durable `file_ingest_job`
  queue with status/source/range checks, the active-path unique index, and the
  `file` foreign key;
- `d4b8e6f1a2c7` (after `d1e2f3a4b5c6`) creates the singleton
  `ingest_config` table, its range and overlap constraints, and seeds row
  `id=1`;
- `b3e5c7d9f1a2` (after `d4b8e6f1a2c7`) adds `context_window_tokens` with a
  1,000,000 server default and an 8,000–2,000,000 check constraint; existing
  rows receive the default;
- `c8f2a4b6d9e1` (after `b3e5c7d9f1a2`) adds the non-null
  `save_memory_requires_approval` boolean with a `true` server default;
  existing rows receive `true`;
- `f2b3c4d5e6a7` (after `c8f2a4b6d9e1`) creates `agent_approval` with its
  status check, conversation/run/entry foreign keys, status indexes, and the
  partial unique pending `(run_id, tool_call_id)` index;
- `8f4b2c6d9e01` drops the retired `media_ngram` and `media_asset` tables. The
  downgrade recreates their original schema and indexes;
- `c4d8e2f6a1b9` (after `8f4b2c6d9e01`) creates the explicit `folder` table,
  copies current folder rows with their ids, and drops `tree_node`. File leaves
  are derived from `file.raw_file_path`. The downgrade recreates current folders
  and current file leaves;
- `d5e9f3a7b2c1` creates the singleton `system_prompt` table for the
  root-authored first system section;
- `e1a2b3c4d5f6` splits `ai_provider_config` into four capability tables
  (`chat_provider_config`, `embedding_provider_config`,
  `web_search_provider_config`, `web_fetch_provider_config`), copies existing
  chat/embedding rows, and creates the per-table partial unique active indexes;
- `a3f7c9d1e5b2` creates `frequently_used_prompt` and seeds the three
  shortcuts that used to be hard-coded in the chat empty state;
- `b8d2e4f6a1c3` relabels `dendro-hash-384` chunks to `apsor-hash-384` after
  the Apsor Archive rebrand;
- `c9e1f3a5b7d2` replaces the singleton `system_prompt` table with ordered
  `system_prompt_section` rows and copies the existing prompt as the first
  section;
- `f4a1c7d9e2b3` adds `memory.title` (backfilled from content),
  `deprecated_at` / `deprecated_reason`, `builtin_key` on
  `system_prompt_section`, and `app_user.display_name` / `bio`. The old
  successor-only check becomes “successor or direct deprecation timestamp”.
  Downgrade re-adds the old check as `NOT VALID` so direct-deprecated rows are
  preserved;
- `b7e2d4f6a8c1` creates `user_profile_card` with ordered title/content rows,
  migrates `app_user.bio` into an `About` card, and drops the bio column;
- `e5c1a9d3b7f2` unifies custom sections and built-in overrides into one
  `system_prompt_section` table. The upgrade materializes the effective built-in
  bodies as ordinary rows after the custom rows, deletes the override rows, and
  drops `builtin_key` and its constraints. The downgrade restores the column and
  converts the first row whose title still matches a canonical default back into
  an override; renamed rows stay custom and the old code falls back to the
  Python default for that slot;
- `b8f4c2d9e6a1` raises the `max_tool_calls_per_turn` default from 6 to 20 and
  promotes an untouched stored default row;
- `e8f1c4d2a7b9` adds `user_id` ownership and owner-safe
  composite lineage foreign keys to the private tables, per-account unique
  indexes, `storage_backend` on `file` and `file_ingest_job`, the single-root
  partial unique index, and the `role` / `is_active` / `must_change_password`
  account columns. It backfills existing rows to the oldest account, creates the
  non-login `apsor_app` role, grants table/sequence privileges, revokes
  `alembic_version`, and enables forced RLS with owner policies on private
  tables and read-all/root-write policies on global config tables. Auth tables
  stay outside RLS. Its downgrade revokes this database's grants but does not
  drop the cluster-wide role;
- `f9c2a7d4e6b1` adds per-run token/API-call counters to
  `agent_run`, per-account rollups to `app_user`, the `agent_run` usage-delta
  trigger, and the nullable `user_session.impersonator_user_id` marker. It
  backfills historical usage from assistant-entry JSON, requires a
  superuser/BYPASSRLS migration role for the forced-RLS backfill, and validates
  both upgrade and downgrade on a scratch database;
- `a4c8e2f6b9d1` removes `max_total_tokens` and its check constraints, repairs a
  threshold that is not below its context window, and replaces the old threshold
  rule with `compaction_threshold_tokens < context_window_tokens`. The downgrade
  restores a 100,000-token ceiling and raises it when the stored threshold
  requires it;
- `a1c3e5f7b9d2` raises the compaction threshold range to 1,000,000 tokens. The
  downgrade clamps stored values back to 200,000 before restoring the old check
  constraint;
- `c2f6a8d4e1b3` adds `ingest_config.vision_description_language`
  as a non-null `varchar(80)` with an `English` server default and a
  trimmed-length check. The downgrade drops the check and column;
- `f7a3c2d9e1b4` adds nullable
  `ingest_config.vision_image_prompt` / `vision_document_prompt` templates, the
  `file.vision_prompt_sha256` / `vision_prompt_mode` /
  `vision_description_language` fingerprint columns with their pair, mode,
  hash-format, and length checks, and `file_ingest_job.source_file_id` with the
  owner-safe composite FK, `reingest` source-kind check, NULL-payload check,
  active-source unique index, and `(user_id, source_file_id)` lookup index. It
  seeds no prompt rows and backfills no fingerprints. The downgrade deletes
  re-ingest jobs before restoring the two-kind source check;
- `a4c9e2f7b1d6` adds the eight `app_user` assignment columns and
  their two `ON DELETE SET NULL` foreign keys into `chat_provider_config`, seven
  CHECK constraints, `chat_provider_config.max_output_tokens` (256–131,072), the
  widened chat provider check that admits `anthropic`, and the four new
  `agent_config` columns (`compaction_prompt`, `compaction_max_output_tokens`,
  `model_escalation_enabled`, `agent_max_output_tokens`). It backfills the lowest
  active non-`none` chat row id and its model into accounts with no assignment;
  no row leaves every account unassigned. New accounts inherit the same primary
  endpoint and model at creation and start unassigned only when no active chat
  row exists. `app_user` stays outside RLS, so no
  policy or grant changes are needed. The downgrade drops the assignment columns
  and refuses to restore the narrower provider check while an `anthropic` row
  exists;
- `d8f2a6c4e1b9` drops `agent_config.max_steps` and
  `agent_config.max_tool_calls_per_turn` with their checks; `max_parallel_tools`
  stays. The downgrade restores both columns;
- `c3e7a1f5b9d2` widens the `storage_backend` checks on `file`,
  `file_ingest_job`, and `agent_chat_attachment` to admit `s3`. The downgrade
  fails while any row still records `s3`;
- `c7a3e9f1d5b2` creates the private `file_thumbnail` table (one tiny WebP per
  file version, cascading with its file, forced owner RLS, `apsor_app` grants);
- `a7d3c9e1f5b2` creates the private `companion`,
  `companion_frame`, and `companion_preference` tables with forced owner-only
  RLS and `apsor_app` grants; frames cascade with their companion. The downgrade
  drops the three tables;
- `b8e4d2f6a1c3` creates the private `companion_story`,
  `companion_lore_fragment`, and `companion_bond` tables with forced owner-only
  RLS and `apsor_app` grants: one account's per-locale copy of a companion's
  persona and lore, its fragments, and the completed-run count (renamed to
  weights and first-met in `d6a1f3c8e2b7`). A custom companion's story cascades with the companion. The downgrade
  drops the three tables.
- `c5f1a8d3e7b4` adds `size` (`compact`, `medium`, `full`;
  default `full`) and `opacity_mode` (`opaque`, `translucent`, `auto`; default
  `opaque`) to `companion_preference`, with check constraints and server
  defaults. RLS and grants are unchanged; the downgrade drops both columns.
- `d2b6f4a8c1e9` adds the nullable `scale` float (0 compact to
  1 full) to `companion_preference` for direct on-screen resizing, with a
  range check. NULL means "use `size`"; sending only `scale` derives `size`,
  and sending only `size` clears `scale`. RLS and grants are unchanged; the
  downgrade drops the column.
- `e4c8a2f6b0d3` adds `companion_lore_told` (per account, companion and
  fragment: `told_count`, `offered_at`, `last_told_at`, `source`) and
  `companion_bond.last_story_run` for story-moment pacing. Owner-only RLS.
- `f1a6c3e8b2d4` adds the global, root-editable companion world tables
  (`companion_preset`, `_preset_text`, `_lore_item`, `_lore_item_text`,
  `_canon_entity`, `_world_doc`, `_world_doc_revision`, `_config`,
  `_prompt_template`, `_seed_state`), seeded from `lore/` with
  `seed_hash`/`admin_modified`/`upstream_seed_hash` so root edits survive
  upgrades. Read-all, root-write.
- `a2d7e4f9c3b5` adds the `app.admin_scope = 'companion'` policies (root may
  read and write companion story rows only, never the archive), the
  admin-managed per-account tables (`companion_account_policy`,
  `_user_config`, `_admin_story_override`, `_admin_lore_override`; the account
  can read but not write them), new bond columns, `companion_lore_fragment.refs`,
  and the append-only `companion_admin_access_log`.
- `b3e8f5a1d6c7` adds `companion_generated_story` and `companion_story_job`
  for worker-written life stories.
- `e7b2d5a9c4f1` adds `chunk.embedding_failures`, a partial
  pending-embedding index, and converts JSON `null` embeddings to SQL NULL so
  the worker can backfill vectors after a provider or allowance outage.
- `d6a1f3c8e2b7` replaces lore tiers with weights (`first` →
  `everyday`, `familiar` → `past`, `rare` → `heart`) on every lore table, drops
  the unlock counters and unlock timestamps, adds `companion_bond.first_met_at`,
  lets `companion_lore_told.source` record `recall`, and stamps every past
  assistant entry with `data.speaker = {ref, name}` from its conversation's
  frozen companion.
- `c6e2a9f4b8d1` (isomorphic memory; later revisions follow it in
  `alembic/versions/`) adds `memory.subject` (`user`, `agent`, `story`),
  `memory.locale`, global story rows (`user_id IS NULL`), the
  `agent_memory` / `story_memory` chunk kinds with ownerless story chunks and
  grams, the story read and root-write policies, and `app_user.story_locale`;
  imports the preset lore as story memories and each account's lore edits as
  its agent memories; and drops `companion_lore_item`, `_text`,
  `companion_lore_fragment`, `companion_lore_told`,
  `companion_admin_lore_override`, and `companion_story.lore_customized`. The
  downgrade recreates those tables empty and deletes agent and story memories.
- `c3f7a9d2e5b8` ("one context limit", after `e6b2d9f4a8c1`) makes the
  compaction threshold the only context limit. It drops
  `agent_config.context_window_tokens`, `max_tool_result_chars`,
  `compaction_prompt`, `compaction_max_output_tokens`, and
  `agent_max_output_tokens` with their checks (including
  `compaction_below_context`), and `app_user.chat_context_window_tokens` with
  its range and order checks. The downgrade restores them with their former
  defaults (context window 1,000,000, `max_tool_result_chars` 100,000, the
  built-in compaction prompt, `compaction_max_output_tokens` 2,600,
  `agent_max_output_tokens` 64,000) and checks, and clamps a stored threshold to
  999,000 so the restored threshold-below-window check holds.
- `f3a8c1e6b2d9` ("drop chunk_ngram", after `e7c2a9d4f1b6`) drops the stored
  BM25 inverted table `chunk_ngram` with its indexes, RLS policies
  (`chunk_ngram_owner`, `chunk_ngram_story_read`,
  `chunk_ngram_story_root_write`), and foreign keys. Retrieval is vector-first:
  cosine recalls the candidates and BM25 is computed in memory over them.
  `ix_chunk_user_current_kind_cover` stays for the owner's current-chunk count.
  The downgrade recreates an empty table; a downgraded release needs a re-index.
- `a4c9e2f7b1d8` ("fp16 unit embeddings", after `f3a8c1e6b2d9`) makes
  `chunk.embedding` a pgvector `halfvec` holding the L2-normalized embedding
  rounded to fp16, converts existing rows with
  `l2_normalize(embedding)::halfvec`, and drops the `embedding_half` copy, the
  `trg_chunk_embedding_halfvec` trigger, and its functions. The downgrade
  restores a float32 `vector` column from the fp16 values plus the copy and
  trigger.
- `b8e1d4a6c2f9` ("memory and summary search top-k", after `a4c9e2f7b1d8`)
  adds `memory_search_top_k` and `summary_search_top_k` to `file_index_config`,
  each with server default 30 and a 1 to 30 check constraint. The downgrade
  drops both columns.

The page-context migration names both existing constraints through `op.f(...)`.
That matters on a real database: the constraint names must be the exact
Alembic/PostgreSQL identifiers that `a7c41e9d2b60` created. The application test
suite runs `alembic upgrade head` on a disposable database and verifies the
role, grants, and policies, so it does execute the migration chain; it still
does not replace a downgrade check. Validate migration downgrade separately
against a development database.

```bash
uv run alembic revision --autogenerate -m "change"
uv run alembic upgrade head
```

## Layout

```text
app/
  main.py
  worker.py                dedicated durable-ingestion process
  dependency/              route auth guards and request RLS context
  shared/                  error registry, list envelope
  infrastructure/
    ai/                    DeepSeek client
    cache/                 Valkey + resilient memory fallback
    config/                settings
    database/              async engine, RLS session helpers, migrations
    embedding/             hosted embedding client
    files/                 local + R2 storage adapters, router, migration CLI
    logger/
    security/              Argon2 hashing, secret cipher, session tokens
    web/                   Tavily and Exa search/fetch clients
  module/auth/
    domain/                username and password policy
    model/                 app_user, user_session, user_profile_card
    repository/            account and session persistence
    router/                auth, password, profile, root-only accounts
    service/               setup, login, password change, account lifecycle
    schema/                auth and account contracts
    exception/             stable auth/account errors
    dependencies.py        composition root
  module/knowledge/
    domain/                chunking, index terms, in-memory BM25, timeline, summary, ingest config
    model/                 SQLAlchemy models (files, chunks, ingest jobs/config)
    repository/            SQL, retrieval, and job-queue queries
    service/               orchestration, indexing, ingest jobs/settings
    router/                HTTP adapters (folders, files, ingest settings)
    schema/                Pydantic request/response contracts
    exception/             stable domain errors
    dependencies.py        composition root
  module/agent/
    domain/                replay builder, compaction, runtime config, envelopes
    model/                 conversation, entry, run, agent_config, saved_question
    protocol/              chat, repository, settings, saved-question protocols
    repository/            transaction, commit sequence, config, saved questions
    service/               agent loop, settings, context, tools, saved questions
    router/                conversation, compact/clear, settings, tools, questions
    schema/                request/response, settings, saved-question contracts
    exception/             stable agent errors
    test/                  FakeChatGenerator (no collected tests)
    dependencies.py        composition root + snapshot + fake-provider seam
  module/prompt/
    model/                 frequently_used_prompt shortcuts
    repository/            per-account prompt persistence
    service/               CRUD with scoped cache invalidation
    router/                authenticated prompt-shortcut routes
    schema/                prompt request/response contracts
    exception/             stable prompt errors
    dependencies.py        composition root
  module/web_research/
    domain/                outbound URL policy for web_fetch
    protocol/              client, cache, and provider-config protocols
    service/               search/fetch orchestration and page cache
    schema/                web search and fetch contracts
    exception/             stable web-provider errors
    dependencies.py        runtime-snapshot client factory
  module/mcp/
    domain/                config parsing, URL/LAN policy, tool hashing, limits
    model/                 mcp_server, mcp_server_tool, mcp_lan_host
    repository/            owner-scoped server/tool rows, LAN allowlist
    service/               test-before-save, tool review, agent call path
    router/                /api/v1/mcp servers, /api/v1/admin/mcp/lan-hosts
    schema/                request/response contracts (header names only)
    exception/             stable mcp_* errors
    dependencies.py        composition root + agent-facing factory
```

The agent uses scoped `user_session` transactions rather than the request
session, so an SSE response never holds a request-scoped session and every later
transaction keeps the conversation owner's RLS context. Runtime settings use a
separate short-lived system session in `get_agent_runtime_config`, which returns
one frozen `AgentRuntimeConfig` per request. The test seam is
`app.state.agent_chat_generator` or an override of
`get_agent_chat_generator`.

## Checks

```bash
uv run ruff check .
uv run mypy app
PYTHONUTF8=1 uv run bandit -r app -c pyproject.toml
uv run pip-audit
PYTHONUNBUFFERED=1 uv run pytest -q 2>&1 | tee /tmp/apsor-archive-pytest.log
```

The tests run in parallel under pytest-xdist (`-n auto --dist loadgroup` in
`pyproject.toml`; `-n 0` runs them in one process). Each run migrates one
disposable template database (`apsor_archive_<run>_tpl_test` on the same
instance) with `alembic upgrade head` as the owning login and verifies the
`apsor_app` role, grants, RLS flags, and policies; every worker clones its own
database from it (`apsor_archive_<run>_gwN_test`), verifies it again, resets
every tracked table between cases, and drops it at the end. Warnings are
errors. There are
46 collected tests:

1. `tests/test_agent.py::test_agent_entry_log_tool_loop_and_cache_usage`
2. `tests/test_agent.py::test_web_fetch_paginates_across_two_calls`
3. `tests/test_errors.py::test_validation_and_error_envelope`
4. `tests/test_file_library.py::test_file_ingest_path_read_and_soft_delete`
5. `tests/test_file_library.py::test_delete_library_selection_soft_deletes_folder_tree`
6. `tests/test_file_library.py::test_rename_file_keeps_identity_and_rejects_path_changes`
7. `tests/test_file_library.py::test_r2_storage_adapter_roundtrip_and_error_safety`
8. `tests/test_markdown_update.py::test_update_markdown_creates_new_version_and_reindexes`
9. `tests/test_markdown_update.py::test_update_markdown_rejects_stale_version`
10. `tests/test_markdown_update.py::test_update_markdown_rejects_non_markdown`
11. `tests/test_markdown_update.py::test_update_markdown_rejects_deleted_or_history_file`
12. `tests/test_markdown_update.py::test_update_markdown_rejects_empty_content`
13. `tests/test_markdown_update.py::test_update_markdown_rejects_oversized_schema_content`
14. `tests/test_memories.py::test_save_memory_supersede_and_trace`
15. `tests/test_multi_user.py::test_account_lifecycle_forced_change_disable_and_reset`
16. `tests/test_multi_user.py::test_root_only_accounts_and_global_settings`
17. `tests/test_multi_user.py::test_account_usage_starts_at_zero`
18. `tests/test_multi_user.py::test_agent_turn_records_usage_and_account_rollup`
19. `tests/test_multi_user.py::test_malformed_completion_records_bounded_usage`
20. `tests/test_multi_user.py::test_root_impersonation_round_trip`
21. `tests/test_multi_user.py::test_stop_impersonation_requires_the_root_password`
22. `tests/test_multi_user.py::test_root_password_change_revokes_impersonation_sessions`
23. `tests/test_multi_user.py::test_impersonation_requires_root_and_stop_requires_impersonation`
24. `tests/test_multi_user.py::test_impersonation_rejects_self_disabled_and_forced_accounts`
25. `tests/test_multi_user.py::test_impersonation_rejects_a_root_target`
26. `tests/test_multi_user.py::test_password_change_is_forbidden_while_impersonating`
27. `tests/test_multi_user.py::test_private_archive_isolation_between_accounts`
28. `tests/test_multi_user.py::test_frequent_prompt_cap_and_reorder_are_per_account`
29. `tests/test_multi_user.py::test_rls_blocks_cross_user_direct_sql_and_requires_context`
30. `tests/test_multi_user.py::test_commit_and_reapply_restores_rls_context`
31. `tests/test_search.py::test_hybrid_search_and_union_query`
32. `tests/test_summaries.py::test_summary_fallback_and_search`
33. `tests/test_system.py::test_health_gzip_and_cache_invalidation`
34. `tests/test_system_prompt.py::test_system_prompt_module_and_section_order`
35. `tests/test_timeline.py::test_timeline_sparse_sampling`
36. `tests/test_versions.py::test_file_history_and_versioning`
37. `tests/test_web_research.py::test_fetch_paginates_full_document_with_one_provider_call`
38. `tests/test_web_research.py::test_single_long_line_is_hard_wrapped_into_contiguous_pages`
39. `tests/test_web_research.py::test_web_fetch_args_expose_only_url_and_page`
40. `tests/test_web_research.py::test_legacy_offset_maps_to_the_containing_page`
41. `tests/test_web_research.py::test_out_of_range_page_returns_empty_page_with_real_totals`
42. `tests/test_web_research.py::test_source_cache_cap_sets_source_truncated_on_last_page`
43. `tests/test_web_research.py::test_empty_content_raises_web_provider_error`
44. `tests/test_web_research.py::test_cache_hit_does_not_require_a_configured_provider`
45. `tests/test_web_research.py::test_legacy_null_page_is_treated_as_omitted`
46. `tests/test_web_research.py::test_tiny_fetch_max_still_fits_one_wrapped_line`

The multi-user tests also prove that a normal account gets `403` from
root-only accounts/settings routes, that two accounts can hold the same library
path without conflict, that cross-account reads are empty or `404` across files,
folders, memories, summaries, conversations, questions, and prompts, and that
`apsor_app` with an owner context cannot select, update, delete, or insert
another account's rows through direct SQL. One test exercises a bare checkpoint
followed by `commit_and_reapply` and proves the session returns to the scoped
role and owner rows instead of the unrestricted owner login.

The agent test injects a deterministic `FakeChatGenerator` by assigning
`client.app.state.agent_chat_generator`; no DeepSeek or OpenAI request is made.
It also covers runtime settings defaults, full PUT and reset, validation
failures (`400 invalid_request`), runtime snapshot handling for later runs, auto
and manual compaction, clear, the page-context boundary and same-page
reattachment, retry, forking at the latest and at a specific entry (parent
fields, new provider session id, entry isolation, head/edit remapping, source
immutability, archived/busy/cutoff validation), parallel versus sequential tool
execution, human save-memory approval, the approval toggle, and the
saved-question library. Approval coverage asserts that the default `true` path
creates a waiting run and pending row with no memory write before approval,
model `user_confirmed=true` does not bypass it, a valid waiting run survives a
fresh app lifespan, approve writes exactly once and appends the result,
duplicate approve/reject returns `409`, reject writes nothing, an orphaned
waiting run fails closed on restart, and an archived conversation fails closed.
Toggle coverage asserts that `false` skips the waiting run and approval row,
saves memory directly with backend authorization even when the model sends
`user_confirmed=false`, completes the run, and that changing the setting never
resolves an existing pending row. Saved-question coverage includes
create/list/pagination, ask success, a failed ask that keeps the row with
`run_status="failed"` and error detail, edit resetting the answer and
conversation link, delete, not-found errors, and the `conversation_id`
`ON DELETE SET NULL` result. The
file library test covers idempotent folder creation, in-place moves, independent
copies, extension checks, and path conflicts. It also exercises the durable
queue: async enqueue for text and upload, worker claim and processing, progress
fields through `ready`/`failed`, the rule that a failed job publishes no
current file or chunks, the synchronous fallback, and the ingestion settings
read/PUT/reset contract. The retry endpoint was also exercised manually against
a failed job. The file-library test also uploads an image without a vision
provider and checks the filename caption, stored original, path listing, and
search result. The provider test creates multiple saved rows per capability,
proves the partial unique active index, clears a key without ever returning
plaintext, exercises the injected `app.state.provider_tester`, and verifies an
identity id is not reused after delete. The agent test injects a deterministic
`app.state.web_research_service` and asserts the `web_search` / `web_fetch` XML,
plus the compressed-summary markers and a two-call `web_fetch` page loop whose
result bodies concatenate to the fake full document. The web-research test uses
an in-memory cache and fetch client to prove full-document caching, offline cache
hits, exact page traversal, hidden legacy arguments and legacy offset mapping,
out-of-range pages, long-line wrapping, and source-cap truncation without
contacting a live web provider. The system-prompt test covers
the four seeded defaults as ordinary rows, create/list/reorder/update/delete/reset,
`system_prompt:<id>` composition order, frozen old conversations, editing and
deleting defaults, reset restoring fresh default identities, whitespace and
partial-reorder validation, identity non-reuse, and scoped cache invalidation;
it also covers the frequently used prompt CRUD, whitespace validation, the
20-row cap, ordering, and scoped cache invalidation.

A separate manual validation used the public-domain 《紅樓夢》 from Project
Gutenberg (about 2.66 MB, 268 chunks at 4,000 characters / 500 overlap) against
the real DeepSeek API. Turns answered questions about Baoyu and Daiyu's
past-life debt and 還淚, the stone's descent and 通靈寶玉, and the ending where
寶玉 leaves with the monk and the Taoist, with citations such as
`[file:27#...]`. That run is evidence, not a committed test fixture.

The suite executes the Alembic upgrade chain on the disposable database but does
not validate downgrade; run downgrade separately against the development
database. Runtime settings and compaction are validated by Pydantic, the frozen
`AgentRuntimeConfig`, and PostgreSQL check constraints.
