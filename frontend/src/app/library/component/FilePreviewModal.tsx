import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import type { UseQueryResult } from "@tanstack/react-query";
import { FilePenLine } from "lucide-react";

import type {
  FileChunksSchema,
  FileSchema,
  HTTPValidationError,
} from "../../generated-apis-types/schemas";
import { useGetFile, useReadFile } from "../../generated-apis-types/files/files";
import { Badge } from "../../component/Badge";
import { Button } from "../../component/Button";
import { ContextMenu, type ContextMenuItem } from "../../component/ContextMenu";
import { CopyButton } from "../../component/CopyButton";
import { Icon } from "../../component/Icon";
import { translateApiError } from "../../i18n/errors";
import { useI18n } from "../../i18n";
import { useScrollLock } from "../../hook/useScrollLock";
import { FileRenderer } from "../../viewer/component/FileViewer";
import {
  ViewerToolbarSlotContext,
  type ViewerToolbarSlot,
} from "../../viewer/component/viewer-toolbar-slot";
import { ViewerErrorState, ViewerLoading } from "../../viewer/component/ViewerStates";
import {
  classifyFile,
  fileDownloadUrl,
  kindLabel,
} from "../../viewer/component/viewer-utils";
import { ExtractionTracePanel } from "./ExtractionTracePanel";
import {
  MarkdownEditor,
  type MarkdownEditorHandle,
} from "./MarkdownEditor";
import {
  clampChunk,
  isNotFoundError,
  type FileOperationTarget,
} from "./library-utils";
import { RelatedMemories } from "../memory/component/RelatedMemories";

type PreviewTab = "page" | "chunk" | "meta";

/**
 * A `?page=N` deep link (a chat card that shows one page): the Page tab opens
 * at that page, and a DOCX highlights the paragraph of `chunk` when given.
 */
export interface PreviewPageTarget {
  readonly page: number;
  readonly chunk: number | null;
}

interface FilePreviewModalProps {
  readonly fileId: number;
  readonly requestedChunk: number;
  readonly pageTarget?: PreviewPageTarget | null;
  readonly startInEdit?: boolean;
  readonly onClose: () => void;
  readonly onChunkChange: (chunk: number) => void;
  readonly onFileVersionChange: (nextFileId: number) => void;
  readonly onEditModeChange?: (editing: boolean) => void;
  readonly onMove: (target: FileOperationTarget) => void;
  readonly onCopy: (target: FileOperationTarget) => void;
  readonly onRename: (target: FileOperationTarget) => void;
  readonly onDelete: (target: FileOperationTarget) => void;
  readonly reingestActive: boolean;
  readonly onReingest: (file: FileSchema) => void;
}

interface PreviewBodyProps {
  readonly fileId: number;
  readonly fileQuery: ReturnType<typeof useGetFile>;
  readonly file: FileSchema | undefined;
  readonly activeTab: PreviewTab;
  readonly requestedChunk: number;
  readonly pageTarget: PreviewPageTarget | null;
  readonly effectiveChunk: number;
  readonly chunkQuery: UseQueryResult<FileChunksSchema, HTTPValidationError>;
  readonly onChunkChange: (chunk: number) => void;
  readonly onClose: () => void;
  readonly reingestActive: boolean;
  readonly onReingest: (file: FileSchema) => void;
}

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

const PREVIEW_TABS: readonly {
  readonly id: PreviewTab;
  readonly labelKey:
    | "library.preview.pageTab"
    | "library.preview.chunkTab"
    | "library.preview.metaTab";
}[] = [
  { id: "page", labelKey: "library.preview.pageTab" },
  { id: "chunk", labelKey: "library.preview.chunkTab" },
  { id: "meta", labelKey: "library.preview.metaTab" },
];

function fileState(file: FileSchema): {
  readonly labelKey:
    | "library.preview.stateDeleted"
    | "library.preview.stateHistory"
    | "library.preview.stateCurrent";
  readonly tone: "moss" | "ochre" | "vermilion";
} {
  if (file.deleted_at) {
    return { labelKey: "library.preview.stateDeleted", tone: "vermilion" };
  }
  if (!file.is_current) {
    return { labelKey: "library.preview.stateHistory", tone: "ochre" };
  }
  return { labelKey: "library.preview.stateCurrent", tone: "moss" };
}

