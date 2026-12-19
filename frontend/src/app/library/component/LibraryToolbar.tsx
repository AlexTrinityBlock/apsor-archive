import { useId, type FormEvent, type ReactNode } from "react";

import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { isSystemRootPath } from "../../component/system-folder";
import { useI18n, type TranslationKey } from "../../i18n";
import { LibraryBreadcrumbs } from "./LibraryBreadcrumbs";
import { LibraryTabStrip, type LibraryCollection } from "./LibraryTabStrip";
import type { LibraryItemRef } from "./library-drag";
import {
  LIBRARY_SORT_OPTIONS,
  type FileOperationMode,
  type LibrarySort,
  type LibraryView,
} from "./library-utils";

interface LibraryToolbarProps {
  readonly path: string;
  readonly rawQuery: string;
  readonly activeQuery: string;
  readonly sort: LibrarySort;
  readonly view: LibraryView;
  readonly selecting: boolean;
  readonly folderCount: number;
  readonly fileCount: number;
  readonly loading: boolean;
  readonly settling: boolean;
  readonly onNavigate: (path: string) => void;
  readonly onQueryChange: (value: string) => void;
  readonly onQuerySubmit: (value: string) => void;
  readonly onClearQuery: () => void;
  readonly onSortChange: (sort: LibrarySort) => void;
  readonly onOpenShared: () => void;
  readonly onViewChange: (view: LibraryView) => void;
  readonly onToggleSelecting: () => void;
  readonly onUpload: () => void;
  readonly onNewFolder: () => void;
  readonly onDeleteFolder: () => void;
  readonly onNewMarkdown: () => void;
  /** The selection bar; while present it replaces the lead and tools row. */
  readonly selectionBar?: ReactNode;
  /** Accept dragged Library items on the ancestor breadcrumbs. */
  readonly onDropItems?: (
    items: readonly LibraryItemRef[],
    targetFolder: string,
    mode: FileOperationMode,
  ) => void;
}

const SORT_LABEL_KEYS: Record<LibrarySort, TranslationKey> = {
  modified: "library.sort.modified",
  name: "library.sort.name",
  size: "library.sort.size",
  type: "library.sort.type",
};

const noop = () => undefined;

function StatusLine({
  activeQuery,
  folderCount,
  fileCount,
  loading,
  settling,
}: Pick<
  LibraryToolbarProps,
  "activeQuery" | "folderCount" | "fileCount" | "loading" | "settling"
>) {
  const { t, tp } = useI18n();
  if (loading) {
    return (
      <span className="library-status library-status--busy">
        {t("library.toolbar.readingShelf")}
      </span>
    );
  }
  if (settling) {
    return (
      <span className="library-status library-status--busy">
        {t("library.toolbar.readingPaths")}
      </span>
    );
  }
  if (activeQuery) {
    return (
      <span className="library-status">
        {tp("library.toolbar.matchStatus", fileCount, { query: activeQuery })}
      </span>
    );
  }
  return (
    <span className="library-status">
      {tp("library.units.folder", folderCount)}
      {" · "}
      {tp("library.units.file", fileCount)}
    </span>
  );
}

interface HeaderToolsProps {
  /** Read-only collections render the same controls, disabled, to keep the header stable. */
  readonly readOnly: boolean;
  readonly rawQuery: string;
  readonly sort: LibrarySort;
  readonly showDeleteFolder: boolean;
  readonly onQueryChange: (value: string) => void;
  readonly onQuerySubmit: (value: string) => void;
  readonly onClearQuery: () => void;
  readonly onSortChange: (sort: LibrarySort) => void;
  readonly onUpload: () => void;
  readonly onNewFolder: () => void;
  readonly onDeleteFolder: () => void;
  readonly onNewMarkdown: () => void;
}

