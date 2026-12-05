import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type MouseEvent as ReactMouseEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from "react";
import { useQueryClient } from "@tanstack/react-query";
import { useLocation, useNavigate } from "react-router-dom";

import type {
  DirectorySchema,
  FileSchema,
  FolderMutationSchema,
  LibraryDeleteResultSchema,
  PathFileSchema,
} from "../generated-apis-types/schemas";
import { getDownloadFolderUrl } from "../generated-apis-types/folders/folders";
import { useAuth } from "../auth/AuthProvider";
import { useReadPath } from "../generated-apis-types/tree/tree";
import { basename, parentPath, pathSegments } from "../../lib/format";
import {
  libraryFileUrl,
  libraryFolderUrl,
  librarySharedUrl,
  type LibraryRoute,
} from "../../lib/library-url";
import { Button } from "../component/Button";
import {
  ContextMenu,
  type ContextMenuItem,
} from "../component/ContextMenu";
import { isContextMenuKey as isMenuKey } from "../component/context-menu";
import { Panel } from "../component/Panel";
import { QueryState } from "../component/QueryState";
import { writeClipboard } from "../component/CopyButton";
import { useToast } from "../component/Toast";
import { useI18n, type Translate, type TranslationKey } from "../i18n";
import { useDebouncedValue } from "../hook/useDebouncedValue";
import { fileDownloadUrl } from "../viewer/component/viewer-utils";
import { BatchMoveDialog, type BatchMoveResult } from "./component/BatchMoveDialog";
import { DeleteFileDialog } from "./component/DeleteFileDialog";
import { FilePreviewModal, type PreviewPageTarget } from "./component/FilePreviewModal";
import { readPageNumber } from "../viewer/component/page-target";
import { LibraryFilesContent } from "./component/LibraryFilesContent";
import { LibraryToolbar } from "./component/LibraryToolbar";
import { LibraryUploadTray } from "./component/LibraryUploadTray";
import { MarkdownEditorDialog } from "./component/MarkdownEditorDialog";
import { MoveCopyDialog } from "./component/MoveCopyDialog";
import { NewFolderDialog } from "./component/NewFolderDialog";
import { ReingestDialog } from "./component/ReingestDialog";
import { ShareDialog, type ShareTarget } from "./component/ShareDialog";
import {
  clearLibraryClipboard,
  cutMarkersFor,
  groupPastePlan,
  planPaste,
  setLibraryClipboard,
  useLibraryClipboardState,
  type ClipboardItem,
  type ClipboardMode,
} from "./component/library-clipboard";
import {
  dragItemsFrom,
  fileItemRef,
  folderItemRef,
  planDrop,
  sameItem,
  type LibraryItemRef,
} from "./component/library-drag";
import {
  libraryShortcutFor,
  notePointerType,
  shortcutAllowed,
  type LibraryShortcut,
} from "./component/library-interaction";
import {
  EMPTY_SELECTION,
  applyFocusMove,
  applySelectionClick,
  fileKey,
  folderKey,
  nextFocusKey,
  pruneSelection,
  selectAllKeys,
  selectionModifiers,
  toggleSelectionKey,
  withoutKeys,
  type FocusDirection,
  type SelectionKey,
  type SelectionModifiers,
  type SelectionState,
} from "./component/library-selection";
import {
  copySharedEntries,
  runTransfer,
  type TransferEntry,
  type TransferFailure,
} from "./component/library-transfer";
import { UploadDialog } from "./component/UploadDialog";
import {
  clipboardFiles,
  describeError,
  invalidateLibraryQueries,
  isEditablePasteTarget,
  isMarkdownFile,
  isNotFoundError,
  isPathInside,
  joinArchivePath,
  nameClipboardFile,
  normalizeLibraryPath,
  parsePositiveInt,
  remapArchivePath,
  sortListing,
  type FileOperationMode,
  type FileOperationTarget,
  type LibraryContextMenuTrigger,
  type LibrarySort,
  type LibraryView,
} from "./component/library-utils";
import { useFileReingest } from "./hook/useFileReingest";
import { useLibraryUploads } from "./hook/useLibraryUploads";

import {
  DeleteSelectionDialogRequest,
  FolderDialogSlots,
  LibrarySelectionBarSlot,
  RenameRequestDialog,
  type DeleteSelectionRequest,
  type FolderMoveCopyRequest,
} from "./component/LibraryDialogSlots";
import { usePreviewRoute } from "./hook/usePreviewRoute";
import { itemRects, useLibraryMarquee } from "./component/useLibraryMarquee";

interface ParamUpdates {
  readonly [key: string]: string | number | null;
}

interface MoveCopyRequest {
  readonly file: FileOperationTarget;
  readonly mode: FileOperationMode;
}


interface DeleteRequest {
  readonly file_id: number;
  readonly file_name: string;
  readonly raw_file_path: string;
}


type LibraryContextTarget =
  | { readonly kind: "file"; readonly file: PathFileSchema }
  | { readonly kind: "folder"; readonly folder: DirectorySchema }
  | { readonly kind: "empty" };

/** How long a touch must rest on empty space to open the Paste menu. */
const LONG_PRESS_MS = 550;
const LONG_PRESS_SLOP_PX = 10;

/** True when a pointer or menu event started on a card, row, or control. */
function startsOnItem(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest("button, a, input, textarea, select, article, tr, li, [role='button']") !==
      null
  );
}

/** True when a click landed on bare canvas, which clears the selection. */
function isEmptySpace(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest(
      "button, a, input, textarea, select, label, article, tr, [role='button'], " +
        "[role='option'], [role='region'], [role='menu'], [role='status']",
    ) === null
  );
}

const NON_TEXT_INPUT_TYPES = new Set([
  "button",
  "checkbox",
  "color",
  "file",
  "image",
  "radio",
  "range",
  "reset",
  "submit",
]);

/**
 * Focus is in a place that types text, so editing keys belong to it. A
 * checkbox (Select mode) or a button is not one: the shortcuts still apply.
 */
function isTextEntryTarget(target: EventTarget | null): boolean {
  if (target instanceof HTMLInputElement) {
    return !NON_TEXT_INPUT_TYPES.has(target.type);
  }
  return isEditablePasteTarget(target);
}

/** A modal dialog, the mobile drawer, or a menu owns the keyboard. */
function overlayIsOpen(): boolean {
  return document.querySelector("[aria-modal='true'], [role='menu'], dialog[open]") !== null;
}

function pageTextIsSelected(): boolean {
  const selection = window.getSelection();
  return selection !== null && !selection.isCollapsed && selection.toString().trim() !== "";
}

/** A pointerdown on bare canvas may start a marquee; one on an item or control may not. */
function isBareCanvas(target: EventTarget | null): boolean {
  return isEmptySpace(target) && !startsOnItem(target);
}

const FOCUS_KEYS: Readonly<Record<string, FocusDirection>> = {
  ArrowLeft: "left",
  ArrowRight: "right",
  ArrowUp: "up",
  ArrowDown: "down",
  Home: "home",
  End: "end",
};

/** Move keyboard focus to the item `key` inside `canvas` and keep it in view. */
function focusItem(canvas: HTMLElement, key: SelectionKey): void {
  const root = canvas.querySelector<HTMLElement>(
    `[data-selection-key="${CSS.escape(key)}"]`,
  );
  if (root === null) {
    return;
  }
  const target = root.querySelector<HTMLElement>("[data-selection-focus]") ?? root;
  target.focus({ preventScroll: true });
  root.scrollIntoView({ block: "nearest", inline: "nearest" });
}

function itemKey(item: LibraryItemRef): SelectionKey {
  return item.kind === "file" ? fileKey(item.fileId) : folderKey(item.path);
}

/** The success toast for a paste: moved, queued shared copies, or pasted copies. */
function pasteSummary(
  mode: ClipboardMode,
  pasted: number,
  queued: number,
  folder: string,
  t: Translate,
  formatNumber: (value: number) => string,
): string {
  if (mode === "cut") {
    return t(pasted === 1 ? "library.transfer.movedOne" : "library.transfer.movedOther", {
      count: formatNumber(pasted),
      folder,
    });
  }
  if (queued > 0) {
    return t("library.clipboard.queuedToast", { count: formatNumber(queued), folder });
  }
  return t("library.clipboard.pastedToast", { count: formatNumber(pasted), folder });
}