function operationTarget(file: FileSchema): FileOperationTarget {
  return {
    file_id: file.id,
    file_name: file.file_name,
    raw_file_path: file.raw_file_path,
  };
}

function MetaItem({
  label,
  value,
  wide = false,
}: {
  readonly label: string;
  readonly value: ReactNode;
  readonly wide?: boolean;
}) {
  return (
    <div className={wide ? "meta-item library-preview__meta-wide" : "meta-item"}>
      <dt className="meta-key">{label}</dt>
      <dd className="meta-value">{value}</dd>
    </div>
  );
}

function MissingPreview({
  fileId,
  onClose,
}: {
  readonly fileId: number;
  readonly onClose: () => void;
}) {
  const { t } = useI18n();
  return (
    <div className="library-preview__status">
      <span className="library-preview__status-mark" aria-hidden="true">
        <Icon name="info" size={22} />
      </span>
      <p className="eyebrow">{t("library.preview.missingEyebrow")}</p>
      <h3>{t("library.preview.missingTitle")}</h3>
      <p>
        {t("library.preview.missingDescription", { id: fileId })}
      </p>
      <Button variant="secondary" size="sm" onClick={onClose}>
        {t("library.common.closePreview")}
      </Button>
    </div>
  );
}

function FileStateNotice({ file }: { readonly file: FileSchema }) {
  const { t } = useI18n();
  if (!file.deleted_at && file.is_current) {
    return null;
  }
  return (
    <div className="viewer-notice viewer-notice--history" role="note">
      <Icon name="history" size={16} />
      <p>
        {file.deleted_at
          ? t("library.preview.softDeletedNotice")
          : t("library.preview.supersededNotice")}
      </p>
    </div>
  );
}

function ChunkResults({
  chunkQuery,
}: {
  readonly chunkQuery: UseQueryResult<FileChunksSchema, HTTPValidationError>;
}) {
  const { t, formatNumber } = useI18n();
  if (chunkQuery.isLoading) {
    return <ViewerLoading label={t("library.preview.chunkLoading")} />;
  }
  if (chunkQuery.error) {
    return (
      <ViewerErrorState
        error={chunkQuery.error}
        title={t("library.preview.chunkErrorTitle")}
        onRetry={() => void chunkQuery.refetch()}
      />
    );
  }
  if (!chunkQuery.data || chunkQuery.data.chunks.length === 0) {
    return (
      <p className="library-preview__chunk-empty-text">{t("library.preview.chunkEmpty")}</p>
    );
  }
  return (
    <div className="library-preview__chunk-list">
      {chunkQuery.data.chunks.map((chunk) => (
        <article className="library-preview__chunk" key={chunk.chunk}>
          <header className="library-preview__chunk-head">
            <span className="library-preview__chunk-index">#{chunk.chunk}</span>
            <span className="library-preview__chunk-meta">
              {t("library.preview.chunkMeta", {
                chars: formatNumber(chunk.char_count),
                tokens: formatNumber(chunk.token_count),
              })}
            </span>
            {chunk.is_current ? null : (
              <Badge tone="ochre">{t("library.preview.stateHistory")}</Badge>
            )}
            <CopyButton
              value={chunk.content}
              label={t("library.preview.copyChunk")}
              iconOnly
              title={t("library.preview.copyChunkTitle", { chunk: chunk.chunk })}
            />
          </header>
          <pre className="library-preview__chunk-body">{chunk.content}</pre>
        </article>
      ))}
    </div>
  );
}

