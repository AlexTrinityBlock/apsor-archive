import {
  Fragment,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type MouseEvent,
  type PointerEvent,
  type ReactNode,
} from "react";

import { Icon } from "../../component/Icon";
import { localizeSystemPath } from "../../component/system-folder";
import { useI18n } from "../../i18n";
import { highlightTerms } from "../../../lib/highlight";
import { useNarrow } from "../hook/useNarrow";
import {
  clearSelection,
  clickRow,
  moveTo,
  selectAll,
  selectForContext,
  toggleRow,
  type Selection,
} from "../selection";
import type { TrashTableRow } from "../table-rows";
import {
  TRASH_SORTS,
  type TrashSort,
  type TrashSortState,
} from "../trash-rules";
import { TrashContextMenu, type TrashMenuTarget } from "./TrashContextMenu";
import { useItemTypeLabel } from "./TrashPropertiesDialog";

const LONG_PRESS_MS = 500;
const LONG_PRESS_SLOP_PX = 8;
const PAGE_STEP = 10;
const COLUMN_COUNT = 8;
const SKELETON_ROWS = 6;

const SORT_LABEL_KEYS = {
  name: "trash.table.colName",
  original_location: "trash.table.colLocation",
  deleted_at: "trash.table.colDeleted",
  size: "trash.table.colSize",
  type: "trash.table.colType",
  modified_at: "trash.table.colModified",
} as const satisfies Record<TrashSort, string>;

export interface TrashRowState {
  readonly busy: boolean;
  readonly error: string | undefined;
}

export interface TrashTableActions {
  readonly onOpen: (row: TrashTableRow) => void;
  readonly onRestore: (rows: readonly TrashTableRow[]) => void;
  readonly onDeleteForever: (rows: readonly TrashTableRow[]) => void;
  readonly onProperties: (row: TrashTableRow) => void;
  readonly onShowInTable: (row: TrashTableRow) => void;
  readonly onRetry: (row: TrashTableRow) => void;
}

interface TrashTableProps {
  readonly rows: readonly TrashTableRow[];
  readonly loading: boolean;
  readonly searching: boolean;
  readonly query: string;
  readonly sort: TrashSortState;
  readonly onSort: (sort: TrashSort) => void;
  readonly onReverse: () => void;
  readonly selection: Selection;
  readonly onSelection: (next: Selection) => void;
  readonly highlightedKey: string | null;
  readonly rowState: (row: TrashTableRow) => TrashRowState;
  readonly hasMore: boolean;
  /** Asks for the next page when the arrow keys run off the loaded rows. */
  readonly onNeedMore: () => void;
  /** Shown as the only row when there are no rows. */
  readonly empty: ReactNode;
  readonly actions: TrashTableActions;
}

function hasCtrl(event: { ctrlKey: boolean; metaKey: boolean }): boolean {
  return event.ctrlKey || event.metaKey;
}

/**
 * The paper basket as a Windows Recycle Bin details table: sortable headers,
 * Windows-style selection, a context menu, and cards on a phone. Selection and
 * sorting are controlled by the page; this component owns focus, the menu, and
 * the touch gestures.
 */
