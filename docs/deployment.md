# Deployment

**English** · [繁體中文](zh-TW/deployment.md) · [简体中文](zh-CN/deployment.md)

## Quick start

Apsor Archive runs on one machine with Docker Compose. You need
[Docker](https://docs.docker.com/get-docker/) (with the `docker compose`
command) and about 4 GB of free memory. You can reach it in one of two ways:

- **At home only**: open it from the computers and phones on your home
  network. You need no domain name and no outside account. See
  [Home network](#home-network-no-tunnel).
- **From anywhere**: put it on the internet through a Cloudflare Tunnel. Your
  router stays closed and needs no port forwarding. See
  [Cloudflare Tunnel](#cloudflare-tunnel).

Both start the same way:

1. Download the code and run the setup wizard. It asks a few questions and
   writes the settings and secret files for you.

   ```bash
   git clone https://github.com/AlexTrinityBlock/apsor-archive.git
   cd apsor-archive
   ./start.sh setup        # or: make setup
   ```

2. Create the data folder and hand it to the container user:

   ```bash
   mkdir -p data && sudo chown -R 10001:10001 data
   ```

3. Start it. At home:

   ```bash
   docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
   ```

   With a Cloudflare Tunnel:

   ```bash
   docker compose up -d --build
   ```

4. Print the first root password, open the address in your browser, and sign
   in as `root`. You choose a new password right away. Root then adds everyone
   else from **Accounts** and an AI provider from **Settings**.

   ```bash
   docker compose exec api apsor-archive show-initial-root-password
   ```

   See [Root account](#root-account) for the details and for resetting a lost
   root password.

### What the setup wizard does

The stack is **Caddy → API + ingestion worker**, with PostgreSQL, Valkey,
RabbitMQ, and (by default) a bundled RustFS object store on the private Compose
network. With a tunnel, `cloudflared` sits in front of Caddy and no host port is
published; the home-network override publishes only Caddy's port 8080.

The wizard asks for the public hostname, the storage backend (bundled
**RustFS** by default, or Cloudflare R2, or any S3-compatible endpoint, or local
disk), the session lifetime, an optional DeepSeek key, and the Cloudflare
Tunnel token. It writes the non-secret `.env`, generates the RustFS and
RabbitMQ credentials, stores pasted keys in `.secrets/*.env` and `secrets/*.txt`
without echoing them, keeps any existing file unless you confirm an overwrite,
and prints the `sudo chgrp` commands the containers need to read the secret
files. `./setup.sh --defaults` runs the same flow non-interactively (production
with RustFS); add `--dev` for a development `.env`.

With a tunnel, point its public hostname at **HTTP `caddy:80`**, then open
`https://$APSOR_PUBLIC_HOST`. Put `APSOR_PUBLIC_HOST` in `.env` so restarts keep
the host matcher. The first start creates the `root` account with a random
password (see [Root account](#root-account)). The root
can then create normal accounts from **Accounts**; each new account receives a
one-time temporary password and must change it at first sign-in. A new account
also inherits the deployment's primary chat endpoint and model, so chat and
background AI work immediately; if the deployment has no active chat endpoint,
the account stays unassigned until root assigns one. PostgreSQL
uses a named volume; local original bytes and the generated secret key live
under the host's `./data` directory. Original file bytes go to the backend the
wizard selected; see [Object storage](#object-storage-rustfs-r2-s3-or-local).

> Note: `./data` is bind-mounted into the container and the container process
> runs as uid `10001`. Create the directory and fix its owner before the first
> boot, otherwise uploads and original-byte writes fail. If the host user is
> already uid `10001`, the `sudo chown` can be skipped.

The `postgres-data` volume is pinned to an explicit physical name:
`apsor-archive_postgres-data` for `docker-compose.yml` and
`apsor-archive-dev_postgres-data` for `docker-compose.dev.yml`, so a Compose
project rename cannot orphan the database. A stack created before this rename
used a different physical volume name, so copy that volume's contents into the
new one (or keep the old name in the local Compose file) before starting.
Otherwise PostgreSQL initialises an empty database.

The `db` service is built from `docker/postgres/Dockerfile`: the same
`postgres:17-alpine` base with the pgvector extension (a pinned release,
checksum-verified) compiled in. Embeddings are stored as pgvector `vector`, and
the first migration that needs it runs `CREATE EXTENSION vector` as the
`apsor` superuser. Because the base image and major version are unchanged, an
existing `postgres-data` volume starts as before. To move an existing install
onto the image, back up first, then rebuild and recreate only the database
container before the application starts its migrations:

```bash
docker compose exec db pg_dump -U apsor -Fc apsor_archive > apsor-archive.dump
docker compose build db
docker compose up -d --no-deps db
docker compose up -d --build
```

The API converts the stored embeddings in one migration at startup and serves
requests once it finishes: about 2.3 ms per chunk, so roughly 90 seconds for
40,000 chunks.

The Docker build compiles the frontend from `frontend/` in a Bun stage, so
`docker compose up --build` picks up a frontend change without a manual build.
Run `cd frontend && bun run build` only when you want a local preview.

To enable AI answers and AI summaries:

```bash
mkdir -p .secrets
printf 'APSOR_DEEPSEEK_API_KEY=sk-your-key\n' > .secrets/deepseek.env
chmod 755 .secrets
sudo chgrp 10001 .secrets/deepseek.env
chmod 640 .secrets/deepseek.env
docker compose up -d --build
```

The Compose file mounts `.secrets/` read-only. The app reads the env file itself,
so the key never becomes a container environment variable and never appears in
`docker compose config`. The API container runs as uid `10001`, so the file must
be readable by that uid: group `10001` with mode `640`, or `644` on a
single-user host. The key is gitignored and is never returned by the API.
Without it, summaries fall back to a deterministic extractive form, image
uploads use the filename caption, and agent messages return
`503 agent_not_configured`.

### Object storage (RustFS, R2, S3, or local)

`APSOR_STORAGE_BACKEND` chooses the default for new original bytes. The setup
wizard sets it; every option uses the same S3-compatible adapter except `local`.

| Value | Where bytes go | Credentials |
|---|---|---|
| `rustfs` | The bundled RustFS service (`COMPOSE_PROFILES=rustfs` starts it). Default for new installs. | Generated by the wizard into `.secrets/s3.env` and `secrets/rustfs_*_key.txt` |
| `r2` | A private Cloudflare R2 bucket | `.secrets/r2.env` |
| `s3` | Any S3-compatible endpoint (AWS S3, MinIO, another RustFS) | `.secrets/s3.env` |
| `local` | `APSOR_DATA_DIR`; the default for development and tests | none |
| `auto` | R2 when `.secrets/r2.env` is complete, else S3, else local | — |

`rustfs` is an alias of `s3`. When `APSOR_STORAGE_BACKEND` is unset, the
production Compose file uses `auto`, so an existing R2 deployment keeps writing
to R2 without an `.env` change. Each row records the backend that holds its
bytes (`local`, `r2`, or `s3`), and every backend whose settings are complete
stays readable, so a staged migration can serve a mixed archive.

Non-secret settings live in `.env`:

- R2: `APSOR_R2_ENDPOINT_URL` (`https://<account-id>.r2.cloudflarestorage.com`,
  no default), `APSOR_R2_BUCKET` (`apsor-archive`), `APSOR_R2_REGION` (`auto`),
  `APSOR_R2_PREFIX`.
- S3 / RustFS: `APSOR_S3_ENDPOINT_URL` (Compose default `http://rustfs:9000`),
  `APSOR_S3_BUCKET` (`apsor-archive`), `APSOR_S3_REGION` (`us-east-1`),
  `APSOR_S3_PREFIX`, `APSOR_S3_ADDRESSING_STYLE` (`path` or `virtual`), and
  `APSOR_S3_CREATE_BUCKET` (create a missing bucket on the first write; the
  bundled RustFS needs it).

Access keys never go in `.env` or container environment variables. Compose
mounts `.secrets/` read-only and the app reads `r2.env` / `s3.env` itself; the
RustFS container reads its pair as Docker secrets. All of them run as uid
`10001`, so the files need group `10001` with mode `640` (the wizard prints the
`sudo chgrp` command). Buckets stay private: no presigned URLs, no public
access, and no lifecycle expiry on `files/`. `data/.secret_key` is the Fernet
master key and remains local; back it up separately from PostgreSQL. With a
passphrase in `APSOR_SECRET_KEY`, back up the passphrase and the salt file,
`data/.secret_key_salt`. Back up
the `apsor-archive_rustfs-data` volume (or the external bucket) with the
database as one backup set.

To move an existing archive from local disk to R2, stop the API and worker and
run the storage CLI from `backend/`:

```bash
uv run python -m script.migrate_storage_to_r2 --dry-run
uv run python -m script.migrate_storage_to_r2 --copy
uv run python -m script.migrate_storage_to_r2 --verify
# only after a verified backup and rollback window
uv run python -m script.migrate_storage_to_r2 --delete-local
```

`--copy` uploads and verifies size and SHA-256, then marks the matching `file`
and retryable `file_ingest_job` rows as `storage_backend='r2'`. Keep the
PostgreSQL dump, the data-directory backup, and the R2 bucket contents together
as one backup set. Back up the bucket with versioning or an object-sync job;
files in the paper basket keep their objects until they are deleted forever.

### Cloudflare Tunnel

The production Compose stack already contains `cloudflared`, Caddy, and the
API. In the Cloudflare dashboard, add one public hostname:

- **Service type**: `HTTP`
- **URL**: `caddy:80`

`cloudflared` makes outbound connections, so no router port forwarding is
needed. Caddy serves only the host named by `APSOR_PUBLIC_HOST` and answers
`404` for every other host; do not add a second public hostname to the tunnel
ingress. See `secrets/README.md` for token permissions and
[`docs/cloudflare-tunnel.md`](../docs/cloudflare-tunnel.md) for the complete
deployment, backup, security, and troubleshooting guide.

### Home network (no tunnel)

To try Apsor Archive on your own computer or home network, skip the tunnel and
let Caddy publish port 8080:

```bash
./start.sh setup                     # choose "production"; leave the tunnel token empty
# in .env, set APSOR_PUBLIC_HOST to the name you will type in the browser,
# for example: APSOR_PUBLIC_HOST=localhost
docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

Open `http://localhost:8080` (or `http://<that name>:8080`). The override
(`docker-compose.local.yml`) switches the tunnel connector off and lets the
session cookie work over plain HTTP. Set `APSOR_LOCAL_PORT` in `.env` to use a
different port. It also tells Caddy to trust no forwarding headers, so the
sign-in throttle sees each browser's own address and nobody on the network can
claim another one. Use the Cloudflare Tunnel for anything reachable from the
internet.

### Root account

On the first start, when no root account exists, the API creates one named
`root` with a random password and writes that password to
`./data/initial-root-password` (`/data/initial-root-password` inside the
container, mode `0600`). The log names only the file, never the password. Print
it with:

```bash
docker compose exec api apsor-archive show-initial-root-password
# or on the host: sudo cat data/initial-root-password
```

Sign in as `root` with that password. The archive asks for a new password
before anything else opens, and the file is deleted as soon as root changes
it. `APSOR_ROOT_USERNAME` picks another name for the first root, and
`APSOR_ROOT_AUTO_INIT=false` turns the automatic creation off so the browser
setup form asks for the root account instead. `docker compose exec api
apsor-archive init-root` does the same initialization by hand and prints the
password once; it refuses when root already exists.

If the root password is lost, reset it from the host:

```bash
docker compose exec api apsor-archive reset-root-password
```

The command prints a new random password once on standard output (status
messages go to standard error, and nothing reaches a log), forces a change at
the next sign-in, signs root out of every browser, ends every impersonation
session root started, and re-enables root if it was disabled. Add
`--username <name>` to rename root at the same time. To choose the password
yourself, use `--password-stdin` (it prompts twice on a terminal or reads one
line from a pipe); a chosen password must have at least 10 characters and is
not forced to change. Run `apsor-archive reset-root-password --help` for the
full list. Failed sign-in attempts are throttled per browser address and
username in Valkey (see [Security](security.md)); a lock clears after the
five-minute login window. Because the window is per address, a stranger's
failures from another address never lock you out.

To lift a sign-in lock before the window ends, delete the throttle keys from
Valkey (this removes every throttle window and nothing else). The delete runs
inside Valkey, so a hostile username in a key name cannot break it:

```bash
docker compose exec cache valkey-cli EVAL "for _,k in ipairs(redis.call('KEYS',ARGV[1])) do redis.call('DEL',k) end return 1" 0 'apsor:login-throttle*'
```

If Valkey was down when the attempts were made, the windows live in the API
process instead; `docker compose restart api` clears those.

### Memory limits

`docker-compose.yml` caps the ingestion `worker` at 2 GB (`mem_limit: 2g`),
so one hostile or huge upload cannot use the whole machine's memory; RabbitMQ
and RustFS have their own smaller caps. If the worker restarts while it reads
very large documents, raise the value in `docker-compose.yml` and run the start
command again.

The Valkey `cache` uses at most 256 MB (`--maxmemory 256mb`) and evicts the
least recently used keys when it is full (`allkeys-lru`). Besides search
results it keeps the drawings the librarian renders when it looks at an SVG
file (one hour each, nothing over 1.5 MB), so an evicted entry only costs a
new render. Lower the value on a very small machine; the archive keeps working
with an empty cache.

### Connection pooling (PgBouncer, optional)

Without it, the API and the worker each keep their own small pool of
PostgreSQL connections, which fits easily under the database's limit of 50. If
you run more processes or reach that limit, turn on PgBouncer in transaction
mode: it shares a few server connections between every client, holding one
only for the length of a transaction.

1. Write PgBouncer's user list from the password secret the database already
   stores. The file holds no plaintext password and stays out of git:

   ```bash
   docker compose exec -T db psql -U apsor -d apsor_archive -Atc \
     "SELECT format('\"%s\" \"%s\"', rolname, rolpassword) FROM pg_authid WHERE rolname = 'apsor'" \
     > secrets/pgbouncer_userlist.txt
   chmod 644 secrets/pgbouncer_userlist.txt
   ```

   Run it again after you change the database password.
2. Add the override to `COMPOSE_FILE` in `.env`, after any embedding override
   you already use:

   ```bash
   COMPOSE_FILE=docker-compose.yml:docker-compose.pgbouncer.yml
   ```

3. Run `docker compose up -d`. The `pgbouncer` service starts, and the API and
   the worker restart with two database addresses:
   - `APSOR_DATABASE_URL` points at `pgbouncer:6432`, for all ordinary work.
   - `APSOR_DATABASE_DIRECT_URL` points at `db:5432`. Startup migrations and
     the HNSW search-index maintenance use it, because they hold a lock for
     the life of one connection, which PgBouncer cannot keep in transaction
     mode. Operator scripts and `alembic` use it as well. When it is empty
     (the default), the direct address is `APSOR_DATABASE_URL`, so nothing
     changes without PgBouncer.

The settings live in `docker/pgbouncer/pgbouncer.ini`: `pool_mode =
transaction`, at most 100 clients, and up to 30 server connections
(`default_pool_size`, capped by `max_db_connections`), which leaves room under
the limit of 50 for the direct connections and your own `psql`. The pool must
cover every connection the API and the worker can hold at once (15 each:
`APSOR_DATABASE_POOL_SIZE` plus `APSOR_DATABASE_MAX_OVERFLOW`, see
[Concurrency on one host](#concurrency-on-one-host)):
a search keeps its request transaction open while it opens four more
sessions, so a smaller pool can leave every server connection waiting for
another one until PgBouncer gives up after two minutes. Add 15 to both values,
and to PostgreSQL's `max_connections`, for each extra API or worker process. When the API and the worker connect through PgBouncer they turn off
psycopg's automatic prepared statements, since the next statement may run on
another server connection. To turn PgBouncer off, remove the override from
`COMPOSE_FILE` and run `docker compose up -d --remove-orphans`.

Rules for code that runs behind PgBouncer (see `backend/AGENTS.md`): every
piece of database state is transaction-local. Use `SET LOCAL` and
`set_config(..., true)`, never a plain `SET` or `set_config(..., false)`;
use `pg_advisory_xact_lock`, never `pg_advisory_lock`; no `LISTEN`, temporary
tables, or `WITH HOLD` cursors. PgBouncer hands a server connection to the next
client as it is, so any session-level setting, the RLS role above all, would
leak into another account's transaction. Work that truly needs one session
uses the direct engine (`Database.direct_engine`).

### Concurrency on one host

One host runs one API process and one worker. How many people can use it at
the same time is set by three things, usually in this order:

1. **The model provider.** A chat turn spends most of its time waiting for the
   model, and your provider's rate limits and speed usually cap simultaneous
   chats long before the host does.
2. **CPU.** The API is one process with one event loop: building each turn's
   context, streaming the reply, and searching all share it.
3. **Database connections.** Each process keeps its own pool: 5 connections
   open and up to 10 more under load (`APSOR_DATABASE_POOL_SIZE`,
   `APSOR_DATABASE_MAX_OVERFLOW`). A request takes one connection at a time
   for one short transaction, and a chat stream holds none while it waits for
   the model. When every connection is busy, a request waits up to
   `APSOR_DATABASE_POOL_TIMEOUT_SECONDS` (30) and then fails, and the log
   shows `QueuePool limit ... reached`.

Measured on one host with the API limited to 2 CPU cores, the default pool,
and a local stand-in model that streams 30 tokens over 1.5 seconds without
tool calls:

| Load | Result (median) |
|---|---|
| 16 people listing conversations without pause | no failures; 0.47 s each (p95 0.95 s) |
| 64 people listing conversations without pause | no failures; 1.7 s each (p95 3.2 s) |
| 10 chats sent in the same second | all complete; first words after 2.7 s, done after 4.3 s |
| 30 chats sent in the same second | all complete; first words after 4.9 s, done after 6.3 s |
| 60 chats sent in the same second | all complete; first words after 10.7 s, done after 14.2 s |

These bursts are far above a family's use: people rarely press send in the
same second. Past about 30 simultaneous chats the CPU sets the pace, not the
pool; a doubled pool (10 and 20) gave the same chat times. A real turn also
calls tools, and each tool call holds one connection for its own short work (a
search opens a few more while it runs), so keep the defaults unless the log
shows pool timeouts.

**Sizing the pool.** Every connection the API and the worker can hold at once
must fit under the database's limit:

- Without PgBouncer: (pool size + overflow) × 2 processes = 30, under
  PostgreSQL's `max_connections` of 50, which leaves room for migrations and
  your own `psql`.
- With PgBouncer: its 30 server connections must cover both processes' pools
  (see above). If you raise the pool settings, raise `default_pool_size` and
  `max_db_connections` in `docker/pgbouncer/pgbouncer.ini`, and PostgreSQL's
  `max_connections` in `docker-compose.yml`, by the same amount.
- A shorter `APSOR_DATABASE_POOL_TIMEOUT_SECONDS` makes an overloaded request
  fail sooner instead of waiting.

### Updating

Make a backup first (see [Backups](cloudflare-tunnel.md#7-backups)). Then pull
the new code and run the same start command you used to install. Compose
rebuilds the images, and the API applies any database changes when it starts:

```bash
git pull
docker compose up -d --build
# at home: docker compose -f docker-compose.yml -f docker-compose.local.yml up -d --build
```

To stop everything and keep your data, run `docker compose down` (at home, add
the same two `-f` options). Never add `-v`: it deletes the database volume.
