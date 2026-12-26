# Local secrets

The setup wizard creates every file below for you: run `./start.sh setup` (or
`make setup`). It generates random credentials where it can, reads pasted keys
without echoing them, never prints a secret, keeps existing files unless you
confirm an overwrite, and prints the `sudo chgrp` commands the containers need.
The manual steps that follow are for hosts where you prefer to do it by hand.

There are two secret locations:

- `secrets/` holds the files `docker-compose.yml` mounts as Docker secrets: the
  Cloudflare Tunnel token and, with the bundled RustFS store, the RustFS access
  key pair.
- `.secrets/` holds application env files that the API and worker read
  themselves: `deepseek.env`, `anthropic.env`, `openai.env`, `gemini.env`, `mistral.env`, `zai.env`, `r2.env`,
  `s3.env`, and the optional `exa.env`. `openai.env` can also carry the key of an external embedding
  API (`APSOR_EMBEDDING_API_KEY`) that a Settings embedding row (which holds the
  endpoint, model, and dimension) uses when it stores no key of its own, as with
  `docker-compose.embedding-external.yml`. Compose mounts `.secrets/` read-only, so these
  values never become container environment variables.

The contents of both directories are gitignored (this README is the tracked
exception). Never put a secret in `environment:`, a committed `.env` file, a
URL, or a log.

## Cloudflare tunnel token

Create `secrets/cf_token.txt` with the tunnel token from the Cloudflare dashboard
(or `cloudflared tunnel token <tunnel-id>`).

