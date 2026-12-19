import type { QueryClient } from "@tanstack/react-query";

/**
 * Query-key predicates for what a move to the paper basket, a restore, or a
 * permanent delete changes. Shared by the basket, the File library, and the
 * chat (the librarian's `trash` tool), which may not import each other.
 */

/** True when a query key belongs to the paper basket API. */
export function isTrashQueryKey(key: readonly unknown[]): boolean {
  const head = key[0];
  return typeof head === "string" && head.startsWith("/api/v1/trash");
}

const ARCHIVE_VIEW_PREFIXES = [
  "/api/v1/paths",
  "/api/v1/stats",
  "/api/v1/timeline",
  "/api/v1/search",
  "/api/v1/files/",
] as const;

/**
 * True when a query key shows something a restore or a permanent delete
 * changes: the Library tree, stats, timeline, search, and any one file (its
 * detail, chunks, versions), so a restored file no longer reads "In the paper
 * basket".
 */
export function isArchiveViewQueryKey(key: readonly unknown[]): boolean {
  const head = key[0];
  return typeof head === "string" && ARCHIVE_VIEW_PREFIXES.some((prefix) => head.startsWith(prefix));
}

/** Refresh the basket and every Library view after the basket changed. */
export function invalidateAfterTrashChange(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({
    predicate: (query) =>
      isTrashQueryKey(query.queryKey) || isArchiveViewQueryKey(query.queryKey),
  });
}

/**
 * Refresh every Library view after the librarian moved a file or folder: the
 * tree, folder listings, search, the timeline, and any open file (its path).
 * A move never changes the paper basket.
 */
export function invalidateAfterMove(queryClient: QueryClient): void {
  invalidateArchiveViews(queryClient);
}

/**
 * Refresh every Library view (tree, folder listings, stats, search, timeline,
 * any open file). The chat's `download_url` card calls it when a new file was
 * saved and again when it finished indexing.
 */
export function invalidateArchiveViews(queryClient: QueryClient): void {
  void queryClient.invalidateQueries({
    predicate: (query) => isArchiveViewQueryKey(query.queryKey),
  });
}