function HeaderTools({
  readOnly,
  rawQuery,
  sort,
  showDeleteFolder,
  onQueryChange,
  onQuerySubmit,
  onClearQuery,
  onSortChange,
  onUpload,
  onNewFolder,
  onDeleteFolder,
  onNewMarkdown,
}: HeaderToolsProps) {
  const { t } = useI18n();
  const searchId = useId();
  const sortId = useId();

  const handleSearchSubmit = (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    onQuerySubmit(rawQuery.trim());
  };

  return (
    <div className="library-topbar__tools">
      <form className="library-search-mini" role="search" onSubmit={handleSearchSubmit}>
        <span className="library-search-mini__icon" aria-hidden="true">
          <Icon name="search" size={14} />
        </span>
        <label className="visually-hidden" htmlFor={searchId}>
          {t("library.toolbar.searchLabel")}
        </label>
        <input
          id={searchId}
          type="search"
          value={rawQuery}
          onChange={(event) => onQueryChange(event.target.value)}
          placeholder={t("library.toolbar.searchPlaceholder")}
          autoComplete="off"
          spellCheck={false}
          disabled={readOnly}
        />
        {rawQuery.length > 0 && !readOnly ? (
          <button
            type="button"
            className="library-search-mini__clear"
            onClick={onClearQuery}
            aria-label={t("library.toolbar.clearSearch")}
          >
            <Icon name="close" size={13} />
          </button>
        ) : null}
      </form>

      <label className="library-sort" htmlFor={sortId}>
        <span className="visually-hidden">{t("library.sort.label")}</span>
        <Icon name="arrow-down" size={13} className="library-sort__icon" />
        <select
          id={sortId}
          className="library-sort__select"
          value={sort}
          onChange={(event) => onSortChange(event.target.value as LibrarySort)}
          disabled={readOnly}
        >
          {LIBRARY_SORT_OPTIONS.map((option) => (
            <option key={option} value={option}>
              {t("library.sort.prefix", { label: t(SORT_LABEL_KEYS[option]) })}
            </option>
          ))}
        </select>
      </label>

      <Button variant="secondary" size="sm" onClick={onUpload} disabled={readOnly}>
        <Icon name="arrow-up" size={14} />
        {t("library.common.upload")}
      </Button>
      <Button variant="secondary" size="sm" onClick={onNewMarkdown} disabled={readOnly}>
        <Icon name="plus" size={14} />
        {t("library.editor.newNote")}
      </Button>
      <Button variant="ink" size="sm" onClick={onNewFolder} disabled={readOnly}>
        <Icon name="folder" size={14} />
        {t("library.common.newFolder")}
      </Button>
      {showDeleteFolder && !readOnly ? (
        <Button variant="danger" size="sm" onClick={onDeleteFolder}>
          <Icon name="paperBasket" size={14} />
          {t("library.toolbar.deleteFolder")}
        </Button>
      ) : null}
    </div>
  );
}

interface ViewControlsProps {
  readonly readOnly: boolean;
  readonly view: LibraryView;
  readonly selecting: boolean;
  readonly selectDisabled: boolean;
  readonly onViewChange: (view: LibraryView) => void;
  readonly onToggleSelecting: () => void;
}

function ViewControls({
  readOnly,
  view,
  selecting,
  selectDisabled,
  onViewChange,
  onToggleSelecting,
}: ViewControlsProps) {
  const { t } = useI18n();
  return (
    <div className="library-viewstrip__controls">
      <div
        className="library-view-toggle"
        role="group"
        aria-label={t("library.toolbar.viewLabel")}
      >
        <button
          type="button"
          className={
            view === "board" ? "library-view-toggle__btn is-active" : "library-view-toggle__btn"
          }
          aria-pressed={view === "board"}
          onClick={() => onViewChange("board")}
          disabled={readOnly}
        >
          <Icon name="layers" size={13} />
          {t("library.toolbar.board")}
        </button>
        <button
          type="button"
          className={
            view === "list" ? "library-view-toggle__btn is-active" : "library-view-toggle__btn"
          }
          aria-pressed={view === "list"}
          onClick={() => onViewChange("list")}
          disabled={readOnly}
        >
          <Icon name="menu" size={13} />
          {t("library.toolbar.list")}
        </button>
      </div>
      <button
        type="button"
        className={selecting ? "library-select-toggle is-active" : "library-select-toggle"}
        aria-pressed={selecting}
        onClick={onToggleSelecting}
        disabled={readOnly || selectDisabled}
      >
        <Icon name="check" size={13} />
        {selecting ? t("library.toolbar.selecting") : t("library.toolbar.select")}
      </button>
    </div>
  );
}

interface LibraryHeaderProps {
  readonly active: LibraryCollection;
  readonly lead: ReactNode;
  readonly tools: ReactNode;
  readonly status: ReactNode;
  readonly controls: ReactNode;
  /** Replaces the lead and tools row at the same position while present. */
  readonly selectionBar?: ReactNode;
  readonly onSelectTab: (collection: LibraryCollection) => void;
}

/**
 * The one Library header shell. Every tab renders the same two rows (lead +
 * tools, then tabs + status + view controls), so switching tabs never changes
 * the header's height or the canvas below it.
 */
