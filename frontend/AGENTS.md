# frontend/ — Agent Guide

Apsor Archive's React single-page application. This directory owns the browser UI, the typed API client generated from the committed OpenAPI schema, the local design system, static fonts, and the production build served by FastAPI.

## Purpose

- Implement every archive workspace and shared interaction in the browser.
- Enforce the root/user surface in the shell: root-only Accounts and global Settings tabs, a private personal block, a forced change-password gate, and a visible impersonation banner with a return-to-root action.
- Keep the UI aligned with the committed FastAPI contract in `openapi.json`.
- Ship a reproducible static bundle under `dist/`; the Docker image compiles it in a Bun stage and the runtime image serves the result.
- Own frontend-only concerns: routing, query caching, i18n, accessibility, responsive layout, PDF.js runtime assets, and visual tokens.

It does not own backend behavior, database migrations, API schemas, or deployment configuration. Change the backend contract first, then export OpenAPI and regenerate the client. Hiding a route or nav item is convenience, never the security boundary; the backend independently returns `403` for non-root or cross-account access.

## Architecture

- **Toolchain:** Bun 1.3.6, React 19, Vite 8, TypeScript 5.9 in strict mode, React Router 7, TanStack Query 5, and Orval 8. There is no Tailwind, CSS-in-JS, or component library.
- **Boot:** `src/main.tsx` imports `styles/index.css`, mounts `AppProviders`, then renders `RouterProvider`. `AppProviders` nests i18n outermost, then React Query, toasts, and auth.
- **Auth:** `AuthProvider` resolves `/auth/status` into `user`, `role`, `isRoot`, `mustChangePassword`, and the optional `impersonation` actor. `isRoot` follows the current session, so it is false while root is impersonating a normal user. `AuthGate` orders loading → load error → setup → login → blocking change-password screen → authenticated outlet. `RequireRoot` guards `/accounts` and `/storage-cleanup` and redirects a normal user to `/profile`, or an impersonation target to `/chat`. Login, impersonation start, impersonation stop, logout, and unauthorized handling clear private query data and the last-chat pointer before installing the new auth-status snapshot. Stopping impersonation re-authenticates with the root password; other tabs receive a BroadcastChannel/localStorage transition and reload so stale account DOM and query rows cannot survive. A status refetch that observes a different user id clears rows and confirms once.
- **Routing:** `src/app/router.tsx` uses `createBrowserRouter` with a root `AuthGate`, the `AppShell` layout, and lazy page imports. `/` redirects to `/chat`; legacy viewer routes, `/media`, `/library/media/*`, and `/memory/:id` redirect into the Library (Files or the memory reader), the retired `/memory` and `/library/memories` indexes redirect to the Timeline, and the retired `/library/memories/new` page redirects to the Timeline's Write memory dialog.
- **Navigation:** `AppShell` renders four groups: archive workspaces, a personal block with User profile and Companion (`/companion`), a system block with Settings, Connectors, Change password, Accounts and Storage cleanup (root only), and About, then a Session block with Sign out. The Change password item opens the dialog. The footer identity is a root-only button into `ImpersonateUserDialog` when not already impersonating; normal accounts and impersonation targets see a plain identity block. While impersonating, a banner above the page canvas names the target and exposes Return to root, which opens `StopImpersonationDialog` for root re-authentication. Visible indices are computed after role filtering.
- **API access:** generated Orval hooks call `src/apis/fetch-client.ts`, which uses same-origin relative URLs and throws `ApiError`. Vite proxies `/api` and `/health` to the backend in development.
- **Framework-free helpers:** `src/lib/` holds pure, React-free utilities shared by several workspaces: locale-free string and path helpers (`format.ts`: `truncate`, `basename`, `parentPath`, `pathSegments`), search highlighting (`highlight.tsx`), and Library URL builders/parsers (`library-url.ts`).
- **Workspace boundaries:** a workspace under `src/app/` imports only its own files, the shared areas (`component/`, `hook/`, `type/`, `i18n/`, `generated-apis-types/`, and the supporting `viewer/` and `auth/` domains), `src/lib/`, and `src/apis/`. `scripts/check-boundaries.ts` enforces this and lists the documented exceptions.
- **Timeline:** `/timeline` requests `complete=true` for the current window and every earlier window, so the human spine shows every event. Earlier windows load through the `useTimelineAutoLoad` sentinel observer instead of a click control: an `IntersectionObserver` plus `window` and `.app-page` scroll listeners stop after three automatic loads until another scroll gesture, and an earlier-window error waits for the retry button. The spine carries `data-page-context="exclude"`, so the agent page context keeps the range, controls, density telemetry, and counts but not event cards or summary text. `read_timeline` and the agent keep their sparse sample; summaries stay collapsed until the reader expands them. A **Your memories / Agent memories** switch above the header keeps `?subject=agent` in the URL; the Agent view lists the agent's own memories (badged, editable and retirable with `subject=agent`) and the read-only story memories of the account's story language (badged **Story**, no edit or retire controls). The reader at `/library/memories/:id` carries the same `?subject=agent`, and a miss among the person's memories offers the agent's. The header's **Write memory** button opens `WriteMemoryDialog` (`src/app/component/memory/`); the open state is `?write=memory[&supersedes=…]`, so other surfaces deep-link into it with `writeMemoryUrl()`, and closing removes those params.
- **MCP Library:** `/mcp` lists the account's own remote MCP servers and `/mcp/:serverId` shows one server's connection, tools, and per-tool Allow / Ask / Off. The add/edit dialog parses a pasted `.mcp.json` on the client only for preview (`mcp/mcp-config.ts`); the backend parses and validates it again and re-tests on every save, so Save appears only after a passing test of the exact values on screen. Secrets stay in dialog state and are never cached. Root's home-network allowlist is the `settings-mcp-network` tab. Stable `mcp_*` error codes map to copy in `mcp/mcp-rules.ts`.
- **Schedules:** `/schedules` lists the account's daily schedules (soonest next run first, paused last) with an on/off switch per row (`component/EnableSwitch.tsx`, shared with the MCP Library); `/schedules/:id` shows status, rule, instruction, the per-action mail and calendar opt-ins, recent runs, Run now, and Delete. Both pages open with the Library's workspace bar (`component/WorkspaceBar.tsx` and the shared `component/Breadcrumbs.tsx` trail): "Schedules" on the list, "Schedules › name" on a schedule, whose actions sit on the bar's right; editing is a dialog over the schedule, so it keeps the detail trail. Run now opens the schedule's conversation in Chat, waiting up to 20 s for a first run to create it (`schedules/wait-for-conversation.ts`). `?new=1` and `?edit=1` open the create/edit dialog, whose pure rules (draft, validation, the under-30-minute cost confirmation, the next-run preview in an IANA zone) live in `schedules/schedule-rules.ts` and whose copy lives in `schedules/schedule-text.ts`. The instruction limit is root's setting, read with `getAgentScheduleLimits` (`schedules/hook/useInstructionLimit.ts`); only a new or changed instruction is checked and sent (`updatePayload`), so a schedule saved under a higher limit keeps its other fields editable. A conversation does not name its schedule, so Chat reads the schedules list (`chat/hook/useScheduleConversations.ts`) for the rail's clock icon and the header line. A firing's `pi.user` entry with `data.schedule` renders as `ScheduleDivider`, never a bubble; a `schedule_failed` notice says why; approvals a schedule expired (`expired_reason`) render after the step that asked, disabled with the reason; and a Google step the opt-in ran (`auto_approved: "schedule"`) carries a badge (`chat/schedule.ts`).
- **Chat resume and missing conversations:** `/chat` resumes the saved conversation (`chat/session-storage.ts`) with route state `resumed: true`. The pure rules live in `chat/missing-conversation.ts` and run through `chat/hook/useMissingConversation.ts`: only a `404` or `403` read counts as missing. A resumed conversation that is gone, or one deleted while open (the active-run poll answers not found, or the conversation leaves the polled active list and its re-read does), clears the pointer and replaces the route with a new conversation and one toast, carrying unsent composer text as `composerDraft` (never a sendable `draft`). An explicit `/chat/:id` that is missing shows a not-found state with New conversation. Every other failure keeps the error state, Try again, and the pointer. An archived conversation is not missing and opens read-only.
- **Connectors:** `/connectors` shows one card per provider (Google for now): not set up (a normal account is told to ask the administrator), ready to connect, connected, or needs reconnecting. A working connection without `contacts_enabled` (linked before Google Contacts was asked for) shows a note and Reconnect (`needsContactsReconnect`). Connect and Reconnect call `startGoogleLink` and then `window.location.assign` the returned URL; Disconnect sits behind a confirm dialog. Root also sees the Google OAuth client under the card (Edit, Remove) and runs the four-step setup wizard there (`connectors/component/GoogleSetupWizard.tsx`); the root-only `settings-google` tab only links to it (`/connectors?setup=google`). The OAuth callback's `?google=…&code=…` notices are mapped in `auth/google-redirect.ts`, shown once on Connectors or the sign-in screen, and removed with `history.replaceState`. The sign-in screen offers "Sign in with Google" when `getGoogleSignInStatus` says so, as a navigation to `getStartGoogleSignInUrl()`, never a fetch. Google action approvals (`preview.mode === "google_action"`: mail, calendar, and contacts) render through `chat/google-approval.ts` and `chat/component/GoogleApprovalCard.tsx`.
- **Build output:** `dist/` is generated and gitignored, built by the Docker image and by `bun run build` for a local preview. `public/pdfjs/` is generated and gitignored too.
- **PDF.js assets:** `scripts/copy-pdfjs-assets.mjs` copies CMaps and standard fonts from the pinned `pdfjs-dist` package. `dev` and `build` run it automatically.