/** How long a Ctrl/Cmd+V waits for the browser's paste event before acting alone. */
const PASTE_FALLBACK_MS = 80;
const NO_CLIPBOARD_ITEMS: readonly ClipboardItem[] = [];

/** Start a same-origin browser download without leaving the SPA. */
function startDownload(url: string, fileName?: string): void {
  const anchor = document.createElement("a");
  anchor.href = url;
  if (fileName) {
    anchor.download = fileName;
  }
  anchor.rel = "noopener";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
}

interface LibraryContextMenuState {
  readonly x: number;
  readonly y: number;
  readonly target: LibraryContextTarget;
  readonly returnFocus: HTMLElement | null;
}

function resolveView(rawView: string | null): LibraryView {
  if (rawView === "board" || rawView === "list") {
    return rawView;
  }
  return "board";
}

type LibraryDestination =
  | {
      readonly kind: "folder";
      readonly path: string;
    }
  | {
      readonly kind: "file";
      readonly fileId: number;
    };

/**
 * The file workspace. One `readPath` listing feeds the Files board and list,
 * images included; the preview modal keeps the shelf behind it. Resource
 * location lives in path parameters: `/library/folders/...` and
 * `/library/files/:id`. `q`, `view`,
 * `chunk`, and `mode` remain query parameters because they refine the current
 * resource rather than identify it.
 */