function LibraryHeader({
  active,
  lead,
  tools,
  status,
  controls,
  selectionBar = null,
  onSelectTab,
}: LibraryHeaderProps) {
  return (
    <header className="library-topbar" data-library-tab={active}>
      {selectionBar ? (
        <div className="library-topbar__row library-topbar__row--selection">{selectionBar}</div>
      ) : (
        <div className="library-topbar__row">
          <div className="library-topbar__lead">{lead}</div>
          {tools}
        </div>
      )}

      <div className="library-viewstrip">
        <LibraryTabStrip active={active} onSelect={onSelectTab} />

        <div className="library-viewstrip__meta">
          {status}
          {controls}
        </div>
      </div>
    </header>
  );
}

/**
 * The Files header: breadcrumb, fuzzy path search, client-side sort, primary
 * actions, the Files/Shared tab strip, and the board/list and select controls.
 */
export function LibraryToolbar({
  path,
  rawQuery,
  activeQuery,
  sort,
  view,
  selecting,
  folderCount,
  fileCount,
  loading,
  settling,
  onNavigate,
  onQueryChange,
  onQuerySubmit,
  onClearQuery,
  onSortChange,
  onOpenShared,
  onViewChange,
  onToggleSelecting,
  onUpload,
  onNewFolder,
  onDeleteFolder,
  onNewMarkdown,
  selectionBar,
  onDropItems,
}: LibraryToolbarProps) {
  return (
    <LibraryHeader
      active="files"
      selectionBar={selectionBar}
      onSelectTab={(collection) => {
        if (collection === "shared") {
          onOpenShared();
        }
      }}
      lead={
        <LibraryBreadcrumbs path={path} onNavigate={onNavigate} onDropItems={onDropItems} />
      }
      tools={
        <HeaderTools
          readOnly={false}
          rawQuery={rawQuery}
          sort={sort}
          showDeleteFolder={path !== "/" && !isSystemRootPath(path)}
          onQueryChange={onQueryChange}
          onQuerySubmit={onQuerySubmit}
          onClearQuery={onClearQuery}
          onSortChange={onSortChange}
          onUpload={onUpload}
          onNewFolder={onNewFolder}
          onDeleteFolder={onDeleteFolder}
          onNewMarkdown={onNewMarkdown}
        />
      }
      status={
        <StatusLine
          activeQuery={activeQuery}
          folderCount={folderCount}
          fileCount={fileCount}
          loading={loading}
          settling={settling}
        />
      }
      controls={
        <ViewControls
          readOnly={false}
          view={view}
          selecting={selecting}
          selectDisabled={fileCount === 0 && folderCount === 0}
          onViewChange={onViewChange}
          onToggleSelecting={onToggleSelecting}
        />
      }
    />
  );
}

interface LibrarySharedToolbarProps {
  /** The Shared with me breadcrumb trail. */
  readonly lead: ReactNode;
  readonly folderCount: number;
  readonly fileCount: number;
  readonly loading: boolean;
  readonly onOpenFiles: () => void;
  /** Re-selecting Shared with me returns to its index from inside a share. */
  readonly onOpenSharedIndex: () => void;
}

/**
 * The Shared with me header. It is the Files header with the write and view
 * controls disabled: shared items are read-only and always listed, and keeping
 * the controls in place keeps the header the same height on every tab.
 */
export function LibrarySharedToolbar({
  lead,
  folderCount,
  fileCount,
  loading,
  onOpenFiles,
  onOpenSharedIndex,
}: LibrarySharedToolbarProps) {
  return (
    <LibraryHeader
      active="shared"
      onSelectTab={(collection) => {
        if (collection === "files") {
          onOpenFiles();
        } else {
          onOpenSharedIndex();
        }
      }}
      lead={lead}
      tools={
        <HeaderTools
          readOnly
          rawQuery=""
          sort="modified"
          showDeleteFolder={false}
          onQueryChange={noop}
          onQuerySubmit={noop}
          onClearQuery={noop}
          onSortChange={noop}
          onUpload={noop}
          onNewFolder={noop}
          onDeleteFolder={noop}
          onNewMarkdown={noop}
        />
      }
      status={
        <StatusLine
          activeQuery=""
          folderCount={folderCount}
          fileCount={fileCount}
          loading={loading}
          settling={false}
        />
      }
      controls={
        <ViewControls
          readOnly
          view="list"
          selecting={false}
          selectDisabled
          onViewChange={noop}
          onToggleSelecting={noop}
        />
      }
    />
  );
}
