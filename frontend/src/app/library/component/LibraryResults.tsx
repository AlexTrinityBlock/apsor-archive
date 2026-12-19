import { useCallback, useEffect, useState, type DragEvent, type ReactNode } from "react";

import type {
  DirectorySchema,
  PathFileSchema,
  PathListingSchema,
} from "../../generated-apis-types/schemas";
import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { Icon } from "../../component/Icon";
import { SystemFolderLock } from "../../component/SystemFolderLock";
import { folderDisplayName, isSystemFolder } from "../../component/system-folder";
import { useI18n } from "../../i18n";
import {
  handleItemClick,
  handleItemDoubleClick,
  handleItemSpace,
  preventShiftTextSelection,
  suppressSpaceActivation,
  type ItemSelectionHandlers,
} from "./item-events";
import {
  canDropAny,
  currentLibraryDrag,
  droppedItems,
  endLibraryDrag,
  fileItemRef,
  folderItemRef,
  resolveDragKind,
  startItemDrag,
  type LibraryItemRef,
} from "./library-drag";
import type { LibraryItemInteractionProps } from "./library-item-props";
import { fileKey, folderKey, type SelectionKey } from "./library-selection";
import {
  contextMenuTriggerFromKeyboard,
  fileKindLabel,
  isContextMenuKey,
  type FileOperationMode,
  type LibraryContextMenuTrigger,
} from "./library-utils";
import { FileThumb } from "./thumbnail/FileThumb";

interface LibraryResultsProps extends LibraryItemInteractionProps {
  readonly listing: PathListingSchema;
  readonly query: string;
  readonly onOpenFolder: (path: string) => void;
  readonly onOpenFile: (fileId: number) => void;
  readonly onFileContextMenu: (
    event: LibraryContextMenuTrigger,
    file: PathFileSchema,
  ) => void;
  readonly onFolderContextMenu: (
    event: LibraryContextMenuTrigger,
    folder: DirectorySchema,
  ) => void;
  readonly onRequestRenameFolder: (folder: DirectorySchema) => void;
  readonly onRequestMoveCopyFolder: (
    folder: DirectorySchema,
    mode: FileOperationMode,
  ) => void;
  readonly onRequestDeleteFolder: (folder: DirectorySchema) => void;
  readonly onRequestMove: (file: PathFileSchema, mode: FileOperationMode) => void;
  readonly onRequestDelete: (file: PathFileSchema) => void;
}

/** Keeps clicks and double-clicks on row controls from selecting or opening the row. */
function stopRowActivation(event: { stopPropagation: () => void }): void {
  event.stopPropagation();
}

function rowClasses(
  kind: "folder" | "file",
  selected: boolean,
  cut: boolean,
  dragging: boolean,
  drop: "allowed" | "blocked" | null,
): string {
  return [
    "library-row",
    `library-row--${kind}`,
    selected ? "is-selected" : null,
    cut ? "is-cut" : null,
    dragging ? "is-dragging" : null,
    drop === "allowed" ? "is-drop-target" : null,
    drop === "blocked" ? "is-drop-blocked" : null,
  ]
    .filter(Boolean)
    .join(" ");
}

interface RowCheckboxProps {
  readonly checked: boolean;
  readonly label: string;
  readonly onToggle: () => void;
}

function RowCheckbox({ checked, label, onToggle }: RowCheckboxProps): ReactNode {
  const { t } = useI18n();
  return (
    <td className="library-table__select" data-label={t("library.list.select")}>
      <label
        className="library-checkbox"
        onClick={stopRowActivation}
        onDoubleClick={stopRowActivation}
      >
        <input type="checkbox" checked={checked} onChange={onToggle} aria-label={label} />
        <span className="library-checkbox__box" aria-hidden="true">
          <Icon name="check" size={12} />
        </span>
      </label>
    </td>
  );
}

/**
 * The dense list presentation of the same folder shelf. Rows follow the board's
 * rules: a click selects, a double-click or Enter opens, rows drag alone or
 * with the selection, and folder rows accept drops.
 */
