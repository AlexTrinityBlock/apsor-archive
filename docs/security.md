# Security and privacy

**English** · [繁體中文](zh-TW/security.md) · [简体中文](zh-CN/security.md)

## Security and privacy

- By default the first start creates `root` with a random password, so the
  public setup form is closed from the beginning. The password is written only
  to the `0600` file `data/initial-root-password`, never to a log, must be
  changed at the first sign-in, and the file is deleted when it is. With
  `APSOR_ROOT_AUTO_INIT=false`, `/api/v1/auth/setup` stays public while no
  account exists; complete setup before exposing such an instance through a
  tunnel.
- Anyone who can run `docker compose exec api apsor-archive reset-root-password`
  can take over root: the command replaces root's password, signs every root
  and root-started impersonation session out, and prints the new password once.
  Host shell access to the containers is therefore root-equivalent, just as
  access to the database credentials already is.
- One root plus normal accounts protect the archive. Passwords are hashed with
  Argon2; session tokens are stored only as SHA-256 hashes in `user_session`.
  The cookie is HttpOnly, SameSite=Lax, and Secure when
  `APSOR_COOKIE_SECURE=true`. A temporary password is returned once, never
  logged or cached, and the account must change it before loading content.
- Every private row carries `user_id`; composite foreign keys keep lineage
  inside one account, and PostgreSQL forced row-level security on `apsor_app`
  denies cross-account reads and writes even if a service filter is missing.
  Root-only route guards protect accounts and global settings, but root is not a
  data superuser and cannot read another account's archive through normal API
  queries. Root password reset and explicit impersonation are deliberate
  trusted-recovery capabilities that can transfer sign-in access to the target
  account; stopping impersonation requires the root password, deletes that
  session, and issues a fresh root session. Treat root as the highest-trust
  credential and do not model RLS as protection against a malicious root.
- **Story memories are the second shared read, after file shares.** The
  librarians' central story lives in the `memory` table as global rows
  (`subject = 'story'`, `user_id IS NULL`). `memory_story_read`
  and `chunk_story_read` let every signed-in account
  SELECT exactly those ownerless rows (and their chunks);
  `*_story_root_write` lets only a root transaction insert, update, or delete
  them. No owner row (`user` or `agent` memories, their chunks) becomes visible
  to another account, and archive queries still filter their owner and kinds.
  Users and the agent cannot change a story memory (`story_memory_read_only`).
- **Life stories are the third exception: the companion admin scope,
  `subject='life_story'` only, read and update, logged.** A life story a
  librarian wrote for an account is that account's own `memory` row
  (`subject = 'life_story'`, never ownerless), cut into `life_story` windows
  like any memory; `companion_generated_story` keeps its metadata and its
  `memory_id`. Two policies, `memory_life_story_admin_read` (SELECT) and
  `memory_life_story_admin_update` (UPDATE), apply only when the transaction is
  root, carries `app.admin_scope = 'companion'`, and the row has
  `subject = 'life_story'`. They never match a `user`, `agent`, or `story`
  memory and never insert; root's delete is a soft delete that sets
  `deleted_at`. No such policy exists on `chunk` or the embeddings, so root
  reads no window. Two triggers on `memory` hold in every session:
  `memory_identity_fixed` refuses any change of a memory's `user_id` or
  `subject`, and `memory_life_story_guard` refuses every insert, update, or
  delete of a life story except by the companion pipeline's writer (the
  transaction-local `app.life_story_writer = 'worker'`, set only by
  `LifeStoryMemoryRepository` in the owner's session) and, under the
  companion admin scope, an update of `title`, `content`, `updated_at`, and
  `deleted_at` only. The owner and subject pin needs no setting and binds every
  session. The writer flag is defence-in-depth against application bugs, not a
  privilege boundary: any `apsor_app` transaction could set it, so it only
  keeps code paths other than the pipeline from writing a life story by
  mistake. Removing a soft-deleted story's memory and re-cutting its
  windows after an edit run as `sync` worker jobs in the owner's own session.
  Users and the agent cannot write a life story (`life_story_read_only`); the
  agent reads one only while the librarian who wrote it speaks, and archive
  search never sees one.
- **Companion administration is a documented exception.** Under
  `/api/v1/admin/companions`, a root request also sets the transaction-local
  `app.admin_scope = 'companion'`. Database policies then let root read and
  manage companion rows across accounts: the companion choice and policy,
  story progress (bonds), root's persona overrides,
  life-story jobs and metadata, and the **full text of life stories** (through
  the life-story policies above), which are written from an account's own
  memories. The scope never reaches the rest of the archive (`file`, `chunk`,
  embeddings, conversations, and every `memory` row but a life story), is
  refused for any role but
  root, and does not apply in an impersonated session. Every full-text read of
  a life story and every per-account companion change is appended to
  `companion_admin_access_log` (root can insert and read it; nothing can update
  or delete it), and story listings never carry the text. The account's
  Companion page states that the administrator can read these stories.
