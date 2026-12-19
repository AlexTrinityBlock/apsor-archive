import { useEffect, useMemo, useRef } from "react";
import { useInfiniteQuery, keepPreviousData } from "@tanstack/react-query";

import {
  getListTrashQueryKey,
  listTrash,
  useSearchTrash,
} from "../../generated-apis-types/trash/trash";
import { rowFromEntry, rowFromHit, sortRows, type TrashTableRow } from "../table-rows";
import type { TrashOrder, TrashSort } from "../trash-rules";

/** How many pages "Show in the paper basket" loads while looking for its entry. */
const FOCUS_PAGE_LIMIT = 40;

export interface TrashTableData {
  readonly rows: readonly TrashTableRow[];
  readonly isPending: boolean;
  readonly isSuccess: boolean;
  readonly error: unknown;
  readonly truncated: boolean;
  readonly hasNextPage: boolean;
  readonly isFetchingNextPage: boolean;
  readonly isFetchNextPageError: boolean;
  readonly pageCount: number;
  readonly fetchNextPage: () => void;
}

/**
 * The table's rows: the whole basket, 50 at a time and sorted by the server,
 * or, while a name is searched, the matches sorted here (the search is ranked
 * and capped, so there is nothing to page).
 */
export function useTrashTableData(
  state: { readonly sort: TrashSort; readonly order: TrashOrder; readonly query: string },
  searching: boolean,
): TrashTableData {
  const listParams = { view: "table", sort: state.sort, order: state.order } as const;
  const list = useInfiniteQuery({
    queryKey: [...getListTrashQueryKey(listParams), "pages"],
    queryFn: ({ pageParam }) => listTrash({ ...listParams, table_cursor: pageParam ?? undefined }),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.next_table_cursor ?? null,
    enabled: !searching,
    placeholderData: keepPreviousData,
  });
  const search = useSearchTrash(
    { q: state.query, path: "/" },
    { query: { enabled: searching } },
  );
  const listed = list.data?.pages;
  const listRows = useMemo(
    () => (listed ?? []).flatMap((page) => page.entries).map(rowFromEntry),
    [listed],
  );
  const hits = search.data?.hits;
  const searchRows = useMemo(
    () => sortRows((hits ?? []).map(rowFromHit), { sort: state.sort, order: state.order }),
    [hits, state.order, state.sort],
  );
  if (searching) {
    return {
      rows: searchRows,
      isPending: search.isPending,
      isSuccess: search.isSuccess,
      error: search.error,
      truncated: search.data?.truncated ?? false,
      hasNextPage: false,
      isFetchingNextPage: false,
      isFetchNextPageError: false,
      pageCount: 0,
      fetchNextPage: () => undefined,
    };
  }
  return {
    rows: listRows,
    isPending: list.isPending,
    isSuccess: list.isSuccess,
    error: list.error,
    truncated: false,
    hasNextPage: list.hasNextPage,
    isFetchingNextPage: list.isFetchingNextPage,
    isFetchNextPageError: list.isFetchNextPageError,
    pageCount: listed?.length ?? 0,
    fetchNextPage: () => void list.fetchNextPage(),
  };
}

/**
 * "Show in the paper basket" may point past the first 50: load pages until the
 * entry is there (or the list ends), so it can be scrolled to and marked.
 */
export function useLoadUntilFocused(
  data: TrashTableData,
  focus: number | null,
  focusLoaded: boolean,
): void {
  const { fetchNextPage, hasNextPage, isFetchingNextPage, isFetchNextPageError, pageCount } = data;
  useEffect(() => {
    if (
      focus !== null &&
      !focusLoaded &&
      hasNextPage &&
      !isFetchingNextPage &&
      !isFetchNextPageError &&
      pageCount < FOCUS_PAGE_LIMIT
    ) {
      fetchNextPage();
    }
  }, [fetchNextPage, focus, focusLoaded, hasNextPage, isFetchNextPageError, isFetchingNextPage, pageCount]);
}

/** Infinite scroll: a sentinel below the table loads the next page when it comes into view. */
export function useInfiniteSentinel(data: TrashTableData, rowCount: number) {
  const sentinel = useRef<HTMLDivElement>(null);
  const { fetchNextPage, hasNextPage, isFetchingNextPage, isFetchNextPageError } = data;
  useEffect(() => {
    const element = sentinel.current;
    if (!element || !hasNextPage || typeof IntersectionObserver === "undefined") {
      return;
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting) && !isFetchingNextPage && !isFetchNextPageError) {
        fetchNextPage();
      }
    });
    observer.observe(element);
    return () => observer.disconnect();
  }, [fetchNextPage, hasNextPage, isFetchNextPageError, isFetchingNextPage, rowCount]);
  return sentinel;
}