export function LibraryResults({
  listing,
  query,
  selecting,
  selectedKeys,
  cutMarkers,
  onToggleItem,
  onSelectItem,
  dragItemsFor,
  onDropItems,
  onOpenFolder,
  onOpenFile,
  onFileContextMenu,
  onFolderContextMenu,
  onRequestRenameFolder,
  onRequestMoveCopyFolder,
  onRequestDeleteFolder,
  onRequestMove,
  onRequestDelete,
}: LibraryResultsProps) {
  const { t, formatDateTime, formatNumber, formatBytes } = useI18n();
  const folders = query ? [] : listing.directories;
  const [dragKeys, setDragKeys] = useState<ReadonlySet<SelectionKey>>(
    () => new Set<SelectionKey>(),
  );
  const [drop, setDrop] = useState<{
    readonly path: string;
    readonly allowed: boolean;
  } | null>(null);

  const finishDrag = useCallback(() => {
    endLibraryDrag();
    setDragKeys(new Set<SelectionKey>());
    setDrop(null);
  }, []);

  useEffect(() => {
    window.addEventListener("dragend", finishDrag);
    return () => window.removeEventListener("dragend", finishDrag);
  }, [finishDrag]);

  const startDrag = (event: DragEvent<HTMLElement>, origin: LibraryItemRef) => {
    const items = dragItemsFor(origin);
    startItemDrag(event, items);
    setDragKeys(
      new Set(
        items.map((item) =>
          item.kind === "file" ? fileKey(item.fileId) : folderKey(item.path),
        ),
      ),
    );
  };

  const dragOverFolder = (event: DragEvent<HTMLElement>, targetPath: string) => {
    if (resolveDragKind(event) !== "items") {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const items = currentLibraryDrag();
    const allowed = items !== null && canDropAny(items, targetPath);
    if (!allowed) {
      event.dataTransfer.dropEffect = "none";
    } else {
      event.dataTransfer.dropEffect = event.altKey ? "copy" : "move";
    }
    setDrop({ path: targetPath, allowed });
  };

  const dragLeaveFolder = (event: DragEvent<HTMLElement>, targetPath: string) => {
    const related = event.relatedTarget;
    if (related instanceof Node && event.currentTarget.contains(related)) {
      return;
    }
    setDrop((current) => (current?.path === targetPath ? null : current));
  };

  const dropOnFolder = (event: DragEvent<HTMLElement>, targetPath: string) => {
    const items = droppedItems(event);
    if (items === null) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const copy = event.altKey;
    finishDrag();
    if (canDropAny(items, targetPath)) {
      onDropItems(items, targetPath, copy ? "copy" : "move");
    }
  };

  const dropStateFor = (targetPath: string): "allowed" | "blocked" | null => {
    if (drop?.path !== targetPath) {
      return null;
    }
    return drop.allowed ? "allowed" : "blocked";
  };

  return (
    <div className="library-table-wrap">
      <table className="library-table">
        <thead>
          <tr>
            {selecting ? (
              <th scope="col" className="library-table__select-head">
                <span className="visually-hidden">{t("library.list.select")}</span>
              </th>
            ) : null}
            <th scope="col">{t("library.list.name")}</th>
            <th scope="col" className="library-table__optional">
              {t("library.list.type")}
            </th>
            <th scope="col" className="library-table__optional">
              {t("library.list.chunks")}
            </th>
            <th scope="col">{t("library.list.size")}</th>
            <th scope="col" className="library-table__optional">
              {t("library.list.modified")}
            </th>
            <th scope="col">{t("library.list.actions")}</th>
          </tr>
        </thead>
        <tbody>
          {folders.map((folder) => {
            const key = folderKey(folder.path);
            const selected = selectedKeys.has(key);
            const cut = cutMarkers.folderPaths.has(folder.path);
            const open = () => onOpenFolder(folder.path);
            const locked = isSystemFolder(folder);
            const lockHint = locked ? t("library.systemFolder.lockedHint") : undefined;
            const displayName = folderDisplayName(folder, t);
            const selection: ItemSelectionHandlers = {
              selecting,
              onOpen: open,
              onToggleItem,
              onSelectItem,
            };
            return (
              <tr
                className={rowClasses(
                  "folder",
                  selected,
                  cut,
                  dragKeys.has(key),
                  dropStateFor(folder.path),
                )}
                key={folder.path}
                aria-selected={selected}
                data-selection-key={key}
                draggable={!locked}
                onDragStart={(event) => startDrag(event, folderItemRef(folder))}
                onDragEnd={finishDrag}
                onDragOver={(event) => dragOverFolder(event, folder.path)}
                onDragLeave={(event) => dragLeaveFolder(event, folder.path)}
                onDrop={(event) => dropOnFolder(event, folder.path)}
                onClick={(event) => handleItemClick(event, key, selection)}
                onDoubleClick={(event) => handleItemDoubleClick(event, open)}
                onMouseDown={preventShiftTextSelection}
                onContextMenu={(event) => onFolderContextMenu(event, folder)}
                tabIndex={-1}
              >
                {selecting ? (
                  <RowCheckbox
                    checked={selected}
                    label={t("library.a11y.selectFolder", { name: displayName })}
                    onToggle={() => onToggleItem(key)}
                  />
                ) : null}
                <td data-label={t("library.list.name")}>
                  <button
                    type="button"
                    className="library-row__open"
                    data-selection-focus
                    aria-label={
                      cut ? t("library.a11y.cutItem", { name: displayName }) : displayName
                    }
                    onClick={(event) => handleItemClick(event, key, selection)}
                    onDoubleClick={(event) => handleItemDoubleClick(event, open)}
                    onKeyUp={suppressSpaceActivation}
                    onKeyDown={(event) => {
                      if (handleItemSpace(event, key, onToggleItem) || !isContextMenuKey(event)) {
                        return;
                      }
                      event.preventDefault();
                      event.stopPropagation();
                      onFolderContextMenu(
                        contextMenuTriggerFromKeyboard(event.currentTarget),
                        folder,
                      );
                    }}
                  >
                    <span
                      className="library-row__icon library-row__icon--folder"
                      aria-hidden="true"
                    >
                      <Icon name="folder" size={18} />
                    </span>
                    <span className="library-row__text">
                      <span className="library-row__label">
                        {displayName}
                        {locked ? <SystemFolderLock /> : null}
                      </span>
                      <span className="library-row__hint">{folder.path}</span>
                    </span>
                    <Icon name="chevron-right" size={14} className="library-row__chevron" />
                  </button>
                </td>
                <td data-label={t("library.list.type")} className="library-table__optional">
                  <Badge tone="neutral">{t("library.list.folder")}</Badge>
                </td>
                <td data-label={t("library.list.chunks")} className="library-table__optional">
                  <span className="library-row__empty">—</span>
                </td>
                <td data-label={t("library.list.size")}>
                  <span className="library-row__empty">—</span>
                </td>
                <td data-label={t("library.list.modified")} className="library-table__optional">
                  <span className="library-row__empty">—</span>
                </td>
                <td data-label={t("library.list.actions")}>
                  <div
                    className="library-row__actions"
                    onClick={stopRowActivation}
                    onDoubleClick={stopRowActivation}
                  >
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      aria-label={t("library.a11y.renameFolder", { name: displayName })}
                      title={lockHint ?? t("library.board.renameFolder")}
                      disabled={locked}
                      onClick={() => onRequestRenameFolder(folder)}
                    >
                      <Icon name="pencil" size={15} />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      aria-label={t("library.a11y.moveFolder", { name: displayName })}
                      title={lockHint ?? t("library.board.moveFolder")}
                      disabled={locked}
                      onClick={() => onRequestMoveCopyFolder(folder, "move")}
                    >
                      <Icon name="branch" size={15} />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      aria-label={t("library.a11y.copyFolder", { name: displayName })}
                      title={t("library.board.copyFolder")}
                      onClick={() => onRequestMoveCopyFolder(folder, "copy")}
                    >
                      <Icon name="copy" size={15} />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      className="library-row__delete"
                      aria-label={t("library.a11y.deleteFolder", { name: displayName })}
                      title={lockHint ?? t("library.board.deleteFolder")}
                      disabled={locked}
                      onClick={() => onRequestDeleteFolder(folder)}
                    >
                      <Icon name="paperBasket" size={15} />
                    </Button>
                  </div>
                </td>
              </tr>
            );
          })}

          {listing.files.map((file) => {
            const key = fileKey(file.file_id);
            const selected = selectedKeys.has(key);
            const cut = cutMarkers.fileIds.has(file.file_id);
            const open = () => onOpenFile(file.file_id);
            const selection: ItemSelectionHandlers = {
              selecting,
              onOpen: open,
              onToggleItem,
              onSelectItem,
            };
            return (
              <tr
                className={rowClasses("file", selected, cut, dragKeys.has(key), null)}
                key={file.file_id}
                aria-selected={selected}
                data-selection-key={key}
                draggable
                onDragStart={(event) => startDrag(event, fileItemRef(file))}
                onDragEnd={finishDrag}
                onClick={(event) => handleItemClick(event, key, selection)}
                onDoubleClick={(event) => handleItemDoubleClick(event, open)}
                onMouseDown={preventShiftTextSelection}
                onContextMenu={(event) => onFileContextMenu(event, file)}
                tabIndex={-1}
              >
                {selecting ? (
                  <RowCheckbox
                    checked={selected}
                    label={t("library.a11y.selectFile", { name: file.file_name })}
                    onToggle={() => onToggleItem(key)}
                  />
                ) : null}
                <td data-label={t("library.list.name")}>
                  <button
                    type="button"
                    className="library-row__open"
                    data-selection-focus
                    aria-label={
                      cut ? t("library.a11y.cutItem", { name: file.file_name }) : file.file_name
                    }
                    onClick={(event) => handleItemClick(event, key, selection)}
                    onDoubleClick={(event) => handleItemDoubleClick(event, open)}
                    onKeyUp={suppressSpaceActivation}
                    onKeyDown={(event) => {
                      if (handleItemSpace(event, key, onToggleItem) || !isContextMenuKey(event)) {
                        return;
                      }
                      event.preventDefault();
                      event.stopPropagation();
                      onFileContextMenu(
                        contextMenuTriggerFromKeyboard(event.currentTarget),
                        file,
                      );
                    }}
                  >
                    <FileThumb file={file} variant="row" />
                    <span className="library-row__text">
                      <span className="library-row__label">{file.file_name}</span>
                      <span className="library-row__hint">{file.raw_file_path}</span>
                    </span>
                  </button>
                </td>
                <td data-label={t("library.list.type")} className="library-table__optional">
                  <span className="file-type-pill">{fileKindLabel(file.raw_file_path)}</span>
                </td>
                <td data-label={t("library.list.chunks")} className="library-table__optional">
                  <span className="library-row__mono">{formatNumber(file.total_chunks)}</span>
                </td>
                <td data-label={t("library.list.size")}>
                  <span className="library-row__mono">{formatBytes(file.size_bytes)}</span>
                </td>
                <td data-label={t("library.list.modified")} className="library-table__optional">
                  <time className="library-row__time" dateTime={file.update_time}>
                    {formatDateTime(file.update_time)}
                  </time>
                </td>
                <td data-label={t("library.list.actions")}>
                  <div
                    className="library-row__actions"
                    onClick={stopRowActivation}
                    onDoubleClick={stopRowActivation}
                  >
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      aria-label={t("library.a11y.moveFile", { name: file.file_name })}
                      title={t("library.board.moveTo")}
                      onClick={() => onRequestMove(file, "move")}
                    >
                      <Icon name="branch" size={15} />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      aria-label={t("library.a11y.copyFile", { name: file.file_name })}
                      title={t("library.board.copyTo")}
                      onClick={() => onRequestMove(file, "copy")}
                    >
                      <Icon name="copy" size={15} />
                    </Button>
                    <Button
                      variant="ghost"
                      size="sm"
                      iconOnly
                      className="library-row__delete"
                      aria-label={t("library.a11y.deleteFile", { name: file.file_name })}
                      title={t("library.board.deleteFile")}
                      onClick={() => onRequestDelete(file)}
                    >
                      <Icon name="paperBasket" size={15} />
                    </Button>
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
