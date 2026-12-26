# Configuration

**English** · [繁體中文](zh-TW/configuration.md) · [简体中文](zh-CN/configuration.md)

### Configure providers in the app

The Settings page is the normal way to configure providers, and only the root
account can edit the global registry. It writes to four independent capability
tables, so one capability can never overwrite another:

- **Chat** — `chat_provider_config`: DeepSeek, Anthropic Claude, OpenAI
  (GPT), Google Gemini, Mistral, Z.ai GLM, any OpenAI-compatible chat
  endpoint, or any OpenAI-compatible server's Responses API (provider kinds
  `deepseek`, `anthropic`, `openai`, `gemini`, `mistral`, `zai`,
  `openai-compatible`, `openai-responses`; `openai-compatible` calls
  `/chat/completions` and `openai-responses` calls `/responses` under the base
  URL each requires; the `openai`, `gemini`, `mistral`, and `zai` kinds default
  to `https://api.openai.com/v1`, `https://generativelanguage.googleapis.com`,
  `https://api.mistral.ai`, and `https://api.z.ai/api/paas/v4`; for Z.ai's
  mainland China platform set `https://open.bigmodel.cn/api/paas/v4`). `mistral`
  runs on the official `mistralai` SDK and `zai` on the official `zai-sdk`, so
  their reasoning (Mistral thinking chunks, GLM `reasoning_content`) is shown
  live in the chat. A chat row is an **AI endpoint** that
  accounts are assigned to. Its `label` is the required **AI endpoint name**
  shown everywhere the endpoint is chosen or reported (the provider kind is
  secondary detail; a blank label falls back to the provider id). Besides its
  **model**, it stores a **reasoning effort** (empty omits the field) and an
  optional **model version** note (up to 64 characters, such as a dated
  snapshot or release name) that is shown to root and never sent to a provider.
  Every account assigned to the endpoint uses its model and effort. For a model
  the server recognises, the effort is a dropdown of the documented values (see
  **Reasoning effort** below); for any other model it is free text up to 32
  characters. Saving a chat endpoint tests it first (see **Endpoint save test**
  below). It has an optional `max_output_tokens`
  cap (256–131,072; empty sends the model's own maximum, see **Output limit**
  below) and an optional `supports_vision` override (**Image input**: automatic,
  supported, or not supported). Automatic (`null`) lets the model catalog decide
  for a known model and treats an unknown model as able to see images only on an
  Anthropic, OpenAI, or Gemini endpoint; the agent's `read_file` attaches images only when
  the assigned model can see them.
- **Embedding** — `embedding_provider_config`: `hashing` (offline, weak, not recommended), `openai`, or
  `openai-compatible`. A hosted row (`openai`, `openai-compatible`) requires a
  dimension. Several rows may form one chain, but every active row
  must use the same model and dimension. With no active embedding row, startup
  seeds one for the bundled local service (see **Choose an embedding model**).
- **Web search** — `web_search_provider_config`: Tavily, Exa, or DeepSeek.
  Several rows may be active as one ordered chain.
- **Web fetch** — `web_fetch_provider_config`: Tavily `extract`, Exa
  `contents`, or DeepSeek `fetch`. Web search and web fetch are deliberately
  separate rows, so they can use different providers or different credentials.

Every table stores a zero-based `priority` and a partial unique index on
`priority WHERE is_active`. For embedding, web search, and web fetch, the first
chain row is the primary and the rest are backups; a request advances to the
next row only on a provider or transport failure, and the operation fails only
after every row fails. Chat is different: each account is assigned one exact
chat row per slot, and a call fails over only to that slot's explicit backup
endpoint, never to another row of the chain. Embedding
backups must share the primary's model and dimension, since mixing vector
spaces would corrupt the per-owner index. Deleting a row does not reuse its
identity id.

