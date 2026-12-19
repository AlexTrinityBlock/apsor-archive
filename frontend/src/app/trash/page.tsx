import { useCallback, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";

import { EmptyState } from "../component/EmptyState";
import { Icon } from "../component/Icon";
import { PageHeader } from "../component/PageHeader";
import { QueryState } from "../component/QueryState";
import { Button } from "../component/Button";
import { useGetTrashTotals } from "../generated-apis-types/trash/trash";
import { useI18n } from "../i18n";
import { CleanupNotices } from "./component/CleanupNotices";
import { EmptyBasketDialog } from "./component/EmptyBasketDialog";
import { TrashDialogs } from "./component/TrashDialogs";
import { TrashTable, type TrashTableActions } from "./component/TrashTable";
import { TrashToolbar } from "./component/TrashToolbar";
import { useFocusEntry, useSearchDraft } from "./hook/useTrashPageUrl";
import { restoreKey, useTrashRestore } from "./hook/useTrashRestore";
import {
  useInfiniteSentinel,
  useLoadUntilFocused,
  useTrashTableData,
} from "./hook/useTrashTableData";
import { clickRow, EMPTY_SELECTION, pruneSelection, type Selection } from "./selection";
import { insideOpenPath, type TrashTableRow } from "./table-rows";
import {
  DEFAULT_TRASH_SORT,
  formatStoredSort,
  nextSort,
  parseStoredSort,
  readTrashUrl,
  trashEntryUrl,
  trashUrl,
  TRASH_SORT_STORAGE_KEY,
  type TrashSort,
  type TrashSortState,
} from "./trash-rules";
import "./trash.css";

function storedSort(): TrashSortState {
  try {
    return parseStoredSort(window.localStorage.getItem(TRASH_SORT_STORAGE_KEY)) ?? DEFAULT_TRASH_SORT;
  } catch {
    return DEFAULT_TRASH_SORT;
  }
}

function rememberSort(sort: TrashSortState): void {
  try {
    window.localStorage.setItem(TRASH_SORT_STORAGE_KEY, formatStoredSort(sort));
  } catch {
    // Storage may be unavailable; the URL still carries the choice.
  }
}

interface StatusInput {
  readonly selected: number;
  readonly searching: boolean;
  readonly searched: boolean;
  readonly matches: number;
  readonly basketTotals: { readonly entries: number; readonly size_bytes: number } | null;
  readonly t: ReturnType<typeof useI18n>["t"];
  readonly tp: ReturnType<typeof useI18n>["tp"];
  readonly formatNumber: (value: number) => string;
  readonly formatBytes: (value: number) => string;
}

/** The toolbar's status text: the selection, else the match count, else the whole basket. */
function statusLine(input: StatusInput): string | null {
  const { t, tp, formatNumber, formatBytes } = input;
  if (input.selected > 0) {
    return tp("trash.toolbar.selected", input.selected);
  }
  if (input.searching) {
    return input.searched ? t("trash.search.count", { count: formatNumber(input.matches) }) : null;
  }
  if (input.basketTotals) {
    return t("trash.page.totals", {
      count: formatNumber(input.basketTotals.entries),
      size: formatBytes(input.basketTotals.size_bytes),
    });
  }
  return null;
}

/**
 * The paper basket: everything set aside from the File library as one
 * sortable details table (the Windows Recycle Bin), with a name search.
 * Nothing here is ever deleted automatically; Delete forever and Empty are the
 * person's own steps.
 */
export function TrashPage() {
  const { t, tp, formatNumber, formatBytes } = useI18n();
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
  const [remembered] = useState(storedSort);
  const state = useMemo(() => readTrashUrl(params, remembered), [params, remembered]);
  const [draft, setDraft] = useSearchDraft(state.query, setParams);
  const [emptying, setEmptying] = useState(false);
  const [rawSelection, setSelection] = useState<Selection>(EMPTY_SELECTION);
  const [properties, setProperties] = useState<TrashTableRow | null>(null);
  const [erasing, setErasing] = useState<readonly TrashTableRow[] | null>(null);
  const restore = useTrashRestore();
  const totals = useGetTrashTotals();
  const basketTotals = totals.data ?? null;
  const basketEmpty = basketTotals !== null && basketTotals.entries === 0;
  const searching = state.query.length > 0;

  const data = useTrashTableData(state, searching);
  const { rows } = data;
  const order = useMemo(() => rows.filter((row) => row.selectable).map((row) => row.key), [rows]);

  // Rows leave the table when restored, erased, or filtered out: so does their selection.
  const selection = useMemo(() => pruneSelection(rawSelection, order), [rawSelection, order]);
  const selectedRows = useMemo(
    () => rows.filter((row) => selection.keys.has(row.key) && row.selectable),
    [rows, selection],
  );

  const changeSort = useCallback(
    (next: TrashSortState) => {
      rememberSort(next);
      setParams(
        (current) => {
          const updated = new URLSearchParams(current);
          updated.set("sort", next.sort);
          updated.set("order", next.order);
          return updated;
        },
        { replace: true },
      );
    },
    [setParams],
  );

  const focus = searching ? null : state.focus;
  const focusLoaded = focus !== null && rows.some((row) => row.key === String(focus));
  const onFound = useCallback(
    (id: number) => {
      setSelection(clickRow(EMPTY_SELECTION, order, String(id)));
      document.getElementById(`trash-entry-${id}`)?.focus({ preventScroll: true });
    },
    [order],
  );
  useFocusEntry(focus, focusLoaded, setParams, onFound);
  useLoadUntilFocused(data, focus, focusLoaded);
  const sentinel = useInfiniteSentinel(data, rows.length);

  const restoreRows = useCallback(
    (targets: readonly TrashTableRow[]) => {
      const entries = targets.filter((row) => row.selectable);
      if (entries.length === 1) {
        const [only] = entries;
        void restore.restore({ kind: "entry", id: only.entry.id, name: only.name });
      } else if (entries.length > 1) {
        void restore.restoreMany(entries.map((row) => ({ id: row.entry.id, name: row.name })));
      }
    },
    [restore],
  );

  const actions: TrashTableActions = {
    onOpen: (row) => {
      if (row.inside) {
        navigate(trashEntryUrl(row.entry.id, insideOpenPath(row)));
      } else if (row.kind === "folder") {
        navigate(trashEntryUrl(row.entry.id));
      } else {
        setProperties(row);
      }
    },
    onRestore: restoreRows,
    onDeleteForever: (targets) => {
      const entries = targets.filter((row) => row.selectable);
      if (entries.length > 0) {
        setErasing(entries);
      }
    },
    onProperties: setProperties,
    onShowInTable: (row) => navigate(trashUrl({ focus: row.entry.id })),
    onRetry: (row) => restoreRows([row]),
  };

  const busy = selectedRows.some((row) =>
    restore.pendingKeys.has(restoreKey({ kind: "entry", id: row.entry.id })),
  );

  const status = statusLine({
    selected: selectedRows.length,
    searching,
    searched: data.isSuccess,
    matches: rows.length,
    basketTotals,
    t,
    tp,
    formatNumber,
    formatBytes,
  });

  const current: TrashSortState = { sort: state.sort, order: state.order };
  const showBasket = !basketEmpty || searching;
  const searchNote = data.truncated
    ? `${t("trash.search.truncated", { count: formatNumber(rows.length) })} `
    : "";

  return (
    <div className="content-container trash-page">
      <PageHeader
        eyebrow={t("trash.page.eyebrow")}
        title={t("trash.page.title")}
        description={t("trash.page.description")}
      />

      <CleanupNotices />

      {showBasket ? (
        <>
          <p className="trash-note">
            <Icon name="info" size={14} />
            <span>{t("trash.page.note")}</span>
          </p>
          <TrashToolbar
            selectedCount={selectedRows.length}
            restoreDisabled={selectedRows.length === 0 || busy}
            emptyDisabled={basketEmpty}
            status={status}
            draft={draft}
            onDraft={setDraft}
            onRestoreSelected={() => restoreRows(selectedRows)}
            onEmpty={() => setEmptying(true)}
          />
          {searching ? (
            <p className="trash-note" role="status">
              <Icon name="info" size={14} />
              <span>
                {searchNote}
                {t("trash.search.sortNote")}
              </span>
            </p>
          ) : null}
          <QueryState loading={false} error={data.error} loadingLabel={t("trash.page.loading")}>
            <TrashTable
              rows={rows}
              loading={data.isPending}
              searching={searching}
              query={state.query}
              sort={current}
              onSort={(chosen: TrashSort) => changeSort(nextSort(current, chosen))}
              onReverse={() =>
                changeSort({ sort: state.sort, order: state.order === "asc" ? "desc" : "asc" })
              }
              selection={selection}
              onSelection={setSelection}
              highlightedKey={focusLoaded ? String(focus) : null}
              rowState={(row) => {
                const key = restoreKey({ kind: "entry", id: row.entry.id });
                return {
                  busy: row.selectable && restore.pendingKeys.has(key),
                  error: row.selectable ? restore.errors[key] : undefined,
                };
              }}
              hasMore={data.hasNextPage}
              onNeedMore={data.fetchNextPage}
              empty={
                searching ? (
                  <div className="trash-no-match">
                    <p>{t("trash.search.none", { q: state.query })}</p>
                    <p className="trash-muted">{t("trash.search.hint")}</p>
                    <button
                      type="button"
                      className="trash-text-button"
                      onClick={() => setDraft("")}
                    >
                      {t("trash.search.clear")}
                    </button>
                  </div>
                ) : null
              }
              actions={actions}
            />
          </QueryState>
          {data.hasNextPage ? (
            <div className="trash-more" ref={sentinel}>
              <Button
                variant="secondary"
                size="sm"
                onClick={data.fetchNextPage}
                disabled={data.isFetchingNextPage}
              >
                {data.isFetchingNextPage ? t("trash.more.loading") : t("trash.more.show")}
              </Button>
              {data.isFetchNextPageError ? (
                <p className="trash-row__error" role="alert">
                  {t("trash.more.error")}
                </p>
              ) : null}
            </div>
          ) : null}
        </>
      ) : (
        <EmptyState
          icon="paperBasket"
          title={t("trash.empty.title")}
          description={t("trash.empty.description")}
        />
      )}

      {emptying ? (
        <EmptyBasketDialog
          onClose={() => setEmptying(false)}
          onEmptied={() => {
            setEmptying(false);
            setSelection(EMPTY_SELECTION);
            navigate(trashUrl(), { replace: true });
          }}
        />
      ) : null}
      <TrashDialogs
        properties={properties}
        erasing={erasing}
        onCloseProperties={() => setProperties(null)}
        onCloseErasing={() => setErasing(null)}
      />
    </div>
  );
}