function ChunkInspection({
  file,
  requestedChunk,
  effectiveChunk,
  onChunkChange,
  chunkQuery,
}: {
  readonly file: FileSchema;
  readonly requestedChunk: number;
  readonly effectiveChunk: number;
  readonly onChunkChange: (chunk: number) => void;
  readonly chunkQuery: UseQueryResult<FileChunksSchema, HTTPValidationError>;
}) {
  const { t, formatNumber } = useI18n();
  if (file.total_chunks === 0) {
    return (
      <div className="library-preview__chunk-empty">
        <Icon name="layers" size={22} />
        <h3>{t("library.preview.noChunksTitle")}</h3>
        <p>{t("library.preview.noChunksDescription")}</p>
      </div>
    );
  }

  return (
    <div className="library-preview__chunks">
      <div className="library-preview__chunkbar">
        <div className="library-preview__chunknav">
          <Button
            variant="secondary"
            size="sm"
            onClick={() => onChunkChange(effectiveChunk - 1)}
            disabled={effectiveChunk <= 1 || chunkQuery.isFetching}
          >
            <Icon name="arrow-right" size={14} className="library-preview__back-icon" />
            {t("library.common.previous")}
          </Button>
          <span className="library-preview__chunk-position">
            #{effectiveChunk} / {formatNumber(file.total_chunks)}
          </span>
          <Button
            variant="secondary"
            size="sm"
            onClick={() => onChunkChange(effectiveChunk + 1)}
            disabled={effectiveChunk >= file.total_chunks || chunkQuery.isFetching}
          >
            {t("library.common.next")}
            <Icon name="arrow-right" size={14} />
          </Button>
        </div>
        <span className="library-preview__chunk-hint">
          {t("library.preview.chunkIndexHint")}
        </span>
      </div>

      {requestedChunk !== effectiveChunk ? (
        <p className="library-preview__clamp" role="status">
          {t("library.preview.clampNotice", {
            requested: requestedChunk,
            total: formatNumber(file.total_chunks),
            effective: effectiveChunk,
          })}
        </p>
      ) : null}

      <ChunkResults chunkQuery={chunkQuery} />
    </div>
  );
}