## Key files

- `package.json` — scripts, pinned runtime dependencies, and Bun package manager version.
- `vite.config.ts` — development proxy, fixed dev/preview hosts, and `dist` output.
- `tsconfig.app.json` — strict application compiler settings; unused locals and parameters fail.
- `eslint.config.js` — React hooks, security, sanitization, JSDoc, and Sonar rules.
- `orval.config.ts` — tags-split React Query generation into `src/app/generated-apis-types/`.
- `openapi.json` — committed FastAPI schema used when no backend is running.
- `src/apis/fetch-client.ts` — shared JSON mutator and `ApiError` contract.
- `src/apis/agent-stream.ts` — the deliberate SSE exception for agent turns.
- `src/apis/ingest-stream.ts` — the fetch-based SSE transport for durable ingestion progress, with polling fallback outside the stream.
- `src/apis/url-download-stream.ts` — the fetch-based SSE transport for one URL download's progress (`download_url` chat card); every frame is a whole `UrlDownloadSchema` row, keepalive comments count as activity, and `chat/hook/useUrlDownload.ts` polls and reconnects with backoff when the stream fails or goes quiet. `src/apis/stream-http.ts` holds the abort and failed-response helpers the fetch streams share.
- `src/apis/sse.ts` — the one SSE reader every stream shares: the body piped through `TextDecoderStream` and `eventsource-parser`'s `EventSourceParserStream`; an unterminated trailing event is dropped per the spec. Do not add another frame parser.
- `src/app/auth/AuthProvider.tsx` / `AuthGate.tsx` / `RequireRoot.tsx` — session state, impersonation transitions, first-run and forced-change gates, root route guard.
- `src/app/auth/component/ChangePasswordScreen.tsx` — non-dismissible forced password change.
- `src/app/auth/component/ImpersonateUserDialog.tsx` — root-only searchable user switcher with focus trap and busy blocking.
- `src/app/auth/component/StopImpersonationDialog.tsx` — root-password re-authentication before returning to a fresh root session.
- `src/app/auth/session-transition.ts` — BroadcastChannel/localStorage notification that reloads other tabs after an auth transition.
- `src/app/accounts/page.tsx` — root-only account directory, usage cards, impersonation action, and one-time temporary-password dialogs.
- `src/app/storage-cleanup/` — root-only Storage cleanup: per-account counts and sizes (never names), the empty-basket and prune-versions panels with preview, the password confirmation, live run progress, and the audit history. `src/app/chat/cleaned-up.ts` makes a chat card that names a removed version say so instead of offering a retry.
- `src/app/settings/component/settings-sections.ts` — role-filtered Settings tab registry.
- `src/app/viewer/component/viewer-utils.ts` — deliberate text/binary viewer fetch exception; URLs still come from generated helpers. `parseCsv` reads CSV with Papa Parse (RFC 4180, delimiter auto-detected among comma, semicolon, and tab) and bounds the sheet to 500 rows and 40 columns.
- `src/app/component/markdown/useMarkdownMath.ts` — the one math setup for every `ReactMarkdown` renderer: normalizes delimiters with `src/lib/markdown-math.ts` and lazy-loads `remark-math`, `rehype-katex`, and the KaTeX stylesheet/fonts (`math-plugins.ts`) only when a document contains math. Options live in `math-config.ts` (`singleDollarTextMath: false`, `trust: false`, bounded `maxSize`/`maxExpand`).
- `scripts/check-i18n.ts` — locale key-parity check against English.
- `scripts/check-boundaries.ts` — cross-workspace import check for `src/app/`.
- `scripts/copy-pdfjs-assets.mjs` — copies the PDF.js CMaps and standard fonts into `public/pdfjs/`.
- `dist/` — generated production bundle, including `dist/pdfjs/`; never edit by hand.

