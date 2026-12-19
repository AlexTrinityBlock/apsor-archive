/**
 * Pure paper basket rules: URL and sort state, path math, and restore wording. Kept
 * React-free so the page, the entry page, and the tests share one source.
 */

export type TrashSort =
  | "deleted_at"
  | "name"
  | "original_location"
  | "size"
  | "type"
  | "modified_at";
export type TrashOrder = "asc" | "desc";

export const TRASH_SORTS: readonly TrashSort[] = [
  "name",
  "original_location",
  "deleted_at",
  "size",
  "type",
  "modified_at",
];

export const TRASH_ROOT = "/trash";
export const TRASH_SORT_STORAGE_KEY = "apsor:trash-sort";
/** Debounce for the name search box, in milliseconds. */
export const TRASH_SEARCH_DEBOUNCE_MS = 250;

export interface TrashSortState {
  readonly sort: TrashSort;
  readonly order: TrashOrder;
}

export const DEFAULT_TRASH_SORT: TrashSortState = { sort: "deleted_at", order: "desc" };

export interface TrashUrlState extends TrashSortState {
  readonly query: string;
  readonly focus: number | null;
}

export function isTrashSort(value: unknown): value is TrashSort {
  return typeof value === "string" && (TRASH_SORTS as readonly string[]).includes(value);
}

/** The direction a column starts in when it is first chosen. */
export function defaultOrderFor(sort: TrashSort): TrashOrder {
  return sort === "name" || sort === "original_location" || sort === "type" ? "asc" : "desc";
}

/** Choosing a header: the active column flips, another starts in its natural order. */
export function nextSort(current: TrashSortState, chosen: TrashSort): TrashSortState {
  if (current.sort === chosen) {
    return { sort: chosen, order: current.order === "asc" ? "desc" : "asc" };
  }
  return { sort: chosen, order: defaultOrderFor(chosen) };
}

/** `sort:order` as kept in localStorage; anything unreadable gives null. */
export function parseStoredSort(raw: string | null): TrashSortState | null {
  if (!raw) {
    return null;
  }
  const [sort, order] = raw.split(":");
  if (!isTrashSort(sort) || (order !== "asc" && order !== "desc")) {
    return null;
  }
  return { sort, order };
}

export function formatStoredSort(state: TrashSortState): string {
  return `${state.sort}:${state.order}`;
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

/**
 * Read the basket page state from its query string; the URL always wins and
 * the remembered sort fills in when the URL names none.
 */
export function readTrashUrl(
  params: URLSearchParams,
  fallback: TrashSortState = DEFAULT_TRASH_SORT,
): TrashUrlState {
  const rawSort = params.get("sort");
  const rawOrder = params.get("order");
  let sortState = fallback;
  if (isTrashSort(rawSort)) {
    sortState = {
      sort: rawSort,
      order: rawOrder === "asc" || rawOrder === "desc" ? rawOrder : defaultOrderFor(rawSort),
    };
  }
  return {
    ...sortState,
    query: (params.get("q") ?? "").trim(),
    focus: positiveInt(params.get("focus")),
  };
}

/** Build a basket URL, leaving unset parts out so links stay short. */
export function trashUrl(
  state: Partial<TrashSortState> & { readonly query?: string; readonly focus?: number | null } = {},
): string {
  const params = new URLSearchParams();
  if (state.sort) {
    params.set("sort", state.sort);
    params.set("order", state.order ?? defaultOrderFor(state.sort));
  }
  if (state.query) {
    params.set("q", state.query);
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