export function TrashTable({
  rows,
  loading,
  searching,
  query,
  sort,
  onSort,
  onReverse,
  selection,
  onSelection,
  highlightedKey,
  rowState,
  hasMore,
  onNeedMore,
  empty,
  actions,
}: TrashTableProps) {
  const { t, formatDateTime, formatBytes, formatNumber } = useI18n();
  const typeLabel = useItemTypeLabel();
  const narrow = useNarrow();
  const rowRefs = useRef(new Map<string, HTMLTableRowElement>());
  const selectAllRef = useRef<HTMLInputElement>(null);
  const longPress = useRef<{ timer: number; x: number; y: number } | null>(null);
  const longPressed = useRef(false);
  const pendingNext = useRef<string | null>(null);
  const [focusKey, setFocusKey] = useState<string | null>(null);
  const [menu, setMenu] = useState<TrashMenuTarget | null>(null);
  const [announcement, setAnnouncement] = useState("");

  const order = useMemo(() => rows.filter((row) => row.selectable).map((row) => row.key), [rows]);
  const rowsByKey = useMemo(() => new Map(rows.map((row) => [row.key, row] as const)), [rows]);
  const tabStop = focusKey !== null && rowsByKey.has(focusKey) ? focusKey : (rows[0]?.key ?? null);
  const selectedCount = selection.keys.size;
  const allSelected = order.length > 0 && order.every((key) => selection.keys.has(key));

  useEffect(() => {
    if (selectAllRef.current) {
      selectAllRef.current.indeterminate = selectedCount > 0 && !allSelected;
    }
  }, [allSelected, selectedCount]);

  const announced = useRef(selectedCount);
  useEffect(() => {
    if (announced.current !== selectedCount) {
      announced.current = selectedCount;
      setAnnouncement(t("trash.a11y.selected", { count: formatNumber(selectedCount) }));
    }
  }, [formatNumber, selectedCount, t]);

  const sortLabel = (column: TrashSort) => t(SORT_LABEL_KEYS[column]);

  const sortAnnounced = useRef(false);
  useEffect(() => {
    if (!sortAnnounced.current) {
      sortAnnounced.current = true;
      return;
    }
    setAnnouncement(
      t(sort.order === "asc" ? "trash.table.sortedAscending" : "trash.table.sortedDescending", {
        column: t(SORT_LABEL_KEYS[sort.sort]),
      }),
    );
  }, [sort.order, sort.sort, t]);

  const focusRow = useCallback((key: string) => {
    setFocusKey(key);
    rowRefs.current.get(key)?.focus();
  }, []);

  // ArrowDown past the last loaded row asked for another page; land on its
  // first new row once it arrives.
  useEffect(() => {
    const from = pendingNext.current;
    if (from === null) {
      return;
    }
    const index = rows.findIndex((row) => row.key === from);
    const next = index >= 0 ? rows[index + 1] : undefined;
    if (next) {
      pendingNext.current = null;
      focusRow(next.key);
      if (next.selectable) {
        onSelection(moveTo(selection, order, next.key));
      }
    } else if (!hasMore) {
      pendingNext.current = null;
    }
  }, [focusRow, hasMore, onSelection, order, rows, selection]);

  const rowsForMenu = (row: TrashTableRow, next: Selection): TrashTableRow[] => {
    if (!row.selectable) {
      return [row];
    }
    return rows.filter((candidate) => next.keys.has(candidate.key));
  };

  const openMenu = (row: TrashTableRow, x: number, y: number, returnFocus: HTMLElement | null) => {
    const next = row.selectable ? selectForContext(selection, row.key) : selection;
    if (row.selectable && next !== selection) {
      onSelection(next);
    }
    setFocusKey(row.key);
    setMenu({ x, y, rows: rowsForMenu(row, next), returnFocus });
  };

  const openMenuBelow = (row: TrashTableRow, anchor: HTMLElement, returnFocus: HTMLElement) => {
    const rect = anchor.getBoundingClientRect();
    openMenu(row, rect.left, rect.bottom, returnFocus);
  };

  const targetsFor = (row: TrashTableRow): TrashTableRow[] =>
    row.selectable && selection.keys.has(row.key)
      ? rows.filter((candidate) => selection.keys.has(candidate.key))
      : [row];

  const cancelLongPress = () => {
    if (longPress.current !== null) {
      window.clearTimeout(longPress.current.timer);
      longPress.current = null;
    }
  };
  useEffect(() => cancelLongPress, []);

  const handlePointerDown = (row: TrashTableRow, event: PointerEvent<HTMLTableRowElement>) => {
    if (event.pointerType !== "touch") {
      return;
    }
    cancelLongPress();
    const { clientX, clientY } = event;
    const element = event.currentTarget;
    const timer = window.setTimeout(() => {
      longPress.current = null;
      longPressed.current = true;
      openMenu(row, clientX, clientY, element);
    }, LONG_PRESS_MS);
    longPress.current = { timer, x: clientX, y: clientY };
  };

  const handlePointerMove = (event: PointerEvent<HTMLTableRowElement>) => {
    const pending = longPress.current;
    if (
      pending !== null &&
      Math.hypot(event.clientX - pending.x, event.clientY - pending.y) > LONG_PRESS_SLOP_PX
    ) {
      cancelLongPress();
    }
  };

  const handleRowClick = (row: TrashTableRow, event: MouseEvent<HTMLTableRowElement>) => {
    if (longPressed.current) {
      longPressed.current = false;
      return;
    }
    if (narrow) {
      actions.onOpen(row);
      return;
    }
    setFocusKey(row.key);
    if (row.selectable) {
      onSelection(clickRow(selection, order, row.key, { ctrl: hasCtrl(event), shift: event.shiftKey }));
    }
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLElement>) => {
    const target = event.target as HTMLElement;
    if (!event.currentTarget.contains(target) || event.defaultPrevented) {
      return;
    }
    if (hasCtrl(event) && event.key.toLowerCase() === "a") {
      event.preventDefault();
      onSelection(selectAll(order, tabStop));
      return;
    }
    const rowEl = target.closest<HTMLTableRowElement>("tr[data-row-key]");
    const key = rowEl?.dataset.rowKey ?? null;
    const row = key === null ? undefined : rowsByKey.get(key);
    if (!row || !rowEl) {
      return;
    }
    if (target.closest("[data-more]")) {
      if (event.key === "ArrowLeft" || event.key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        rowEl.focus();
      }
      return;
    }
    if (target !== rowEl) {
      return;
    }
    const index = rows.findIndex((candidate) => candidate.key === row.key);
    const move = (to: number | "first" | "last") => {
      event.preventDefault();
      let nextIndex: number;
      if (to === "first") {
        nextIndex = 0;
      } else if (to === "last") {
        nextIndex = rows.length - 1;
      } else {
        nextIndex = index + to;
      }
      if (nextIndex >= rows.length && hasMore) {
        pendingNext.current = row.key;
        onNeedMore();
        return;
      }
      const next = rows[Math.max(0, Math.min(rows.length - 1, nextIndex))];
      if (!next) {
        return;
      }
      focusRow(next.key);
      if (next.selectable) {
        onSelection(moveTo(selection, order, next.key, { ctrl: hasCtrl(event), shift: event.shiftKey }));
      }
    };
    switch (event.key) {
      case "ArrowDown":
        move(1);
        break;
      case "ArrowUp":
        move(-1);
        break;
      case "PageDown":
        move(PAGE_STEP);
        break;
      case "PageUp":
        move(-PAGE_STEP);
        break;
      case "Home":
        move("first");
        break;
      case "End":
        move("last");
        break;
      case "ArrowRight":
        event.preventDefault();
        rowEl.querySelector<HTMLElement>("[data-more]")?.focus();
        break;
      case " ":
        event.preventDefault();
        if (row.selectable) {
          onSelection(toggleRow(selection, row.key));
        }
        break;
      case "Enter":
        event.preventDefault();
        if (event.altKey && !row.inside) {
          actions.onProperties(row);
        } else {
          actions.onOpen(row);
        }
        break;
      case "Delete":
        event.preventDefault();
        if (row.selectable) {
          actions.onDeleteForever(targetsFor(row));
        }
        break;
      case "Escape":
        if (selectedCount > 0) {
          event.preventDefault();
          onSelection(clearSelection(selection));
        }
        break;
      case "ContextMenu":
        event.preventDefault();
        openMenuBelow(row, rowEl, rowEl);
        break;
      case "F10":
        if (event.shiftKey) {
          event.preventDefault();
          openMenuBelow(row, rowEl, rowEl);
        }
        break;
      default:
        break;
    }
  };

  const toggleAll = () => onSelection(allSelected ? clearSelection(selection) : selectAll(order, tabStop));

  const header = (column: TrashSort, className: string) => {
    const active = sort.sort === column;
    const ariaSort = sort.order === "asc" ? "ascending" : "descending";
    const label = sortLabel(column);
    return (
      <th
        scope="col"
        className={`trash-table-th ${className}${active ? " is-sorted" : ""}`}
        aria-sort={active ? ariaSort : undefined}
      >
        <button
          type="button"
          className="trash-table-sort-btn"
          title={t("trash.table.sortBy", { column: label })}
          onClick={() => onSort(column)}
        >
          <span className="trash-table-sort-btn__label">{label}</span>
          <span className="trash-table-glyph" aria-hidden="true">
            {active && sort.order === "desc" ? "▼" : "▲"}
          </span>
        </button>
      </th>
    );
  };

  const renderRow = (row: TrashTableRow, position: number) => {
    const state = rowState(row);
    const selected = selection.keys.has(row.key);
    const folder = row.kind === "folder";
    const type = typeLabel(row);
    const deleted = formatDateTime(row.deletedAt);
    const modified = row.modifiedAt ? formatDateTime(row.modifiedAt) : t("trash.table.noDate");
    const size = formatBytes(row.sizeBytes);
    const className = [
      "trash-table-row",
      selected ? "is-selected" : null,
      highlightedKey === row.key ? "is-highlighted" : null,
      state.busy ? "is-busy" : null,
    ]
      .filter(Boolean)
      .join(" ");
    return (
      <Fragment key={row.key}>
        <tr
          id={row.selectable ? `trash-entry-${row.entry.id}` : undefined}
          ref={(element) => {
            if (element) {
              rowRefs.current.set(row.key, element);
            } else {
              rowRefs.current.delete(row.key);
            }
          }}
          className={className}
          data-row-key={row.key}
          role="row"
          aria-rowindex={position + 2}
          aria-selected={row.selectable ? selected : undefined}
          aria-busy={state.busy || undefined}
          tabIndex={row.key === tabStop ? 0 : -1}
          onFocus={(event) => {
            if (event.target === event.currentTarget) {
              setFocusKey(row.key);
            }
          }}
          onClick={(event) => handleRowClick(row, event)}
          onDoubleClick={() => {
            if (!narrow) {
              actions.onOpen(row);
            }
          }}
          onContextMenu={(event) => {
            event.preventDefault();
            cancelLongPress();
            openMenu(row, event.clientX, event.clientY, event.currentTarget);
          }}
          onPointerDown={(event) => handlePointerDown(row, event)}
          onPointerMove={handlePointerMove}
          onPointerUp={cancelLongPress}
          onPointerCancel={cancelLongPress}
        >
          <td className="trash-table-cell trash-table-cell--select" role="gridcell">
            {row.selectable ? (
              <label
                className="trash-table-check"
                onClick={(event) => event.stopPropagation()}
                onDoubleClick={(event) => event.stopPropagation()}
              >
                <input
                  type="checkbox"
                  tabIndex={-1}
                  checked={selected}
                  aria-label={t("trash.table.selectRow", { name: row.name })}
                  onChange={() => {
                    setFocusKey(row.key);
                    onSelection(toggleRow(selection, row.key));
                  }}
                />
                <span className="trash-table-check__box" aria-hidden="true">
                  <Icon name="check" size={12} />
                </span>
              </label>
            ) : null}
          </td>
          <td className="trash-table-cell trash-table-cell--name" role="gridcell">
            <span className="trash-table-name" title={row.name}>
              <span
                className={folder ? "trash-table-name__icon is-folder" : "trash-table-name__icon"}
                aria-hidden="true"
              >
                <Icon name={folder ? "folder" : "file"} size={18} />
              </span>
              <span className="trash-table-name__text">
                {query ? highlightTerms(row.name, query) : row.name}
              </span>
            </span>
          </td>
          <td
            className="trash-table-cell trash-table-cell--location"
            role="gridcell"
            title={localizeSystemPath(row.location, t)}
          >
            {localizeSystemPath(row.location, t)}
          </td>
          <td className="trash-table-cell trash-table-cell--date" role="gridcell">
            <time dateTime={row.deletedAt} title={deleted}>
              {deleted}
            </time>
          </td>
          <td className="trash-table-cell trash-table-cell--size" role="gridcell">
            {size}
          </td>
          <td className="trash-table-cell trash-table-cell--type" role="gridcell" title={type}>
            {type}
          </td>
          <td className="trash-table-cell trash-table-cell--modified" role="gridcell">
            {row.modifiedAt ? (
              <time dateTime={row.modifiedAt} title={modified}>
                {modified}
              </time>
            ) : (
              modified
            )}
          </td>
          <td className="trash-table-cell trash-table-cell--summary" aria-hidden="true">
            {[deleted, size, type].join(" · ")}
          </td>
          <td className="trash-table-cell trash-table-cell--actions" role="gridcell">
            <button
              type="button"
              className="trash-table-more"
              data-more
              tabIndex={-1}
              aria-haspopup="menu"
              aria-expanded={menu?.rows.some((candidate) => candidate.key === row.key) || undefined}
              aria-label={t("trash.row.more", { name: row.name })}
              onClick={(event) => {
                event.stopPropagation();
                openMenuBelow(row, event.currentTarget, event.currentTarget);
              }}
              onDoubleClick={(event) => event.stopPropagation()}
            >
              <Icon name="more" size={16} />
            </button>
          </td>
        </tr>
        {state.error ? (
          <tr className="trash-table-error" role="row">
            <td colSpan={COLUMN_COUNT} role="gridcell">
              <p role="alert">
                <Icon name="info" size={13} />
                <span>{state.error}</span>
                <button
                  type="button"
                  className="trash-text-button"
                  onClick={() => actions.onRetry(row)}
                >
                  {t("trash.row.tryAgain")}
                </button>
              </p>
            </td>
          </tr>
        ) : null}
      </Fragment>
    );
  };

  let body: ReactNode;
  if (loading) {
    body = Array.from({ length: SKELETON_ROWS }, (_, index) => (
      <tr key={index} className="trash-table-skeleton" role="row">
        <td colSpan={COLUMN_COUNT} role="gridcell">
          <span className="visually-hidden">{t("trash.table.skeleton")}</span>
          <span className="trash-table-skeleton__bar" aria-hidden="true" />
        </td>
      </tr>
    ));
  } else if (rows.length === 0) {
    body = (
      <tr role="row" className="trash-table-empty">
        <td colSpan={COLUMN_COUNT} role="gridcell">
          {empty}
        </td>
      </tr>
    );
  } else {
    body = rows.map((row, index) => renderRow(row, index));
  }

  const sortDirectionGlyph = sort.order === "asc" ? "▲" : "▼";

  return (
    <div className="trash-table-wrap" onKeyDown={handleKeyDown}>
      <p id="trash-table-shortcuts" className="visually-hidden">
        {t("trash.a11y.shortcuts")}
      </p>
      <p className="visually-hidden" role="status" aria-live="polite">
        {announcement}
      </p>
      <div className="trash-table-mobilebar">
        <label className="trash-table-check">
          <input
            type="checkbox"
            checked={allSelected}
            disabled={order.length === 0}
            aria-label={t("trash.table.selectAll")}
            onChange={toggleAll}
          />
          <span className="trash-table-check__box" aria-hidden="true">
            <Icon name="check" size={12} />
          </span>
        </label>
        <label className="trash-table-sort">
          <span className="visually-hidden">{t("trash.table.sortLabel")}</span>
          <select
            className="trash-table-sort__select"
            value={sort.sort}
            onChange={(event) => {
              const chosen = TRASH_SORTS.find((column) => column === event.target.value);
              if (chosen) {
                onSort(chosen);
              }
            }}
          >
            {TRASH_SORTS.map((column) => (
              <option key={column} value={column}>
                {sortLabel(column)}
              </option>
            ))}
          </select>
        </label>
        <button
          type="button"
          className="trash-table-reverse"
          aria-label={t("trash.table.reverse")}
          title={t("trash.table.reverse")}
          onClick={onReverse}
        >
          <span aria-hidden="true">{sortDirectionGlyph}</span>
        </button>
      </div>
      <table
        className="trash-table"
        role="grid"
        aria-multiselectable="true"
        aria-rowcount={rows.length + 1}
        aria-label={t("trash.page.listLabel")}
        aria-describedby="trash-table-shortcuts"
        aria-busy={loading || undefined}
      >
        <colgroup>
          <col className="trash-table-col--select" />
          <col className="trash-table-col--name" />
          <col className="trash-table-col--location" />
          <col className="trash-table-col--date" />
          <col className="trash-table-col--size" />
          <col className="trash-table-col--type" />
          <col className="trash-table-col--modified" />
          <col className="trash-table-col--actions" />
        </colgroup>
        <thead className="trash-table-head">
          <tr role="row" aria-rowindex={1}>
            <th scope="col" className="trash-table-th trash-table-th--select">
              <label className="trash-table-check">
                <input
                  ref={selectAllRef}
                  type="checkbox"
                  checked={allSelected}
                  disabled={order.length === 0}
                  aria-label={t("trash.table.selectAll")}
                  onChange={toggleAll}
                />
                <span className="trash-table-check__box" aria-hidden="true">
                  <Icon name="check" size={12} />
                </span>
              </label>
            </th>
            {header("name", "trash-table-th--name")}
            {header("original_location", "trash-table-th--location")}
            {header("deleted_at", "trash-table-th--date")}
            {header("size", "trash-table-th--size")}
            {header("type", "trash-table-th--type")}
            {header("modified_at", "trash-table-th--modified")}
            <th className="trash-table-th trash-table-th--actions">
              <span className="visually-hidden">{t("trash.table.more")}</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {body}
        </tbody>
      </table>
      {menu ? (
        <TrashContextMenu
          target={menu}
          searching={searching}
          onClose={() => setMenu(null)}
          onRestore={actions.onRestore}
          onDeleteForever={actions.onDeleteForever}
          onProperties={actions.onProperties}
          onShowInTable={actions.onShowInTable}
          onOpenInside={actions.onOpen}
        />
      ) : null}
    </div>
  );
}