- **Storage cleanup shows root aggregates, never names.** Under
  `/api/v1/admin/storage-cleanup`, root sees per-account counts and sizes only:
  paper basket entries, files, and bytes, and old non-current versions and
  their bytes. No file name, path, or content leaves an account. No admin scope
  or archive policy is added: the counts and the deletions run in each owner's
  own RLS session, and the run ledger (`storage_cleanup_run`) is readable and
  writable only by a root transaction. A run must repeat a preview taken less
  than 24 hours earlier, requires the root password again, is refused when it
  would remove more items than the confirmed preview
  (`409 storage_cleanup_preview_changed`), and removes only the entry or file
  ids it counted when it started (ids, never names, are kept in the ledger). It
  runs as a durable worker job fenced by its attempt number, and a run whose
  worker vanished three times is failed. It is kept as an audit record (who,
  when, options, per-account counts and bytes, status). A version prune keeps every current version and
  the newest K old versions of each file, and never touches paper basket items,
  story memories, or files an ingestion job is still working on. Each affected
  account receives one owner-only `storage_cleanup_notice` per run, written in
  the same transaction as each purge batch so a crash never hides a removal,
  shown on its paper basket page ("An administrator cleared N items on
  <date>"). A pruned version leaves an owner-only `storage_cleanup_tombstone`,
  so its old links answer `file_version_cleaned_up` while anything else
  missing stays a plain `file_not_found`.
- **Read-only sharing is the one owner-granted exception.** An owner may share
  one file or one folder with another account (`file_share`). The recipient can
  list the share rows addressed to them, and, only inside the dedicated
  shared-with-me service, which sets the transaction-local
  `app.share_scope = 'recipient'` around its own reads, the SELECT-only
  `file_share_read` / `folder_share_read` policies expose the shared file (or
  the shared folder and everything below it) while it is current and not
  deleted. The service also repeats the owner and subtree boundary in SQL.
- **Shared files are searchable by their recipient (owner decision,
  2026-12-07).** One more SELECT-only policy, `chunk_share_read`, lets the
  recipient read, under the same scope, only the current, non-staged
  `source_kind = 'file'` chunks of a current, non-deleted file that an
  active share covers. Embeddings live on `chunk`, so no other table is
  opened. `file_share_read` and `chunk_share_read` use one predicate, the
  invoker function `file_share_covers(owner, file_id, path)`, so a file and
  its chunks are visible under exactly the same shares. The scope is set
  only by the shared-with-me repository, around the shared-search
  statements, which run apart from the account's own search; it is never
  active for an ordinary query, and without it the policy cannot match.
  Search results mark shared hits with the owner's display name and the
  share, and show only paths relative to the shared root; a chunk's
  contextual-retrieval context is never read for the recipient. The agent's
  `read_file` opens a shared hit through the shared-with-me service (indexed
  chunk text only). Nothing else of the owner's archive (other files,
  memories, summaries, conversation history, other chunk kinds, thumbnails,
  conversations) has a share policy, so the timeline, related memories, and
  every other read stay private. The search cache key includes the visible
  share ids and each sharing owner's index version, so revocation is
  immediate even for a cached query. The policy opens whole `chunk` rows;
  keeping a chunk's `context` and `embedding` from the recipient is an
  application-level rule, enforced in one place: the shared-with-me
  repository selects only `_SHARED_CHUNK_COLUMNS` (text and position), and
  the vector match happens inside the query without returning the vector.
  A recipient can never update, lock, move, or delete the owner's rows,
  revoking (or deleting the item, or disabling the owner) ends access on the
  next request, and recipients see paths relative to the shared folder only.
  The recipient search returns only active accounts other than the caller,
  with id, username, and display name, needs at least two characters, and
  returns at most 20 rows per page.
- **A move never widens or narrows a share silently.** A folder share covers
  whatever is inside the folder, so moving a file or folder into a shared
  folder gives that share's recipients read access, and moving it out takes
  their access away (a share of the moved item itself follows it by id). The
  librarian's `move_file_directory` always asks the person before such a move,
  whatever the Librarian access switch says; the approval card names the
  accounts that gain or lose access by display name, never by email, and the
  approved move is refused as `approval_stale` if the files or the shares
  changed before it runs. A move the person makes in the File library is
  their own choice and does not ask.