## Conventions

- Use Bun and the existing scripts. Do not introduce npm, pnpm, or a second lockfile.
- Do not edit `src/app/generated-apis-types/`; regenerate with `bun run api:generate`. Generated code is ignored by ESLint for a reason.
- Do not add hand-written API clients. The only exceptions are the existing agent, ingestion-progress, and URL-download SSE streams, viewer text/binary loaders, the chat-upload XHR (`src/app/chat/attachments.ts`), which needs `xhr.upload.onprogress` and `xhr.abort()`, and the static companion preset manifests under `public/companions/` (`src/app/companion/api.ts`), which are same-origin assets rather than API calls. All of them preserve `ApiError` behavior and dispatch `apsor-archive:unauthorized` on `401`.
- After mutations, invalidate the narrow React Query keys that changed. Avoid blanket invalidation except for deliberate seeding. Account create/disable/enable/reset invalidates the account list; patch or invalidate auth status only when the current account changes. Impersonation start and stop must use `useAuth().impersonate` / `stopImpersonation`: `AuthProvider` replaces the auth-status snapshot, clears every private query, and broadcasts the transition so root and target rows never survive in this tab or another tab. Stopping requires the root password and must not navigate from inside the provider.
- Keep a one-time temporary password in local dialog state only. Never place it in the React Query cache, localStorage, a URL, a log, or a toast; clear it when the dialog closes.
- Derive role visibility from `useAuth` (`isRoot`) and the Settings section `roles` field. Hidden deep links fall back to the first visible Settings tab, and a direct `/accounts` visit redirects a normal user to `/profile`.
- All interface copy goes through `src/app/i18n`; add keys to English and both Chinese locales. Never hardcode user-facing labels, ARIA text, toasts, or errors. Counted copy uses `tp(stem, count)` (`Intl.PluralRules`) over `<stem>One` / `<stem>Other` keys, never a `count === 1` ternary or an "(s)" string; dates, numbers, and byte sizes use the `useI18n()` formatters.
- Every workspace owns its `page.tsx`, `component/`, `hook/`, and page CSS. Only reusable primitives belong in `src/app/component/`.
- Prefer the design tokens and shared primitives in `src/styles/` and `src/app/component/`. Do not add a second styling system.
- HTML and SVG files render only through `viewer/component/SandboxedFrame.tsx`: `sandbox="allow-scripts"` alone, a `srcdoc` built by `buildSandboxedSrcdoc` whose first head element is the fetch-blocking CSP meta, and `readFrameHeight` as the only accepted message (frame's own `source`, exact `{type: "apsor-frame-height", height}` shape, clamped). Never add `allow-same-origin`, `allow-popups`, `allow-forms`, or `allow-top-navigation` to it, never load an HTML or SVG original into an `<img>`/`<object>`/frame `src`, and never frame indexed chunks; Library cards and thumbnails show HTML as text, and SVG as the server's sandboxed rasterization (an ordinary WebP thumbnail) when one exists, else as text. The chat file card is the one other surface: `chat/component/InlineFramePreview.tsx` renders the same `SandboxedFrame` (only its `className`, `initialHeight`, and `onHeightChange` props differ), never inside a `<button>` or link, inert until clicked, mounted only near the transcript viewport, and limited to `INLINE_FRAME_LIVE_LIMIT` live frames (`chat/inline-frame.ts`). `chat/inline-frame.test.ts` fails if a chat module builds its own `<iframe>`, `sandbox`, or `srcdoc`. The server sends `frame-src 'self'` on the app document so the frame cannot navigate away.
- Program text (`run_code`'s code, live while the model writes it from `tool_call_delta` fragments read by `src/lib/partial-json.ts`, and in the finished card) renders only through `chat/component/CodeBlock.tsx`. It highlights with `highlight.js/lib/core` plus the Python grammar alone (`src/lib/code-highlight.ts`), turns the output into React nodes so no HTML string is injected, and styles tokens with `.hljs-*` rules in `chat.css` from the palette tokens; never import the full `highlight.js` bundle or a vendor theme stylesheet.
- A new `ReactMarkdown` surface keeps `skipHtml`, passes a module-level `remarkPlugins` array through `useMarkdownMath`, and never imports `katex`, `remark-math`, or `rehype-katex` directly, so KaTeX stays out of the main bundle.
- Keep TypeScript strict: no `any`, use type-only imports, and preserve the security and sanitization lint rules.
- Never hand-edit `dist/`; the Docker build rebuilds it from source. Run `bun run build` only when you need a local preview.
- Unit tests are colocated `*.test.ts` files that import `bun:test` behind the standard `// @ts-expect-error` header; run them with `bun run test`. Do not add a separate `tests/` tree.

## Verification

```bash
cd frontend
bun run lint
bun run typecheck
bun run i18n:check
bun run check:boundaries
bun run test
bun run build
bun audit          # needs network; part of `make audit`
```

On a memory-constrained host, prefix the ESLint and build steps with `NODE_OPTIONS=--max-old-space-size=2048`.

A successful build writes `dist/` and the generated PDF.js assets to the working tree; both are gitignored, so commit only the source changes.

## Related guides

- [Repository](../AGENTS.md)
- [Application layer](./src/app/AGENTS.md)
- [Global styles](./src/styles/AGENTS.md)
