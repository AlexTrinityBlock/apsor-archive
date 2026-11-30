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
import {
  copyFile,
  moveFile,
} from "../generated-apis-types/files/files";
import {
  copyFolder,
  getDownloadFolderUrl,
} from "../generated-apis-types/folders/folders";
import { copySharedItem } from "../generated-apis-types/shares/shares";
import { useAuth } from "../auth/AuthProvider";
import { useReadPath } from "../generated-apis-types/tree/tree";
import { basename, parentPath, pathSegments } from "../../lib/format";
import {
  libraryFileUrl,
  libraryFolderUrl,
  libraryMemoriesUrl,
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
import { useI18n } from "../i18n";
import { useDebouncedValue } from "../hook/useDebouncedValue";
import { fileDownloadUrl } from "../viewer/component/viewer-utils";
import { BatchMoveDialog, type BatchMoveResult } from "./component/BatchMoveDialog";
import { DeleteFileDialog } from "./component/DeleteFileDialog";
import { FilePreviewModal } from "./component/FilePreviewModal";
import { LibraryFilesContent } from "./component/LibraryFilesContent";
import { LibraryToolbar } from "./component/LibraryToolbar";
import { LibraryUploadTray } from "./component/LibraryUploadTray";
import { MarkdownEditorDialog } from "./component/MarkdownEditorDialog";
import { MoveCopyDialog } from "./component/MoveCopyDialog";
import { NewFolderDialog } from "./component/NewFolderDialog";
import { ReingestDialog } from "./component/ReingestDialog";
import { ShareDialog, type ShareTarget } from "./component/ShareDialog";
import {
  pastesIntoItself,
  planPaste,
  setLibraryClipboard,
  useLibraryClipboard,
  type ClipboardItem,
} from "./component/library-clipboard";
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
  sameArchivePath,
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

const EMPTY_SELECTED_FILE_IDS: ReadonlySet<number> = new Set<number>();
const EMPTY_SELECTED_FOLDER_PATHS: ReadonlySet<string> = new Set<string>();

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
  const clipboardItems = useLibraryClipboard(user?.user_id);
  const [shareTarget, setShareTarget] = useState<ShareTarget | null>(null);
  const [pasting, setPasting] = useState(false);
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
  const [selectedFileIds, setSelectedFileIds] = useState<ReadonlySet<number>>(
    () => new Set<number>(),
  );
  const [selectedFolderPaths, setSelectedFolderPaths] = useState<
    ReadonlySet<string>
  >(() => new Set<string>());
  const [selectionPath, setSelectionPath] = useState<string | null>(null);
  const [batchMoveFiles, setBatchMoveFiles] = useState<readonly PathFileSchema[] | null>(null);
  const [deleteSelectionRequest, setDeleteSelectionRequest] =
    useState<DeleteSelectionRequest | null>(null);
  const [sort, setSort] = useState<LibrarySort>("modified");

  const previewFileId = route.fileId;
  const { previewFolderPath, path, resolvingPath } = usePreviewRoute(route);

  const requestedChunk = parsePositiveInt(searchParams.get("chunk")) ?? 1;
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
    setSelectedFileIds(new Set<number>());
    setSelectedFolderPaths(new Set<string>());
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
      // here also covers a redirect followed by an immediate action.
      for (const key of ["tab", "path", "file", "media"]) {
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
      updateParams({ chunk }, { replace: true });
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


  // Clipboard files use the same ingest queue as drag/drop. Text paste in
  // inputs, textareas, and contenteditable regions is left to the browser.
  // Pasting is the one intake path that renames a colliding file: clipboard
  // names are often generic (`image.png`), and versioning over the previous
  // paste would silently hide it.
  useEffect(() => {
    const handlePaste = (event: ClipboardEvent) => {
      if (isEditablePasteTarget(event.target)) {
        return;
      }
      const files = clipboardFiles(event.clipboardData);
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

  const handleDropMoveCopy = useCallback(
    async (file: FileOperationTarget, targetFolder: string, mode: FileOperationMode) => {
      if (mode === "move" && sameArchivePath(parentPath(file.raw_file_path), targetFolder)) {
        toast.info(
          t("library.page.alreadyThereToast", {
            name: file.file_name,
            folder: targetFolder,
          }),
        );
        return;
      }
      const targetPath = joinArchivePath(targetFolder, file.file_name);
      try {
        const result =
          mode === "move"
            ? await moveFile(file.file_id, { path: targetPath })
            : await copyFile(file.file_id, { path: targetPath });
        handleOperationDone(result, targetFolder, mode);
      } catch (error) {
        toast.error(describeError(error));
      }
    },
    [handleOperationDone, t, toast],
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
      setSelectedFileIds((current) => {
        if (!current.has(deletedFileId)) {
          return current;
        }
        const next = new Set(current);
        next.delete(deletedFileId);
        return next;
      });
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

  const activeSelectedFileIds =
    selectionPath === path ? selectedFileIds : EMPTY_SELECTED_FILE_IDS;
  const activeSelectedFolderPaths =
    selectionPath === path ? selectedFolderPaths : EMPTY_SELECTED_FOLDER_PATHS;
  const selectedFiles = useMemo(
    () => visibleFiles.filter((file) => activeSelectedFileIds.has(file.file_id)),
    [activeSelectedFileIds, visibleFiles],
  );
  const selectedFolders = useMemo(
    () => visibleFolders.filter((folder) => activeSelectedFolderPaths.has(folder.path)),
    [activeSelectedFolderPaths, visibleFolders],
  );

  const toggleSelecting = useCallback(() => {
    setSelecting((current) => !current);
    setSelectedFileIds(new Set<number>());
    setSelectedFolderPaths(new Set<string>());
    setSelectionPath(path);
  }, [path]);

  const toggleSelected = useCallback(
    (selectedFileId: number) => {
      setSelectedFileIds((current) => {
        const next = new Set(selectionPath === path ? current : []);
        if (next.has(selectedFileId)) {
          next.delete(selectedFileId);
        } else {
          next.add(selectedFileId);
        }
        return next;
      });
      setSelectionPath(path);
    },
    [path, selectionPath],
  );

  const toggleSelectedFolder = useCallback(
    (folderPath: string) => {
      setSelectedFolderPaths((current) => {
        const next = new Set(selectionPath === path ? current : []);
        if (next.has(folderPath)) {
          next.delete(folderPath);
        } else {
          next.add(folderPath);
        }
        return next;
      });
      setSelectionPath(path);
    },
    [path, selectionPath],
  );

  const selectAllVisible = useCallback(() => {
    setSelectedFileIds(new Set(visibleFiles.map((file) => file.file_id)));
    setSelectedFolderPaths(new Set(visibleFolders.map((folder) => folder.path)));
    setSelectionPath(path);
  }, [path, visibleFiles, visibleFolders]);

  const clearSelection = useCallback(() => {
    setSelectedFileIds(new Set<number>());
    setSelectedFolderPaths(new Set<string>());
  }, []);

  const exitSelection = useCallback(() => {
    setSelecting(false);
    setSelectedFileIds(new Set<number>());
    setSelectedFolderPaths(new Set<string>());
  }, []);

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
      const moved = new Set(result.movedIds);
      setSelectedFileIds((current) => {
        const next = new Set([...current].filter((id) => !moved.has(id)));
        return next.size === current.size ? current : next;
      });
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

  const copyToLibraryClipboard = useCallback(
    (item: ClipboardItem) => {
      if (!user) {
        return;
      }
      setLibraryClipboard(user.user_id, [item]);
      toast.success(t("library.clipboard.copiedToast", { name: item.name }));
    },
    [t, toast, user],
  );

  const pasteClipboard = useCallback(async () => {
    if (clipboardItems.length === 0 || pasting) {
      return;
    }
    const listingNow = pasteListingQuery.data;
    const existing = [
      ...(listingNow?.files ?? []).map((file) => file.file_name),
      ...(listingNow?.directories ?? []).map((folder) => folder.name),
    ];
    const plan = planPaste(clipboardItems, path, existing);
    setPasting(true);
    let pasted = 0;
    let queued = 0;
    try {
      for (const { item, targetPath } of plan) {
        if (pastesIntoItself(item, path)) {
          toast.error(t("library.clipboard.intoItself", { name: item.name }));
          continue;
        }
        try {
          if (item.source === "own" && item.kind === "file") {
            await copyFile(item.fileId, { path: targetPath });
          } else if (item.source === "own") {
            await copyFolder({ path: item.path, target_path: targetPath });
          } else if (item.kind === "file") {
            const result = await copySharedItem(item.shareId, {
              file_id: item.fileId,
              target_path: targetPath,
            });
            queued += result.job_ids.length;
          } else {
            const result = await copySharedItem(item.shareId, {
              path: item.path,
              target_path: targetPath,
            });
            queued += result.job_ids.length;
          }
          pasted += 1;
        } catch (error) {
          toast.error(describeError(error));
        }
      }
    } finally {
      setPasting(false);
    }
    if (pasted > 0) {
      invalidateLibraryQueries(queryClient, {
        paths: true,
        stats: true,
        timeline: true,
        search: true,
      });
      if (queued > 0) {
        void queryClient.invalidateQueries({ queryKey: ["/api/v1/files/ingest-jobs"] });
      }
      toast.success(
        queued > 0
          ? t("library.clipboard.queuedToast", {
              count: formatNumber(queued),
              folder: path,
            })
          : t("library.clipboard.pastedToast", {
              count: formatNumber(pasted),
              folder: path,
            }),
      );
    }
  }, [
    clipboardItems,
    formatNumber,
    pasteListingQuery.data,
    path,
    pasting,
    queryClient,
    t,
    toast,
  ]);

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
    [],
  );

  const openFolderContextMenu = useCallback(
    (event: LibraryContextMenuTrigger, folder: DirectorySchema) => {
      event.preventDefault();
      event.stopPropagation();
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
    [],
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
      if (event.target !== event.currentTarget || !isMenuKey(event)) {
        return;
      }
      event.preventDefault();
      const rect = event.currentTarget.getBoundingClientRect();
      openEmptyContextMenu(rect.left + 24, rect.top + 24, event.currentTarget);
    },
    [openEmptyContextMenu],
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
    [cancelLongPress, openEmptyContextMenu],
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
          disabled: count === 0 || pasting,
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
          onSelect: () =>
            copyToLibraryClipboard({
              source: "own",
              kind: "file",
              fileId: file.file_id,
              name: file.file_name,
              path: file.raw_file_path,
            }),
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
          icon: "trash",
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
        onSelect: () =>
          copyToLibraryClipboard({
            source: "own",
            kind: "folder",
            name: folder.name,
            path: folder.path,
          }),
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
        icon: "trash",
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
    copyToLibraryClipboard,
    downloadArchiveFile,
    downloadArchiveFolder,
    formatNumber,
    pasteClipboard,
    pasting,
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

  let panelContent: ReactNode = null;
  if (sortedListing) {
    panelContent = (
      <LibraryFilesContent
        listing={{ ...sortedListing, directories: visibleFolders }}
        path={path}
        query={activeQuery}
        view={view}
        selecting={selecting}
        selectedFileIds={activeSelectedFileIds}
        selectedFolderPaths={activeSelectedFolderPaths}
        onToggleSelected={toggleSelected}
        onToggleSelectedFolder={toggleSelectedFolder}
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
        onMoveFile={(file, targetFolder, mode) => {
          void handleDropMoveCopy(file, targetFolder, mode);
        }}
        onFilesDropped={(files, targetFolder) => {
          void enqueueFiles(files, targetFolder);
        }}
      />
    );
  }

  return (
    <div className="library-page">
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
        onOpenMemories={() => navigate(libraryMemoriesUrl())}
        onOpenShared={() => navigate(librarySharedUrl())}
        onViewChange={handleViewChange}
        onToggleSelecting={toggleSelecting}
        onUpload={() => openUpload()}
        onNewFolder={() => setNewFolderOpen(true)}
        onDeleteFolder={requestDeleteCurrentFolder}
        onNewMarkdown={() => openNewMarkdown(path)}
      />

      <div
        className="library-canvas"
        id="library-panel"
        role="tabpanel"
        aria-labelledby="library-tab-files"
        aria-keyshortcuts="Shift+F10"
        tabIndex={0}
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

        <LibrarySelectionBarSlot
          selecting={selecting}
          selectedFileCount={selectedFiles.length}
          selectedFolderCount={selectedFolders.length}
          visibleCount={visibleFiles.length + visibleFolders.length}
          onSelectAll={selectAllVisible}
          onClear={clearSelection}
          onMoveSelected={requestBatchMove}
          onDeleteSelected={requestDeleteSelected}
          onExit={exitSelection}
        />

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