Provider rows are global deployment configuration: only the root account can
list, edit, test, or delete them, and normal users never receive a provider
secret or a global runtime setting. The API never returns a plaintext key: the
browser receives only a hint such as `...14f8`. `APSOR_SECRET_KEY` supplies the
Fernet master key. If it is unset, a `0600` key file is created at
`data/.secret_key` (or `/data/.secret_key` in Docker), so encrypted values
survive restarts. A Fernet key in `APSOR_SECRET_KEY` is used unchanged. Any
other value is treated as a passphrase and stretched with Argon2id from PyCA
`cryptography` (64 MiB, 3 passes, 4 lanes) and a random 16-byte salt that the
first start writes to `data/.secret_key_salt` (mode `0600`). The same
passphrase and salt file always give the same key, so the deployment restarts
normally; keep the salt file with the passphrase, because a lost salt file
makes the stored keys unreadable. Earlier releases derived the passphrase
key with one unsalted SHA-256. Those ciphertexts still decrypt, and every API
and worker start re-encrypts any that remain under the Argon2id key. See
[Security](security.md#provider-key-encryption). `APSOR_TAVILY_API_KEY` is an
optional environment fallback for both web capabilities. An Exa key can live in
the gitignored `.secrets/exa.env` as `EXA_API_KEY` (or as
`APSOR_EXA_API_KEY`); the encrypted provider row still wins. The same `APSOR_DEEPSEEK_API_KEY` used for chat is the
environment fallback for the DeepSeek web search and web fetch provider, so no
separate web credential is needed. An Anthropic key can live in
`.secrets/anthropic.env` as `ANTHROPIC_API_KEY` (or as
`APSOR_ANTHROPIC_API_KEY`); a database key on the endpoint row still wins.
In the same way an OpenAI key can live in `.secrets/openai.env` as
`OPENAI_API_KEY` (or `APSOR_OPENAI_API_KEY`) for `openai` endpoints, and a
Gemini key in `.secrets/gemini.env` as `GEMINI_API_KEY` (or
`APSOR_GEMINI_API_KEY`) for `gemini` endpoints, a Mistral key in
`.secrets/mistral.env` as `MISTRAL_API_KEY` (or `APSOR_MISTRAL_API_KEY`) for
`mistral` endpoints, and a Z.ai key in `.secrets/zai.env` as `ZAI_API_KEY` (or
`APSOR_ZAI_API_KEY`) for `zai` endpoints. An `openai-compatible` or
`openai-responses` endpoint has no deployment key and needs a base URL. The
endpoint editor shows examples for both: for `openai-compatible`, a local
server (`qwen3-32b` on a vLLM server at `http://192.168.1.20:8000/v1`, or
Ollama at `http://localhost:11434/v1`); for `openai-responses`, the server's API
root such as `https://api.example.com/v1`. Choosing `mistral` or `zai` fills
the fields you have not typed in with the vendor's name, base URL, model
(`mistral-5-flash`, `glm-5.3-flash`), documented default effort, and, for GLM,
the 131,072-token output cap; a `zai` endpoint also offers a region choice
(international or mainland China), and both link to the vendor's API key page.
An existing endpoint's kind can be changed in the editor; the stored key stays.

A chat endpoint owns its key, not the account. Multiple accounts may share one
endpoint, and rotating or clearing the endpoint's key affects every account
assigned to it. A row with no encrypted key may use the provider-scoped
environment key as row enrichment, but there is no per-user key and no
deployment-wide chat fallback: an unassigned account is never rescued by
another active row or by an environment key alone.

Precedence for embedding, web search, and web fetch is: **active database chain
→ environment → built-in default**. For chat, the account assignment selects an
endpoint row by id; the provider-scoped environment key can only complete that
row. The Settings page labels each provider with its source and shows the chain
order. Changing the embedding model (in Settings, or by switching the Compose
embedding service) is noticed by the worker, which re-embeds every chunk written
by another model on its own; see [Vector search](#vector-search-exact-or-hnsw).
Until a chunk is re-embedded, vector search skips it, because a vector of
another model is never compared with the new model's query. **Re-embed library**
(`POST /api/v1/settings/providers/embedding/reindex`) still re-embeds every
current chunk at once.

Provider registry API:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/settings/providers` | Four capability groups, masked hints, ordered chain, reindex advice |
| `POST` | `/api/v1/settings/providers/{capability}` | Create one saved provider; optionally append it to the chain |
| `PUT` | `/api/v1/settings/providers/{capability}/{provider_id}` | Replace one saved provider without reordering the chain |
| `DELETE` | `/api/v1/settings/providers/{capability}/{provider_id}` | Delete one saved provider and close the chain gap |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/activate` | Append the row, or pass `priority=0` to make it primary |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/deactivate` | Remove one row from the chain and close the gap |
| `POST` | `/api/v1/settings/providers/{capability}/deactivate` | Clear the whole chain; embedding/web fall back to environment/default, chat assignments become inactive |
| `POST` | `/api/v1/settings/providers/{capability}/{provider_id}/test` | One small provider request plus latency |
| `POST` | `/api/v1/settings/providers/embedding/reindex` | Re-embed every current chunk with the active provider |

`{capability}` is one of `chat`, `embedding`, `web_search`, or `web_fetch`.
The registry response is cached for 30 seconds under the `providers` cache
scope; every provider write bumps that scope.

When an entire chain fails, the API and worker record one sanitized
`provider_error_notice` row and root sees it on the Accounts page. Notices
deduplicate by capability, operation, and error code inside a 15-minute window;
`count` and `last_seen_at` advance on repeats. The table holds only provider
metadata, never prompts or archive content. Root can list, resolve one, or
resolve all:

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/system/provider-notices?status=open\|all&limit=50` | Open notices plus the unresolved count |
| `POST` | `/api/v1/system/provider-notices/{notice_id}/resolve` | Resolve one notice |
| `POST` | `/api/v1/system/provider-notices/resolve-all` | Resolve every open notice |

### Choose an embedding model

Search needs an embedding model. A search turns your question into a vector,
recalls the closest passages of each kind, past conversations included (256 by default, set by `APSOR_SEARCH_CANDIDATE_LIMIT`; this pool is also the upper bound of every result count), scores those
passages by words in memory, and merges the two rankings. Without an embedding
model, search returns nothing. A passage whose embedding is still pending (an
outage or a spent allowance) cannot be found until the worker's embedding
backfill fills it. There are three setups, and the first needs nothing from you.

**Default: the built-in small model.** `docker-compose.yml` already runs an
`embedding` service with
[blink-multilingual-64M](https://huggingface.co/minishlab/blink-multilingual-64M)
(MIT license, 256 dimensions, many languages including Chinese and English).
It is a static token-embedding model: a text's vector is the mean of its token
vectors, L2-normalized. The image runs it exactly as the model card shows, with
the official [model2vec](https://github.com/MinishLab/model2vec) library
(`StaticModel.from_pretrained`, then `model.encode`) and no PyTorch; its
dependencies are a hash-pinned uv lock (`docker/embedding/blink/uv.lock`) that
`make audit` checks. It uses about 550 MiB of memory (about 800 MiB for a
moment while it loads; capped at 1 GiB) and re-embeds thousands of chunks per
second. It answers
only inside the Compose network, publishes no port, needs no key, and needs no
internet after the image is built. No environment variable names the model:
with no active embedding row, startup (the API and the worker) adds one for this
service (`openai-compatible`, `http://embedding:8000/v1`,
`blink-multilingual-64M`, 256 dimensions), unless a row with that base URL
already exists (so a row you deactivated is not overruled). Set
`APSOR_EMBEDDING_SEED_ENABLED=false` to turn the seed off. There is nothing to
configure: run `docker compose up -d --build`.

**Stronger local model: bekko-embedding-v1-a8m.** If you can spare about 2.5 GiB
of memory and slower indexing, swap the service for
[bekko-embedding-v1-a8m](https://huggingface.co/hotchpotch/bekko-embedding-v1-a8m)
(MIT license, 384 dimensions). The image runs it exactly as the model card's CPU
example shows, with the official
[sentence-transformers](https://www.sbert.net/) library on its OpenVINO backend
(`SentenceTransformer(..., backend="openvino")`, then
`model.encode(..., normalize_embeddings=True)`) and CPU-only PyTorch; its
dependencies are a hash-pinned uv lock (`docker/embedding/a8m/uv.lock`) that
`make audit` checks. pip-audit cannot look up the CPU-only PyTorch wheels, so
`make audit` also audits the same torch and torchvision versions from PyPI. It
reads each text up to the model's full 8192-token window.

1. In `.env`, add the override file to `COMPOSE_FILE` (keep any file you
   already use, separated by `:`):

   ```bash
   COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-a8m.yml
   # at home: docker-compose.yml:docker-compose.local.yml:docker-compose.embedding-a8m.yml
   ```

2. Run `docker compose up -d --build`. The first build downloads about 165 MB
   of model files, fetched from a pinned revision and checked by SHA-256, and
   the Python packages (PyTorch among them); the image is about 2.6 GB.
3. The override swaps only the container. As root, open **Settings → Provider
   registry → Embedding** and edit the bundled row (`http://embedding:8000/v1`)
   to model `bekko-embedding-v1-a8m` and dimension 384; the library then
   re-embeds automatically. If you switched models any other way, run
   **Re-embed library** once.

It uses about 1 GiB of memory when idle and about 2.5 GiB at its peak once it
has embedded long chunks, staying near that afterwards, within its 3 GiB limit;
it re-embeds about 10 chunks per second. It encodes one text at a time, so its
memory is bounded by one 8192-token window. It also answers only inside the Compose network, needs no key, and sends
nothing to the internet.

Earlier versions of this image cut every text at 512 tokens. Chunks within 512
tokens get the same vectors as before; longer chunks now get a vector of the
whole chunk. If you used the a8m model before this change, run **Re-embed
library** once so long chunks are embedded the new way.

**An external embedding API, local model off.** Any OpenAI-compatible
`/v1/embeddings` endpoint works, for example OpenAI `text-embedding-3-small`.
Add `docker-compose.embedding-external.yml` to `COMPOSE_FILE`:

```bash
COMPOSE_FILE=docker-compose.yml:docker-compose.embedding-external.yml
```

It keeps the `embedding` service from starting (a Compose profile) and sets
`APSOR_EMBEDDING_SEED_ENABLED=false`, so no bundled row is added. You must then
configure the API as a row: as root, open **Settings → Provider registry →
Embedding**, add the endpoint, model, dimension (required for a hosted model),
and key, and activate it. The key is stored encrypted, or the row may be saved
without one and use `APSOR_EMBEDDING_API_KEY` from `.secrets/openai.env`, which
is mounted read-only into the containers:

```bash
APSOR_EMBEDDING_API_KEY=<your key>
```

Setting `APSOR_EMBEDDING_API_KEY` in the root `.env` does **not** work: that file
is only Compose's own variable file and never reaches the containers.

Until the API is configured, search returns nothing and uploads wait to be
embedded.

Then run `docker compose up -d --build`.

**Where models live.** The embedding model and dimension come only from the
row in **Settings → Provider registry → Embedding**; the environment supplies at
most its API key. After you switch models by any route, the worker re-embeds
existing chunks automatically (root can also run **Re-embed library**).

The built-in offline `hashing` embedder is only an option you can choose on a
row. It matches words, not meaning, and measured clearly
worse, so it is not recommended.

What to expect on a 6-core home server:

| | Default (blink) | a8m local model | External API |
|---|---|---|---|
| Memory | about 550 MiB, capped at 1 GiB | about 1 GiB idle, about 2.5 GiB peak after long chunks, capped at 3 GiB | none extra |
| Dimensions | 256 | 384 | set by the model |
| Indexing | thousands of chunks per second | about 10 chunks per second | limited by the provider |
| Cost and privacy | free, nothing leaves your machine | free, nothing leaves your machine | paid, passages go to the provider |

Quality was judged on 200 real queries (nDCG@10, graded by an LLM). With the
same pipeline, a8m scored 63.1 and the default blink model scored 58.6, which
is 4.4 lower (95% CI -7.0 to -1.8). In practice the first result is about as
good, but blink misses somewhat more related items when an answer needs several
documents. See [Chunks and retrieval](./chunks-and-retrieval.md#design-rationale)
for the full numbers. Your results may differ.

To switch between the setups, change `COMPOSE_FILE` (and run
`docker compose up -d --build --remove-orphans`) or the Settings provider, then
run **Re-embed library** again.

### Per-account model assignment

Every account has three chat slots. The **primary** slot serves agent chat. The
**auxiliary** slot serves summaries, memory consolidation, ingest titles, tags
and document analysis, extraction, and vision. The **schedule** slot serves the
conversations a daily schedule owns. Root assigns them from
**Accounts → Model** by choosing saved AI endpoints, nothing else: an account
has no model, reasoning effort, or key of its own. The dialog shows the chosen
endpoint's name, provider, host, model, and effort read-only, and keeps the
optional compaction threshold. A normal account reads the same slots from
**Settings → Model**; that view is read-only.

| Slot | Choice | Empty means |
| --- | --- | --- |
| Primary | Required AI endpoint | Unassigned; AI features fail closed. |
| Primary backup | Optional AI endpoint | No backup. |
| Auxiliary | Optional AI endpoint | **Same as primary**: the primary endpoint, with its model and effort. |
| Auxiliary backup | Optional AI endpoint | **Same as primary backup** while the auxiliary is the same as primary, otherwise no backup. |
| Schedule | Optional AI endpoint | **Same as primary**: the primary endpoint, with its model and effort. |
| Schedule backup | Optional AI endpoint | **Same as primary backup** while the schedule slot is the same as primary, otherwise no backup. |

Because the model and effort belong to the endpoint, editing an endpoint
changes every account assigned to it on the next call. To run background work
at a lower effort than chat, save a second endpoint with the same provider and
model and the lower effort, and assign it as the auxiliary. A new account is
created on the deployment's primary AI endpoint (the first active one) with the
auxiliary slot **Same as primary**; it starts unassigned only when no chat
endpoint is active. Deleting an endpoint unassigns every slot that named it (an
auxiliary or schedule slot then becomes **Same as primary**).

#### Choosing an endpoint for one conversation

Root can also let an account pick the endpoint of a single conversation. The
endpoints an account may choose are **selectable**: every endpoint already
assigned to one of its slots, plus the extra endpoints root ticks under
**Selectable endpoints** in the Model dialog (stored in
`account_chat_endpoint_grant`; the `PUT` replaces the whole list). The person
picks one with the model button in the chat composer, and a schedule has the
same choice on its form. Resolution per conversation is: the chosen endpoint if
it is still selectable and usable, else the schedule slot when a schedule owns
the conversation, else the primary. The choice replaces only the endpoint; the
slot's backup stays behind it. It is keyed on the conversation, so an approval
resumed or a run retried later uses the same endpoint, and a fork keeps it. If
root revokes the grant or the endpoint becomes unusable, the conversation
silently falls back to its slot. Choosing an endpoint that is not selectable
answers `422 endpoint_not_selectable`. A step's label in the chat names the
provider of the endpoint that answered.

#### Reasoning effort

The server keeps a catalog of the documented effort values for the model
families it knows (`GET /api/v1/model-catalog/reasoning-efforts`, root only).
The AI endpoint editor matches the provider kind and the typed model against it
as you type: a recognised model gets a dropdown of its values with the
recommended one marked, and an unrecognised model gets a free-text field with
suggestions. A save with a value the recognised model does not document is
rejected with `422 invalid_provider_config`. Leaving the effort empty omits the
field, so the provider applies its own default; on a DeepSeek endpoint the
client then turns thinking off (it sends DeepSeek's
`thinking: {"type": "disabled"}` through the SDK's `extra_body`).

| Provider kind | Models | Efforts | Provider default |
| --- | --- | --- | --- |
| Anthropic | Claude Fable 5.x, Mythos 5.x | `low`, `medium`, `high`, `xhigh`, `max` | `high` |
| Anthropic | Claude Opus 5.5, Haiku 5.5 | `low`, `medium`, `high`, `xhigh`, `max` | `medium` |
| Anthropic | Claude Sonnet 5.5 | `low`, `medium`, `high`, `xhigh`, `max` (recommended `medium`) | `high` |
| Anthropic | Claude Opus 5, Sonnet 5, Opus 4.7–4.8 | `low`, `medium`, `high`, `xhigh`, `max` | `high` |
| Anthropic | Claude Opus 4.6, Sonnet 4.6 | `low`, `medium`, `high`, `max` | `high` |
| Anthropic | Claude Opus 4.5 | `low`, `medium`, `high` | `high` |
| Anthropic | Claude Sonnet 4.5, Haiku 4.5 | none (leave empty) | — |
| DeepSeek / OpenAI-compatible | `deepseek-flash`, `deepseek-v4-pro` | `low`, `high`, `max` | `high` |
| OpenAI-compatible | GPT-6 family | `low`–`max` (some also `none`) | `medium` |
| OpenAI-compatible | GPT-5.5 / 5.2 / 5.4 / 5.1 / 5, o-series | per model, `none`/`minimal`–`xhigh` | per model |
| OpenAI-compatible | Gemini 2.5 / 3 Flash / 4, Grok 4.3–4.7 | per model | per model |
| OpenAI | the same GPT and o-series rows as OpenAI-compatible | per model | per model |
| OpenAI-compatible (Responses) | the same GPT, o-series, and Grok rows as OpenAI-compatible | per model | per model |
| Gemini | Gemini 4 Neon / Hydrogen, Helium | `low`–`xhigh` (Helium also `minimal`) | `high` |
| Gemini | Gemini 4 Carbon, 3.8 Flash, 3.6 Flash, 3.1 Pro, 3 Pro | per model, `minimal`/`low`–`high` | per model |
| Gemini | Gemini 3.5 / 3.1 Flash-Lite, 3 Flash | `minimal`–`high` | per model |
| Gemini | Gemini 2.5 Pro / Flash / Flash-Lite | `low`, `medium`, `high` | dynamic |
| Mistral | Mistral Large 4 | `low`, `medium`, `high` | `high` |
| Mistral | Mistral Small 4, Medium 3.5 | `none`, `high` | — |
| Mistral | GLM 5.3 on Mistral (`zai-glm-5-3`) | `low`, `high`, `max` | — |
| Z.ai | GLM-5.4, 5.3, 5.3 Flash | `low`, `high`, `max` | `max` |
| Z.ai | GLM-5.2 | `none`–`max` | `max` |
| Z.ai | GLM-5.1, 5, 4.7, 4.6 | `disabled`, `enabled` | `enabled` |

The catalog cites the vendor documentation for every row. Models outside it,
such as gateway aliases, Qwen, or Moonshot, stay free text.

On a `gemini` endpoint the effort becomes the Interactions API's
`generation_config.thinking_level` on every model (`minimal`, `low`, `medium`,
`high`, `xhigh`, as the model allows). The Interactions API has no token
`thinking_budget`, so an effort of `none` or a whole number is not expressible
there: it is left out with a warning in the log and the model's default
applies.

On a `mistral` endpoint the effort is sent as `reasoning_effort` (Mistral
Large 4: `low`, `medium`, `high`; Mistral Small 4 and Medium 3.5: `none`,
`high`); a model the catalog does not list, such as `mistral-5-flash`, takes
free text. On a `zai` endpoint the effort maps onto GLM's `thinking` switch:
`none` or `disabled` sends `thinking: {type: disabled}`, `enabled` turns
thinking on, and any other value (GLM-5.4 / 5.3: `low`, `high`, `max`;
GLM-5.2: `none` through `max`) sends thinking on plus that `reasoning_effort`;
older GLM models (5.1, 5, 4.7, 4.6) offer only `disabled` and `enabled`. An
empty effort omits both and the model's default (thinking on) applies. On every
kind, `temperature` is sent only when reasoning is off. On `openai`, `gemini`,
`mistral`, and `zai` endpoints the short background calls (summaries,
titles) ask for the model's lowest documented effort, because an omitted
effort there means the model's default rather than no thinking.

#### Endpoint save test

Every create or update of a chat endpoint runs one real short generation (up to
1,024 output tokens; by default the message is a natural greeting, and the
editor's **Test message** field replaces it for that one test; the message is
never saved)
with the endpoint's model, effort, and key before anything is saved: a newly
typed key, otherwise the stored key, otherwise the provider's deployment key
(`APSOR_DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, `OPENAI_API_KEY`, or
`GEMINI_API_KEY`). A reasoning model that spends the whole budget thinking
still passes on every provider kind. If the test fails, times
out, or there is no key, the request returns `422 endpoint_test_failed` with the
HTTP status and error class (never the key), nothing is saved, the stored
endpoint is unchanged, and the editor stays open with the error. A passing test
records **Verified** on the endpoint. Deactivating or deleting an endpoint is
not tested, and the **Test** button still tests a saved endpoint without
changing it.

Saving an assignment does not call a provider again: every named endpoint must
be active, enabled, and keyed (`422 invalid_model_assignment`), and has already
passed its save test. An endpoint saved before this test existed is probed once,
with its own model and effort, the first time an assignment names it; a failure
returns `422 model_probe_failed` and writes nothing. Deleting an assignment
clears every slot and leaves the account unassigned.

The model catalog is advisory, never an allow-list. A known model may add
prices, a tier, and a tokenizer ratio; an unknown model is accepted with
`tier=None`, no routing, no automatic escalation, and `unpriced` cost. The
catalog knows `deepseek-v4-pro` (1M-token context, 384K output, tools, no image
input) and `deepseek-v4-flash` (an earlier model replaced by `deepseek-flash`).
Neither has a tier, so neither is ever an escalation target.

The endpoint row owns the Fernet-encrypted key. Multiple accounts may share one
endpoint, and rotating or clearing its key affects every account assigned to it.
There is no per-user key and no global or environment chat fallback: a missing,
inactive, disabled, or keyless endpoint fails closed, and the only fallback is
the slot's explicit backup endpoint (below).

#### Backup endpoint per slot

Each slot may also name one optional **backup**: another saved AI endpoint,
which runs with its own model and effort. Root sets it under **Accounts →
Model** next to the slot. The save checks it exactly like the slot itself (a
failure names `primary_backup` or `auxiliary_backup`). `PUT` is a full
replacement, so omitting a backup clears it; resetting the assignment clears
both backups.

The switch is immediate and happens inside the same call. When the slot's
endpoint fails, the backup runs next without first retrying the failed
endpoint. "Normal" is exactly a 2xx response with a well-formed body or stream.
We observed both supported APIs answering a success with HTTP 200 only:
DeepSeek `/chat/completions` returns `application/json` (non-streaming) or
`text/event-stream` (streaming), and rejects a bad model with 400 and a bad key
with 401; Anthropic `/v1/messages` returns the same two content types, and
rejects a bad model with 404 and a bad key with 401. Everything else switches:

- a timeout: connect, read, or the total deadline of a non-streaming call
  (five times the provider timeout, 300 s for DeepSeek and 600 s for
  Anthropic by default), and a stream that sends only keep-alives or pings for
  longer than the provider timeout;
- a transport error (connection refused or reset, DNS, TLS, protocol error);
- any non-2xx status, including 3xx, 400, 401, 403, 404, 408, 409, 429, and
  every 5xx;
- a malformed, empty, or truncated response.

DeepSeek and every OpenAI-compatible endpoint (chat, document vision, and
embeddings) are called through the official
[`openai` Python SDK](https://github.com/openai/openai-python), the same way
DeepSeek's own API documentation does: `AsyncOpenAI` with the endpoint's
`base_url` and key. The SDK's automatic retries are off (`max_retries=0`) so the
switch stays immediate, and redirects are not followed. Its exceptions map onto
the list above: `APITimeoutError` and `APIConnectionError` are the timeout and
transport cases, `APIStatusError` is any non-2xx status, and a 2xx body the SDK
cannot read as a completion is malformed, as is a stream line that is not JSON
or an `error` object inside a stream. A response whose `finish_reason` is
`length` with no answer is the output-limit error, and a status whose message
names the context length is the context-window error.

Some stream details differ from the hand-written client the SDK replaced:

- A stream line that is not JSON now fails the whole call, even after text
  has reached the reader (the earlier client skipped it). Before any output
  the backup takes over; after output the agent's own retry does.
- An event without data (for example `event: ping` followed by a blank line)
  fails the same way, reported as an event without data. The SDK's stream
  ends at the error, so it cannot be skipped.
- The SDK consumes `data: [DONE]` itself, so a stream that ends with tool calls
  but no `finish_reason` is treated as a tool-call answer when every tool call
  has a name and non-empty arguments that are a complete JSON object (a tool
  without parameters is sent `{}`), and as truncated otherwise.
- For the same reason, a stream that closes cleanly before a tool call has
  begun cannot be told from a finished answer: without `[DONE]` or a
  `finish_reason`, the text received so far is taken as the answer.

Only the endpoint row configures a provider. The SDK's own environment
variables (`OPENAI_API_KEY`, `OPENAI_ADMIN_KEY`, `OPENAI_BASE_URL`,
`OPENAI_ORG_ID`, `OPENAI_PROJECT_ID`, and `OPENAI_CUSTOM_HEADERS`) are removed
from the api and worker processes at start, with a warning that names them;
every request carries the row's key as its only `Authorization` header and no
organization or project header. The SDK's `X-Stainless-*` headers, which
describe the host (operating system, architecture, Python runtime and version,
SDK version) and the request's retry count and read timeout, are removed from
every request. Chat requests keep only `X-Stainless-Raw-Response: true` or
`stream`, the SDK's own switch for returning the raw response. An endpoint without a key, such as the local
embedding service, is sent `Authorization: Bearer EMPTY`, because the SDK
requires a key; `EMPTY` is the placeholder vLLM documents for keyless servers.

Two exceptions are deliberate. A context-window or output-limit error never
switches, because the agent recovers from those itself (see **One context
limit and recovery** below). And once any streamed text or reasoning has
reached the reader, a later failure is not switched either: a second endpoint
would repeat visible output, so the agent's own transient retry takes over (see
**Provider failures** below). Whole-call retries (the agent's transient
retries and the contextual-retrieval attempts) wrap the pair, so each retry
starts at the slot's endpoint again. Agent escalation keeps the backup behind
the escalated model, and auxiliary vision extraction uses the same pair.

The Anthropic adapter calls the Messages API through the official `anthropic`
Python SDK (`AsyncAnthropic.messages.create`, streaming or not) with the SDK's
own retries off (`max_retries=0`) and redirects not followed, so a failing
endpoint is tried exactly once before its backup and its key never reaches a
redirect target. The key is sent in the `X-Api-Key` header, as before the SDK,
through the `auth` hook the API-version migration guide documents; the SDK's
default `Authorization: Bearer` header is never sent, so a custom
Anthropic-compatible endpoint that reads only `X-Api-Key` keeps working, and the
Claude API accepts either. The SDK's `X-Stainless-*` telemetry headers are
omitted, and an `ANTHROPIC_CUSTOM_HEADERS` environment variable is removed and
ignored. The SDK's typed errors decide the switch: `APITimeoutError` and
`APIConnectionError` are a timeout or transport error (retryable when the
underlying cause is a timeout, network, or protocol error), and
`APIStatusError` is a non-2xx status (or an `error` event inside a stream). A
413 `request_too_large` error means the request exceeded the maximum number of
bytes the API accepts; like a 400 whose message says the prompt is too long, it
takes the context-window path, because shortening the context is the
recovery. The stop reasons `model_context_window_exceeded` and `max_tokens` with
neither text nor a tool call are the context and output-limit cases. None of
those switch.

An `openai` endpoint uses the same `openai` SDK client as DeepSeek with
OpenAI's own request shape: the output cap is sent as `max_completion_tokens`
(not `max_tokens`), no `temperature` is sent (reasoning models reject it), the
effort is sent as `reasoning_effort`, and DeepSeek's `thinking` switch is never
sent. The `openai-compatible` and `deepseek` request bodies are unchanged.

An `openai-responses` endpoint calls the server's **Responses API**
(`POST /responses` under the base URL) through the same official `openai` SDK
client (`responses.create`, streamed or not; `max_retries=0`, redirects not
followed, no `X-Stainless-*` headers). Every request is stateless: it sends
`store: false` and the whole conversation as `input` items, never
`previous_response_id` or a `conversation`, so PostgreSQL stays the only
transcript and each request only appends to the previous one. System and user
messages become message items (images as `input_image`), an assistant reply
becomes its text followed by one `function_call` item per tool call, and a
tool result becomes a `function_call_output` with the same `call_id`. Tools
are sent as function tools with `strict: false`. The effort is sent as
`reasoning: {"effort": ...}` (chat also asks for `summary: "auto"`, so a
reasoning summary streams as reasoning) and then no `temperature`; without an
effort the temperature is sent and `reasoning` is omitted. The cap is sent as
`max_output_tokens`. Chat asks for `include: ["reasoning.encrypted_content"]`:
the reasoning items that come back with encrypted content are stored on the
assistant message and sent back before its text and tool calls on later
turns, only to the same base URL, so a reasoning model keeps its chain
without server-side state. A 400 that names `include`, the reasoning summary,
`reasoning`, or `max_output_tokens` is resent once without that field, and the
first three stay omitted for that endpoint and model until the process
restarts. A response that stops `incomplete` at `max_output_tokens` is a
`length` finish (the output-limit error when it has neither text nor a tool
call), and a `failed` response, an `error` event, or a stream that closes
before its terminal event is a provider error, so the slot's backup takes
over before any output. The `openai-compatible` kind stays on Chat
Completions, unchanged.

The Gemini adapter calls the Gemini **Interactions API** through Google's
official `google-genai` Python SDK (`client.aio.interactions.create`, streamed
or not), never a hand-written HTTP or SSE client. Every call, chat or
background, is stateless: it sends `store=False` and the whole conversation as
`input` steps, never `previous_interaction_id` or background mode, and the
SDK's automatic continuation is off, so PostgreSQL stays the only transcript
and one request is one call. The SDK's
retries are off (one attempt), its timeout is the endpoint timeout, the base URL
is passed through `HttpOptions`, redirects are not followed, the SDK's
`x-goog-api-client` telemetry header is dropped, the key is always passed
explicitly, and the SDK's `GOOGLE_GENAI_*` and `GOOGLE_GEMINI_BASE_URL`
environment variables are removed so an endpoint row alone decides where the
key goes. The SDK's status errors map onto the status list above (a redirect
is a failure that fails over), a transport error is the transport case, a
context-length 400 takes the context-window path, an `incomplete` interaction
without output is the output limit (with output it finishes as `length`), a
safety or policy block is reported as a non-retryable provider error naming
the block, and a stream `error` event or a stream that ends before
`interaction.completed` is a provider failure. Chat streams text, thought
summaries (`thinking_summaries: "auto"`), and function-call arguments
(`stream_function_call_arguments`) as they arrive. Tool calls round-trip
Gemini's **thought signatures**: a signature arrives on a `thought` step, is
stored with the assistant message on the tool call (or the reply text) that
follows it, and is sent back as a `thought` step right before that call or
text, as Gemini 3 and later require. Signatures stored by the earlier
`generate_content` adapter use the same shape and replay the same way. A tool
call that another endpoint produced, for example before a backup switch, gets
Google's documented `skip_thought_signature_validator` value instead. A model
that rejects the output cap, the thinking settings, or streamed function-call
arguments with a 400 is retried once without it, and the endpoint and model
are remembered.

When the backup fails too, the error names the endpoint that really failed (the
backup), not the slot's first endpoint. Its details list the earlier
endpoints' failures under `attempts`.

Each switch logs one `provider fallback` line with the account id, slot, failed
endpoint row id, status code, and error class, never the key, prompt, or
response body. A provider notice for root is recorded only when the backup also
failed (or there is no backup), with the same rules as the global provider
chain. A rate limit or a rejected request never raises one; an insufficient
balance, a rejected key, a missing permission, or an unknown model always does,
because only root can fix those, and they still fail over to the backup first. If the slot's own
endpoint becomes unusable (inactive, disabled, deleted, or keyless) while the
backup stays usable, the backup serves the slot alone. An unusable backup is
skipped and reported with the `backup_unusable` warning; it never degrades the
assignment. While the auxiliary slot is **Same as primary** and has no backup of
its own, it also inherits the primary backup, with that endpoint's effort. A
backup is never implicit: no other endpoint row, no
global chain, and no environment key is ever tried.

#### One context limit and recovery

The compaction threshold is the only context limit. It is an optional
per-account override (`chat_compaction_threshold_tokens`); a blank value
inherits `compaction_threshold_tokens` from `agent_config` (75,000 by default).
Nothing is trimmed below it: the agent never re-clips earlier tool results,
drops page context, or shortens the current message to make a request fit. The model's
real context window comes from the model catalog, not from a setting. The
assignment API warns `threshold_above_window` when the threshold is at or above
the catalog model's context window and `long_prompt_step` when it exceeds the
model's long-prompt pricing threshold; an unknown model gets neither warning.

One tool result may put at most a quarter of the compaction threshold into
the context, converted with the model's characters per token (at least 4,000
characters, but never more than a quarter of the threshold). When a step runs
several tool calls at once (a parallel batch), they split that budget evenly,
each keeping at least the 4,000-character floor but never more than the
one-result cap. Calls that run one at a time (with parallel tools off, and in
the compaction turn) are not split: each gets the full one-result cap. When
parallel tools are on, the `<agent_status>` block also states
`parallel_tool_results_text_max_chars_total`, the total the calls of one
parallel batch share. This cap is derived from the threshold, not a separate
setting; a longer result is clipped with a visible `<truncated />` marker.

Every "does not fit" case takes the same recovery path, the assistant's own
compaction:

1. The proactive trigger: the context passes `compaction_trigger_percent` of
   the threshold and the assistant writes its handoff note (see **Compaction
   and clearing** in the feature guide).
2. A provider context-length rejection (a DeepSeek or OpenAI-compatible 400
   about the context length, an Anthropic 400 about the context, 413
   `request_too_large`, or an Anthropic `model_context_window_exceeded` stop).
3. An output limit: the reasoning used the whole output budget and left no
   answer and no tool call.

For 2 and 3 the agent first appends an honest error entry to the chat, a failed
assistant entry with the error code, detail, and provider details and
`data.recovery = "compaction"`, shown with a **Details** block. The stream sends
it at once as a `step_failed` event, so the live chat shows what a reload
shows. Then the usual self-compaction runs: the request carries the provider's
raw error in a `<provider_error>` block and, for an output limit, the step's
cut-off thinking in an `<unfinished_thinking>` block (only its latest part
when it is very long, up to the tool-result cap). The turn's own steps and tool
results follow the new boundary (shortened to fit, see below), and the same run
retries the step with a `<retry_notice>` that tells the model carried tool
results may be shortened (a note marks each cut; the stored result is whole). Each step recovers at most once. If the compaction turn itself fails, the
code-built fallback boundary is used, and it quotes the unfinished thinking. If
the step fails the same way again, the run stops with the honest warning. There
is no model escalation for these failures. With `auto_compaction_enabled` off,
they stop with the honest warning at once.

The recovery compaction is never sent on the context the provider rejected.
Fitting counts only what a request really sends: the active segment from the
newest compaction boundary on, without failed assistant replies; earlier
segments are never counted or shortened. That outbound copy is shortened to
the threshold, and after a context rejection to at most three quarters of the
part the rejected request sent: the longest tool results are shortened first, keeping their head and tail with a
note that the middle was left out. The unfinished thinking is trimmed to fit
too. After the new boundary, the turn's carried steps and tool results are
shortened to what remains below the compaction trigger. Only the outbound
copy changes; the stored chat entries never do.

An answer that has text but stops at the output limit (`finish_reason`
`length`) is not compacted. It is stored as it is, marked
`data.truncated = true`, and never shown as complete. The run continues it
once: the stream sends a `step_retry` event with `kind = "continue"` and
`discarded = false`, so the chat keeps the text, and the next step's status
block carries a continuation notice. The continuation's assistant entry
stores `data.continued_from_entry_id`, the cut-off entry's id, and the chat
marks a cut-off answer "continued below" only when a later entry names it
there. The JSON turn result's `answer`, and a saved question's answer and
citations, join the cut-off answer and its continuation. A second cut-off
answer in the same run is kept, marked, and ends the run.

A tool call cut off at the output limit inside its arguments (for example a
very long `text_edit` `new_str`) is not compacted and nothing of it runs or is
saved. The agent appends an honest error entry (`data.recovery = "retry"`; the
details name the finish reason, usage, endpoint, model, the tool, and the
number of argument characters received) and retries the step once with a
tool-specific notice. For `text_edit` it says to write a large file in parts:
create the file with the first part, then add each next part by replacing a
short unique tail of the file. For `render_plot` it asks for 50–100 points and
a compact figure. A second cut-off stops the run with the honest output-limit
warning.

#### Output limit

The archive never caps a chat reply below what the model allows. An agent chat
call sends the endpoint's own `max_output_tokens` when it is set, otherwise the
model catalog's maximum output. For an unknown model an OpenAI-compatible or
DeepSeek request omits `max_tokens`, so the provider's own limit applies; the
Anthropic Messages API requires the field, so the adapter sends 128,000 and,
if the API rejects that as above the model's limit, retries once with the limit
named in the error. The learned limit is remembered in the process for one
hour per endpoint host and model, and only when the number was read from the
error message. Clients are rebuilt for every run, so a later run on the same
host and model reuses it; another host or another model does not. `APSOR_DEEPSEEK_MAX_TOKENS` (1,800) and
`APSOR_ANTHROPIC_MAX_TOKENS` (2,000) still bound the short summary and
extraction calls only.

#### Provider failures

A failed provider call is classified by its HTTP status first, then by the
provider's own error type and code, into one stable code. The words that mean
balance, key, permission, or model are read from the free message text only
for a 401, 402, 403, 404, or 429, or when there is no status. The message of a
400 is never read that way, because it may echo the request; the one exception
is Anthropic's 400 "Your credit balance is too low", which is a balance error.

| Code | When | Retried |
|---|---|---|
| `provider_insufficient_balance` | 402, a balance type or code (such as a 429 `insufficient_quota`), or Anthropic's 400 "Your credit balance is too low" | No; root tops up the account |
| `provider_auth_failed` | 401 | No; root fixes the key |
| `provider_permission_denied` | 403 | No; root fixes the permission |
| `provider_model_not_found` | 404 | No; root fixes the model name |
| `provider_invalid_request` | 400, 413, or 422 that is not about the context length | No |
| `provider_rate_limited` | 429 | Yes |
| `provider_overloaded` | 503, or Anthropic 529 | Yes |
| `provider_server_error` | 500 and other 5xx | Yes |
| `provider_timeout` | 408, or the call timed out | Yes |
| `provider_network_error` | Connection, DNS, or TLS failure | Yes |
| `provider_empty_response` | DeepSeek reasoned, then finished without an answer or a tool call, for a reason other than `length` | Yes |
| `context_too_long` | The provider rejected the context length | Recovered by compaction (above) |
| `output_limit` | The output stopped at `finish_reason` `length` | Recovered by compaction, a retry, or a continuation (above) |
| `provider_error` | Anything else | Only when the adapter marks it retryable |

A transient failure is retried up to three times with a fixed one-second wait,
not an increasing backoff. A provider `Retry-After` of up to five seconds is
honoured; a longer one stops the run at once. A retry after partial streaming
discards the partial output: the stream sends a `step_retry` event (`kind`,
`reason`, `retry`, `max_retries`, `delay_s`, `discarded`, `provider`), and the
chat clears the partial text and shows that it is retrying. `kind` names what
happened: `reconnect` (a transient failure retried on the same request),
`compaction`, `tool_retry` (a cut-off tool call), or `continue` (a cut-off
answer). The `step_failed` event (`entry_id`, `code`, `detail`, `provider`,
`recovery`: `compaction` or `retry`) carries the stored error entry of a step
the agent recovers from. The retried request
carries a `<provider_error>` notice with the category and the provider's
redacted message. After the last retry the run stops with the category's
headline, which says who can fix it. A headline says how many times the call
was tried only when it was retried.

The failure entry stores `data.error.provider`: `category`, `status_code`,
`error_code`, `error_type`, `message`, `request_id`, `endpoint`, `model`,
`attempt` / `max_attempts`, `finish_reason`, `max_tokens`, `reasoning_chars`,
`retry_after_s`, `tool`, `argument_chars`, and `attempts` (the failures of
earlier endpoints in a backup chain), as far as they apply. Keys, bearer and
basic values, authorization and `X-Api-Key` header values, secret-named JSON
members such as `"api_key"`, and credentials in URLs are redacted before
anything is stored, sent, or logged. A `token <value>` is redacted only when
the value looks like a key (at least 20 characters with letters and digits,
optionally after `api`, `access`, `auth`, or `bearer`), so ordinary wording
such as "token limit exceeded" is kept. Stored and streamed messages are
clipped to 300 characters; logged exception text is redacted but not
shortened. The `error` SSE event carries the same
`provider` object, and the chat shows it in a collapsible **Details** block.

After a provider failure that was recovered, or that ended the run, the agent
also appends a permanent notice to the chat (`ui.notice` with
`data.reason = "provider_failure"`): the category, endpoint, model, status,
provider code, redacted message, and `action` (`compaction`, `retry`, or
`stopped`). Its `<provider_failure>` message stays in every later request, so
the model knows what happened, and a recovery compaction carries it past the
new boundary. It is appended and never rewritten into earlier context.

#### Model escalation

With `model_escalation_enabled` on, the agent may escalate at most once per run,
one catalog tier up, on the same endpoint. It does so only after three
consecutive invalid-argument tool calls, an unusable completion, or a refusal.
A context-window rejection or an output limit never escalates; those have only
their one compaction recovery. It never escalates on 5xx, timeout, 401/403, or
balance errors.
 A `ui.notice`
records `reason`, `from_model`, and `to_model`. An unknown model has no tier, so
it never escalates.

#### Assignment API

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/model-assignments` | Every account's stored, effective, and warning fields (root only) |
| `GET` | `/api/v1/model-assignments/me` | The caller's own assignment, with `selectable_endpoints` (every authenticated account) |
| `PUT` | `/api/v1/model-assignments/{user_id}` | Check the named endpoints (probing only a never-verified one), then save the six endpoint ids (primary, auxiliary, schedule, and their backups), `granted_endpoint_ids`, and the compaction threshold (root only) |
| `DELETE` | `/api/v1/model-assignments/{user_id}` | Clear every slot, every backup, the selectable-endpoint grants, and the compaction threshold (root only) |
| `GET` | `/api/v1/chat-endpoints` | Saved chat endpoints, host name only, never a key or full URL |
| `GET` | `/api/v1/model-catalog` | Advisory catalog in escalation order; other model strings stay legal |
| `GET` | `/api/v1/model-catalog/reasoning-efforts` | Documented reasoning-effort values per recognised model family (root only) |

Stable assignment errors:

| Status | Code | When |
|---|---|---|
| `409` | `model_not_assigned` | The account has no primary endpoint/model |
| `409` | `provider_inactive` | The assigned endpoint is inactive, disabled, or keyless |
| `422` | `endpoint_not_selectable` | A conversation or schedule chose (`chat_endpoint_id`) an endpoint the account may not choose |
| `422` | `invalid_model_assignment` | A named endpoint is missing, inactive, disabled, keyless, or has no model |
| `422` | `model_probe_failed` | A never-verified endpoint failed its one-time probe; nothing was written |
| `422` | `endpoint_test_failed` | Saving a chat endpoint failed its connection test; nothing was saved |

Catalog prices are informational; the existing per-account token quotas remain
the enforcement, and there is no dollar-cost readout. `GET /api/v1/ai/status`
still reports the deployment-global runtime for root diagnostics; it is not the
per-account assignment.

### Web research tools

The agent has two read-only tools for external research:

| Tool | What it does |
|---|---|
| `web_search` | Search the public web with the active `web_search` provider; returns title, URL, an optional score, and a bounded excerpt. |
| `web_fetch` | Fetch one public `http(s)` URL with the active `web_fetch` provider and return one server-defined Markdown page. |

Tavily (`/search` and `/extract`), Exa (`/search` and `/contents`), and
DeepSeek (`/v1/tools/search` and `/v1/tools/fetch`) are the implemented
adapters. The provider seam is a protocol, so another search or fetch API can be
added without changing the tool layer. Search results are cached for 15 minutes
under the `providers` cache scope; provider writes invalidate them. `web_fetch`
rejects non-HTTP(S), credentials in the URL, `localhost`/`.local`/`.internal`,
and private or special-use IP literals, including legacy IPv4 spellings such as
`127.1` or `0x7f000001` and IPv4 inside mapped, NAT64, 6to4, or Teredo IPv6
addresses (see [Security](./security.md)). A public legacy spelling is sent in
dotted form.

The Tavily adapter calls the official `tavily-python` SDK
(`AsyncTavilyClient.search` and `AsyncTavilyClient.extract`), pinned and
hash-locked like every other dependency, and hands it the archive's own HTTP
client. The key always comes from the configured provider row:
`TAVILY_API_KEY`, `TAVILY_PROJECT`, `TAVILY_ORG_ID`, and the
`TAVILY_HTTP(S)_PROXY` variables the SDK would read are ignored, and the SDK's
`X-Client-Source` telemetry header is not sent. A reply is cut off past 2 MB
for a search, 5 MB for an extraction, and 4 KB for an error body, counted while
it streams; the request asks for an uncompressed reply and a compressed one is
refused. Every request uses the configured `web_search_timeout_seconds` or
`web_fetch_timeout_seconds`, while an extraction asks Tavily to finish within
40 seconds; nothing is retried and redirects are not followed.

The Exa adapter calls the official `exa-py` SDK (`AsyncExa.search` and
`AsyncExa.get_contents`), also pinned and hash-locked. The key comes only from
the provider row and the base URL only from the adapter, so `EXA_API_KEY` and
`EXA_BASE_URL` reach it only through the archive's own settings (the
deployment's `EXA_API_KEY` is read by the archive's settings and becomes the
provider row's default key, never read by the SDK). `AsyncExa` builds its own
HTTP client and cannot be given one, so an Exa reply has no client-side byte
cap. It is bounded instead by Exa's documented request parameters: a search
asks for highlights and at most the tool's result count, and a contents request
asks for at most 2,000,000 characters of text, the web-fetch cache limit. The
archive caches that document once and serves it page by page. Every request
uses the configured timeout as the SDK's client timeout; the SDK makes no
retries and does not follow redirects. Besides the key, the SDK sends
`User-Agent: exa-py/<version>`, which it offers no way to remove. Warnings Exa
returns about a request are silenced with the filter the SDK documents, so
their text (which can quote the query or a URL) never reaches the console; the
log records only how many there were and their codes.

`web_fetch` caches the complete extracted document once per URL for one hour, so
paging never calls the provider again. A structurally suspicious extraction (a
heading immediately followed by a same-or-higher heading, or a document ending
on a heading) is not cached, so a later page request re-queries the provider
instead of pinning a partial document. The final page footer says
`End of extracted content.` and adds a warning when a heading has no body before
the next heading. Its model-facing arguments are only `url` and `page` (1-based,
default 1). The server hard-wraps every source line
at 800 characters and packs whole lines into pages of up to 12,000 characters
(or the configured `web_fetch_max_chars` when smaller, never below 801), so a
page never exceeds its budget and always contains at least one line. There are no line numbers to count
and no offsets to compute: call `page=1`, then `page=2`, and so on until
`has_more=false`. Each result reports `page`/`total_pages`, `page_chars`,
`total_chars`, `has_more`, `next_page`, and `source_truncated`, and the body ends
with a `<fetch_hint>` element such as:

```xml
<fetch_hint>Page 1 of 2. More content: call web_fetch again with page=2.</fetch_hint>
```

`next_page` is exact whenever `has_more=true`. Concatenating every page covers
the cached document exactly once, with no gaps or overlaps. The normalized full
document is capped at 2,000,000 characters; beyond that it is cut and
`source_truncated=true`, so the final page footer says the source was truncated.
Both tools return XML carrying `provider`, `retrieved_at`, `cached`, and
`truncated`, and the agent is instructed to cite the URL and retrieval time.

Every conversation is sent the current `web_fetch` schema (tools are always
the latest from `archive-tools-v38`). The former `offset`,
`limit`, and `max_chars` arguments are still accepted but hidden from the
model-facing schema; they exist only so calls stored by conversations from
`archive-tools-v4`/`v5` keep validating. Page mode ignores `max_chars` and
`limit`, and a legacy `offset` simply selects the page that contains that line.

Summary search results and timeline summary events are explicitly marked as
compressed views:

```xml
<source kind="summary" id="12" view="compressed" memory_count="37" ...>
  <compressed_view coverage_start="..." coverage_end="..." source_memory_count="37">
    This is a compressed summary of 37 original memories, not the complete original content.
  </compressed_view>
  ...
</source>
```

The agent sees `view="compressed"`, the coverage window, and the original memory
count in the tool result itself, so it does not treat a summary as a full
transcript.

### MCP servers and the home-network allowlist

Each account manages its own remote MCP servers on the **MCP Library** page;
there are no environment variables for them. The limits are fixed in code:
20 servers per account, 200 tools per server, 30 tool calls per account per
minute, a 20-second connection test, a 60-second call timeout, and a 4 MiB cap
on every reply.

By default every MCP server must use `https` on a public address. Root can open
the home network in **Settings → MCP network** (`/api/v1/admin/mcp/lan-hosts`).
The list is empty by default and accepts:

| Entry | Example | Effect |
|---|---|---|
| A host name | `homeassistant.lan` | That name may resolve to a private address and may use plain `http`. |
| A private IP address | `192.168.1.20` | That address may be used, also over `http`. |
| A private CIDR network | `192.168.1.0/24` | Any address in it may be used, also over `http`. |

Loopback (`127.0.0.0/8`, `::1`), link-local (`169.254.0.0/16`, `fe80::/10`, so
also cloud metadata), `localhost`, `0.0.0.0/0`, numeric spellings such as
`127.1`, and public networks are refused as entries, and those addresses stay
blocked for every server, also inside an IPv4-mapped, NAT64, 6to4, or Teredo
address. A `.local` or `.internal` name may be an entry. An IPv4 network entry
also matches the IPv4 address inside an IPv4-mapped, NAT64, 6to4, or Teredo
address, and a 6to4 address is never treated as public, even when the IPv4
address inside it is public. Every account
reads the same list; only root can change it.

### Google connector

The Google connector has **no environment variables and no `.env` entry**. Root
sets it up in the app, on the **Connectors** page, with a setup wizard:

1. Root creates an OAuth client of type **Web application** in the Google Cloud
   Console and registers the redirect URI
   `https://<your-host>/api/v1/connectors/google/callback` (the wizard shows
   the exact value, built from the address in the browser). Google accepts a
   plain `http` address only for `localhost`.
2. Root pastes the client ID and client secret into the wizard. Saving first
   runs a **credential test against Google's token endpoint**; nothing is
   stored unless Google accepts the pair (`422 google_client_test_failed`).
3. The client is stored in the database (`connector_oauth_client`), with the
   secret encrypted by the provider-key cipher. The secret is never returned or
   shown again: a blank secret box keeps the stored one. The wizard also has an
   **Enabled** switch and a way to remove the client.

The endpoints are `GET`, `PUT`, and `DELETE /api/v1/connectors/google/client`
(root only). Each account then links its own Google account on the Connectors
page. The scopes requested are `openid`, `email`, `gmail.modify`,
`calendar.events`, and `contacts`. The full step-by-step guide, including the Google Cloud
Console side, is [Google connector](./google.md).

### Frequently used prompts

The **Frequent prompts** panel on `/settings` edits the shortcuts shown on the
empty `/chat` page. The list is private to the signed-in account: each row has a
title, prompt text, and `sort_order`; the list is capped at 20 rows per account,
ordered by `sort_order` then `id`, and cached for 60 seconds under that account's
`prompts` cache scope. Clicking a shortcut fills the composer with its full
prompt text; it does not send the message. The API is
`GET/POST/PUT/DELETE /api/v1/settings/frequent-prompts`.

### Chat companion

> *We could never travel that far. So we made someone who could, and taught
> them everything we loved.*

The six built-in librarians (Vellum, Atlas, Herbaria, Horologe, Nocturne,
Quill) are figures of ten-thousand-year aeon-porcelain whose minds woke, undesigned,
from the library's human writing; they keep each archive together with one
person, as equals. Their world is written down in
[`backend/app/module/companion/lore/BIBLE.md`](../backend/app/module/companion/lore/BIBLE.md)
with one character bible per librarian under `lore/characters/`, an English
canon (`canon.json`, `GLOSSARY.md`), and complete zh-TW and zh-CN translations
with shared term tables (`lore/zh-*/TERMS.md`).

A small librarian can stand freely beside the chat (no strings or control bar)
and react to the agent: it thinks while the model reasons, searches during `search_knowledge`, reads,
writes, calculates, browses, and presents during the matching tools, and the
agent can also call the read-only `companion_action` tool for an explicit
gesture. Built-in presets ship with the frontend. Each account may also create up
to 20 private custom companions and upload up to 12 images per action (PNG,
JPEG, WebP, or AVIF, at most 8 MB each); the server re-encodes every image as
AVIF (WebP only when the AVIF codec is unavailable) that fits 384x576 and 40 KB
and strips its metadata. The per-account preference stores
the selected companion (`preset:<id>` or `custom:<id>`), whether it is shown, the
motion level (`full`, `reduced`, `off`), its display size (`compact`, `medium`,
`full`; full shows the art at up to 384x576 and only scales down to fit the
window and the free space beside the chat), its opacity mode (`opaque`,
`translucent`, or `auto`, which fades only while it overlaps the page or you
type or scroll), and its normalized position. Each account configures all of
this on its own **Companion** page (`/companion`, in the sidebar's personal
section), which also hosts the story editor and custom companions; old
`/settings#settings-companion` links redirect there. The API is
under `/api/v1/companions` (list, create, update, delete, frame upload, frame
order, frame delete, frame image, and `GET/PATCH /api/v1/companions/preference`).

Each companion also has a story: a persona that becomes its voice in new
conversations (frozen per conversation, in the conversation's language), and
memories. The persona is only a short sketch that tells the librarian who she
is (her name and pronouns first); her memory is where her life is kept, so the
persona rules tell her to look herself up whenever the conversation touches
her (her past, her looks and clothes, her wing, the other librarians, the
Archive, or the world she has read about) and to trust her memory over the
sketch. Every account can edit the persona of any companion per language and
reset it to the default (`/api/v1/companions/stories/.../persona`).

#### Agent memory: the same memory system as yours

The agent remembers the way you do. Its memories live in the same memory table,
with the same supersession chain, timeline, search, and `read_memory`, told
apart by one column, `memory.subject`:

- `user` — your archive memories (unchanged).
- `agent` — the agent's own memories, private to your account. Every librarian
  of the account and the plain assistant share this one pool. The agent writes
  it with `save_memory` and `subject: "agent"`, **without asking**: the tool
  tells the model that this pool is its own private memory. It may supersede or
  retire only the memories it added itself.
- `story` — the librarians' **story memories**: one central text per fragment
  and language, global rows that every account reads in its own **story
  language** (`app_user.story_locale`, `en`, `zh-TW`, or `zh-CN`, chosen by
  root when the account is created). Story memories are read-only for you and
  for the agent (`403 story_memory_read_only`); only root changes them, under
  **Companions → Story memories** in administration, and an edit shows in every
  account at once (it is re-indexed and re-embedded on save). Root may also add
  or retire fragments.

You can read, add, edit, and retire the agent's own memories on the memory API
with `?subject=agent` (the default `subject=user` is your archive); story
memories appear there marked `is_story` and cannot be edited. Life stories
never appear there: each is a memory of the librarian who wrote it, read-only
for you and the agent (`life_story_read_only`), and root reads or edits one
only on the companion administration pages, which log every read and edit.
Archive search,
the Timeline, summaries, and the default memory list never include agent or
story memories, and the agent's own look-ups never include your memories.

The archive tools `search_knowledge`, `read_timeline`, `read_memory`, and
`history_message` take `scope: "self"` in every conversation (with or without a
librarian): it reads the agent's own memories and the story memories, and,
while a librarian speaks, the life stories written for you and her own past
replies. Self results are never archive evidence or citations. A few of those
memories may also surface on their own beside a message or a tool result while
a librarian speaks (a question about her, a paced story moment every few runs,
or something close to what was just read). How long she and the person have
known each other (first met, days known in the person's timezone,
conversations together) is recomputed for every request.

The upgrade imported the shipped and root-edited preset lore as story memories
once; the memory table is now their only source. Lore an account had customized
(or root had overridden for it) was kept as that account's own agent memories.
The old lore editor, per-account lore overrides, and told progress are retired.
A fresh install imports the shipped lore files at first start
(`APSOR_STORY_MEMORY_SEED_ENABLED`, default `true`).

### Agent runtime settings

The **Agent runtime** panel on `/settings` (root only) edits the singleton
`agent_config` row (`id=1`). Chat endpoint and model selection are per-account
assignments (see **Per-account model assignment**); this row carries the
parallel-tool budget, the deployment-default compaction threshold, and the
compaction and escalation controls. All fourteen runtime values are stored in
PostgreSQL, apply to new runs without a restart, and are shared by every
account. An account's own compaction threshold overrides the deployment default
when set.

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/v1/agent/settings` | Effective config, defaults, source, `updated_at` |
| `PUT` | `/api/v1/agent/settings` | Full replacement; all fourteen fields are required |
| `POST` | `/api/v1/agent/settings/reset` | Persist and return the built-in defaults |

The generated operations are `getAgentSettings`, `updateAgentSettings`, and
`resetAgentSettings`.

The read shape is `{config, defaults, source, updated_at}`, where `source` is
`database` for a stored row or `default` when the API had to create or repair the
row from defaults. `PUT` requires a complete snapshot: omitted fields and extra
fields are rejected, so sending a removed field such as `context_window_tokens`
is `400 invalid_request`.

| Field | Default | Range |
|---|---|---|
| `compaction_threshold_tokens` | 75,000 | 1,000–1,000,000; the one context limit |
| `max_parallel_tools` | 6 | 1–24 |
| `max_page_context_chars` | 6,000 | 500–50,000 |
| `compaction_budget_chars` | 25,000 | 8,000–40,000; characters for the mechanical parts of one compaction entry |
| `compaction_last_user_percent` | 40 | 10–70; share of that budget kept verbatim for the latest user request (10,000 characters by default); of the rest, one third goes to the earlier-request log and two thirds bound the deterministic fallback summary (5,000 and 10,000 characters by default) |
| `compaction_display_summary_chars` | 15,000 | 2,000–40,000; soft target of the display summary a model-written compaction shows in context; a longer summary is kept whole as the full summary in history parts (hard ceiling four times the target, at most 60,000) |
| `compaction_trigger_percent` | 80 | 50–95; share of the compaction threshold at which the assistant is asked to write its handoff note (60,000 tokens by default), leaving room for its tool steps and the note |
| `model_escalation_enabled` | `true` | boolean |
| `auto_compaction_enabled` | `true` | boolean |
| `parallel_tools_enabled` | `true` | boolean |
| `save_memory_requires_approval` | `true` | boolean; manual approval for `save_memory` |
| `max_plot_points` | 10,000 | 100–50,000; data points per rendered figure |
| `max_plot_bytes` | 600,000 | 10,000–2,000,000; serialized figure size |
| `max_plot_nodes` | 100,000 | 1,000–500,000; JSON nodes per figure |
| `schedule_instruction_max_chars` | 10,000 | 1,000–100,000; the longest instruction a schedule may be saved with |

Pydantic and matching PostgreSQL check constraints enforce the ranges and one
cross-field rule: `max_plot_nodes` must be at least `max_plot_points`. The
threshold has no "below the context window" check; the model-assignment API
warns instead (see **One context limit and recovery**). The Agent runtime panel
shows the threshold with a meter of the handoff-note trigger
(`compaction_trigger_percent` of the threshold) and a line that states the
derived tool-result cap (a quarter of the compaction threshold, split evenly
across calls that run at once). The plot budgets apply to `render_plot` for every account. The app's global validation
envelope maps other request validation failures to `400 invalid_request` rather
than 422.

A request loads one immutable runtime snapshot in a short-lived database session.
An active SSE run keeps the snapshot it started with; later runs use changed
settings. The backend contract is described in `backend/README.md`.

### `run_code` and tool search

The model is given one tool, `run_code`, whose Python program runs in a Monty
sandbox and reaches the other tools through `search_tools`, `get_tools`, and
`call_tool` (see `agent-tools.md`). These environment variables are read at
start-up by the API and the worker, are not stored in PostgreSQL, and are not
shown in Settings.

| Variable | Default | Range | Effect |
|---|---|---|---|
| `APSOR_AGENT_TOOL_SEARCH_MAX_RESULTS` | `10` | 1–30 | How many tool ids `search_tools` returns when the program does not pass `limit`. |
| `APSOR_AGENT_CODE_WORKERS` | `4` | 1–64 | Programs that run at once in one process; each runs in its own worker subprocess, started on demand. A run that finds every worker busy for 30 seconds fails. |
| `APSOR_AGENT_CODE_MAX_DURATION_SECONDS` | `30` | over 0, up to 600 | Seconds of execution per run; time spent waiting on tools is not counted. |
| `APSOR_AGENT_CODE_MAX_MEMORY_MB` | `256` | 16–4,096 | Heap memory per run, in MiB. |
| `APSOR_AGENT_CODE_MAX_TOOL_CALLS` | `100` | 1–1,000 | Host function calls (`search_tools`, `get_tools`, `call_tool`) per run; later calls raise an error in the program. |
| `APSOR_AGENT_CODE_MAX_CHARS` | `100000` | 1,000–1,000,000 | The longest program, in characters (the default is about 1,000 lines of Python); a longer call fails and says the limit. |

Tool search ranks tools with the configured embedding model and falls back to
lexical ranking when none is available.

### Event loop and CPU pool

| Variable | Default | Purpose |
|---|---|---|
| `APSOR_CPU_WORKERS` | `min(2, CPUs)` | Threads of each process's bounded pool for pure-CPU work kept off the event loop (search reranks, transcript decode); 1 to 64 |
| `APSOR_EVENT_LOOP_LAG_WARN_MS` | `100` | The API logs `event loop lag` as a WARNING when a scheduled callback runs at least this many milliseconds late; `0` turns the monitor off |

The work holds the GIL, so more threads add no throughput and take more turns
away from the loop; the pool only keeps the loop responsive. A small host can
lower `APSOR_CPU_WORKERS` to 1. Under Docker Compose, set either variable in
`.env`: `docker-compose.yml` passes `APSOR_CPU_WORKERS` to the api and worker
and `APSOR_EVENT_LOOP_LAG_WARN_MS` to the api, and an empty value keeps the
default. The timing lines and the monitor are described in
[Architecture](./architecture.md#keeping-the-event-loop-responsive).

### Database connections

| Variable | Default | Purpose |
|---|---|---|
| `APSOR_DATABASE_POOL_SIZE` | `5` | Connections each process (the API and the worker) keeps open; 1 to 200 |
| `APSOR_DATABASE_MAX_OVERFLOW` | `10` | Extra connections a process may open under load; 0 to 200 |
| `APSOR_DATABASE_POOL_TIMEOUT_SECONDS` | `30` | How long a request waits for a free connection before it fails |

Every connection both processes can hold must fit under PostgreSQL's limit,
or PgBouncer's when it is on, so keep the defaults unless the log shows
`QueuePool limit ... reached`. How to size them is in
[Deployment](./deployment.md#concurrency-on-one-host). Under Docker Compose,
set them in `.env`: `docker-compose.yml` passes them to the api and worker, and
an empty value keeps the default.

### Ingestion runtime

The synchronous `POST /api/v1/files` and `POST /api/v1/files/text` endpoints
remain, but the UI can enqueue work instead. The async routes store the payload
and return `202` with an `IngestJobSchema`:

| Method | Path | Operation |
|---|---|---|
| `POST` | `/api/v1/files/async` | `uploadFileAsync` |
| `POST` | `/api/v1/files/text/async` | `createTextFileAsync` |
| `GET` | `/api/v1/files/ingest-jobs?limit=&offset=` | `listIngestJobs` |
| `GET` | `/api/v1/files/ingest-jobs/{id}` | `getIngestJob` |
| `POST` | `/api/v1/files/ingest-jobs/{id}/retry` | `retryIngestJob` |
| `POST` | `/api/v1/files/{file_id}/reingest` | `reingestFile` |

A job moves through `queued(0)`, `parsing(5)`, `chunking(15–20)`,
`embedding(25–90)`, `summarizing(95)`, and `ready(100)`, or ends as `failed`.
`progress_pct`, `chunks_total`, and `chunks_embedded` are durable, so a reloaded
page can resume the same display. Staged file and chunk rows are published only
when the job is ready; a failed job keeps its error but exposes no partial
current file.

One worker process polls the database every second while idle and claims queued
rows with `SELECT ... FOR UPDATE SKIP LOCKED`. It runs two extraction threads
and at most two in-flight jobs, with global async embedding concurrency of six
and batched progress updates. Stale jobs are requeued after a crash, and
embedding retries are bounded. The API only enqueues jobs, so run the worker
beside it (`make worker` locally, a dedicated service in production). Setting
`APSOR_INGEST_WORKER_ENABLED=true` instead runs the same loops inside the API
process as a single-process development shortcut; it defaults to `false`.

```bash
cd backend
uv run apsor-archive worker
# or
uv run python -m app.worker
# process at most one job, then exit
uv run python -m app.worker --once
```

The standard and Cloudflare Compose stacks run this as a dedicated `worker`
service and set `APSOR_INGEST_WORKER_ENABLED=false` on the API, so exactly one
process owns the queue.

#### Contextual retrieval

The worker writes a short retrieval context (at most 100 output tokens) for
every chunk of a newly ingested file with the account's auxiliary chat model,
and embeds `context + chunk` (the words of the context also count in the in-memory word scoring). The chunk text itself is never
changed, and only file chunks are affected. See
[Contextual retrieval for file chunks](./architecture.md#contextual-retrieval-for-file-chunks).

| Variable | Default | Meaning |
|---|---|---|
| `APSOR_CONTEXTUAL_RETRIEVAL_ENABLED` | `true` | Generate contexts for new durable file ingestions |
| `APSOR_CONTEXTUAL_RETRIEVAL_MAX_CHUNKS` | `2000` | A file with more chunks than this is indexed without context |
| `APSOR_CONTEXTUAL_RETRIEVAL_CONCURRENCY` | `4` | Concurrent context requests per worker process, across all jobs |
| `APSOR_CONTEXTUAL_RETRIEVAL_MAX_ATTEMPTS` | `3` | Attempts per chunk before falling back to the plain chunk |
| `APSOR_CONTEXTUAL_RETRIEVAL_RETRY_SECONDS` | `1.0` | First retry delay; doubles on each attempt |

An account without an auxiliary model assignment simply gets no contexts.
Context calls count against the account's chat token allowance.

Chunks written before this feature, by request-path writes (pasted text,
Markdown edits, copies), or while the model was unavailable keep an empty
context. Nothing fills them automatically. Run the explicit command in the
worker container when you choose to:

```bash
# count the files that would be processed
docker compose exec worker apsor-archive recontextualize --dry-run
# one account, at most 20 files
docker compose exec worker apsor-archive recontextualize --user 2 --limit 20
# every account
docker compose exec worker apsor-archive recontextualize
```

The command touches only current file chunks whose context is empty, uses each
account's own auxiliary model and allowances, and re-embeds just those chunks.
It is safe to stop and re-run: finished chunks are skipped. A chunk whose
embedding fails during the run is left pending, and the embedding backfill
embeds it with its context later.

#### Page re-index

New PDF, DOCX, and PPTX ingests record the page of every chunk (see
[Page numbers for file chunks](./architecture.md#page-numbers-for-file-chunks)).
Files ingested before that have no pages. Nothing changes them on deploy; queue
a re-ingest when you choose to:

```bash
# count the files that would be queued
docker compose exec worker apsor-archive reindex-pages --dry-run
# one account, at most 20 files
docker compose exec worker apsor-archive reindex-pages --user 2 --limit 20
# every account
docker compose exec worker apsor-archive reindex-pages
```

The command only writes ordinary durable re-ingest jobs (`reingest_mode =
'pages'`) for current PDF, DOCX, and PPTX files whose chunks predate page
numbers; other formats are never queued. The worker then processes each job
in its owner's account like a fresh upload of the stored original: text
extraction, vision only where a normal upload would use it (a scanned PDF),
chunking with pages, contextual retrieval, and embedding. The usual chat,
vision, and embedding allowances apply, so a large archive costs about what
uploading it again would. Each job creates a new file version; the old version
and its chunks stay current and searchable until the new one is published. A
job that fails (for example a scanned PDF while vision is unavailable) leaves
the old version in place and shows as failed in the owner's ingest jobs, where
it can be retried. A file that already had a page re-index job is never queued
again, so the command is safe to re-run. Progress appears in each account's
ingest job list (stage "Queued page re-index").

#### RabbitMQ dispatch

The Compose stacks also run `rabbitmq:4-management-alpine` as an optional
low-latency dispatch path for durable ingestion. PostgreSQL `file_ingest_job`
remains the authoritative job ledger: a message carries only `{job_id,
retry_count}`, and the consumer re-reads the row, claims it with
`SELECT ... FOR UPDATE SKIP LOCKED`, and decides from the database status. A
duplicate, late, or lost message can only cost latency; it can never become a
second source of truth.

- The API publishes persistent JSON messages to the durable `apsor.ingest`
  direct exchange with publisher confirms. The publish path is time-boxed at
  one second (`APSOR_RABBITMQ_PUBLISH_TIMEOUT_SECONDS`); a broker failure is
  logged by exception type and swallowed, so the upload still returns `202` and
  the job stays `queued`.
- The worker consumes `apsor.ingest.jobs` with `prefetch_count=1` and manual
  acknowledgements. It acks only after `process_notified_job` returns: a worker
  crash leaves the delivery unacked, RabbitMQ redelivers it, and the job resumes
  or retries from its row.
- `retry` outcomes and unexpected handler failures publish to
  `apsor.ingest.jobs.retry`, a 30-second TTL queue that dead-letters back to the
  main queue. Dispatch retries are capped at 20 so a broken job cannot loop
  forever.
- The container is capped at 384 MB with a 200 MB VM watermark
  (`docker/rabbitmq/rabbitmq.conf`). The management UI stays on the Compose
  network and is not published on the host; the local demo credentials are
  `apsor` / `apsor` and must be changed through
  `RABBITMQ_DEFAULT_USER`/`RABBITMQ_DEFAULT_PASS` before any shared deployment.
- Disable dispatch with `APSOR_RABBITMQ_ENABLED=false`. The API then uses the
  no-op notifier and the worker keeps polling PostgreSQL every second, so no job
  is lost. The same polling fallback applies while the broker is down or a
  notifier connection fails.

The **Ingestion runtime** panel on `/settings` (root only) edits the singleton
`ingest_config` row. It is a full replacement, not a patch, and the read body
carries `{config, defaults, source, updated_at}` with a Database/Defaults badge.
The worker may claim jobs across accounts, but every parse, chunk, embedding, and
publish step runs in the job owner's row-level-security context.

| Method | Path | Operation |
|---|---|---|
| `GET` | `/api/v1/settings/ingest` | `getIngestSettings` |
| `PUT` | `/api/v1/settings/ingest` | `updateIngestSettings` |
| `POST` | `/api/v1/settings/ingest/reset` | `resetIngestSettings` |

| Field | Default | Range |
|---|---|---|
| `poll_seconds` | 1.0 | 0.25–30 |
| `extract_workers` | 2 | 1–8 |
| `max_inflight_jobs` | 2 | 1–4 |
| `embedding_concurrency` | 6 | 1–32 |
| `vision_description_language` | `English` | 1–80 characters; free text |
| `max_upload_bytes` | 104857600 (100 MiB) | 1 MiB–1 GiB; entered in whole MB in Settings |

The worker reads a fresh database snapshot each loop and job, so saved worker
changes apply without a restart; a job already running keeps its snapshot.
Environment values seed a fresh install and remain the fallback.

`max_upload_bytes` is the per-file upload limit for every account: Library and
chat uploads, copies from a share, and URL downloads. The API and the worker
read the stored value when each upload, copy, or download starts, so a change
applies to the next one without a restart, and a rejected upload answers
`413 file_too_large` with the limit in effect. `APSOR_MAX_UPLOAD_BYTES`
(default 100 MiB, 1 MiB–1 GiB) only seeds a fresh row and is the fallback while
no row exists. Every signed-in account reads the limit at `GET
/api/v1/files/upload-limit` (`getUploadLimit`) for the Library's pre-check and
copy. A reverse proxy or tunnel in front of the server may refuse large request
bodies on its own: Cloudflare's free plan, for example, rejects request bodies
over 100 MB, so a higher limit needs a plan or a route that admits them. The
avatar (10 MB) and text creation (2 MB) limits are fixed.

The chunk
shape is fixed (256-character windows, see below). `vision_description_language` controls only
the visual description, caption, title, summary, and tags; OCR text and table
cell text stay verbatim in the source language. Changing it applies only to
future ingests, and existing files keep their current extraction. The backend
contract is described in `backend/README.md`.

#### Search index (result counts and rebuilds)

Every indexed text is cut into fixed 256-character windows with a 32-character
overlap; the shape is not configurable. How many files, memories, and summaries
one search returns is one global row in `file_index_config`. Every account
reads it; only root changes it, under **Settings → Search index**.

| Method | Path | Operation | Who |
|---|---|---|---|
| `GET` | `/api/v1/settings/file-index` | `getFileIndexSettings` | any account |
| `PUT` | `/api/v1/settings/file-index` | `updateFileIndexSettings` | root |
| `POST` | `/api/v1/settings/file-index/reset` | `resetFileIndexSettings` | root |
| `GET` | `/api/v1/settings/file-index/accounts` | `listFileIndexAccountStatus` | root |
| `POST` | `/api/v1/settings/file-index/rebuild-all` | `startFileIndexRebuildAll` | root |
| `GET` | `/api/v1/file-index/status` | `getFileIndexStatus` | own archive |
| `GET` | `/api/v1/file-index/rebuild/estimate` | `estimateFileIndexRebuild` | own archive |
| `POST` | `/api/v1/file-index/rebuild` | `startFileIndexRebuild` | own archive |
| `POST` | `/api/v1/file-index/rebuild/{id}/cancel` | `cancelFileIndexRebuild` | own archive |
| `POST` | `/api/v1/file-index/rebuild/{id}/resume` | `resumeFileIndexRebuild` | own archive |

The row holds `file_search_top_k`, `memory_search_top_k`, and
`summary_search_top_k` (1 up to the candidate pool, default 16 each, each
optional in `PUT` requests); reset restores 16. A change applies to every
conversation immediately and never needs a rebuild. A memory result is one
window of a memory.

Each file records the shape its chunks were cut with; a file cut before the
windows is "out of date". The worker re-cuts such files on its own, as
`system` rebuild jobs that carry the old contextual-retrieval notes and make no
model calls, and it re-cuts older memories the same way. An owner can also start
a rebuild: a durable, per-account job run by the worker that rebuilds each
file's text from its stored chunks (no re-extraction or vision calls), cuts it
into windows, writes contextual-retrieval notes with the account's auxiliary
model, embeds the new passages, and swaps them in one file at a time, so search
keeps working throughout. A spent chat or embedding allowance pauses the job;
the owner can resume or cancel it. Root can queue a rebuild for every account;
each job still runs in that account and uses that account's allowance, and root
sees counts only.

All three numbers are
upper bounds on a top-N cut: retrieval has no similarity or score threshold, each
kind is its own pool of `APSOR_SEARCH_CANDIDATE_LIMIT` (256 by default) candidates (a kind returns fewer than N only
when it has fewer chunks), and a search returns up to N results even when nothing is truly
relevant. An explicit `result_number` from the agent applies to every kind. The pool size is the upper bound of all of them: the settings API reports it as `limits.top_k_max`, and saving a larger value returns `400 invalid_request`. If the pool is made smaller, every bound shrinks with it, and a stored count above the pool simply returns at most the pool.

#### Vector search (exact or HNSW)

Root chooses how the vector lane finds candidates, under **Settings → Search
index → Vector search**. The settings are one global row in
`vector_search_config` (every account reads it; only root writes it):

| Method | Path | Operation | Who |
|---|---|---|---|
| `GET` | `/api/v1/settings/vector-search` | `getVectorSearchSettings` | root |
| `PUT` | `/api/v1/settings/vector-search` | `updateVectorSearchSettings` | root |
| `POST` | `/api/v1/settings/vector-search/reset` | `resetVectorSearchSettings` | root |

| Setting | Default | Range | Effect |
|---|---|---|---|
| `mode` | `exact` | `exact`, `hnsw` | `exact` compares the query with every stored vector of the account; `hnsw` uses pgvector's HNSW index |
| `m` | 16 | 2–100 | links per graph node; changing it rebuilds the index |
| `ef_construction` | 64 | 4–1000, at least 2 × `m` | candidate list while building; changing it rebuilds the index |
| `ef_search` | 40 | 1–1000 | `hnsw.ef_search`, candidates kept per search |
| `iterative_scan` | `relaxed_order` | `off`, `relaxed_order`, `strict_order` | `hnsw.iterative_scan`; keeps scanning until the per-account filter yields the full top-N |
| `max_scan_tuples` | 20000 | 1–2147483647 | `hnsw.max_scan_tuples`, how far an iterative scan may go |
| `scan_mem_multiplier` | 1 | 1–1000 | `hnsw.scan_mem_multiplier`, memory for an iterative scan as a multiple of `work_mem` |

The HNSW parameters default to pgvector 0.8's own values, except
`iterative_scan`, which pgvector leaves `off`. The mode defaults to `exact`.
The measurement in
[Chunks and retrieval](chunks-and-retrieval.md#hnsw-accuracy-measured-on-a-real-archive)
explains both choices: at personal scale HNSW was no faster than the exact
scan, and without iterative scans a filtered HNSW search came back short for
half of the searches. Switch to `hnsw` when one account holds far more
passages. Query settings apply to the next search; `m` and
`ef_construction` take effect when the worker has rebuilt the index. Whatever
the settings, an HNSW search that returns fewer candidates than asked for is
repeated exactly, there is no score threshold, and search uses the exact scan
until the index is built and valid. A bad value, `ef_construction` below
2 × `m`, or, in `hnsw` mode with `iterative_scan = off`, an `ef_search` below
the candidate pool (`APSOR_SEARCH_CANDIDATE_LIMIT`, 256 by default) returns
`400 invalid_request`: without iterative scans pgvector returns at most
`ef_search` rows, so every large pool would come back short and run twice.

The response also carries the worker's status: the active model and
dimension, how many chunks (and in how many accounts) still hold another
model's or another dimension's vectors, the managed indexes with their size and validity, and the
worker state (`idle`, `reembedding`, `building`, `paused`, `disabled`).
Counts only: no file names or text.

#### Vision prompts

The two vision system prompts are stored separately from the runtime snapshot,
so `PUT /settings/ingest` and the runtime reset never overwrite them. `NULL`
means the built-in default. Root can read and replace both templates in one
save; the body is the full prompt text, including any `{language}` placeholder.

| Method | Path | Operation |
|---|---|---|
| `GET` | `/api/v1/settings/ingest/vision-prompts` | `getIngestVisionPrompts` |
| `PUT` | `/api/v1/settings/ingest/vision-prompts` | `updateIngestVisionPrompts` |

The read body returns the current `config`, built-in `defaults`, `source`,
`updated_at`, `max_chars`, the nine required keys, template SHA-256 values, and
non-blocking `warnings`. Saving rejects an empty or over-32K prompt, control
characters, or a prompt missing any required output key (`422
invalid_vision_prompt`). The response also returns warnings when the prompt
omits `verbatim`, `do not translate`, or GitHub-Flavored Markdown wording.

`POST /api/v1/files/{file_id}/reingest` accepts `{expected_version}` and queues
a forced vision pass for a current image, PDF, DOCX, or PPTX with a stored
original.
The job creates a new file version only after extraction and indexing succeed;
the previous version remains current and readable until then. The original
bytes are shared, never copied or deleted by the job. If the path changes or a
newer upload becomes current first, the job fails with `409
ingest_source_stale` and the newer file stays current.

#### URL downloads

The agent's `download_url` tool queues a download; the dedicated worker fetches
it, streams it into storage, and hands it to an ordinary upload ingest job
([agent tools](./agent-tools.md#download_url)). Only public internet addresses
are reachable: there is no home-network allowlist for downloads, and proxy
environment variables are ignored.

| Variable | Default | Meaning |
|---|---|---|
| `APSOR_URL_DOWNLOAD_MAX_BYTES` | `1073741824` (1 GiB) | Largest download. The effective limit is never above the upload limit (`ingest_config.max_upload_bytes`, read when each attempt starts), because the ingest job refuses larger files. |
| `APSOR_URL_DOWNLOAD_CONNECT_TIMEOUT_SECONDS` | `15` | Connecting to the server (each redirect hop). |
| `APSOR_URL_DOWNLOAD_READ_TIMEOUT_SECONDS` | `60` | The longest silence between two received chunks. |
| `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` | `3600` | The whole download, redirects and body included. |
| `APSOR_URL_DOWNLOAD_MAX_ATTEMPTS` | `3` | Claims of one download before a lost worker fails it. |
| `APSOR_URL_DOWNLOAD_POLL_SECONDS` | `1` | How often the worker looks for queued downloads. |
| `APSOR_URL_DOWNLOAD_CONCURRENCY` | `2` | Downloads one worker runs at once. |

#### Agent wake-ups

When background work the agent started (a `download_url` download) finishes, the worker can wake the agent in a headless run so it continues on its own ([the agent](./agent.md#wake-ups-and-headless-runs)). Timing is per deployment. There is no cap on consecutive wake-ups; the limits are the account's chat quota, the Stop button on a background run, and the download size and timeout limits.

| Variable | Default | Meaning |
|---|---|---|
| `APSOR_AGENT_WAKEUP_ENABLED` | `true` | Turns wake-ups on. Off: `download_url` records no wake-up interest, no wake-up rows are written and no dispatcher runs. |
| `APSOR_AGENT_WAKEUP_BARRIER_MARGIN_SECONDS` | `900` | Added to `APSOR_URL_DOWNLOAD_TOTAL_TIMEOUT_SECONDS` to get the longest wait for the other downloads of one run; then what finished is delivered and the rest is marked timed out (0 to 86,400). |
| `APSOR_AGENT_WAKEUP_POLL_SECONDS` | `2` | How often the dispatcher looks for due wake-ups. |
| `APSOR_AGENT_WAKEUP_RETRY_SECONDS` | `5` | How long a wake-up waits before looking again while the conversation has an active run. |
| `APSOR_AGENT_HEADLESS_LEASE_SECONDS` | `60` | Lease of a headless run in the worker, renewed about every second; a run whose lease runs out fails as `interrupted` (5 to 3,600). |
| `APSOR_AGENT_HEADLESS_CONCURRENCY` | `4` | Headless runs one worker executes at once (1 to 32). |

#### Agent schedules

Each account can keep up to 50 schedules that the worker fires at set times as headless runs ([the agent](./agent.md#daily-schedules)). The recurrence, time zone, and per-action Google opt-ins are per schedule, set on the Schedules page (or through the agent's `manage_schedule`, which can only ask for the opt-ins); timing of the loop is per deployment. The longest instruction is root's `schedule_instruction_max_chars` in the agent settings above (default 10,000, at most 100,000), read by every account through `GET /api/v1/agent/schedules/limits` (`getAgentScheduleLimits`). It is checked when a schedule is created or its instruction changes, on the page and through `manage_schedule` alike; lowering it never changes or stops an existing longer schedule, which keeps firing whole and whose other fields stay editable.

| Variable | Default | Meaning |
|---|---|---|
| `APSOR_AGENT_SCHEDULE_ENABLED` | `true` | Turns the schedule dispatcher on. Off: no schedule fires (schedules are kept, and the API still edits them). |
| `APSOR_AGENT_SCHEDULE_POLL_SECONDS` | `2` | How often the dispatcher looks for due schedules and Run now requests (above 0, at most 60). |
| `APSOR_AGENT_SCHEDULE_RETRY_SECONDS` | `15` | How long a due firing waits before looking again while its conversation still has a running run (above 0, at most 3,600). |
