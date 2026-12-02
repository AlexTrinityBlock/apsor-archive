import type {
  DirectorySchema,
  PathFileSchema,
  PathListingSchema,
} from "../../generated-apis-types/schemas";
import { LibraryBoard } from "./LibraryBoard";
import { LibraryEmptyState } from "./LibraryEmptyState";
import { LibraryResults } from "./LibraryResults";
import type { LibraryItemInteractionProps } from "./library-item-props";
import type {
  FileOperationMode,
  LibraryContextMenuTrigger,
  LibraryView,
} from "./library-utils";

interface LibraryFilesContentProps extends LibraryItemInteractionProps {
  readonly listing: PathListingSchema;
  readonly path: string;
  readonly query: string;
  readonly view: LibraryView;
  readonly onOpenFolder: (path: string) => void;
  readonly onOpenFile: (fileId: number) => void;
  readonly onEditFile: (fileId: number) => void;
  readonly onFileContextMenu: (
    event: LibraryContextMenuTrigger,
    file: PathFileSchema,
  ) => void;
  readonly onFolderContextMenu: (
    event: LibraryContextMenuTrigger,
    folder: DirectorySchema,
  ) => void;
  readonly onUpload: () => void;
  readonly onUploadHere: (path: string) => void;
  readonly onNewMarkdownHere: (path: string) => void;
  readonly onCopyPath: (path: string) => void;
  readonly onRequestRenameFolder: (folder: DirectorySchema) => void;
  readonly onRequestMoveCopyFolder: (
    folder: DirectorySchema,
    mode: FileOperationMode,
  ) => void;
  readonly onRequestDeleteFolder: (folder: DirectorySchema) => void;
  readonly onNewFolder: () => void;
  readonly onClearSearch: () => void;
  readonly onOpenRoot: () => void;
  readonly onRequestMove: (file: PathFileSchema, mode: FileOperationMode) => void;
  readonly onRequestDelete: (file: PathFileSchema) => void;
  readonly onFilesDropped: (files: readonly File[], targetFolder: string) => void;
}

/** Chooses the Files tab presentation without duplicating empty-state logic. */
export function LibraryFilesContent({
  listing,
  path,
  query,
  view,
  onUpload,
  onNewFolder,
  onClearSearch,
  onOpenRoot,
  onEditFile,
  onUploadHere,
  onNewMarkdownHere,
  onCopyPath,
  onFilesDropped,
  ...shared
}: LibraryFilesContentProps) {
  const entryCount = listing.directories.length + listing.files.length;

  if (view === "list" && entryCount > 0) {
    return <LibraryResults listing={listing} query={query} {...shared} />;
  }

  return (
    <LibraryBoard
      listing={listing}
      path={path}
      query={query}
      onEditFile={onEditFile}
      onUploadHere={onUploadHere}
      onNewMarkdownHere={onNewMarkdownHere}
      onCopyPath={onCopyPath}
      onFilesDropped={onFilesDropped}
      {...shared}
      emptyState={
        entryCount === 0 ? (
          <LibraryEmptyState
            path={path}
            query={query}
            onUpload={onUpload}
            onNewFolder={onNewFolder}
            onClearSearch={onClearSearch}
            onOpenRoot={onOpenRoot}
          />
        ) : null
      }
    />
  );
}
