/**
 * Pure paper basket rules: URL state, path math, and restore wording. Kept
 * React-free so the page, the entry page, and the tests share one source.
 */

export type TrashView = "location" | "recent";

export const TRASH_ROOT = "/trash";
export const TRASH_VIEW_STORAGE_KEY = "apsor:trash-view";
/** Debounce for the name search box, in milliseconds. */
export const TRASH_SEARCH_DEBOUNCE_MS = 250;

export interface TrashUrlState {
  readonly view: TrashView;
  readonly location: string;
  readonly query: string;
  readonly focus: number | null;
}

/** Normalize an original-location path: leading slash, no empty or dot segments. */
export function normalizeTrashPath(raw: string | null | undefined): string {
  if (!raw) {
    return "/";
  }
  const segments = raw
    .split("/")
    .map((segment) => segment.trim())
    .filter((segment) => segment.length > 0 && segment !== "." && segment !== "..");
  return segments.length === 0 ? "/" : `/${segments.join("/")}`;
}

function positiveInt(raw: string | null): number | null {
  if (!raw || !/^\d+$/.test(raw)) {
    return null;
  }
  const value = Number(raw);
  return Number.isSafeInteger(value) && value > 0 ? value : null;
}

/** Read the basket page state from its query string; the URL always wins. */
export function readTrashUrl(
  params: URLSearchParams,
  fallbackView: TrashView = "location",
): TrashUrlState {
  const rawView = params.get("view");
  const view: TrashView =
    rawView === "recent" || rawView === "location" ? rawView : fallbackView;
  return {
    view,
    location: normalizeTrashPath(params.get("loc")),
    query: (params.get("q") ?? "").trim(),
    focus: positiveInt(params.get("focus")),
  };
}

/** Build a basket URL, leaving defaults out so links stay short. */
export function trashUrl(state: Partial<TrashUrlState> = {}): string {
  const params = new URLSearchParams();
  if (state.query) {
    params.set("q", state.query);
  } else {
    if (state.view === "recent") {
      params.set("view", "recent");
    } else if (state.view === "location") {
      params.set("view", "location");
    }
    if (state.location && state.location !== "/" && state.view !== "recent") {
      params.set("loc", state.location);
    }
  }
  if (state.focus) {
    params.set("focus", String(state.focus));
  }
  const query = params.toString();
  return query ? `${TRASH_ROOT}?${query}` : TRASH_ROOT;
}

/** The page inside one deleted folder entry, optionally at a subfolder. */
export function trashEntryUrl(entryId: number, path = "/"): string {
  const normalized = normalizeTrashPath(path);
  const base = `${TRASH_ROOT}/e/${entryId}`;
  return normalized === "/" ? base : `${base}?path=${encodeURIComponent(normalized)}`;
}

export function baseName(path: string): string {
  const segments = path.split("/").filter(Boolean);
  return segments[segments.length - 1] ?? "/";
}

export function parentPath(path: string): string {
  const segments = path.split("/").filter(Boolean);
  return segments.length <= 1 ? "/" : `/${segments.slice(0, -1).join("/")}`;
}

export interface TrashCrumb {
  readonly name: string;
  readonly path: string;
}

/** Breadcrumb segments below the root, each with the path it opens. */
export function trashCrumbs(path: string): TrashCrumb[] {
  const segments = normalizeTrashPath(path).split("/").filter(Boolean);
  return segments.map((name, index) => ({
    name,
    path: `/${segments.slice(0, index + 1).join("/")}`,
  }));
}

/**
 * Keep the first and last segments of a long path and elide the middle, so a
 * row's original location stays readable on one line.
 */
export function middleTruncatePath(path: string, maxChars = 48): string {
  if (path.length <= maxChars) {
    return path;
  }
  const segments = path.split("/").filter(Boolean);
  if (segments.length <= 2) {
    return `${path.slice(0, Math.max(1, maxChars - 1))}…`;
  }
  const first = segments[0];
  const last = segments[segments.length - 1];
  const shortened = `/${first}/…/${last}`;
  return shortened.length <= maxChars ? shortened : `/…/${last}`;
}

export interface RestoreOutcome {
  readonly kind?: "file" | "folder";
  readonly name: string;
  readonly original_path: string;
  readonly restored_path: string;
  readonly renamed: boolean;
  readonly renamed_files?: number;
  readonly folders_recreated: boolean;
}

export type RestoreMessageKey =
  | "trash.toast.restored"
  | "trash.toast.restoredRenamed"
  | "trash.toast.restoredMerged";

export interface RestoreMessage {
  readonly key: RestoreMessageKey;
  readonly values: Readonly<Record<string, string>>;
  readonly foldersRecreated: boolean;
  /** True when anything came back under a "(restored)" name. */
  readonly renamed: boolean;
}

/** The folder a path sits in, with the archive root named for people. */
export function folderLabel(path: string, rootLabel: string): string {
  const folderPath = parentPath(path);
  return folderPath === "/" ? rootLabel : folderPath;
}

/**
 * Which toast tells the person where a restored item landed. A folder merges
 * into a folder already at its path; then only the files whose names were
 * taken come back renamed, and the toast says how many.
 */
export function restoreMessage(
  result: RestoreOutcome,
  rootLabel: string,
  formatCount: (value: number) => string = String,
): RestoreMessage {
  const folder = folderLabel(result.restored_path, rootLabel);
  const renamedFiles = result.renamed_files ?? 0;
  if (result.kind === "folder" && result.restored_path === result.original_path) {
    if (renamedFiles > 0) {
      return {
        key: "trash.toast.restoredMerged",
        values: { folder, name: result.name, count: formatCount(renamedFiles) },
        foldersRecreated: result.folders_recreated,
        renamed: true,
      };
    }
    return {
      key: "trash.toast.restored",
      values: { folder, name: result.name },
      foldersRecreated: result.folders_recreated,
      renamed: false,
    };
  }
  if (result.renamed) {
    return {
      key: "trash.toast.restoredRenamed",
      values: { folder, name: result.name, newName: baseName(result.restored_path) },
      foldersRecreated: result.folders_recreated,
      renamed: true,
    };
  }
  return {
    key: "trash.toast.restored",
    values: { folder, name: result.name },
    foldersRecreated: result.folders_recreated,
    renamed: false,
  };
}

export { isArchiveViewQueryKey, isTrashQueryKey } from "../../lib/archive-query-keys";