- **One address policy decides what is public.** Web research and MCP share
  `backend/app/shared/net/address_policy.py`, built on the standard library
  (`ipaddress` and `socket`). A host is first put in the ASCII form a browser
  would use: a host containing `%` is refused (a fetcher may decode
  `127%2e0%2e0%2e1`), and a non-ASCII host is mapped with IDNA 2008 / UTS #46
  via the `idna` package, the same mapping browsers use, so fullwidth or
  circled characters and `。` cannot hide an address or a reserved name
  (`１２７.０.０.１` is `127.0.0.1`, `ⓛocalhost` is `localhost`) and
  `faß.example` becomes `xn--fa-hia.example`; the HTTP client then receives
  that already-ASCII host. A host `idna` rejects, or one with an invalid
  `xn--` label, is refused. The result must be an IP literal or labels of
  letters, digits, `-`, and `_`, so a backslash (which a fetcher reads as `/`,
  as in `127.0.0.1\x.example`) or a quote is refused. Every check runs on that
  ASCII host, and it is what is sent or stored. MCP vets exactly the ASCII
  host name its HTTP client (httpx2) connects with. An address is public only
  when it is not private, loopback, link-local, multicast, unspecified, reserved, or IPv6
  site-local (`fec0::/10`), and is globally routable, which also excludes
  carrier-grade NAT (`100.64.0.0/10`), documentation, and benchmarking ranges.
  IPv4 inside IPv6 is judged too: an IPv4-mapped (`::ffff:0:0/96`) or NAT64
  (`64:ff9b::/96`, `64:ff9b:1::/48`) address is judged as the IPv4 address it
  carries, and a 6to4 (`2002::/16`) or Teredo (`2001::/32`) address is judged
  both as IPv6 and by its embedded IPv4 address, so it is never public, even
  when the IPv4 address inside it is public (MCP refuses such a 6to4 address
  unless root allowlisted it). Legacy IPv4 spellings that browsers and the C library still accept (`127.1`,
  `0x7f000001`, `2130706433`, `0177.0.0.1`) are read with `inet_aton` as the
  dotted address they denote and judged as that address; a host whose last
  label is a number but that is not a valid address (`0x.1`, `1.2.3.4.5`) is
  never treated as a name. `localhost`, `local`, `internal`, and every name
  under them are reserved. `web_fetch` checks the URL text only, because
  DeepSeek, Tavily, or Exa resolve and fetch the URL on their own side: it
  refuses reserved names and non-public literals and sends a legacy spelling
  in dotted form. That is defence in depth, not a DNS check.
- **URL downloads reach the public internet only.** The agent's
  `download_url` tool only queues a row; the dedicated worker fetches the URL
  through the same pinned design as MCP (`app/infrastructure/net/`): the URL
  may carry no credentials, reserved names and non-public literals are refused
  before any lookup, the host is resolved once and every resolved address must
  be public (there is no home-network allowlist for downloads), the connection
  is pinned to the vetted address, TLS verifies the host name, proxy variables
  are ignored, and redirects are followed by hand (at most 5, each hop vetted
  again, never from `https` to `http`). The body is capped by
  `APSOR_URL_DOWNLOAD_MAX_BYTES` and the per-file upload limit, partial objects are
  deleted when a download stops, and logs carry only the scheme and host of a
  URL, never its path or query.
- **MCP servers are a per-account private resource.** Each account's remote
  MCP servers (`mcp_server`, `mcp_server_tool`) are owner-only under RLS, and
  their header values are encrypted with the same cipher as provider keys and
  returned only as header names and a short hint. This is the one owner-approved
  exception to "no per-user provider keys": the keys belong to services the
  account itself chose, are never shared with other accounts, and are never
  used for the archive's own models. The archive never installs or runs MCP
  packages; only remote Streamable HTTP servers are accepted. The protocol
  itself (version negotiation, sessions, JSON-RPC, SSE) is the official MCP
  Python SDK (`mcp`), pinned and hash-locked so it appears in the SBOM and in
  dependency audits; the archive supplies only the HTTP client the SDK runs
  on, and that client enforces the rules that follow. Outbound connections
  are checked at DNS time and pinned: every resolved address must pass the
  address policy above (loopback, private, link-local, site-local,
  carrier-grade NAT, metadata, and IPv4-mapped, NAT64, 6to4, or Teredo forms
  of them are refused), the names `localhost`, `*.localhost`, `local`,
  `internal`, and `metadata.google.internal` and every numeric spelling that
  is not a standard IP literal are refused before any lookup, TLS still
  verifies the host name, requests go only to the saved URL, redirects are
  never followed (not even the same-origin ones the SDK would accept), replies
  are cut off past 4 MiB, the server-initiated GET stream is never opened, and
  `HTTP(S)_PROXY` variables are ignored. Root may allow named home-network
  hosts (including `.local` and `.internal` names, which are judged by their
  DNS answers) or private networks in the global `mcp_lan_host` table (read
  by every account, written only by root). An allowlisted IPv4 network also
  matches the IPv4 address inside an IPv4-mapped, NAT64, 6to4, or Teredo
  address. Loopback, link-local, metadata, multicast, unspecified, and
  reserved addresses, also inside a mapped, NAT64, 6to4, or Teredo address,
  stay blocked even then. Tool definitions are hashed,
  and a changed tool is hidden from the model until the owner approves it
  again. Tool arguments are checked against the approved input schema with
  the official `jsonschema` validator, in the dialect the schema declares
  (Draft 2020-12 by default). Its reference registry has no retrieval
  function, so a `$ref` resolves only inside the schema and a schema can never
  make the archive fetch a URL; a schema that is invalid or refers outside
  itself refuses the call. Regex keywords (`pattern`, `patternProperties`, and
  `unevaluatedProperties`, which depends on them) and `format` are not
  enforced: Python's regular expressions have no time limit, so a pattern from
  an untrusted server could backtrack for minutes and stall the archive for
  every account. `additionalProperties` is judged against `properties` only
  when the schema has no `patternProperties`; beside them it is not judged,
  because the patterns that decide which keys they admit never run. The check
  itself is bounded too: arguments holding an array of more than 100 items are
  not checked, and a check that would spend more than a fixed work budget is
  abandoned. The budget charges every keyword evaluated, every subschema or
  name a keyword lists, every item or key a keyword applies a subschema to,
  every JSON pointer segment or whole-schema search a `$ref` needs, and every
  error found, plus the size of the values `enum` and `const` compare, of the
  arrays `uniqueItems` compares, and of the values an error is about; at most
  eight problems are phrased, each naming one property. The schema's own
  validity check against its meta-schema runs once per schema and process,
  and its verdict is cached. A schema of more than 400 JSON values or with an
  array of more than 300 items skips that meta-schema check, because the
  check is not metered, but its arguments are still checked within the
  budget; if such a schema has keyword values that cannot be evaluated, its
  arguments go to the server unchecked rather than being refused, but a
  malformed keyword that jsonschema can still evaluate may reject arguments.
  Arguments with a number too large to compare are also left to the server.
  The slowest schemas and arguments we found within the size limits take
  about 0.1 s and a few megabytes on a schema's first check, most of it the
  meta-schema check, and about 0.03 s once that verdict is cached or skipped
  (medians; single runs on a heavily loaded host reached 0.25 s). Skipped
  arguments go to the server unchecked, the server still judges its own
  arguments, and the skip is logged with counts only. The check runs after
  the database transaction that loaded the tool has closed.
  Results are wrapped as untrusted third-party data, binary content is
  dropped, links are never fetched, and server instructions never reach the
  model. A call to any tool the owner did not set to Allow waits for approval
  with every argument shown. Residual risk: an MCP server the owner trusts
  can still return misleading text, and an allowed read-only tool can still
  receive whatever arguments the model chooses; set tools to Ask or Off when
  that matters.
