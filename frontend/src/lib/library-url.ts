/**
 * Canonical Library resource URLs.
 *
 * Folder names are user text and may contain characters that would otherwise
 * split a URL (`?`, `#`, `%`, `&`, `+`, spaces, or non-ASCII). Each path
 * segment is percent-encoded independently, and parsing decodes exactly once
 * and rejects separators or traversal segments. File resources use numeric ids
 * only, so a citation link can never be broken by a file name.
 */

/**
 * The Library's only folder collection. The former Media gallery was folded
 * into Files; the parameter stays on the URL builders so call sites that name
 * the collection explicitly keep compiling.
 */
export type LibraryTab = "files";

export interface LibraryRoute {
  readonly folderPath: string | null;
  readonly fileId: number | null;
}

export interface LegacyLibraryRedirect {
  readonly to: string;
  readonly state?: { readonly libraryFolderPath: string };
}

type QueryValue = string | number | null | undefined;

const LIBRARY_ROOT = "/library";
/** Retired Media gallery root; its URLs redirect to the matching Files URL. */
const LEGACY_MEDIA_ROOT = "/library/media";
const LEGACY_KEYS = ["tab", "path", "file", "media"] as const;
const PRESERVED_LEGACY_KEYS = ["q", "view", "chunk", "mode"] as const;

function withQuery(
  pathname: string,
  params?: Readonly<Record<string, QueryValue>>,
): string {
  if (!params) {
    return pathname;
  }
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== "") {
      search.set(key, String(value));
    }
  }
  const query = search.toString();
  return query ? `${pathname}?${query}` : pathname;
}

function normalizeFolderSegments(value: string): string[] {
  return value.split("/").filter(Boolean);
}

function stripTrailingSlashes(value: string): string {
  let end = value.length;
  while (end > 0 && value[end - 1] === "/") {
    end -= 1;
  }
  return value.slice(0, end);
}

function isUnsafeSegment(segment: string): boolean {
  return (
    segment === "" ||
    segment === "." ||
    segment === ".." ||
    segment.includes("/") ||
    segment.includes("\\") ||
    [...segment].some((character) => {
      const code = character.codePointAt(0) ?? 0;
      return code < 32 || code === 127;
    })
  );
}

/** Encode an archive folder path as one or more URL path segments. */
export function encodeLibraryFolderPath(path: string): string {
  return normalizeFolderSegments(path)
    .map((segment) => encodeURIComponent(segment.normalize("NFC")))
    .join("/");
}

/**
 * Decode a folder path from raw pathname segments. Returns null for malformed
 * escapes, traversal segments, separators hidden inside a segment, or control
 * characters instead of throwing.
 */
export function decodeLibraryFolderSegments(
  segments: readonly string[],
): string | null {
  const names: string[] = [];
  for (const segment of segments) {
    let decoded: string;
    try {
      decoded = decodeURIComponent(segment);
    } catch {
      return null;
    }
    const normalized = decoded.normalize("NFC");
    if (isUnsafeSegment(normalized)) {
      return null;
    }
    names.push(normalized);
  }
  return names.length === 0 ? "/" : `/${names.join("/")}`;
}

function parsePositiveId(raw: string | null | undefined): number | null {
  if (raw === null || raw === undefined || !/^[1-9]\d*$/.test(raw)) {
    return null;
  }
  const parsed = Number(raw);
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : null;
}

/** True when a pathname belongs to the Library workspace. */
export function isLibraryPath(pathname: string): boolean {
  return pathname === LIBRARY_ROOT || pathname.startsWith(`${LIBRARY_ROOT}/`);
}

/**
 * Parse a canonical Library pathname.
 *
 * `/library` is the collection root, `/library/folders/...` addresses a folder
 * by encoded archive path, and `/library/files/:id` addresses one file.
 */
export function parseLibraryUrl(pathname: string): LibraryRoute | null {
  if (!isLibraryPath(pathname)) {
    return null;
  }
  const tail = pathname.slice(LIBRARY_ROOT.length);
  if (tail === "" || tail === "/") {
    return { folderPath: "/", fileId: null };
  }
  if (!tail.startsWith("/")) {
    return null;
  }

  const segments = stripTrailingSlashes(tail.slice(1)).split("/");
  if (segments.some((segment) => segment === "")) {
    return null;
  }

  if (segments[0] === "folders") {
    if (segments.length === 1) {
      return null;
    }
    const folderPath = decodeLibraryFolderSegments(segments.slice(1));
    return folderPath === null ? null : { folderPath, fileId: null };
  }

  if (segments[0] === "files" && segments.length === 2) {
    const fileId = parsePositiveId(segments[1]);
    return fileId === null ? null : { folderPath: null, fileId };
  }

  return null;
}