export function LibraryBrowser({ route }: { readonly route: LibraryRoute }) {
  const location = useLocation();
  const navigate = useNavigate();
  const searchParams = useMemo(
    () => new URLSearchParams(location.search),
    [location.search],
  );
  const queryClient = useQueryClient();
  const toast = useToast();
  const { t, formatNumber } = useI18n();
  const { user } = useAuth();
  const clipboardState = useLibraryClipboardState(user?.user_id);
  const clipboardItems = clipboardState?.items ?? NO_CLIPBOARD_ITEMS;
  const clipboardMode: ClipboardMode = clipboardState?.mode ?? "copy";
  const cutMarkers = useMemo(() => cutMarkersFor(clipboardState), [clipboardState]);
  const [shareTarget, setShareTarget] = useState<ShareTarget | null>(null);
  const [transferring, setTransferring] = useState(false);
  const pageRef = useRef<HTMLDivElement>(null);
  const pendingPasteRef = useRef<number | null>(null);
  /** Paths to place on the OS clipboard by the copy/cut event of this keystroke. */
  const osClipboardTextRef = useRef<string | null>(null);
  const longPressRef = useRef<{
    readonly timer: number;
    readonly x: number;
    readonly y: number;
  } | null>(null);
  const {
    tasks: uploadTasks,
    enqueueFiles,
    retryTask: handleRetryTask,
    dismiss: dismissUploads,
  } = useLibraryUploads();

  const [uploadOpen, setUploadOpen] = useState(false);
  const [uploadTarget, setUploadTarget] = useState("/");
  const [newFolderOpen, setNewFolderOpen] = useState(false);
  const [newMarkdownDirectory, setNewMarkdownDirectory] = useState("/");
  const [newMarkdownOpen, setNewMarkdownOpen] = useState(false);
  const [contextMenu, setContextMenu] = useState<LibraryContextMenuState | null>(
    null,
  );
  const [moveCopyRequest, setMoveCopyRequest] = useState<MoveCopyRequest | null>(null);
  const [deleteRequest, setDeleteRequest] = useState<DeleteRequest | null>(null);
  const [renameRequest, setRenameRequest] = useState<FileOperationTarget | null>(
    null,
  );
  const [renameFolderRequest, setRenameFolderRequest] =
    useState<DirectorySchema | null>(null);
  const [folderMoveCopyRequest, setFolderMoveCopyRequest] =
    useState<FolderMoveCopyRequest | null>(null);
  const [deleteFolderRequest, setDeleteFolderRequest] =
    useState<DirectorySchema | null>(null);
  const [selecting, setSelecting] = useState(false);
  const [selection, setSelection] = useState<SelectionState>(EMPTY_SELECTION);
  const [selectionPath, setSelectionPath] = useState<string | null>(null);
  const [batchMoveFiles, setBatchMoveFiles] = useState<readonly PathFileSchema[] | null>(null);
  const [deleteSelectionRequest, setDeleteSelectionRequest] =
    useState<DeleteSelectionRequest | null>(null);
  const [sort, setSort] = useState<LibrarySort>("modified");

  const previewFileId = route.fileId;
  const { previewFolderPath, path, resolvingPath } = usePreviewRoute(route);

  const requestedChunk = parsePositiveInt(searchParams.get("chunk")) ?? 1;
  const requestedPage = readPageNumber(searchParams.get("page"));
  const rawChunkParam = searchParams.get("chunk");
  const pageTarget = useMemo<PreviewPageTarget | null>(
    () =>
      requestedPage === null
        ? null
        : { page: requestedPage, chunk: parsePositiveInt(rawChunkParam) },
    [requestedPage, rawChunkParam],
  );
  const rawQuery = searchParams.get("q") ?? "";
  const query = rawQuery.trim();
  const debouncedQuery = useDebouncedValue(query, 300);
  const activeQuery = query.length > 0 ? debouncedQuery.trim() : "";
  const view = resolveView(searchParams.get("view"));
  const startInEdit = searchParams.get("mode") === "edit";

  const browseQuery = useReadPath(
    {
      path,
      path_depth: 1,
      fuzzy_search: activeQuery ? activeQuery : undefined,
    },
    { query: { enabled: !resolvingPath } },
  );

  // Clipboard naming must see every sibling, including files a fuzzy search
  // currently hides, so it reads the unfiltered folder listing. With no active
  // search this shares the browse query's cache entry.
  const pasteListingQuery = useReadPath(
    { path, path_depth: 1, fuzzy_search: undefined },
    { query: { enabled: !resolvingPath } },
  );

  const resetSelection = useCallback(() => {
    setSelecting(false);
    setSelection(EMPTY_SELECTION);
    setSelectionPath(null);
  }, []);

  const updateParams = useCallback(
    (updates: ParamUpdates, options?: { readonly replace?: boolean }) => {
      const next = new URLSearchParams(location.search);
      for (const [key, value] of Object.entries(updates)) {
        if (value === null || value === "") {
          next.delete(key);
        } else {
          next.set(key, String(value));
        }
      }
      const search = next.toString();
      navigate(
        {
          pathname: location.pathname,
          search: search.length > 0 ? `?${search}` : "",
        },
        { replace: options?.replace ?? false },
      );
    },
    [location.pathname, location.search, navigate],
  );

  const navigateLibrary = useCallback(
    (
      destination: LibraryDestination,
      updates?: ParamUpdates,
      options?: { readonly replace?: boolean; readonly state?: unknown },
    ) => {
      const next = new URLSearchParams(location.search);
      // Legacy keys never belong in a canonical resource URL. Clearing them
      // here also covers a redirect followed by an immediate action. `page`
      // is a one-shot deep link into one file, so it never follows navigation.
      for (const key of ["tab", "path", "file", "media", "page"]) {
        next.delete(key);
      }
      for (const [key, value] of Object.entries(updates ?? {})) {
        if (value === null || value === "") {
          next.delete(key);
        } else {
          next.set(key, String(value));
        }
      }
      const pathname =
        destination.kind === "folder"
          ? libraryFolderUrl(destination.path || "/")
          : libraryFileUrl(destination.fileId);
      const search = next.toString();
      navigate(
        { pathname, search: search.length > 0 ? `?${search}` : "" },
        { replace: options?.replace ?? false, state: options?.state ?? null },
      );
    },
    [location.search, navigate],
  );

  // Re-ingest lives at page level so progress survives closing the preview.
  // The hook owns enqueue/poll state; the callback invalidates both versions
  // and follows the new file when the preview is still on the source.
  const reingest = useFileReingest({
    onSuccess: (source, result) => {
      invalidateLibraryQueries(queryClient, {
        paths: true,
        stats: true,
        timeline: true,
        search: true,
        fileIds: [source.id, result.id],
      });
      toast.success(
        t("library.reingest.successToast", {
          name: result.file_name,
          version: result.version,
        }),
      );
      if (previewFileId === source.id) {
        navigateLibrary(
          { kind: "file", fileId: result.id },
          { chunk: null, mode: null },
          {
            replace: true,
            state: { libraryFolderPath: parentPath(result.raw_file_path) },
          },
        );
      }
    },
  });

  const openFolder = useCallback(
    (folderPath: string) => {
      resetSelection();
      navigateLibrary(
        { kind: "folder", path: folderPath || "/" },
        { chunk: null, q: null, mode: null },
      );
    },
    [navigateLibrary, resetSelection],
  );

  const openPreview = useCallback(
    (nextFileId: number) => {
      resetSelection();
      navigateLibrary(
        { kind: "file", fileId: nextFileId },
        { chunk: null, mode: null },
        { state: { libraryFolderPath: path } },
      );
    },
    [navigateLibrary, path, resetSelection],
  );

  const closePreview = useCallback(() => {
    navigateLibrary(
      { kind: "folder", path: previewFolderPath ?? path },
      { chunk: null, mode: null },
      { replace: true },
    );
  }, [navigateLibrary, path, previewFolderPath]);

  const handleEditModeChange = useCallback(
    (editing: boolean) => {
      updateParams({ mode: editing ? "edit" : null }, { replace: true });
    },
    [updateParams],
  );

  const openMarkdownEditor = useCallback(
    (nextFileId: number) => {
      resetSelection();
      navigateLibrary(
        { kind: "file", fileId: nextFileId },
        { mode: "edit", chunk: null, q: null },
        { state: { libraryFolderPath: path } },
      );
    },
    [navigateLibrary, path, resetSelection],
  );

  const openNewMarkdown = useCallback((directory: string) => {
    setNewMarkdownDirectory(normalizeLibraryPath(directory));
    setNewMarkdownOpen(true);
  }, []);

  const handleChunkChange = useCallback(
    (nextChunk: number) => {
      if (previewFileId === null) {
        return;
      }
      const chunk = Math.max(1, nextChunk);
      // Browsing chunks ends a `?page=` deep link, so the page view stays put.
      updateParams({ chunk, page: null }, { replace: true });
    },
    [previewFileId, updateParams],
  );

  const openUpload = useCallback(
    (targetPath?: string) => {
      setUploadTarget(targetPath ?? path);
      setUploadOpen(true);
    },
    [path],
  );

  const openCreatedFile = useCallback(
    (file: FileSchema) => {
      setUploadOpen(false);
      resetSelection();
      toast.success(
        t("library.page.archivedToast", {
          name: file.file_name,
          version: file.version,
        }),
      );
      invalidateLibraryQueries(queryClient, {
        paths: true,
        stats: true,
        timeline: true,
        search: true,
        fileIds: [file.id],
      });
      const nextPath = parentPath(file.raw_file_path);
      navigateLibrary(
        { kind: "file", fileId: file.id },
        { chunk: null, q: null, mode: null },
        { state: { libraryFolderPath: nextPath } },
      );
    },
    [navigateLibrary, queryClient, resetSelection, t, toast],
  );

  const handleQueryChange = useCallback(
    (value: string) => {
      updateParams({ q: value.length > 0 ? value : null }, { replace: true });
    },
    [updateParams],
  );

  const handleQuerySubmit = useCallback(
    (value: string) => {
      updateParams({ q: value.length > 0 ? value : null }, { replace: true });
    },
    [updateParams],
  );

  const clearQuery = useCallback(() => {
    updateParams({ q: null }, { replace: true });
  }, [updateParams]);

  const handleViewChange = useCallback(
    (nextView: LibraryView) => {
      updateParams({ view: nextView }, { replace: true });
    },
    [updateParams],
  );


  // The latest in-app paste, for the window-level listeners below.
  const pasteClipboardRef = useRef<() => Promise<void>>(() => Promise.resolve());

  // Clipboard files use the same ingest queue as drag/drop. Text paste in
  // inputs, textareas, and contenteditable regions is left to the browser.
  // Pasting is the one intake path that renames a colliding file: clipboard
  // names are often generic (`image.png`), and versioning over the previous
  // paste would silently hide it.
  //
  // A Ctrl/Cmd+V in the workspace with in-app items waiting arms
  // `pendingPasteRef`. The browser's paste event then decides: files on the OS
  // clipboard are newer than the in-app items (an in-app Copy replaces the OS
  // clipboard with the item paths), so they upload; otherwise the in-app items
  // paste. Browsers that fire no paste event fall back to the armed timer.
  useEffect(() => {
    const handlePaste = (event: ClipboardEvent) => {
      if (isTextEntryTarget(event.target)) {
        return;
      }
      const files = clipboardFiles(event.clipboardData);
      const pending = pendingPasteRef.current;
      if (pending !== null) {
        window.clearTimeout(pending);
        pendingPasteRef.current = null;
        if (files.length === 0) {
          event.preventDefault();
          void pasteClipboardRef.current();
          return;
        }
      }
      if (files.length === 0) {
        return;
      }
      event.preventDefault();
      const takenPaths = new Set<string>();
      for (const file of pasteListingQuery.data?.files ?? []) {
        takenPaths.add(file.raw_file_path);
      }
      for (const folder of pasteListingQuery.data?.directories ?? []) {
        takenPaths.add(folder.path);
      }
      const named = files.map((file, index) => nameClipboardFile(file, index));
      void enqueueFiles(named, path, { takenPaths });
    };
    window.addEventListener("paste", handlePaste);
    return () => window.removeEventListener("paste", handlePaste);
  }, [enqueueFiles, pasteListingQuery.data, path]);

  const handleOperationDone = useCallback(
    (result: FileSchema, targetFolder: string, mode: FileOperationMode) => {
      invalidateLibraryQueries(queryClient, {
        paths: true,
        stats: true,
        timeline: true,
        fileIds: [result.id],
      });
      if (mode === "move") {
        toast.success(
          t("library.page.movedToast", {
            name: result.file_name,
            folder: targetFolder,
          }),
        );
        if (previewFileId === result.id) {
          const nextPath = parentPath(result.raw_file_path);
          const chunk = requestedChunk > 1 ? requestedChunk : null;
          navigateLibrary(
            { kind: "file", fileId: result.id },
            { chunk, mode: null },
            { replace: true, state: { libraryFolderPath: nextPath } },
          );
        }
      } else {
        toast.success(
          t("library.page.copiedToast", {
            name: result.file_name,
            folder: targetFolder,
            id: result.id,
          }),
        );
      }
      setMoveCopyRequest(null);
    },
    [navigateLibrary, previewFileId, queryClient, requestedChunk, t, toast],
  );

  const handleRequestMoveCopy = useCallback(
    (file: FileOperationTarget, mode: FileOperationMode) => {
      setMoveCopyRequest({ file, mode });
    },
    [],
  );

  const handleRequestDelete = useCallback((target: FileOperationTarget) => {
    setDeleteRequest({
      file_id: target.file_id,
      file_name: target.file_name,
      raw_file_path: target.raw_file_path,
    });
  }, []);

  const handleRequestRename = useCallback((file: FileOperationTarget) => {
    setRenameRequest(file);
  }, []);

  const handleRequestRenameFolder = useCallback((folder: DirectorySchema) => {
    setRenameFolderRequest(folder);
  }, []);

  const handleRequestMoveCopyFolder = useCallback(
    (folder: DirectorySchema, mode: FileOperationMode) => {
      setFolderMoveCopyRequest({ folder, mode });
    },
    [],
  );

  const handleRequestDeleteFolder = useCallback((folder: DirectorySchema) => {
    setDeleteFolderRequest(folder);
  }, []);

  const handleFolderRenamed = useCallback(
    (result: FolderMutationSchema) => {
      const sourcePath = renameFolderRequest?.path ?? null;
      setRenameFolderRequest(null);
      resetSelection();
      if (sourcePath !== null && isPathInside(path, sourcePath)) {
        const nextPath = remapArchivePath(path, sourcePath, result.folder.path);
        if (previewFileId !== null) {
          navigateLibrary(
            { kind: "file", fileId: previewFileId },
            undefined,
            { replace: true, state: { libraryFolderPath: nextPath } },
          );
        } else {
          navigateLibrary(
            { kind: "folder", path: nextPath },
            undefined,
            { replace: true },
          );
        }
      }
    },
    [
      navigateLibrary,
      path,
      previewFileId,
      renameFolderRequest,
      resetSelection,
    ],
  );

  const handleFolderMoveCopyDone = useCallback(
    (result: FolderMutationSchema, mode: FileOperationMode) => {
      const request = folderMoveCopyRequest;
      setFolderMoveCopyRequest(null);
      resetSelection();
      if (
        mode === "move" &&
        request !== null &&
        isPathInside(path, request.folder.path)
      ) {
        const nextPath = remapArchivePath(
          path,
          request.folder.path,
          result.folder.path,
        );
        if (previewFileId !== null) {
          navigateLibrary(
            { kind: "file", fileId: previewFileId },
            undefined,
            { replace: true, state: { libraryFolderPath: nextPath } },
          );
        } else {
          navigateLibrary(
            { kind: "folder", path: nextPath },
            undefined,
            { replace: true },
          );
        }
      }
    },
    [
      folderMoveCopyRequest,
      navigateLibrary,
      path,
      previewFileId,
      resetSelection,
    ],
  );

  const handleFolderDeleted = useCallback(
    (result: LibraryDeleteResultSchema) => {
      const deletedPath = deleteFolderRequest?.path ?? null;
      setDeleteFolderRequest(null);
      resetSelection();
      const previewDeleted =
        previewFileId !== null && result.deleted_file_ids.includes(previewFileId);
      if (deletedPath !== null && isPathInside(path, deletedPath)) {
        navigateLibrary(
          { kind: "folder", path: parentPath(deletedPath) },
          { chunk: null, mode: null },
          { replace: true },
        );
      } else if (previewDeleted) {
        navigateLibrary(
          { kind: "folder", path },
          { chunk: null, mode: null },
          { replace: true },
        );
      }
    },
    [
      deleteFolderRequest,
      navigateLibrary,
      path,
      previewFileId,
      resetSelection,
    ],
  );

  const handleDeleted = useCallback(
    (deletedFileId: number) => {
      setDeleteRequest(null);
      setSelection((current) => withoutKeys(current, [fileKey(deletedFileId)]));
      if (previewFileId === deletedFileId) {
        navigateLibrary(
          { kind: "folder", path },
          { chunk: null, mode: null },
          { replace: true },
        );
      }
    },
    [navigateLibrary, path, previewFileId],
  );

  const listing = browseQuery.data;
  const sortedListing = useMemo(
    () => (listing ? sortListing(listing, sort) : undefined),
    [listing, sort],
  );
  const visibleFiles = useMemo(() => sortedListing?.files ?? [], [sortedListing]);
  const visibleFolders = useMemo(
    () => (activeQuery ? [] : sortedListing?.directories ?? []),
    [activeQuery, sortedListing],
  );
  const settling = query !== activeQuery;

  // The on-screen order (folders, then files) drives Shift ranges.
  const itemOrder = useMemo<readonly SelectionKey[]>(
    () => [
      ...visibleFolders.map((folder) => folderKey(folder.path)),
      ...visibleFiles.map((file) => fileKey(file.file_id)),
    ],
    [visibleFiles, visibleFolders],
  );
  // A selection belongs to one folder and only ever names visible items.
  const activeSelection = useMemo(
    () => (selectionPath === path ? pruneSelection(selection, itemOrder) : EMPTY_SELECTION),
    [itemOrder, path, selection, selectionPath],
  );
  const selectedKeys = activeSelection.keys;
  const selectedFiles = useMemo(
    () => visibleFiles.filter((file) => selectedKeys.has(fileKey(file.file_id))),
    [selectedKeys, visibleFiles],
  );
  const selectedFolders = useMemo(
    () => visibleFolders.filter((folder) => selectedKeys.has(folderKey(folder.path))),
    [selectedKeys, visibleFolders],
  );
  const selectedItems = useMemo<readonly LibraryItemRef[]>(
    () => [...selectedFolders.map(folderItemRef), ...selectedFiles.map(fileItemRef)],
    [selectedFiles, selectedFolders],
  );

  const toggleSelecting = useCallback(() => {
    // Entering Select mode keeps a click-made selection; leaving clears it.
    if (selecting) {
      setSelection(EMPTY_SELECTION);
    }
    setSelecting(!selecting);
    setSelectionPath(path);
  }, [path, selecting]);

  const toggleItem = useCallback(
    (key: SelectionKey) => {
      setSelection(toggleSelectionKey(activeSelection, key));
      setSelectionPath(path);
    },
    [activeSelection, path],
  );

  const selectItem = useCallback(
    (key: SelectionKey, modifiers: SelectionModifiers) => {
      setSelection(applySelectionClick(activeSelection, itemOrder, key, modifiers));
      setSelectionPath(path);
    },
    [activeSelection, itemOrder, path],
  );

  /** Right-clicking an unselected item selects it, like a desktop file manager. */
  const selectForMenu = useCallback(
    (key: SelectionKey) => {
      if (!activeSelection.keys.has(key)) {
        setSelection({ keys: new Set([key]), anchor: key });
        setSelectionPath(path);
      }
    },
    [activeSelection, path],
  );

  const selectAllVisible = useCallback(() => {
    setSelection(selectAllKeys(itemOrder));
    setSelectionPath(path);
  }, [itemOrder, path]);

  const clearSelection = useCallback(() => {
    setSelection(EMPTY_SELECTION);
  }, []);

  const exitSelection = useCallback(() => {
    setSelecting(false);
    setSelection(EMPTY_SELECTION);
  }, []);

  const selectFromMarquee = useCallback(
    (next: SelectionState) => {
      setSelection(next);
      setSelectionPath(path);
    },
    [path],
  );
  const marquee = useLibraryMarquee({
    selection: activeSelection,
    isBareCanvas,
    onSelect: selectFromMarquee,
  });
  const { consumeClick: consumeMarqueeClick, onPointerDown: startMarquee } = marquee;

  /**
   * Arrow keys, Home, and End move the focus between items: a plain move
   * selects only the new item, Shift extends the range from the anchor, and
   * Ctrl/Cmd (or Select mode) moves the focus without changing the selection.
   */
  const handleFocusKey = useCallback(
    (event: ReactKeyboardEvent<HTMLDivElement>): boolean => {
      const direction = FOCUS_KEYS[event.key];
      if (direction === undefined || event.altKey || isTextEntryTarget(event.target)) {
        return false;
      }
      const canvas = event.currentTarget;
      const owner =
        event.target instanceof Element
          ? event.target.closest<HTMLElement>("[data-selection-key]")
          : null;
      if (owner === null && event.target !== canvas) {
        return false;
      }
      // With no item focused (after a marquee, say) the move starts at the anchor.
      const current =
        (owner?.dataset.selectionKey as SelectionKey | undefined) ?? activeSelection.anchor;
      const target = nextFocusKey(itemOrder, itemRects(canvas), current, direction);
      if (target === null) {
        return false;
      }
      event.preventDefault();
      const modifiers = selectionModifiers(event);
      const focusOnly = selecting && !modifiers.range;
      setSelection(
        applyFocusMove(activeSelection, itemOrder, target, {
          toggle: modifiers.toggle || focusOnly,
          range: modifiers.range,
        }),
      );
      setSelectionPath(path);
      focusItem(canvas, target);
      return true;
    },
    [activeSelection, itemOrder, path, selecting],
  );

  /** An action on `origin` covers the whole selection when it is part of it. */
  const itemsForAction = useCallback(
    (origin: LibraryItemRef): readonly LibraryItemRef[] =>
      selectedItems.some((item) => sameItem(item, origin)) ? selectedItems : [origin],
    [selectedItems],
  );

  const dragItemsFor = useCallback(
    (origin: LibraryItemRef) => dragItemsFrom(origin, selectedItems),
    [selectedItems],
  );

  const requestBatchMove = useCallback(() => {
    if (selectedFiles.length === 0) {
      return;
    }
    setBatchMoveFiles(selectedFiles);
  }, [selectedFiles]);

  const requestDeleteSelected = useCallback(() => {
    const selectedCount = selectedFiles.length + selectedFolders.length;
    if (selectedCount === 0) {
      return;
    }
    setDeleteSelectionRequest({ files: selectedFiles, folders: selectedFolders });
  }, [selectedFiles, selectedFolders]);

  const requestDeleteCurrentFolder = useCallback(() => {
    if (path === "/") {
      return;
    }
    const segments = pathSegments(path);
    setDeleteSelectionRequest({
      files: [],
      folders: [
        {
          depth: segments.length,
          name: basename(path),
          path,
        },
      ],
      afterDeletePath: parentPath(path),
    });
  }, [path]);

  const handleSelectionDeleted = useCallback(
    (result: LibraryDeleteResultSchema) => {
      const afterDeletePath = deleteSelectionRequest?.afterDeletePath ?? null;
      setDeleteSelectionRequest(null);
      exitSelection();
      if (afterDeletePath !== null) {
        navigateLibrary(
          { kind: "folder", path: afterDeletePath },
          { chunk: null, q: null, mode: null },
          { replace: true },
        );
        return;
      }
      if (result.deleted_file_ids.includes(previewFileId ?? -1)) {
        navigateLibrary(
          { kind: "folder", path },
          { chunk: null, mode: null },
          { replace: true },
        );
      }
    },
    [
      deleteSelectionRequest,
      exitSelection,
      navigateLibrary,
      path,
      previewFileId,
    ],
  );

  const handleBatchMoveFinished = useCallback(
    (result: BatchMoveResult) => {
      invalidateLibraryQueries(queryClient, {
        paths: true,
        stats: true,
        timeline: true,
        fileIds: result.movedIds,
      });
      setSelection((current) => withoutKeys(current, result.movedIds.map(fileKey)));
      if (previewFileId !== null && result.movedIds.includes(previewFileId)) {
        const chunk = requestedChunk > 1 ? requestedChunk : null;
        navigateLibrary(
          { kind: "file", fileId: previewFileId },
          { chunk, mode: null },
          {
            replace: true,
            state: { libraryFolderPath: result.targetFolder },
          },
        );
      }
      if (result.movedIds.length > 0) {
        toast.success(
          t(
            result.movedIds.length === 1
              ? "library.batch.movedToastOne"
              : "library.batch.movedToastOther",
            {
              count: formatNumber(result.movedIds.length),
              folder: result.targetFolder,
            },
          ),
        );
      }
      if (result.skipped > 0) {
        toast.info(
          t(
            result.skipped === 1
              ? "library.batch.skippedToastOne"
              : "library.batch.skippedToastOther",
            { count: formatNumber(result.skipped), folder: result.targetFolder },
          ),
        );
      }
      if (result.failures.length > 0) {
        toast.error(
          t(
            result.failures.length === 1
              ? "library.batch.failuresToastOne"
              : "library.batch.failuresToastOther",
            { count: formatNumber(result.failures.length) },
          ),
        );
      } else {
        setBatchMoveFiles(null);
      }
    },
    [
      formatNumber,
      navigateLibrary,
      previewFileId,
      queryClient,
      requestedChunk,
      t,
      toast,
    ],
  );

  const handleNewMarkdownSaved = useCallback(
    (savedFile: FileSchema) => {
      resetSelection();
      const nextPath = parentPath(savedFile.raw_file_path);
      // Keep the editor dialog open for continuous editing. Only the folder
      // behind it follows the saved file so closing the dialog lands in place.
      navigateLibrary(
        { kind: "folder", path: nextPath },
        { chunk: null, q: null, mode: null },
      );
    },
    [navigateLibrary, resetSelection],
  );

  const downloadArchiveFile = useCallback((file: PathFileSchema) => {
    // A temporary anchor is safer than window.location: it never leaves the SPA
    // and reuses the download endpoint.
    startDownload(fileDownloadUrl(file.file_id), file.file_name);
  }, []);

  const downloadArchiveFolder = useCallback((folder: DirectorySchema) => {
    // The server streams the subtree as a ZIP; the browser names it.
    startDownload(getDownloadFolderUrl({ path: folder.path }));
  }, []);

  const putOnClipboard = useCallback(
    (items: readonly ClipboardItem[], mode: ClipboardMode) => {
      if (!user || items.length === 0) {
        return;
      }
      setLibraryClipboard(user.user_id, items, mode);
      if (items.length === 1) {
        toast.success(
          t(mode === "cut" ? "library.clipboard.cutToast" : "library.clipboard.copiedToast", {
            name: items[0].name,
          }),
        );
      } else {
        toast.success(
          t(
            mode === "cut"
              ? "library.clipboard.cutManyToast"
              : "library.clipboard.copiedManyToast",
            { count: formatNumber(items.length) },
          ),
        );
      }
    },
    [formatNumber, t, toast, user],
  );

  /** One error toast for a batch: the reason itself, or a count plus the first reason. */
  const reportTransferFailures = useCallback(
    (failures: readonly TransferFailure[], mode: FileOperationMode) => {
      if (failures.length === 0) {
        return;
      }
      const detail = describeError(failures[0].error);
      if (failures.length === 1) {
        toast.error(detail);
        return;
      }
      toast.error(
        t(
          mode === "move"
            ? "library.transfer.moveFailedToast"
            : "library.transfer.copyFailedToast",
          { count: formatNumber(failures.length), detail },
        ),
      );
    },
    [formatNumber, t, toast],
  );

  const invalidateAfterTransfer = useCallback(
    (fileIds: readonly number[]) => {
      invalidateLibraryQueries(queryClient, {
        paths: true,
        stats: true,
        timeline: true,
        search: true,
        fileIds: [...fileIds],
      });
    },
    [queryClient],
  );

  /** Move (or Alt: copy) dropped items into `targetFolder`, keeping their names. */
  const handleDropItems = useCallback(
    async (
      items: readonly LibraryItemRef[],
      targetFolder: string,
      mode: FileOperationMode,
    ) => {
      if (transferring) {
        return;
      }
      const plan = planDrop(items, targetFolder);
      if (plan.movable.length === 0) {
        return;
      }
      const entries: TransferEntry[] = plan.movable.map((item) => ({
        item,
        targetPath: joinArchivePath(targetFolder, item.name),
      }));
      setTransferring(true);
      try {
        const result = await runTransfer(entries, mode);
        if (result.succeeded.length > 0) {
          invalidateAfterTransfer(result.fileIds);
          if (mode === "move") {
            setSelection((current) => withoutKeys(current, result.succeeded.map(itemKey)));
          }
          const done = result.succeeded.length;
          let key: TranslationKey;
          if (mode === "move") {
            key = done === 1 ? "library.transfer.movedOne" : "library.transfer.movedOther";
          } else {
            key = done === 1 ? "library.transfer.copiedOne" : "library.transfer.copiedOther";
          }
          toast.success(t(key, { count: formatNumber(done), folder: targetFolder }));
        }
        if (plan.blocked.length > 0) {
          toast.info(
            t(
              plan.blocked.length === 1
                ? "library.transfer.skippedOne"
                : "library.transfer.skippedOther",
              { count: formatNumber(plan.blocked.length), folder: targetFolder },
            ),
          );
        }
        reportTransferFailures(result.failures, mode);
      } finally {
        setTransferring(false);
      }
    },
    [
      formatNumber,
      invalidateAfterTransfer,
      reportTransferFailures,
      t,
      toast,
      transferring,
    ],
  );

  const pasteClipboard = useCallback(async () => {
    if (clipboardItems.length === 0 || transferring) {
      return;
    }
    const mode = clipboardMode;
    const listingNow = pasteListingQuery.data;
    const existing = [
      ...(listingNow?.files ?? []).map((file) => file.file_name),
      ...(listingNow?.directories ?? []).map((folder) => folder.name),
    ];
    const groups = groupPastePlan(planPaste(clipboardItems, path, existing, mode), path);
    for (const item of groups.intoItself) {
      toast.error(t("library.clipboard.intoItself", { name: item.name }));
    }
    const transferMode: FileOperationMode = mode === "cut" ? "move" : "copy";
    setTransferring(true);
    try {
      const shared = await copySharedEntries(groups.shared);
      for (const error of shared.errors) {
        toast.error(describeError(error));
      }
      const result = await runTransfer(groups.own, transferMode);
      const pasted = shared.pasted + result.succeeded.length;
      if (pasted > 0) {
        invalidateAfterTransfer(result.fileIds);
        if (shared.queued > 0) {
          void queryClient.invalidateQueries({ queryKey: ["/api/v1/files/ingest-jobs"] });
        }
        toast.success(
          pasteSummary(mode, pasted, shared.queued, path, t, formatNumber),
        );
      }
      if (groups.alreadyHere > 0) {
        toast.info(
          t(
            groups.alreadyHere === 1
              ? "library.clipboard.alreadyHereOne"
              : "library.clipboard.alreadyHereOther",
            { count: formatNumber(groups.alreadyHere), folder: path },
          ),
        );
      }
      reportTransferFailures(result.failures, transferMode);
      // A cut is spent once its items moved; failed items stay cut for a retry.
      if (mode === "cut" && user) {
        const remaining = [
          ...groups.intoItself,
          ...result.failures.map((failure) => failure.item),
        ];
        if (remaining.length > 0) {
          setLibraryClipboard(user.user_id, remaining, "cut");
        } else {
          clearLibraryClipboard();
        }
      }
    } finally {
      setTransferring(false);
    }
  }, [
    clipboardItems,
    clipboardMode,
    formatNumber,
    invalidateAfterTransfer,
    pasteListingQuery.data,
    path,
    queryClient,
    reportTransferFailures,
    t,
    toast,
    transferring,
    user,
  ]);

  useEffect(() => {
    pasteClipboardRef.current = pasteClipboard;
  }, [pasteClipboard]);

  const runShortcut = useCallback(
    (shortcut: LibraryShortcut, event: KeyboardEvent) => {
      switch (shortcut) {
        case "copy":
        case "cut": {
          if (selectedItems.length === 0) {
            return;
          }
          // No preventDefault: the browser's copy/cut event follows and
          // replaces the OS clipboard with the item paths (see below).
          osClipboardTextRef.current = selectedItems.map((item) => item.path).join("\n");
          // A browser that fires no copy event must not hand this text to a
          // later, unrelated copy.
          window.setTimeout(() => {
            osClipboardTextRef.current = null;
          }, 0);
          putOnClipboard(selectedItems, shortcut === "cut" ? "cut" : "copy");
          return;
        }
        case "paste": {
          if (clipboardItems.length === 0 || event.repeat) {
            return;
          }
          if (pendingPasteRef.current !== null) {
            window.clearTimeout(pendingPasteRef.current);
          }
          pendingPasteRef.current = window.setTimeout(() => {
            pendingPasteRef.current = null;
            void pasteClipboardRef.current();
          }, PASTE_FALLBACK_MS);
          return;
        }
        case "selectAll": {
          if (itemOrder.length === 0) {
            return;
          }
          event.preventDefault();
          selectAllVisible();
          return;
        }
        case "clearSelection": {
          if (activeSelection.keys.size > 0) {
            clearSelection();
          } else if (clipboardMode === "cut" && clipboardItems.length > 0) {
            // Escape with nothing selected cancels a pending cut.
            clearLibraryClipboard();
          }
        }
      }
    },
    [
      activeSelection.keys.size,
      clearSelection,
      clipboardItems.length,
      clipboardMode,
      itemOrder.length,
      putOnClipboard,
      selectAllVisible,
      selectedItems,
    ],
  );

  const runShortcutRef = useRef(runShortcut);
  useEffect(() => {
    runShortcutRef.current = runShortcut;
  }, [runShortcut]);

  // Workspace shortcuts: Ctrl/Cmd+C, X, V, A and Escape. They never act while
  // focus is in a text field, while a dialog, drawer, or menu is open, or
  // outside the Files workspace; selected page text keeps the native copy.
  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.defaultPrevented) {
        return;
      }
      const shortcut = libraryShortcutFor(event);
      if (shortcut === null) {
        return;
      }
      const target = event.target;
      const page = pageRef.current;
      const allowed = shortcutAllowed(shortcut, {
        editableTarget: isTextEntryTarget(target),
        overlayOpen: overlayIsOpen(),
        insideWorkspace:
          target === document.body ||
          (target instanceof Node && page !== null && page.contains(target)),
        textSelected: pageTextIsSelected(),
      });
      if (allowed) {
        runShortcutRef.current(shortcut, event);
      }
    };
    // The copy/cut event right after an in-app Copy/Cut keystroke puts the
    // item paths on the OS clipboard, so a later OS file copy is recognisably
    // newer on paste.
    const handleClipboardWrite = (event: ClipboardEvent) => {
      const text = osClipboardTextRef.current;
      osClipboardTextRef.current = null;
      if (text === null || isTextEntryTarget(event.target) || !event.clipboardData) {
        return;
      }
      event.preventDefault();
      event.clipboardData.setData("text/plain", text);
    };
    const handlePointerDown = (event: PointerEvent) => {
      notePointerType(event.pointerType);
    };
    window.addEventListener("keydown", handleKeyDown);
    window.addEventListener("copy", handleClipboardWrite);
    window.addEventListener("cut", handleClipboardWrite);
    window.addEventListener("pointerdown", handlePointerDown, true);
    return () => {
      window.removeEventListener("keydown", handleKeyDown);
      window.removeEventListener("copy", handleClipboardWrite);
      window.removeEventListener("cut", handleClipboardWrite);
      window.removeEventListener("pointerdown", handlePointerDown, true);
      if (pendingPasteRef.current !== null) {
        window.clearTimeout(pendingPasteRef.current);
        pendingPasteRef.current = null;
      }
    };
  }, []);

  const handleCanvasClick = useCallback(
    (event: ReactMouseEvent<HTMLDivElement>) => {
      // The click that ends a marquee drag keeps what the band selected; a
      // Shift or Ctrl/Cmd click on bare canvas keeps the selection too.
      if (consumeMarqueeClick()) {
        return;
      }
      const modified = event.shiftKey || event.ctrlKey || event.metaKey;
      if (!modified && isEmptySpace(event.target)) {
        clearSelection();
      }
    },
    [clearSelection, consumeMarqueeClick],
  );

  const copyArchivePath = useCallback(
    async (archivePath: string) => {
      try {
        await writeClipboard(archivePath);
        toast.success(t("library.contextMenu.pathCopied"));
      } catch {
        toast.error(t("core.copy.failed"));
      }
    },
    [t, toast],
  );

  const openFileContextMenu = useCallback(
    (event: LibraryContextMenuTrigger, file: PathFileSchema) => {
      event.preventDefault();
      event.stopPropagation();
      selectForMenu(fileKey(file.file_id));
      const returnFocus =
        event.currentTarget instanceof HTMLElement
          ? event.currentTarget
          : null;
      setContextMenu({
        x: event.clientX,
        y: event.clientY,
        target: { kind: "file", file },
        returnFocus,
      });
    },
    [selectForMenu],
  );

  const openFolderContextMenu = useCallback(
    (event: LibraryContextMenuTrigger, folder: DirectorySchema) => {
      event.preventDefault();
      event.stopPropagation();
      selectForMenu(folderKey(folder.path));
      const returnFocus =
        event.currentTarget instanceof HTMLElement
          ? event.currentTarget
          : null;
      setContextMenu({
        x: event.clientX,
        y: event.clientY,
        target: { kind: "folder", folder },
        returnFocus,
      });
    },
    [selectForMenu],
  );

  const closeContextMenu = useCallback(() => {
    setContextMenu(null);
  }, []);

  const openEmptyContextMenu = useCallback(
    (x: number, y: number, returnFocus: HTMLElement | null) => {
      setContextMenu({ x, y, target: { kind: "empty" }, returnFocus });
    },
    [],
  );

  // Right-click on empty canvas space. Cards and rows open their own menus and
  // stop propagation; a control without its own menu keeps the native one.
  const handleCanvasContextMenu = useCallback(
    (event: ReactMouseEvent<HTMLDivElement>) => {
      if (event.target !== event.currentTarget && startsOnItem(event.target)) {
        return;
      }
      event.preventDefault();
      openEmptyContextMenu(event.clientX, event.clientY, event.currentTarget);
    },
    [openEmptyContextMenu],
  );

  const handleCanvasKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLDivElement>) => {
      if (handleFocusKey(event)) {
        return;
      }
      if (event.target !== event.currentTarget || !isMenuKey(event)) {
        return;
      }
      event.preventDefault();
      const rect = event.currentTarget.getBoundingClientRect();
      openEmptyContextMenu(rect.left + 24, rect.top + 24, event.currentTarget);
    },
    [handleFocusKey, openEmptyContextMenu],
  );

  const cancelLongPress = useCallback(() => {
    if (longPressRef.current !== null) {
      window.clearTimeout(longPressRef.current.timer);
      longPressRef.current = null;
    }
  }, []);

  // Touch browsers that never fire `contextmenu` (iOS Safari) get the same
  // empty-space menu from a long press. Item cards keep their own menus.
  const handleCanvasPointerDown = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      startMarquee(event);
      if (event.pointerType !== "touch" || startsOnItem(event.target)) {
        return;
      }
      cancelLongPress();
      const { clientX, clientY } = event;
      const surface = event.currentTarget;
      const timer = window.setTimeout(() => {
        longPressRef.current = null;
        openEmptyContextMenu(clientX, clientY, surface);
      }, LONG_PRESS_MS);
      longPressRef.current = { timer, x: clientX, y: clientY };
    },
    [cancelLongPress, openEmptyContextMenu, startMarquee],
  );

  const handleCanvasPointerMove = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      const pending = longPressRef.current;
      if (
        pending !== null &&
        Math.hypot(event.clientX - pending.x, event.clientY - pending.y) > LONG_PRESS_SLOP_PX
      ) {
        cancelLongPress();
      }
    },
    [cancelLongPress],
  );

  useEffect(() => cancelLongPress, [cancelLongPress]);

  const contextMenuItems = useMemo<readonly ContextMenuItem[]>(() => {
    if (!contextMenu) {
      return [];
    }

    if (contextMenu.target.kind === "empty") {
      const count = clipboardItems.length;
      return [
        {
          id: "paste",
          label:
            count > 0
              ? t("library.contextMenu.pasteCount", { count: formatNumber(count) })
              : t("library.contextMenu.paste"),
          icon: "layers",
          disabled: count === 0 || transferring,
          onSelect: () => void pasteClipboard(),
        },
        {
          id: "newFolder",
          label: t("library.contextMenu.newFolder"),
          icon: "folder",
          onSelect: () => setNewFolderOpen(true),
        },
      ];
    }

    if (contextMenu.target.kind === "file") {
      const file = contextMenu.target.file;
      const items: ContextMenuItem[] = [
        {
          id: "open",
          label: t("library.contextMenu.open"),
          icon: "file",
          onSelect: () => openPreview(file.file_id),
        },
      ];

      if (isMarkdownFile(file.raw_file_path)) {
        items.push({
          id: "edit",
          label: t("library.contextMenu.editMarkdown"),
          icon: "pencil",
          onSelect: () => openMarkdownEditor(file.file_id),
        });
      }

      items.push(
        {
          id: "download",
          label: t("library.contextMenu.download"),
          icon: "arrow-down",
          disabled: !file.has_original,
          onSelect: () => downloadArchiveFile(file),
        },
        {
          id: "rename",
          label: t("library.common.rename"),
          icon: "pencil",
          onSelect: () => handleRequestRename(file),
        },
        {
          id: "copyItem",
          label: t("library.contextMenu.copyItem"),
          icon: "copy",
          onSelect: () => putOnClipboard(itemsForAction(fileItemRef(file)), "copy"),
        },
        {
          id: "cutItem",
          label: t("library.contextMenu.cutItem"),
          icon: "scissors",
          onSelect: () => putOnClipboard(itemsForAction(fileItemRef(file)), "cut"),
        },
        {
          id: "share",
          label: t("library.contextMenu.share"),
          icon: "users",
          onSelect: () =>
            setShareTarget({ kind: "file", fileId: file.file_id, name: file.file_name }),
        },
        {
          id: "move",
          label: t("library.contextMenu.move"),
          icon: "branch",
          onSelect: () => handleRequestMoveCopy(file, "move"),
        },
        {
          id: "copy",
          label: t("library.contextMenu.copy"),
          icon: "copy",
          onSelect: () => handleRequestMoveCopy(file, "copy"),
        },
        {
          id: "delete",
          label: t("library.contextMenu.delete"),
          icon: "paperBasket",
          danger: true,
          onSelect: () => handleRequestDelete(file),
        },
        {
          id: "copyPath",
          label: t("library.contextMenu.copyPath"),
          icon: "copy",
          onSelect: () => void copyArchivePath(file.raw_file_path),
        },
      );
      return items;
    }

    const folder = contextMenu.target.folder;
    return [
      {
        id: "open",
        label: t("library.contextMenu.openFolder"),
        icon: "folder",
        onSelect: () => openFolder(folder.path),
      },
      {
        id: "download",
        label: t("library.contextMenu.downloadZip"),
        icon: "arrow-down",
        onSelect: () => downloadArchiveFolder(folder),
      },
      {
        id: "renameFolder",
        label: t("library.contextMenu.renameFolder"),
        icon: "pencil",
        onSelect: () => handleRequestRenameFolder(folder),
      },
      {
        id: "copyItem",
        label: t("library.contextMenu.copyItem"),
        icon: "copy",
        onSelect: () => putOnClipboard(itemsForAction(folderItemRef(folder)), "copy"),
      },
      {
        id: "cutItem",
        label: t("library.contextMenu.cutItem"),
        icon: "scissors",
        onSelect: () => putOnClipboard(itemsForAction(folderItemRef(folder)), "cut"),
      },
      {
        id: "share",
        label: t("library.contextMenu.share"),
        icon: "users",
        onSelect: () =>
          setShareTarget({ kind: "folder", path: folder.path, name: folder.name }),
      },
      {
        id: "newMarkdownHere",
        label: t("library.contextMenu.newMarkdownHere"),
        icon: "file",
        onSelect: () => openNewMarkdown(folder.path),
      },
      {
        id: "uploadHere",
        label: t("library.contextMenu.uploadHere"),
        icon: "plus",
        onSelect: () => openUpload(folder.path),
      },
      {
        id: "moveFolder",
        label: t("library.contextMenu.moveFolder"),
        icon: "branch",
        onSelect: () => handleRequestMoveCopyFolder(folder, "move"),
      },
      {
        id: "copyFolder",
        label: t("library.contextMenu.copyFolder"),
        icon: "copy",
        onSelect: () => handleRequestMoveCopyFolder(folder, "copy"),
      },
      {
        id: "deleteFolder",
        label: t("library.contextMenu.deleteFolder"),
        icon: "paperBasket",
        danger: true,
        onSelect: () => handleRequestDeleteFolder(folder),
      },
      {
        id: "copyPath",
        label: t("library.contextMenu.copyPath"),
        icon: "copy",
        onSelect: () => void copyArchivePath(folder.path),
      },
    ];
  }, [
    clipboardItems.length,
    contextMenu,
    copyArchivePath,
    downloadArchiveFile,
    downloadArchiveFolder,
    formatNumber,
    itemsForAction,
    pasteClipboard,
    putOnClipboard,
    transferring,
    handleRequestDelete,
    handleRequestDeleteFolder,
    handleRequestMoveCopy,
    handleRequestMoveCopyFolder,
    handleRequestRename,
    handleRequestRenameFolder,
    openFolder,
    openMarkdownEditor,
    openNewMarkdown,
    openPreview,
    openUpload,
    t,
  ]);

  const folderSuggestions = useMemo(() => {
    const suggestions: string[] = [];
    const seen = new Set<string>();
    const add = (candidate: string) => {
      if (!seen.has(candidate)) {
        seen.add(candidate);
        suggestions.push(candidate);
      }
    };
    add(path);
    if (path !== "/") {
      add(parentPath(path));
    }
    const segments = pathSegments(path);
    for (let index = 1; index <= segments.length; index += 1) {
      add(`/${segments.slice(0, index).join("/")}`);
    }
    for (const folder of listing?.directories ?? []) {
      add(folder.path);
    }
    add("/");
    return suggestions;
  }, [listing?.directories, path]);

  const selectionBarProps = {
    selecting,
    selectedFileCount: selectedFiles.length,
    selectedFolderCount: selectedFolders.length,
    visibleCount: visibleFiles.length + visibleFolders.length,
    onSelectAll: selectAllVisible,
    onClear: clearSelection,
    onCopySelected: () => putOnClipboard(selectedItems, "copy"),
    onCutSelected: () => putOnClipboard(selectedItems, "cut"),
    onMoveSelected: requestBatchMove,
    onDeleteSelected: requestDeleteSelected,
    onExit: exitSelection,
  };

  let panelContent: ReactNode = null;
  if (sortedListing) {
    panelContent = (
      <LibraryFilesContent
        listing={{ ...sortedListing, directories: visibleFolders }}
        path={path}
        query={activeQuery}
        view={view}
        selecting={selecting}
        selectedKeys={selectedKeys}
        cutMarkers={cutMarkers}
        onToggleItem={toggleItem}
        onSelectItem={selectItem}
        dragItemsFor={dragItemsFor}
        onDropItems={(items, targetFolder, mode) => {
          void handleDropItems(items, targetFolder, mode);
        }}
        onOpenFolder={openFolder}
        onOpenFile={openPreview}
        onEditFile={openMarkdownEditor}
        onFileContextMenu={openFileContextMenu}
        onFolderContextMenu={openFolderContextMenu}
        onUpload={() => openUpload()}
        onUploadHere={(folderPath) => openUpload(folderPath)}
        onNewMarkdownHere={openNewMarkdown}
        onCopyPath={(folderPath) => {
          void copyArchivePath(folderPath);
        }}
        onRequestRenameFolder={handleRequestRenameFolder}
        onRequestMoveCopyFolder={handleRequestMoveCopyFolder}
        onRequestDeleteFolder={handleRequestDeleteFolder}
        onNewFolder={() => setNewFolderOpen(true)}
        onClearSearch={clearQuery}
        onOpenRoot={() => openFolder("/")}
        onRequestMove={handleRequestMoveCopy}
        onRequestDelete={handleRequestDelete}
        onFilesDropped={(files, targetFolder) => {
          void enqueueFiles(files, targetFolder);
        }}
      />
    );
  }

  return (
    <div className="library-page" ref={pageRef}>
      <h1 className="visually-hidden">{t("library.page.title")}</h1>

      <LibraryToolbar
        path={path}
        rawQuery={rawQuery}
        activeQuery={activeQuery}
        sort={sort}
        view={view}
        selecting={selecting}
        folderCount={visibleFolders.length}
        fileCount={visibleFiles.length}
        loading={browseQuery.isLoading}
        settling={settling}
        onNavigate={openFolder}
        onQueryChange={handleQueryChange}
        onQuerySubmit={handleQuerySubmit}
        onClearQuery={clearQuery}
        onSortChange={setSort}
        onOpenShared={() => navigate(librarySharedUrl())}
        onViewChange={handleViewChange}
        onToggleSelecting={toggleSelecting}
        onUpload={() => openUpload()}
        onNewFolder={() => setNewFolderOpen(true)}
        onDeleteFolder={requestDeleteCurrentFolder}
        onNewMarkdown={() => openNewMarkdown(path)}
        onDropItems={(items, targetFolder, mode) => {
          void handleDropItems(items, targetFolder, mode);
        }}
      />

      <div
        className="library-canvas"
        id="library-panel"
        role="tabpanel"
        aria-labelledby="library-tab-files"
        aria-keyshortcuts="Shift+F10 Control+C Control+X Control+V Control+A Escape ArrowUp ArrowDown ArrowLeft ArrowRight Shift+ArrowUp Shift+ArrowDown Home End"
        tabIndex={0}
        onClick={handleCanvasClick}
        onContextMenu={handleCanvasContextMenu}
        onKeyDown={handleCanvasKeyDown}
        onPointerDown={handleCanvasPointerDown}
        onPointerMove={handleCanvasPointerMove}
        onPointerUp={cancelLongPress}
        onPointerCancel={cancelLongPress}
      >
        <LibraryUploadTray
          tasks={uploadTasks}
          onRetry={handleRetryTask}
          onDismiss={dismissUploads}
        />

        <LibrarySelectionBarSlot placement="top" {...selectionBarProps} />

        {browseQuery.error && isNotFoundError(browseQuery.error) ? (
          <Panel tone="plain" className="library-not-found">
            <p className="eyebrow">{t("library.page.pathNotFoundEyebrow")}</p>
            <h2>{t("library.page.pathNotFoundTitle")}</h2>
            <p>
              {t("library.page.pathNotFoundBefore")}
              <code>{path}</code>
              {t("library.page.pathNotFoundAfter")}
            </p>
            <div className="library-not-found__actions">
              <Button variant="secondary" size="sm" onClick={() => openFolder("/")}>
                {t("library.common.backToRoot")}
              </Button>
            </div>
          </Panel>
        ) : (
          <QueryState
            loading={resolvingPath || browseQuery.isLoading}
            error={browseQuery.error}
            loadingLabel={t("library.page.loadingShelf")}
          >
            {panelContent}
          </QueryState>
        )}

        <LibrarySelectionBarSlot placement="bottom" {...selectionBarProps} />

        {marquee.band ? (
          <div
            className="library-marquee"
            aria-hidden="true"
            style={{
              left: marquee.band.left,
              top: marquee.band.top,
              width: marquee.band.right - marquee.band.left,
              height: marquee.band.bottom - marquee.band.top,
            }}
          />
        ) : null}
      </div>

      {uploadOpen ? (
        <UploadDialog
          currentPath={uploadTarget}
          onClose={() => setUploadOpen(false)}
          onUploadFiles={(files) => {
            void enqueueFiles(files, uploadTarget);
          }}
          onUploaded={openCreatedFile}
        />
      ) : null}

      {newFolderOpen ? (
        <NewFolderDialog
          currentPath={path}
          onClose={() => setNewFolderOpen(false)}
          onCreated={(createdPath) => {
            setNewFolderOpen(false);
            openFolder(createdPath);
          }}
        />
      ) : null}

      {newMarkdownOpen ? (
        <MarkdownEditorDialog
          defaultDirectory={newMarkdownDirectory}
          onClose={() => setNewMarkdownOpen(false)}
          onSaved={handleNewMarkdownSaved}
        />
      ) : null}

      {moveCopyRequest ? (
        <MoveCopyDialog
          file={moveCopyRequest.file}
          mode={moveCopyRequest.mode}
          currentPath={path}
          suggestions={folderSuggestions}
          onClose={() => setMoveCopyRequest(null)}
          onDone={handleOperationDone}
        />
      ) : null}

      <RenameRequestDialog
        request={renameRequest}
        onClose={() => setRenameRequest(null)}
      />

      <FolderDialogSlots
        renameRequest={renameFolderRequest}
        moveCopyRequest={folderMoveCopyRequest}
        deleteRequest={deleteFolderRequest}
        currentPath={path}
        onCloseRename={() => setRenameFolderRequest(null)}
        onRenamed={handleFolderRenamed}
        onCloseMoveCopy={() => setFolderMoveCopyRequest(null)}
        onMoveCopyDone={handleFolderMoveCopyDone}
        onCloseDelete={() => setDeleteFolderRequest(null)}
        onDeleted={handleFolderDeleted}
      />

      {batchMoveFiles ? (
        <BatchMoveDialog
          files={batchMoveFiles}
          currentPath={path}
          suggestions={folderSuggestions}
          onClose={() => setBatchMoveFiles(null)}
          onFinished={handleBatchMoveFinished}
        />
      ) : null}

      <DeleteSelectionDialogRequest
        request={deleteSelectionRequest}
        onClose={() => setDeleteSelectionRequest(null)}
        onDeleted={handleSelectionDeleted}
      />

      {deleteRequest ? (
        <DeleteFileDialog
          fileId={deleteRequest.file_id}
          fileName={deleteRequest.file_name}
          rawFilePath={deleteRequest.raw_file_path}
          onClose={() => setDeleteRequest(null)}
          onDeleted={() => handleDeleted(deleteRequest.file_id)}
        />
      ) : null}

      {previewFileId !== null ? (
        <FilePreviewModal
          fileId={previewFileId}
          requestedChunk={requestedChunk}
          pageTarget={pageTarget}
          startInEdit={startInEdit}
          onClose={closePreview}
          onChunkChange={handleChunkChange}
          onFileVersionChange={(nextFileId) => {
            navigateLibrary(
              { kind: "file", fileId: nextFileId },
              { mode: "edit", chunk: null },
              { replace: true, state: { libraryFolderPath: path } },
            );
          }}
          onEditModeChange={handleEditModeChange}
          onMove={(target) => handleRequestMoveCopy(target, "move")}
          onCopy={(target) => handleRequestMoveCopy(target, "copy")}
          onRename={handleRequestRename}
          onDelete={handleRequestDelete}
          reingestActive={reingest.busy}
          onReingest={reingest.open}
        />
      ) : null}

      {reingest.sourceFile ? (
        <ReingestDialog
          sourceFile={reingest.sourceFile}
          phase={reingest.phase}
          job={reingest.job}
          result={reingest.result}
          failureMessage={reingest.failureMessage}
          onConfirm={reingest.confirm}
          onClose={reingest.close}
        />
      ) : null}

      {shareTarget ? (
        <ShareDialog target={shareTarget} onClose={() => setShareTarget(null)} />
      ) : null}

      {contextMenu ? (
        <ContextMenu
          x={contextMenu.x}
          y={contextMenu.y}
          items={contextMenuItems}
          label={t("library.contextMenu.label")}
          onClose={closeContextMenu}
          returnFocus={contextMenu.returnFocus}
        />
      ) : null}
    </div>
  );
}