- **Model-written code runs in a sandbox with no host access.** The agent's
  one tool, `run_code`, runs the model's Python in Monty, Pydantic's Rust
  interpreter (`pydantic-monty`, pinned and hash-locked), in a worker
  subprocess. Each run gets a fresh worker; nothing is mounted, and the
  program has no file system, network, environment, subprocess, or clock
  sleep: such a call is refused inside the program. Its only way out is three
  host functions (`search_tools`, `get_tools`, `call_tool`), and a
  `call_tool` takes exactly the path of a direct tool call: argument
  validation, account switches, approvals, MCP permissions, quotas, and the
  owner's RLS session. Each run is bounded in execution time, heap, recursion,
  host calls, and printed output, and at most `APSOR_AGENT_CODE_WORKERS`
  programs run at once per process; a worker that reaches a limit or crashes
  is discarded and the run reports an error. A program paused for an approval
  is stored as a Monty dump on the owner-only `agent_approval` row; the dump
  is not authenticated, so it is never stored anywhere else, is cleared when
  the approval is resolved or expires, and is restored only into a fresh
  sandbox, where it has the same three functions and nothing more. Residual
  risk: the sandbox is a young project; it is one layer, and the tool paths
  behind it keep their own checks.
- **RLS is an application boundary, not a host boundary.** The deployment login
  is a PostgreSQL superuser used for migrations and maintenance; the app
  switches to `apsor_app` for request transactions. Any local OS user, any
  container on the database/cache network, or anyone who can read
  `.secrets/`/`.env` can bypass the API and RLS. Keep the host trusted, keep the
  database and cache bound to localhost or an internal network, use distinct
  host accounts, set a strong database/cache password for any shared host, and
  rotate credentials after exposure. A future hardening step is a dedicated
  non-superuser runtime login plus a separate maintenance credential.
- **The HNSW index is not an access path.** The worker builds and drops the
  vector index as the deployment login on its own autocommit connection,
  because `CREATE INDEX CONCURRENTLY` cannot run in a transaction. The DDL
  reads no row into the application, and the maintenance session it uses for
  planning returns only owner ids and counts. The index covers every account's
  rows of one model, but a search can only use it inside its own
  `user_session`: the query filters `user_id` and the active model, and forced
  RLS removes other accounts' rows before any is returned. The root vector
  search status shows counts and index names, never content. One residual
  side channel remains: an HNSW walk also visits other accounts' rows, so the
  latency of a search depends slightly on how much other accounts stored.
  It reveals no content; use `exact` mode if even that matters.
- The production Compose file publishes no host port; Cloudflare Tunnel reaches
  Caddy, and Caddy reaches the API.