/** The URL root of each folder collection. */
const COLLECTION_ROOTS: Readonly<Record<LibraryTab, string>> = {
  files: LIBRARY_ROOT,
};

/** Build the canonical URL for one archive folder. */
export function libraryFolderUrl(
  path: string,
  tab: LibraryTab = "files",
  params?: Readonly<Record<string, QueryValue>>,
): string {
  const base = COLLECTION_ROOTS[tab];
  const encoded = encodeLibraryFolderPath(path);
  const pathname = encoded.length > 0 ? `${base}/folders/${encoded}` : base;
  return withQuery(pathname, params);
}

/** Build the canonical URL for one file resource. */
export function libraryFileUrl(
  fileId: number,
  tab: LibraryTab = "files",
  params?: Readonly<Record<string, QueryValue>>,
): string {
  return withQuery(`${COLLECTION_ROOTS[tab]}/files/${fileId}`, params);
}

function normalizeLegacyFolderPath(raw: string | null): string {
  if (!raw) {
    return "/";
  }
  const names = normalizeFolderSegments(raw).map((segment) =>
    segment.normalize("NFC"),
  );
  if (names.some(isUnsafeSegment)) {
    return "/";
  }
  return names.length === 0 ? "/" : `/${names.join("/")}`;
}

/**
 * Map a retired `/library/media...` URL to the same Files resource:
 * `/library/media` → `/library`, `/library/media/folders/a` →
 * `/library/folders/a`, and `/library/media/files/3` → `/library/files/3`.
 * The query string is kept. Returns null for any other pathname.
 */
function legacyMediaRedirect(pathname: string, search: string): string | null {
  if (
    pathname !== LEGACY_MEDIA_ROOT &&
    !pathname.startsWith(`${LEGACY_MEDIA_ROOT}/`)
  ) {
    return null;
  }
  const tail = stripTrailingSlashes(pathname.slice(LEGACY_MEDIA_ROOT.length));
  const query = search.startsWith("?") ? search.slice(1) : search;
  const suffix = query ? `?${query}` : "";
  return `${LIBRARY_ROOT}${tail}${suffix}`;
}

/**
 * Canonicalize a legacy Library link. Old citations used
 * `?tab=files&file=123&chunk=2`, folder links used `?path=/a/b`, and the
 * retired Media gallery used `?tab=media&media=123` and `/library/media/...`.
 *
 * Returns null when the location is not a legacy Library URL, so canonical
 * paths render without a redirect.
 */
export function legacyLibraryRedirect(
  pathname: string,
  search: string,
): LegacyLibraryRedirect | null {
  const media = legacyMediaRedirect(pathname, search);
  if (media !== null) {
    return { to: media };
  }
  if (pathname !== LIBRARY_ROOT && pathname !== `${LIBRARY_ROOT}/`) {
    return null;
  }
  const params = new URLSearchParams(search);
  if (!LEGACY_KEYS.some((key) => params.has(key))) {
    return null;
  }

  const idSource =
    params.get("tab") === "media"
      ? params.get("media") ?? params.get("file")
      : params.get("file");
  const fileId = parsePositiveId(idSource);
  const folderPath = normalizeLegacyFolderPath(params.get("path"));

  const preserved: Record<string, string> = {};
  for (const key of PRESERVED_LEGACY_KEYS) {
    const value = params.get(key);
    if (value !== null && value.length > 0) {
      preserved[key] = value;
    }
  }

  if (fileId !== null) {
    const to = libraryFileUrl(fileId, "files", preserved);
    return folderPath === "/"
      ? { to }
      : { to, state: { libraryFolderPath: folderPath } };
  }

  return { to: libraryFolderUrl(folderPath, "files", preserved) };
}