The file must be readable by the `cloudflared` container, which runs as uid
65532 (the image's default user; the Compose file does not override it). On
Linux:

```bash
chmod 755 secrets
sudo chown 65532 secrets/cf_token.txt && chmod 640 secrets/cf_token.txt
```

If the host cannot chown the file to uid `65532` (for example, a filesystem
that does not support it), fall back to `chmod 644 secrets/cf_token.txt`. That
makes the token world-readable, so prefer a host where the chown works.

## R2 credentials

Create `.secrets/r2.env` with the S3-compatible access key pair for the private
bucket:

```text
APSOR_R2_ACCESS_KEY_ID=...
APSOR_R2_SECRET_ACCESS_KEY=...
```

The endpoint, bucket, region, and prefix are non-secret deployment values.
`APSOR_R2_BUCKET` (`apsor-archive`), `APSOR_R2_REGION` (`auto`), and an empty
`APSOR_R2_PREFIX` have production defaults; `APSOR_R2_ENDPOINT_URL` has none and
must be set to `https://<account-id>.r2.cloudflarestorage.com` in `.env` or in
this file. The app also accepts the legacy unprefixed `R2_ACCESS_KEY_ID`,
`R2_SECRET_ACCESS_KEY`, `R2_ACCOUNT_ENDPOINT`, and `R2_BUCKET` names used by
local migration shells.

The API and worker run as uid `10001` and must be able to read the file:

```bash
chmod 755 .secrets
# Container uid 10001 needs read access; unrelated host users do not.
sudo chgrp 10001 .secrets/r2.env .secrets/deepseek.env .secrets/anthropic.env .secrets/openai.env .secrets/gemini.env
chmod 640 .secrets/r2.env .secrets/deepseek.env .secrets/anthropic.env .secrets/openai.env .secrets/gemini.env
```

On a single-user host, `644` also works, but `640` with group `10001` is the
safer default. Never make `.secrets` world-writable.

The bucket stays private; do not enable public access or presigned URLs, and do
not add a lifecycle expiry rule for `files/`. Back up `.secrets/r2.env`
separately from the bucket: it is required for restores and for the storage
migration CLI. `data/.secret_key` remains the Fernet master key for provider
credentials and is not an R2 secret. With a passphrase in `APSOR_SECRET_KEY`,
`data/.secret_key_salt` holds the Argon2id salt; back up the passphrase and
the salt file.

## RustFS and other S3-compatible stores

Create `.secrets/s3.env` with the access key pair:

```text
APSOR_S3_ACCESS_KEY_ID=...
APSOR_S3_SECRET_ACCESS_KEY=...
```

With the bundled RustFS service, the same pair must also exist as two
single-line files (no trailing newline is needed) that RustFS reads as Docker
secrets:

```text
secrets/rustfs_access_key.txt
secrets/rustfs_secret_key.txt
```

The wizard writes all three from one generated pair. RustFS, the API, and the
worker all run as uid `10001`:

```bash
sudo chgrp 10001 .secrets/s3.env secrets/rustfs_access_key.txt secrets/rustfs_secret_key.txt
chmod 640 .secrets/s3.env secrets/rustfs_access_key.txt secrets/rustfs_secret_key.txt
```

To rotate the pair, change all three files together and restart `rustfs`,
`api`, and `worker`. The
endpoint, bucket, region, prefix, and addressing style are non-secret and live
in `.env` (`APSOR_S3_*`). Back up the RustFS volume alongside PostgreSQL.

## Anthropic Claude (optional)

Create `.secrets/anthropic.env` with the key from the Anthropic console:

```text
ANTHROPIC_API_KEY=...
```

The app also accepts the prefixed `APSOR_ANTHROPIC_API_KEY` name. The key is
the environment fallback for `anthropic` chat provider rows only: an Anthropic
row never receives the DeepSeek key, and a database key on the row wins. The
Settings UI can store an encrypted key in the database instead. Keep the same
read permissions as the other application secret files:

```bash
sudo chgrp 10001 .secrets/anthropic.env
chmod 640 .secrets/anthropic.env
```

`APSOR_ANTHROPIC_BASE_URL`,
`APSOR_ANTHROPIC_TIMEOUT_SECONDS`, `APSOR_ANTHROPIC_MAX_TOKENS`, and
`APSOR_ANTHROPIC_VERSION` are non-secret deployment defaults; set them in the
untracked `.env` if needed. `.env.example` documents the names with placeholders
only. Model names are never environment settings: they live on the provider
rows in Settings. A DeepSeek Anthropic-compatible origin can be set as a row's `base_url`;
it is not a provider default. Do not put the key in `.env`, a URL, or a log line.

## OpenAI GPT chat (optional)

An `openai` chat endpoint (OpenAI's own API) falls back to `OPENAI_API_KEY` (or
`APSOR_OPENAI_API_KEY`) in `.secrets/openai.env`, the same file the external
embedding override reads:

```text
OPENAI_API_KEY=...
```

An `openai` row never receives the DeepSeek or Anthropic key, and a database key
on the row wins. `APSOR_OPENAI_BASE_URL`,
`APSOR_OPENAI_TIMEOUT_SECONDS`, and `APSOR_OPENAI_MAX_TOKENS` are non-secret
defaults for the untracked `.env`.

## Google Gemini chat (optional)

Create `.secrets/gemini.env` with a key from Google AI Studio:

```text
GEMINI_API_KEY=...
```

The app also accepts the prefixed `APSOR_GEMINI_API_KEY` name. The key is the
environment fallback for `gemini` chat provider rows only, and a database key
on the row wins. Keep the same read permissions as the other application
secret files:

```bash
sudo chgrp 10001 .secrets/gemini.env
chmod 640 .secrets/gemini.env
```

`APSOR_GEMINI_BASE_URL`, `APSOR_GEMINI_TIMEOUT_SECONDS`,
and `APSOR_GEMINI_MAX_TOKENS` are non-secret deployment defaults for the
untracked `.env`. The key and base URL are always passed to the SDK
explicitly, and the SDK's own `GOOGLE_GENAI_*` and `GOOGLE_GEMINI_BASE_URL`
variables are removed at startup, so they cannot redirect a call.

## Mistral and Z.ai GLM chat (optional)

Create `.secrets/mistral.env` with a key from the Mistral console
(`https://console.mistral.ai/api-keys`), or `.secrets/zai.env` with a key from
Z.ai (`https://z.ai/manage-apikey/apikey-list`):

```text
MISTRAL_API_KEY=...
ZAI_API_KEY=...
```

The app also accepts `APSOR_MISTRAL_API_KEY` and `APSOR_ZAI_API_KEY`. Each key
is the environment fallback for its own kind's chat rows only (`mistral` or
`zai`), and a database key on the row wins. Keep the same read permissions:

```bash
sudo chgrp 10001 .secrets/mistral.env .secrets/zai.env
chmod 640 .secrets/mistral.env .secrets/zai.env
```

`APSOR_MISTRAL_BASE_URL` / `APSOR_ZAI_BASE_URL`, `*_TIMEOUT_SECONDS`, and
`*_MAX_TOKENS` are non-secret defaults for the untracked `.env`. The Mistral
SDK's own `MISTRAL_*` telemetry and debug variables are removed at startup.

## Exa web search/fetch (optional)

Create `.secrets/exa.env` with the key from the Exa dashboard:

```text
EXA_API_KEY=...
```

The app reads it as the environment fallback for the `exa` provider. The
Settings UI can also store an encrypted key in the database; the database row
wins. Keep the same read permissions as the other application secret files:

```bash
sudo chgrp 10001 .secrets/exa.env
chmod 640 .secrets/exa.env
```

Exa is pay-as-you-go; the monthly free credit is applied automatically. Do not
put the key in `.env`, a URL, or a log line.