- **Sign-in throttle.** Password attempts are counted with the `limits`
  library's moving window (`MovingWindowRateLimiter`) in Valkey, so every API
  process shares one count and each key expires on its own. Each attempt is
  counted atomically (`hit`) before the account lookup and the Argon2 check, so
  concurrent requests cannot verify more passwords than the limit allows. The
  window is per client address and username: after `APSOR_LOGIN_ATTEMPT_LIMIT`
  attempts (default 10) within `APSOR_LOGIN_WINDOW_MINUTES` (default 5), further
  attempts answer `429 login_throttled` until the window moves on, and a
  correct password clears it. An IPv4 address (including an IPv4-mapped IPv6
  address) is one window; an IPv6 address is widened to its /64, the block one
  subscriber usually receives, so rotating addresses inside it gains nothing.
  Stopping an impersonation and confirming a storage cleanup use their own
  buckets with the same limit. If Valkey cannot be reached, the throttle falls
  back to an in-process memory window, as the cache does: Valkey is disposable,
  so its outage neither locks every account out (fail closed) nor stops
  throttling (fail open). After a failure it leaves Valkey alone for 15 seconds
  (each Valkey call waits at most 0.5 seconds), and it logs each outage and
  each recovery once. Attempts counted in memory during an outage are not
  copied to Valkey when it returns, so each outage can grant up to one extra
  window of attempts per address and username. Valkey runs with
  `allkeys-lru`, so under memory pressure
  it may evict a throttle key before its window ends; the keys are tiny next to
  the 256 MB cap, but treat the throttle as a brake, not a guarantee. There is
  deliberately no username-only limit: a counter that ignores the address lets
  anyone lock any account, root included, which is the denial of service the
  per-address key prevents. Distributed guessing is bounded instead by the
  per-address windows (every 10 guesses per 5 minutes need another IPv4
  address or another IPv6 /64), the 10-character password minimum, and
  Argon2's cost; add a Cloudflare rate-limiting rule in front of the tunnel if
  you need more. [Deployment](deployment.md) shows how to lift a lock early.
- **Unknown usernames cost the same as wrong passwords.** Sign-in runs one
  Argon2 verify on every attempt: against the account's hash, or for an unknown
  username against a fixed dummy hash built once with the same parameters. Both
  answer `401 invalid_credentials`, so neither the response nor its timing
  reveals which usernames exist.
- **Bursts of sign-ins.** Every Argon2 hash and verify runs on a dedicated
  pool of two threads (about 64 MiB each), which bounds Argon2's memory and
  keeps it off the shared executor other work uses. The pool alone does not
  bound the queue in front of it, and each waiting sign-in holds a database
  connection, so two further limits keep a burst from stalling the API:
  - A per-address window across all usernames, three times the per-username
    limit (30 attempts per 5 minutes by default), checked first. One address
    cannot keep the queue full by rotating made-up usernames. It pauses
    sign-ins from that address only, never locks an account, and a correct
    password does not clear it. If `FORWARDED_ALLOW_IPS` does not cover
    Caddy's address, every visitor shares Caddy's address and this window
    becomes one global cap of 30 sign-ins per 5 minutes; see the client
    address notes below.
  - When 8 password checks are already queued or running, sign-in, password
    change, impersonation stop, and the root-password confirmations answer
    `429 login_throttled` at once instead of waiting. A cheap check of the
    queue comes before any window is touched, so a request refused for depth
    usually costs the address nothing (one that passes the cheap check and is
    refused by the pool's own check has already spent its windows). Password change also has its own window per
    address and account (the per-username limit), cleared by a correct
    current password.

  Only this work still queues without being refused: root's host commands
  (`init-root`, `reset-root-password`), startup (the dummy hash and the
  first-run root account), root's account create and password reset, and the
  new password's hash once a password change has verified the current one.
  None of it is reachable by an anonymous visitor, except the first-run
  `/auth/setup` form, which answers only while no account exists; create root
  before exposing the instance. A burst spread over many
  addresses can still reach the queue cap and turn sign-ins away for a
  moment, but it does not stall other requests; add a Cloudflare
  rate-limiting rule on the sign-in path if that matters.
- **The client address comes only from trusted hops.** The throttle keys on
  the address uvicorn reports, which must be the visitor, not Caddy, and must
  not be something the visitor wrote. Behind the tunnel the chain is
  Cloudflare → `cloudflared` → Caddy → uvicorn:
  1. Cloudflare sets `CF-Connecting-IP` to the address that connected to its
     edge. Cloudflare recommends it over `X-Forwarded-For`, which it only
     appends to, so its left part is whatever the client sent.
  2. Caddy publishes no port in this stack, so only `cloudflared` and sibling
     containers reach it. It trusts those peers
     (`APSOR_CADDY_TRUSTED_PROXIES=private_ranges`) and reads the visitor
     address from `CF-Connecting-IP` alone (`client_ip_headers`).
  3. Caddy replaces `X-Forwarded-For` with that one address
     (`header_up X-Forwarded-For {client_ip}`) instead of extending it, and
     drops `CF-Connecting-IP` (`header_up -CF-Connecting-IP`), which the api
     never reads.
  4. Uvicorn's `ProxyHeadersMiddleware` honors `X-Forwarded-For` only from a
     peer listed in `FORWARDED_ALLOW_IPS`. The api publishes no port, so only
     Compose-network containers reach it; the list is the private address
     ranges because Caddy's container address is assigned at start. Never set
     it to `*`.

  In the home-network install (`docker-compose.local.yml`) browsers reach
  Caddy directly on port 8080 from private addresses, so Caddy trusts only its
  own loopback (`127.0.0.1/32 ::1/128`): it ignores every forwarding header and
  uses the connection's address. A header a client sends therefore never
  becomes its address: Caddy either takes the value from Cloudflare or from the
  TCP connection, and always overwrites what reaches uvicorn. A process on the
  Compose network can still claim any address to the api; that network is
  inside the trusted host boundary below. Running the API without Compose
  keeps uvicorn's default, which trusts only loopback.

  Consequences of trusting these hops:
  - Caddy's access log (`access.log` in the `caddy-logs` volume, rolled at
    100 MiB, five files, kept seven days) and uvicorn's access log now record
    each visitor's real address rather than the tunnel's. Treat them as
    personal data and keep the retention short.
  - Uvicorn also honors `X-Forwarded-Proto` from the same peers, so a request
    that reached Cloudflare over HTTPS reports `https` to the app.
  - `FORWARDED_ALLOW_IPS` assumes Docker hands out RFC 1918 networks, its
    default. If the daemon's `default-address-pools` uses other ranges, the api
    no longer trusts Caddy and every visitor shares Caddy's address again; add
    that pool to `FORWARDED_ALLOW_IPS` in `docker-compose.yml`.