/* --------------------------------------------------------------------------
   Memories. A memory record is read at `/library/memories/:id`, the target of
   every memory citation. Memories are browsed on the Timeline in the side
   navigation, so the Library has no Memories tab: the retired
   `/library/memories` index redirects to the Timeline.
   -------------------------------------------------------------------------- */

export const LIBRARY_MEMORIES_ROOT = "/library/memories";
const LEGACY_MEMORY_ROOT = "/memory";

/** Where memories are browsed: the Timeline. */
export const MEMORIES_HOME_URL = "/timeline";

export type LibraryMemoryRoute =
  | { readonly kind: "index" }
  | { readonly kind: "new" }
  | { readonly kind: "read"; readonly rawId: string };

/** Build the canonical reader URL for one memory. */
export function libraryMemoryUrl(
  memoryId: number | string,
  params?: Readonly<Record<string, QueryValue>>,
): string {
  return withQuery(
    `${LIBRARY_MEMORIES_ROOT}/${encodeURIComponent(String(memoryId))}`,
    params,
  );
}

/*
 * Memory subject. The person's own memories (`user`) are the default; the
 * agent's memories (`agent`: its own notes plus the read-only story memories
 * of the account's story language) are read with `?subject=agent`, both on
 * the Timeline's memory switch and on the reader.
 */

export type MemorySubjectView = "user" | "agent";
export const MEMORY_SUBJECT_PARAM = "subject";
const AGENT_SUBJECT = "agent";

/** Read `?subject=agent`; anything else is the person's own memories. */
export function readMemorySubject(params: URLSearchParams): MemorySubjectView {
  return params.get(MEMORY_SUBJECT_PARAM) === AGENT_SUBJECT ? "agent" : "user";
}

/** The reader URL for one memory of a subject; `user` keeps the plain URL. */
export function memoryReaderUrl(
  memoryId: number | string,
  subject: MemorySubjectView,
): string {
  return subject === "agent"
    ? libraryMemoryUrl(memoryId, { [MEMORY_SUBJECT_PARAM]: AGENT_SUBJECT })
    : libraryMemoryUrl(memoryId);
}

/** Where a subject's memories are browsed: the Timeline, or its agent view. */
export function memoriesHomeUrl(subject: MemorySubjectView): string {
  return subject === "agent"
    ? `${MEMORIES_HOME_URL}?${MEMORY_SUBJECT_PARAM}=${AGENT_SUBJECT}`
    : MEMORIES_HOME_URL;
}

/*
 * Writing a memory happens in the Write memory dialog on the Timeline.
 * `/timeline?write=memory` opens it; each `supersedes` param pre-fills one id.
 * The retired `/library/memories/new` page redirects here with its query.
 */

const TIMELINE_ROOT = MEMORIES_HOME_URL;
export const WRITE_MEMORY_PARAM = "write";
export const WRITE_MEMORY_VALUE = "memory";
export const SUPERSEDES_PARAM = "supersedes";

/** Build the Timeline URL that opens the Write memory dialog. */
export function writeMemoryUrl(supersedes: readonly number[] = []): string {
  const search = new URLSearchParams();
  search.set(WRITE_MEMORY_PARAM, WRITE_MEMORY_VALUE);
  for (const id of supersedes) {
    search.append(SUPERSEDES_PARAM, String(id));
  }
  return `${TIMELINE_ROOT}?${search.toString()}`;
}

/**
 * Map the retired new-memory page's query to the Timeline dialog URL. Every
 * `supersedes` value is kept verbatim, so the dialog validates it the same way.
 */
export function legacyNewMemoryRedirect(search: string): string {
  const legacy = new URLSearchParams(search);
  const next = new URLSearchParams();
  next.set(WRITE_MEMORY_PARAM, WRITE_MEMORY_VALUE);
  for (const value of legacy.getAll(SUPERSEDES_PARAM)) {
    next.append(SUPERSEDES_PARAM, value);
  }
  return `${TIMELINE_ROOT}?${next.toString()}`;
}

/** The dialog request carried by a Timeline query string, if any. */
export interface WriteMemoryRequest {
  /** The raw supersedes field text, comma-joined from repeated params. */
  readonly supersedes: string;
}