function PagePreview({
  file,
  isImage,
  pageTarget,
}: {
  readonly file: FileSchema;
  readonly isImage: boolean;
  readonly pageTarget: PreviewPageTarget | null;
}) {
  const { t } = useI18n();
  return (
    <div className="library-preview__stage">
      <FileStateNotice file={file} />
      {pageTarget === null ? (
        <FileRenderer file={file} />
      ) : (
        <FileRenderer file={file} jumpChunk={pageTarget.chunk} page={pageTarget.page} />
      )}
      {isImage && (file.ai_summary || file.ai_tags.length > 0) ? (
        <div className="library-preview__caption">
          {file.ai_summary ? (
            <div>
              <p className="eyebrow">{t("library.preview.summary")}</p>
              <p className="prose-text">{file.ai_summary}</p>
            </div>
          ) : null}
          {file.ai_tags.length > 0 ? (
            <ul className="library-preview__tags">
              {file.ai_tags.map((tag, index) => (
                <li key={`${tag}-${index}`}>{tag}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function MetadataPanel({
  file,
  reingestActive,
  onReingest,
}: {
  readonly file: FileSchema;
  readonly reingestActive: boolean;
  readonly onReingest: (file: FileSchema) => void;
}) {
  const { t, formatDateTime, formatNumber, formatBytes } = useI18n();
  return (
    <div className="library-preview__metadata">
      <dl className="meta-grid library-preview__meta">
        <MetaItem label={t("library.preview.meta.fileName")} value={file.file_name} />
        <MetaItem label={t("library.preview.meta.fileId")} value={`#${file.id}`} />
        <MetaItem label={t("library.preview.meta.path")} value={file.raw_file_path} wide />
        <MetaItem
          label={t("library.preview.meta.mimeType")}
          value={file.mime_type || "—"}
        />
        <MetaItem
          label={t("library.preview.meta.extension")}
          value={file.extension ? file.extension.toUpperCase() : "—"}
        />
        <MetaItem
          label={t("library.preview.meta.documentType")}
          value={file.document_type || "—"}
        />
        <MetaItem label={t("library.preview.meta.version")} value={`v${file.version}`} />
        <MetaItem
          label={t("library.preview.meta.current")}
          value={file.is_current ? t("library.preview.yes") : t("library.preview.no")}
        />
        <MetaItem label={t("library.preview.meta.size")} value={formatBytes(file.size_bytes)} />
        <MetaItem
          label={t("library.preview.meta.indexedChunks")}
          value={formatNumber(file.total_chunks)}
        />
        <MetaItem
          label={t("library.preview.meta.originalStored")}
          value={file.has_original ? t("library.preview.yes") : t("library.preview.no")}
        />
        <MetaItem
          label={t("library.preview.meta.supersedes")}
          value={
            file.supersedes_file_id !== null
              ? t("library.preview.fileIdFallback", { id: file.supersedes_file_id })
              : "—"
          }
        />
        <MetaItem
          label={t("library.preview.meta.created")}
          value={formatDateTime(file.created_at)}
        />
        <MetaItem
          label={t("library.preview.meta.updated")}
          value={formatDateTime(file.updated_at)}
        />
        {file.deleted_at ? (
          <MetaItem
            label={t("library.preview.meta.deleted")}
            value={formatDateTime(file.deleted_at)}
          />
        ) : null}
        {file.ai_summary ? (
          <MetaItem
            label={t("library.preview.meta.summary")}
            value={<span className="library-preview__meta-text">{file.ai_summary}</span>}
            wide
          />
        ) : null}
        {file.ai_tags.length > 0 ? (
          <MetaItem
            label={t("library.preview.meta.tags")}
            value={
              <ul className="library-preview__tags">
                {file.ai_tags.map((tag, index) => (
                  <li key={`${tag}-${index}`}>{tag}</li>
                ))}
              </ul>
            }
            wide
          />
        ) : null}
      </dl>
      <ExtractionTracePanel
        file={file}
        reingestActive={reingestActive}
        onReingest={onReingest}
      />
      <p className="library-preview__meta-note">
        {t("library.preview.metaNote")}
      </p>
    </div>
  );
}

function PreviewBody({
  fileId,
  fileQuery,
  file,
  activeTab,
  requestedChunk,
  pageTarget,
  effectiveChunk,
  chunkQuery,
  onChunkChange,
  onClose,
  reingestActive,
  onReingest,
}: PreviewBodyProps) {
  const { t } = useI18n();
  if (fileQuery.isLoading) {
    return <ViewerLoading label={t("library.preview.metaLoading")} />;
  }
  if (fileQuery.error) {
    if (isNotFoundError(fileQuery.error)) {
      return <MissingPreview fileId={fileId} onClose={onClose} />;
    }
    return (
      <ViewerErrorState
        error={fileQuery.error}
        title={t("library.preview.metaErrorTitle")}
        onRetry={() => void fileQuery.refetch()}
      />
    );
  }
  if (!file) {
    return (
      <p className="library-preview__chunk-empty-text">
        {translateApiError(fileQuery.error, t, "library.errors.generic")}
      </p>
    );
  }
  if (activeTab === "chunk") {
    return (
      <ChunkInspection
        file={file}
        requestedChunk={requestedChunk}
        effectiveChunk={effectiveChunk}
        onChunkChange={onChunkChange}
        chunkQuery={chunkQuery}
      />
    );
  }
  if (activeTab === "meta") {
    return (
      <>
        <MetadataPanel
          file={file}
          reingestActive={reingestActive}
          onReingest={onReingest}
        />
        <RelatedMemories
          source={{
            kind: "file",
            fileId: file.id,
            historical: !file.is_current || file.deleted_at !== null,
          }}
        />
      </>
    );
  }
  return (
    <PagePreview
      file={file}
      isImage={classifyFile(file) === "image"}
      pageTarget={pageTarget}
    />
  );
}

/** Row two's facts about the shown version: state, version, size, chunks. */
function PreviewFacts({ file }: { readonly file: FileSchema }) {
  const { t, formatBytes, tp } = useI18n();
  const state = fileState(file);
  return (
    <div className="library-preview__badges">
      <Badge tone={state.tone} dot>
        {t(state.labelKey)}
      </Badge>
      <Badge tone="neutral">v{file.version}</Badge>
      <Badge tone="neutral">{formatBytes(file.size_bytes)}</Badge>
      <Badge tone="neutral">
        {tp("library.units.chunk", file.total_chunks)}
      </Badge>
    </div>
  );
}

/**
 * Row one's file actions, like a Drive or Explorer preview: the common ones
 * (Edit for Markdown, Download) stay visible, and Rename, Move, Copy, and Move
 * to paper basket live in a "More actions" menu.
 */
function PreviewActions({
  file,
  onEdit,
  onMove,
  onCopy,
  onRename,
  onDelete,
}: {
  readonly file: FileSchema;
  readonly onEdit: () => void;
  readonly onMove: (target: FileOperationTarget) => void;
  readonly onCopy: (target: FileOperationTarget) => void;
  readonly onRename: (target: FileOperationTarget) => void;
  readonly onDelete: (target: FileOperationTarget) => void;
}) {
  const { t } = useI18n();
  const markdown = classifyFile(file) === "markdown";
  const moreRef = useRef<HTMLButtonElement>(null);
  const [menuAt, setMenuAt] = useState<{
    readonly x: number;
    readonly y: number;
    readonly trigger: HTMLButtonElement;
  } | null>(null);
  const target = operationTarget(file);
  const moreItems: ContextMenuItem[] = file.deleted_at
    ? []
    : [
        {
          id: "rename",
          label: t("library.common.rename"),
          icon: "pencil",
          onSelect: () => onRename(target),
        },
        {
          id: "move",
          label: t("library.common.move"),
          icon: "branch",
          onSelect: () => onMove(target),
        },
        {
          id: "copy",
          label: t("library.common.copy"),
          icon: "copy",
          onSelect: () => onCopy(target),
        },
        // Only the current version moves to the paper basket; an older
        // version is history of that file, not a file of its own.
        ...(file.is_current
          ? [
              {
                id: "delete",
                label: t("library.common.delete"),
                icon: "paperBasket" as const,
                danger: true,
                onSelect: () => onDelete(target),
              },
            ]
          : []),
      ];

  const openMenu = () => {
    const trigger = moreRef.current;
    if (trigger) {
      const rect = trigger.getBoundingClientRect();
      setMenuAt({ x: rect.right, y: rect.bottom + 4, trigger });
    }
  };

  return (
    <div className="library-preview__action-buttons">
      {markdown && file.is_current && !file.deleted_at ? (
        <Button
          variant="secondary"
          size="sm"
          onClick={onEdit}
          title={t("library.editor.editFile")}
        >
          <FilePenLine size={14} strokeWidth={1.7} aria-hidden="true" />
          <span className="library-preview__action-label">
            {t("library.editor.editFile")}
          </span>
        </Button>
      ) : null}
      {file.has_original ? (
        <a
          className="btn btn--secondary btn--sm"
          href={fileDownloadUrl(file.id)}
          download={file.file_name}
          title={t("library.common.download")}
        >
          <Icon name="arrow-down" size={14} />
          <span className="library-preview__action-label">
            {t("library.common.download")}
          </span>
        </a>
      ) : (
        <span className="library-preview__text-only">
          {t("library.preview.indexedTextOnly")}
        </span>
      )}
      {moreItems.length > 0 ? (
        <button
          ref={moreRef}
          type="button"
          className="btn btn--ghost btn--sm btn--icon library-preview__more"
          aria-label={t("library.preview.moreActions")}
          title={t("library.preview.moreActions")}
          aria-haspopup="menu"
          aria-expanded={menuAt !== null}
          onClick={() => (menuAt === null ? openMenu() : setMenuAt(null))}
        >
          <Icon name="more" size={16} />
        </button>
      ) : null}
      {menuAt !== null ? (
        <ContextMenu
          x={menuAt.x}
          y={menuAt.y}
          items={moreItems}
          label={t("library.preview.moreActions")}
          onClose={() => setMenuAt(null)}
          returnFocus={menuAt.trigger}
        />
      ) : null}
    </div>
  );
}

/**
 * The in-situ file preview: a 90vw desktop dialog that becomes full screen on
 * mobile. It keeps the shelf behind it, reuses `FileRenderer` for PDF/DOCX/
 * image/text/Markdown/CSV/JSON, and reads chunk windows from the file API.
 */
export function FilePreviewModal({
  fileId,
  requestedChunk,
  pageTarget = null,
  startInEdit = false,
  onClose,
  onChunkChange,
  onFileVersionChange,
  onEditModeChange,
  onMove,
  onCopy,
  onRename,
  onDelete,
  reingestActive,
  onReingest,
}: FilePreviewModalProps) {
  const { t } = useI18n();
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const editorRef = useRef<MarkdownEditorHandle>(null);
  const onCloseRef = useRef(onClose);
  const startInEditAppliedRef = useRef(false);
  const keepEditingAfterSaveRef = useRef(false);
  const [activeTab, setActiveTab] = useState<PreviewTab>(
    pageTarget === null && requestedChunk > 1 ? "chunk" : "page",
  );
  const [editing, setEditing] = useState(false);
  const [editingFile, setEditingFile] = useState<FileSchema | null>(null);
  // The PDF viewer portals its page status and zoom controls into this
  // header element instead of drawing a second bar above the pages.
  const [toolbarElement, setToolbarElement] = useState<HTMLDivElement | null>(null);

  useScrollLock(true);

  const fileQuery = useGetFile(fileId, { query: { retry: false } });
  const file = fileQuery.data;

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  // Switching the file id starts a new preview session; a save keeps the editor
  // mounted and only swaps the version id in the URL.
  /* eslint-disable react-hooks/set-state-in-effect */
  useEffect(() => {
    if (keepEditingAfterSaveRef.current) {
      keepEditingAfterSaveRef.current = false;
      return;
    }
    startInEditAppliedRef.current = false;
    setEditing(false);
    setEditingFile(null);
  }, [fileId]);

  // A deep link may ask for edit mode before the file query has finished.
  useEffect(() => {
    if (!startInEdit || startInEditAppliedRef.current || !file) {
      return;
    }
    startInEditAppliedRef.current = true;
    if (
      classifyFile(file) === "markdown" &&
      file.is_current &&
      !file.deleted_at
    ) {
      setEditing(true);
    } else {
      // When the URL points at a file that cannot be edited, clear the invalid `mode=edit`.
      onEditModeChange?.(false);
    }
  }, [file, onEditModeChange, startInEdit]);
  /* eslint-enable react-hooks/set-state-in-effect */

  useEffect(() => {
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    dialogRef.current?.focus();
    return () => {
      previous?.focus();
    };
  }, []);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
      // While the Markdown editor is open, it takes over Escape, Tab, and Ctrl/Cmd+S.
      if (editing) {
        return;
      }
      // A move/delete dialog can sit above the preview. It owns Escape and Tab
      // while open, so the preview must not close underneath it.
      if (document.querySelector(".library-dialog-layer")) {
        return;
      }
      if (event.key === "Escape") {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== "Tab") {
        return;
      }
      const dialog = dialogRef.current;
      if (!dialog) {
        return;
      }
      const focusable = Array.from(dialog.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (element) => element.offsetParent !== null,
      );
      if (focusable.length === 0) {
        event.preventDefault();
        dialog.focus();
        return;
      }
      const first = focusable[0];
      const last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    };
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [editing]);

  const effectiveChunk = file
    ? clampChunk(requestedChunk, file.total_chunks || requestedChunk)
    : Math.max(1, requestedChunk);
  const chunkQuery = useReadFile(
    fileId,
    effectiveChunk,
    { chunk_range: 0 },
    {
      query: {
        enabled: activeTab === "chunk" && file !== undefined && file.total_chunks > 0,
        retry: false,
      },
    },
  );
  const kind = file ? classifyFile(file) : null;
  const activeEditFile =
    editingFile && file && editingFile.id === file.id
      ? file
      : (editingFile ?? file);

  // Row one offers Download whenever the original is stored, so a viewer bar
  // in row two leaves its own download link out.
  const offersDownload = file?.has_original ?? false;
  const toolbarSlot = useMemo<ViewerToolbarSlot | null>(
    () => (toolbarElement === null ? null : { element: toolbarElement, offersDownload }),
    [offersDownload, toolbarElement],
  );

  const handleCancelEdit = useCallback(() => {
    setEditingFile(null);
    setEditing(false);
    onEditModeChange?.(false);
  }, [onEditModeChange]);

  const handleSaved = useCallback(
    (updatedFile: FileSchema) => {
      // Keep editing the new version. The file id changes with the version, so
      // remember the saved file and tell the URL without resetting edit mode.
      setEditingFile(updatedFile);
      if (updatedFile.id !== fileId) {
        keepEditingAfterSaveRef.current = true;
        onFileVersionChange(updatedFile.id);
      }
    },
    [fileId, onFileVersionChange],
  );

  const handleStartEdit = useCallback(() => {
    setEditingFile(file ?? null);
    setEditing(true);
    onEditModeChange?.(true);
  }, [file, onEditModeChange]);

  return (
    <div
      className={[
        "modal",
        "library-preview",
        editing ? "library-preview--editing" : null,
        kind === "pdf" ? "library-preview--pdf" : null,
      ]
        .filter(Boolean)
        .join(" ")}
      onMouseDown={(event) => {
        if (!editing && event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={dialogRef}
        className="modal-dialog library-preview__dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={editing ? undefined : titleId}
        aria-label={editing ? t("library.editor.editing") : undefined}
        tabIndex={-1}
      >
        {/* Two rows above the document, like a Drive preview: row one is the
            file (title, path, actions, close), row two is what is shown
            (tabs, the version's facts, and the viewer's own controls). */}
        {editing ? null : (
          <header className="modal-head library-preview__head">
            <div className="library-preview__identity">
              <p className="eyebrow">
                {kind
                  ? t("library.preview.eyebrowKind", { kind: kindLabel(kind, t) })
                  : t("library.preview.eyebrow")}
              </p>
              <h2 id={titleId} className="library-preview__title">
                {file?.file_name ?? t("library.preview.fileIdFallback", { id: fileId })}
              </h2>
              {file ? (
                <code className="library-preview__path">{file.raw_file_path}</code>
              ) : null}
            </div>

            {file ? (
              <PreviewActions
                file={file}
                onEdit={handleStartEdit}
                onMove={onMove}
                onCopy={onCopy}
                onRename={onRename}
                onDelete={onDelete}
              />
            ) : null}

            <button
              type="button"
              className="modal-btn-close"
              onClick={onClose}
              aria-label={t("library.common.closePreview")}
              title={t("library.common.closePreview")}
            >
              <Icon name="close" size={18} />
            </button>
          </header>
        )}

        {editing ? null : (
          <div className="library-preview__bar">
            <div
              className="tabs library-preview__tabs"
              role="tablist"
              aria-label={t("library.preview.sectionsAria")}
            >
              {PREVIEW_TABS.map((tab) => (
                <button
                  key={tab.id}
                  type="button"
                  role="tab"
                  aria-selected={activeTab === tab.id}
                  className={activeTab === tab.id ? "tab is-active" : "tab"}
                  onClick={() => setActiveTab(tab.id)}
                  disabled={!file}
                >
                  {t(tab.labelKey)}
                </button>
              ))}
            </div>
            {file ? <PreviewFacts file={file} /> : null}
            <div ref={setToolbarElement} className="viewer-toolbar-slot" />
          </div>
        )}

        <div
          className={
            editing
              ? "modal-body library-preview__body library-preview__body--editing"
              : "modal-body library-preview__body"
          }
        >
          {editing && activeEditFile ? (
            <MarkdownEditor
              ref={editorRef}
              mode="edit"
              file={activeEditFile}
              onRename={() => onRename(operationTarget(activeEditFile))}
              onCancel={handleCancelEdit}
              onSaved={handleSaved}
            />
          ) : (
            <ViewerToolbarSlotContext value={toolbarSlot}>
              <PreviewBody
                fileId={fileId}
                fileQuery={fileQuery}
                file={file}
                activeTab={activeTab}
                requestedChunk={requestedChunk}
                pageTarget={pageTarget}
                effectiveChunk={effectiveChunk}
                chunkQuery={chunkQuery}
                onChunkChange={onChunkChange}
                onClose={onClose}
                reingestActive={reingestActive}
                onReingest={onReingest}
              />
            </ViewerToolbarSlotContext>
          )}
        </div>
      </div>
    </div>
  );
}