- Paths reject traversal segments, backslashes, control characters, and
  over-long values. Uploads are capped at the per-file upload limit root sets in
  Settings (`ingest_config.max_upload_bytes`, 100 MB by default, 1 MB to 1 GB),
  enforced while streaming, and restricted to an extension allowlist.
- HTML from files and memories is rendered as text through React. Agent Markdown
  uses `skipHtml`; DOCX previews run in a script-disabled sandbox and PPTX slides
  render to a local canvas. The UI never uses `dangerouslySetInnerHTML`.
- **HTML and SVG previews** run the file's own markup, scripts included, in
  layers that each stand alone:
  1. an iframe with `sandbox="allow-scripts"` and nothing else, so the page has
     an opaque origin: it cannot read the app's cookies, storage, DOM, or API,
     submit forms, open pop-ups, or navigate the top window;
  2. a `srcdoc` document whose first `<head>` element is the policy
     `default-src 'none'; script-src 'unsafe-inline'; style-src
     'unsafe-inline'; img-src data: blob:` (plus `data:` fonts and media), so
     it can load nothing from the network. A policy the file adds later can
     only add restrictions, because a request must pass every policy;
  3. one message channel: the app accepts only
     `{type: "apsor-frame-height", height: number}` from that frame's own
     window, clamped to 80–20,000 px, and ignores everything else;
  4. the app document is served with `Content-Security-Policy: frame-src
     'self'`, so the frame cannot navigate itself (by script, link, or meta
     refresh) to another site and carry data in the URL.
  Residual risk: a sandboxed script can still use the CPU, and WebRTC is not
  governed by CSP in every browser, so a hostile page could try to signal out
  through it; it can only reveal what is in the file itself. A future option is
  to serve previews from a separate user-content domain (for example
  `usercontent.archive.example.com`) so even a sandbox escape would land on
  another origin. Indexed chunks of an HTML file are never framed, and the
  browser never loads an HTML or SVG original into an image: library cards
  show HTML as text and SVG as the server-rendered thumbnail below.
- **SVG thumbnails** are rasterized on the server, never in the API or worker
  process itself. A short-lived child process (`python -I`, empty environment,
  empty working directory) receives at most 2 MiB on stdin and is killed after
  10 seconds, and each process runs at most one such child at a time. It caps
  its own address space (512 MiB), CPU time, open files, and file writes. It
  also tries to enter an empty network namespace, but that is best effort
  only: Docker's default profile refuses it, so in a normal deployment the
  child keeps the container's network, and the protection is that the
  renderer has no network client and every external reference is removed
  first. The worker container is capped at 2 GB. The SVG is
  parsed with `defusedxml` (no external entities), every `href` that is not a
  same-document `#fragment` or a `data:` URL is removed, because the renderer
  would otherwise read an `<image>` or `<feImage>` from any local path, such as
  another account's original, and resvg draws the result: it runs no
  scripts, has no network client, and ignores `foreignObject`. A timeout or
  invalid file is recorded as a failed thumbnail and retried at most three
  times; a few-kilobyte drawing that expands into millions of shapes costs
  one child process at most ten seconds, never the browser. Unit tests
  check a timeout on a `<use>` fan-out, that local files and remote URLs are
  never loaded, and that scripts do not run.
  A chat file card for an HTML or SVG file renders through this same frame
  component, with the same sandbox, `srcdoc`, and message filter; there is no
  second render path. The frame sits beside the card's open button, never
  inside a button or link, it is inert (no pointer or keyboard input) until
  the reader clicks it, it is built only near the screen, and at most four
  run at once, which bounds the CPU a long conversation of pages can use. A
  file over 512 KiB, without a stored original, or that fails to load stays
  a text card. Unit tests check that the chat path renders exactly
  `sandbox="allow-scripts"` with the `buildSandboxedSrcdoc` document and that
  no chat module builds its own frame.
- Originals are never executable on the app origin. `/content` sends `nosniff`
  and, for every type but PDF, `default-src 'none'; img-src data:; style-src
  'unsafe-inline'; sandbox`, and `/download` sends an attachment disposition, `nosniff`, and
  `default-src 'none'; sandbox`, so an HTML or SVG original opened directly is
  inert.
- The DeepSeek key lives in `.secrets/deepseek.env` or the environment. It is
  never logged, returned, or committed. Keys saved from the Settings page are
  encrypted in PostgreSQL and returned only as a four-character hint.