/** Read `?write=memory[&supersedes=…]`; null when the dialog is not requested. */
export function readWriteMemoryRequest(
  params: URLSearchParams,
): WriteMemoryRequest | null {
  if (params.get(WRITE_MEMORY_PARAM) !== WRITE_MEMORY_VALUE) {
    return null;
  }
  return { supersedes: params.getAll(SUPERSEDES_PARAM).join(", ") };
}

/** Remove the dialog request from a Timeline query, keeping everything else. */
export function clearWriteMemoryRequest(params: URLSearchParams): URLSearchParams {
  const next = new URLSearchParams(params);
  next.delete(WRITE_MEMORY_PARAM);
  next.delete(SUPERSEDES_PARAM);
  return next;
}

/**
 * Parse the retired `/library/memories` index and `/library/memories/new` (which
 * `LibraryPage` redirects to the Timeline), and `/library/memories/:id`. The reader keeps the raw id so an invalid id still
 * renders the "memory missing" state instead of silently redirecting.
 */
export function parseLibraryMemoryUrl(
  pathname: string,
): LibraryMemoryRoute | null {
  if (
    pathname !== LIBRARY_MEMORIES_ROOT &&
    !pathname.startsWith(`${LIBRARY_MEMORIES_ROOT}/`)
  ) {
    return null;
  }
  const tail = stripTrailingSlashes(pathname.slice(LIBRARY_MEMORIES_ROOT.length));
  if (tail === "") {
    return { kind: "index" };
  }
  const segments = tail.slice(1).split("/");
  if (segments.length !== 1 || segments[0] === "") {
    return null;
  }
  if (segments[0] === "new") {
    return { kind: "new" };
  }
  let rawId: string;
  try {
    rawId = decodeURIComponent(segments[0]);
  } catch {
    rawId = segments[0];
  }
  return { kind: "read", rawId };
}

/**
 * Map a legacy `/memory`, `/memory/new`, or `/memory/:id` URL to its Library
 * location, keeping the query string (including repeated `supersedes`). The
 * bare `/memory` index goes straight to the Timeline, where memories are
 * browsed. Returns null for any other pathname.
 */
export function legacyMemoryRedirect(
  pathname: string,
  search: string,
): string | null {
  if (
    pathname !== LEGACY_MEMORY_ROOT &&
    !pathname.startsWith(`${LEGACY_MEMORY_ROOT}/`)
  ) {
    return null;
  }
  const tail = stripTrailingSlashes(pathname.slice(LEGACY_MEMORY_ROOT.length));
  if (tail === "") {
    return MEMORIES_HOME_URL;
  }
  const query = search.startsWith("?") ? search.slice(1) : search;
  const suffix = query ? `?${query}` : "";
  return `${LIBRARY_MEMORIES_ROOT}${tail}${suffix}`;
}

/* --------------------------------------------------------------------------
   Shared with me: items other accounts shared read-only with this account.
   `/library/shared` lists them; `/library/shared/:shareId?path=/a/b` browses
   inside one share, with `path` relative to the shared root.
   -------------------------------------------------------------------------- */

export const LIBRARY_SHARED_ROOT = "/library/shared";

export type LibrarySharedRoute =
  | { readonly kind: "index" }
  | { readonly kind: "share"; readonly shareId: number };

/** Build the Shared with me URL, optionally inside one share and folder. */
export function librarySharedUrl(shareId?: number | null, path?: string | null): string {
  if (shareId === null || shareId === undefined) {
    return LIBRARY_SHARED_ROOT;
  }
  return withQuery(`${LIBRARY_SHARED_ROOT}/${encodeURIComponent(String(shareId))}`, {
    path: path && path !== "/" ? path : null,
  });
}

/** Parse `/library/shared` and `/library/shared/:shareId`; null otherwise. */
export function parseLibrarySharedUrl(pathname: string): LibrarySharedRoute | null {
  if (pathname !== LIBRARY_SHARED_ROOT && !pathname.startsWith(`${LIBRARY_SHARED_ROOT}/`)) {
    return null;
  }
  const tail = stripTrailingSlashes(pathname.slice(LIBRARY_SHARED_ROOT.length));
  if (tail === "") {
    return { kind: "index" };
  }
  const segments = tail.slice(1).split("/");
  if (segments.length !== 1 || !/^[1-9]\d{0,15}$/.test(segments[0])) {
    return null;
  }
  return { kind: "share", shareId: Number(segments[0]) };
}