- Object-store credentials live in the gitignored `.secrets/r2.env` or
  `.secrets/s3.env` (and, for the bundled RustFS, Docker secret files under
  `secrets/`), are mounted read-only, and never become container environment
  variables. Buckets are private, with no presigned or public URLs.
- AI calls happen for summaries and agent turns. If the provider fails, the API
  returns a stable error instead of inventing an answer.

## Google connector

The owner approved a second narrow exception to the per-user provider-key
ban: **per-account Google connections**. The user guide is
[Google connector](./google.md); this section is what is stored and how it is
protected.

- **Root's OAuth client** is one global row (`connector_oauth_client`): the
  client ID, the client secret encrypted with the provider-key cipher, the
  redirect URI, an enabled switch, and when its credential test last passed.
  It is read-all and root-write like other global configuration. The secret is
  never returned, logged, or placed in a URL or an environment variable, and it
  is saved only after a credential test against Google's token endpoint.
- **Each account's connection** (`connector_connection`) is one owner-only row
  under forced RLS: the Google account's subject id, its address as a label,
  the granted scopes, the **refresh token encrypted** with the same cipher, and
  a status. At most one per account. The token is never returned, logged, or
  shared, is deleted with the account (`ON DELETE CASCADE`), and is used only for
  that account's own Gmail, Calendar, and Contacts tools, never for the archive's AI model
  calls. Access tokens are short-lived and are not stored. The model never sees
  a token. Root cannot read another account's connection through normal API
  queries, and the connection endpoints carry no secret.
- **Sign-in identity** (`auth_identity`) binds a Google subject id to one account
  so sign-in can find the account before a user context exists, so like
  `user_session` it sits outside RLS. One subject belongs to at most one account
  and an account has at most one identity. It only signs in an already linked,
  active account, root included (root's password keeps working): **there is no
  automatic sign-up**. Linking is refused while impersonating, and sign-in
  uses the same throttle as password login.
- **The OAuth flow** uses the official `google-auth`, `google-auth-oauthlib`, and
  `google-api-python-client` libraries, never hand-written OAuth or REST. It uses
  **PKCE**, a single-use **`state`**, and an OpenID **`nonce`** that is checked
  in the verified ID token. The pending request (`connector_oauth_state`, outside
  RLS) stores only the SHA-256 of the state, the PKCE verifier encrypted, the
  nonce, the purpose, and a ten-minute expiry; it is consumed on first use. The
  flow is bound to the browser that started it by a short-lived `HttpOnly`,
  `SameSite=Lax` cookie that must match the state. The callback answers only with
  a redirect to a fixed internal page, with an error code from an allowlist, so
  it can never be an open redirect or reflect text from Google. A refresh token
  that a failed flow received is revoked at once. Sign-in asks only for `openid`
  and `email`; linking asks for the Gmail, Calendar, and Contacts scopes as
  well, with `include_granted_scopes`, so a reconnect keeps earlier grants.
- **Redirect URI** must be `https` (plain `http` only for `localhost`), end in
  exactly `/api/v1/connectors/google/callback`, and carry no query, fragment, or
  credentials.
- **Agent tools.** The scopes are `gmail.modify` (read, organize, draft, send,
  trash; **mail is never permanently deleted**, "delete" is Gmail's Trash),
  `calendar.events`, and `contacts` (the People API; **a deleted contact is
  gone for good**, Google keeps no copy). `gmail_send`, `gmail_trash`, the
  three calendar writes, and the three contacts writes wait for the person's
  approval card, independent of any other approval setting, and the card shows
  the message, the event, or the contact as it is now. The contacts writes
  always ask: no schedule can grant them. The one exception for the others is a
  daily schedule's per-action opt-ins (`agent_schedule.auto_approve`, empty by
  default): in runs that schedule started, each action it names runs without a
  card. The backend decides from the run's `origin = schedule` and
  `schedule_id` and the schedule row, never from a model argument; a run the
  person starts always asks, and each such result is stored with
  `auto_approved = "schedule"`. The agent's `manage_schedule` tool has no way to
  set them: it can only ask, on one approval card where the person ticks the
  actions, and a run a schedule started may only list and read schedules, so a schedule
  can never create or widen schedules by itself. Because a scheduled run reads
  untrusted mail with nobody watching, each opt-in is a deliberate owner choice
  with a visible warning
  ([agent](./agent.md#approvals-in-scheduled-runs)). Forwarding sends text only
  and calendar writes notify guests. Calendar, mail, and contact content is wrapped as
  untrusted third-party data (`<google_result ... trust="untrusted">`), so a
  hostile email cannot give the agent orders; the approval gate is what limits
  the damage if the model is misled anyway. Attachments are listed, never opened.
  A tool is hidden unless the account has an active connection with the scope it
  needs.
- **Disconnecting** deletes the connection and the identity in one transaction and
  then asks Google to revoke the token (best effort; the token is gone from the
  archive either way). A token Google reports as revoked or expired marks the
  connection for reconnecting and stops the tools. Root removing the client
  stops sign-in and the tools but does not revoke tokens at Google.
- **Not stored:** mail, events, and contacts. They are fetched on demand and appear only in
  the conversation, unless the person asks the agent to save something.

Residual risk, as with MCP: a person who approves a message or event the model
wrote on the strength of a hostile email can still be tricked, so read approval
cards before accepting them.

## Provider-key encryption

Provider and endpoint keys, MCP header values, the Google client secret, and Google refresh tokens are stored as Fernet tokens
(PyCA `cryptography`). The master key comes from one of three sources:

- **Generated key file (default).** With `APSOR_SECRET_KEY` unset, the first
  start writes a random Fernet key to `data/.secret_key` (`/data/.secret_key`
  in Docker, mode `0600`) and every later start reads it.
- **Fernet key.** A valid Fernet key in `APSOR_SECRET_KEY` (32 url-safe base64
  bytes) is used as is, with no derivation.
- **Passphrase.** Any other `APSOR_SECRET_KEY` value is stretched with
  `cryptography`'s Argon2id, as its Fernet guide prescribes for passwords
  ([Using passwords with Fernet](https://cryptography.io/en/latest/fernet/#using-passwords-with-fernet)):
  a 32-byte output, 3 passes and 64 MiB of memory (the RFC 9106 values that
  page gives for memory-constrained applications), 4 lanes, and a 16-byte
  random salt (the [Argon2id reference](https://cryptography.io/en/latest/hazmat/primitives/key-derivation-functions/#argon2id)
  asks for a random salt of 16 bytes or more). The first start writes the salt,
  base64 encoded, to `data/.secret_key_salt` (mode `0600`); the API and the
  worker share it, and every start derives the same key from the same
  passphrase and salt.

What to back up: PostgreSQL holds only ciphertexts. Keep `data/.secret_key`
for the default path, or the passphrase together with
`data/.secret_key_salt` for the passphrase path, in the same backup set but
stored apart from the database dump. The salt is not secret, but without it
the passphrase cannot rebuild the key. A start with a missing salt file writes
a new one and logs a warning, then counts the stored secrets before changing
any. If at least one secret is stored and none of them decrypts under any key,
the salt is lost: the start removes the salt file it just wrote and stops with
an error that names the passphrase and the salt file. Because the new salt is
removed, every restart (Compose restarts the services) stops the same way
until the original `data/.secret_key_salt` is restored, the passphrase is
corrected, or the stored keys are cleared (see "If the salt is lost for good"
below). The API and the worker take this decision one at a time, so neither
keeps running on a salt the other removed. If some secrets decrypt and others
do not (for example rows saved under an earlier `APSOR_SECRET_KEY`), the start
continues: the legacy rows are rotated, the others are left untouched, and only
their count is logged at ERROR; re-enter those keys.

Earlier releases turned a passphrase into the key with a single unsalted
SHA-256. On the passphrase path that legacy key stays in a `MultiFernet` as a
decrypt-only fallback, so old ciphertexts and restored older backups still
decrypt. Every API and worker start then rewrites each ciphertext that does
not use the Argon2id key with `MultiFernet.rotate`: the four provider tables
in a root `system_session`, and `mcp_server` rows in each owner's own
`user_session` after a `maintenance_session` lists only the owner ids. Each
update is a compare-and-set on the old ciphertext, so a concurrent change is
never overwritten, and only counts are logged. Rows already on the Argon2id
key are left alone, so the rotation happens once per row. The Fernet-key and
key-file paths have no legacy key and never rotate.

Rotation is one-way: to roll back to an earlier release, restore the database
dump taken before the upgrade or re-enter the provider keys. Database dumps
taken before the upgrade still hold the legacy unsalted ciphertexts; retire
them once the upgrade is settled, or change the passphrase (clearing and
re-entering the keys as below) if it may have leaked.

### If the salt is lost for good

The salt stop holds back the whole archive, not only the AI features. When the
original `data/.secret_key_salt` cannot be restored, abandon the stored keys
instead: they cannot be decrypted without it. The same steps apply when you
change the passphrase on purpose, since a new passphrase cannot decrypt the old
keys either.

1. Stop the services that use the key, leaving the database running:
   `docker compose stop api worker`.
2. Clear every stored key as the database owner login (`apsor` in the
   shipped Compose file). It is a superuser (or has BYPASSRLS), which these
   FORCE ROW LEVEL SECURITY tables require; ownership alone would update
   nothing:

   ```bash
   docker compose exec -T db psql -U apsor -d apsor_archive <<'SQL'
   UPDATE chat_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE embedding_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE web_search_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE web_fetch_provider_config SET api_key_ciphertext = NULL, api_key_hint = NULL;
   UPDATE mcp_server SET headers_encrypted = NULL, key_hint = NULL;
   DELETE FROM connector_oauth_state;
   DELETE FROM connector_oauth_client;
   UPDATE connector_connection SET refresh_token_encrypted = NULL, status = 'revoked',
     last_error_code = 'google_token_revoked';
   SQL
   ```

3. Start normally (`docker compose up -d`). With no stored keys left, the start
   writes a new salt and continues.
4. Root re-enters the provider and endpoint keys in Settings, and each account
   re-enters the headers of its MCP servers. Root sets up the Google client again
   and each account reconnects Google.
