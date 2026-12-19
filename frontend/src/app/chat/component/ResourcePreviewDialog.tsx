import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { createPortal } from "react-dom";
import { Link } from "react-router-dom";

import { Badge } from "../../component/Badge";
import { Icon, type IconName } from "../../component/Icon";
import { MemoryReferenceCopy } from "../../component/memory/MemoryReferenceCopy";
import {
  MemorySubjectBadge,
  memoryOrigin,
} from "../../component/memory/MemorySubjectBadge";
import { useResolvedMemory } from "../../component/memory/useResolvedMemory";
import { useGetFile } from "../../generated-apis-types/files/files";
import { useI18n } from "../../i18n";
import { useScrollLock } from "../../hook/useScrollLock";
import {
  libraryFileUrl,
  memoryReaderUrl,
  type MemorySubjectView,
} from "../../../lib/library-url";
import { CitedChunk } from "../../viewer/component/CitedChunk";
import { FileRenderer } from "../../viewer/component/FileViewer";
import {
  ViewerToolbarSlotContext,
  useViewerToolbarSlot,
  type ViewerToolbarSlot,
} from "../../viewer/component/viewer-toolbar-slot";
import { formatPageLabel, useChunkPages } from "../../viewer/hook/useChunkPages";
import {
  ViewerErrorState,
  ViewerLoading,
  ViewerThumbnailLoading,
} from "../../viewer/component/ViewerStates";
import type { ThumbnailInfo } from "../../viewer/component/thumbnail";
import {
  classifyFile,
  kindLabel,
} from "../../viewer/component/viewer-utils";
import { handleTabListKeyDown } from "../tab-keys";
import { isCleanedUpVersion } from "../cleaned-up";
import { type ResourceMeta } from "../types";

const FOCUSABLE =
  'a[href], button:not([disabled]), input:not([disabled]), textarea:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

function ResourceDialogShell({
  eyebrow,
  title,
  meta,
  action,
  children,
  onClose,
}: {
  readonly eyebrow: string;
  readonly title: string;
  readonly meta: string;
  readonly action: ReactNode;
  readonly children: ReactNode;
  readonly onClose: () => void;
}) {
  const { t } = useI18n();
  const titleId = useId();
  const dialogRef = useRef<HTMLDivElement>(null);
  const onCloseRef = useRef(onClose);
  // The viewer portals its own controls (PDF page and zoom, text wrap, sheet
  // tabs...) into this header element instead of drawing a bar above the
  // document. This header has no Download, so a viewer keeps its own.
  const [toolbarElement, setToolbarElement] = useState<HTMLDivElement | null>(null);
  const toolbarSlot = useMemo<ViewerToolbarSlot | null>(
    () =>
      toolbarElement === null ? null : { element: toolbarElement, offersDownload: false },
    [toolbarElement],
  );

  useScrollLock(true);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  useEffect(() => {
    const previous =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    dialogRef.current?.focus();
    return () => previous?.focus();
  }, []);

  useEffect(() => {
    const handleKeyDown = (event: KeyboardEvent) => {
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
      const focusable = Array.from(
        dialog.querySelectorAll<HTMLElement>(FOCUSABLE),
      ).filter((element) => element.offsetParent !== null);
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
  }, []);

  return createPortal(
    <div
      className="modal chat-resource-modal"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) {
          onClose();
        }
      }}
    >
      <div
        ref={dialogRef}
        className="modal-dialog chat-resource-modal__dialog"
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        tabIndex={-1}
      >
        <header className="modal-head chat-resource-modal__head">
          <div className="chat-resource-modal__identity">
            <p className="eyebrow">{eyebrow}</p>
            <h2 id={titleId}>{title}</h2>
            <code>{meta}</code>
          </div>
          <div ref={setToolbarElement} className="viewer-toolbar-slot" />
          <div className="chat-resource-modal__actions">
            {action}
            <button
              type="button"
              className="modal-btn-close"
              onClick={onClose}
              aria-label={t("chat.resource.closePreview")}
              title={t("chat.resource.closePreview")}
            >
              <Icon name="close" size={18} />
            </button>
          </div>
        </header>
        <div className="modal-body chat-resource-modal__body">
          <div className="chat-resource-modal__stage">
            <ViewerToolbarSlotContext value={toolbarSlot}>
              {children}
            </ViewerToolbarSlotContext>
          </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}

type FileTab = "full" | "citations";
const FILE_TABS: readonly FileTab[] = ["full", "citations"];

/**
 * The Citations tab: the passage the agent cited (`chunk`), otherwise the text
 * it read (a grep snippet), otherwise a short note.
 */
function CitationsPanel({
  fileId,
  chunk,
  excerpt,
}: {
  readonly fileId: number;
  readonly chunk: number | null;
  readonly excerpt: string | null;
}) {
  const { t } = useI18n();
  if (chunk !== null) {
    return <CitedChunk fileId={fileId} chunk={chunk} />;
  }
  if (excerpt !== null) {
    return (
      <aside className="viewer-citation" aria-label={t("chat.resource.readExcerpt")}>
        <div className="viewer-citation__head">
          <span className="eyebrow">
            <Icon name="quote" size={13} /> {t("chat.resource.readExcerpt")}
          </span>
        </div>
        <pre className="viewer-citation__text">{excerpt}</pre>
      </aside>
    );
  }
  return <p className="chat-resource-modal__empty">{t("chat.resource.noCitation")}</p>;
}

/**
 * A presented file in two tabs: Full text (the default, the whole rendered
 * file) and Citations (the cited passage). The full renderer stays mounted
 * while Citations is open, so switching back never reloads the document.
 */
function FileResourceTabs({
  fileId,
  chunk,
  page,
  excerpt,
  fallbackTitle,
  thumbnail,
}: {
  readonly fileId: number;
  readonly chunk: number | null;
  readonly page: number | null;
  readonly excerpt: string | null;
  readonly fallbackTitle: string | null;
  readonly thumbnail: ThumbnailInfo | null;
}) {
  const { t } = useI18n();
  const [tab, setTab] = useState<FileTab>("full");
  const baseId = useId();
  const tabId = (value: FileTab) => `${baseId}-tab-${value}`;
  const panelId = (value: FileTab) => `${baseId}-panel-${value}`;
  const labels: Record<FileTab, string> = {
    full: t("chat.resource.fullTextTab"),
    citations: t("chat.resource.citationsTab"),
  };
  const icons: Record<FileTab, IconName> = { full: "file", citations: "quote" };
  // The viewer's header controls belong to the Full text tab; while Citations
  // is open the hidden viewer keeps them in its own (hidden) inline bar.
  const toolbarSlot = useViewerToolbarSlot();

  return (
    <>
      <div
        className="tabs tabs--light chat-resource-modal__tabs"
        role="tablist"
        aria-label={t("chat.resource.tabsAria")}
        onKeyDown={(event) => handleTabListKeyDown(event, FILE_TABS, tab, setTab, tabId)}
      >
        {FILE_TABS.map((value) => (
          <button
            key={value}
            type="button"
            role="tab"
            id={tabId(value)}
            aria-controls={panelId(value)}
            aria-selected={tab === value}
            tabIndex={tab === value ? 0 : -1}
            className={tab === value ? "tab is-active" : "tab"}
            onClick={() => setTab(value)}
          >
            <Icon name={icons[value]} size={12} />
            {labels[value]}
          </button>
        ))}
      </div>
      <div
        role="tabpanel"
        id={panelId("full")}
        aria-labelledby={tabId("full")}
        className="chat-resource-modal__panel"
        hidden={tab !== "full"}
      >
        <ViewerToolbarSlotContext value={tab === "full" ? toolbarSlot : null}>
          <FileResourceBody
            fileId={fileId}
            chunk={chunk}
            page={page}
            fallbackTitle={fallbackTitle}
            thumbnail={thumbnail}
          />
        </ViewerToolbarSlotContext>
      </div>
      {tab === "citations" ? (
        <div
          role="tabpanel"
          id={panelId("citations")}
          aria-labelledby={tabId("citations")}
          className="chat-resource-modal__panel"
          tabIndex={0}
        >
          <CitationsPanel fileId={fileId} chunk={chunk} excerpt={excerpt} />
        </div>
      ) : null}
    </>
  );
}

function FileResourceBody({
  fileId,
  chunk,
  page,
  fallbackTitle,
  thumbnail,
}: {
  readonly fileId: number;
  readonly chunk: number | null;
  readonly page: number | null;
  readonly fallbackTitle: string | null;
  readonly thumbnail: ThumbnailInfo | null;
}) {
  const { t } = useI18n();
  const query = useGetFile(fileId, { query: { retry: false } });

  if (query.isLoading) {
    // The presented resource already carries the thumbnail, so the dialog
    // shows the page or picture at once instead of an empty spinner.
    const label = t("chat.resource.loadingPreview");
    return thumbnail ? (
      <ViewerThumbnailLoading fileId={fileId} thumbnail={thumbnail} label={label} />
    ) : (
      <ViewerLoading label={label} />
    );
  }
  if (query.error && isCleanedUpVersion(query.error)) {
    return (
      <section className="viewer-state viewer-state--error" role="note">
        <span className="viewer-state__mark" aria-hidden="true">
          <Icon name="history" size={22} />
        </span>
        <h2>{t("chat.resource.cleanedUpTitle")}</h2>
        <p>{t("chat.resource.cleanedUpBody")}</p>
      </section>
    );
  }
  if (query.error || !query.data) {
    return (
      <ViewerErrorState
        error={query.error}
        title={fallbackTitle ?? t("chat.resource.previewError")}
        onRetry={() => void query.refetch()}
      />
    );
  }

  // The cited passage lives in its own tab, so no passage card is shown here;
  // a PDF, PPTX, or DOCX still opens at the shown page, else at the cited
  // chunk's page when it has one.
  return <FileRenderer file={query.data} jumpChunk={chunk} page={page} />;
}

function MemoryResourceBody({
  memoryId,
  subject,
  fallbackTitle,
}: {
  readonly memoryId: number;
  readonly subject: MemorySubjectView | null;
  readonly fallbackTitle: string | null;
}) {
  const { t, formatDateTime } = useI18n();
  // The card may not say whose memory it is (older cards, the agent's own
  // notes): a miss among the person's memories reads the agent's pool.
  const query = useResolvedMemory(
    memoryId,
    { memory_range: 1, trace_history: true },
    { subject },
  );

  if (query.loading) {
    return <ViewerLoading label={t("chat.resource.loadingPreview")} />;
  }
  if (query.error || !query.data) {
    return (
      <ViewerErrorState
        error={query.error}
        title={fallbackTitle ?? t("chat.resource.previewError")}
        onRetry={query.refetch}
      />
    );
  }

  const memory = query.data.target;
  const origin = memoryOrigin(memory);
  return (
    <article className="chat-resource-memory">
      <header className="chat-resource-memory__head">
        <div>
          <p className="eyebrow">{t("chat.inspector.memoryPreview")}</p>
          <h3>{memory.title}</h3>
          <span className="memory-ref-inline">
            <code>memory:{memory.memory_id}</code>
            <MemoryReferenceCopy memoryId={memory.memory_id} />
          </span>
        </div>
        <span className="chat-resource-memory__badges">
          {origin === "user" ? null : <MemorySubjectBadge origin={origin} />}
          <Badge tone={memory.status === "active" ? "moss" : "ochre"}>
            {memory.status}
          </Badge>
        </span>
      </header>
      <div className="chat-resource-memory__body">{memory.content}</div>
      <footer className="chat-resource-memory__foot">
        <span>
          {t("chat.resource.updatedAt", {
            time: formatDateTime(memory.update_time),
          })}
        </span>
        <Link
          className="text-link"
          to={memoryReaderUrl(memory.memory_id, query.subject)}
        >
          {t("chat.resource.openMemory")}
          <Icon name="arrow-up-right" size={12} />
        </Link>
      </footer>
    </article>
  );
}

interface ResourcePreviewDialogProps {
  readonly resource: ResourceMeta | null;
  readonly onClose: () => void;
}

/** The chat-area preview dialog for a presented file or memory. */
export function ResourcePreviewDialog({
  resource,
  onClose,
}: ResourcePreviewDialogProps) {
  const { t, formatBytes } = useI18n();
  const fileQuery = useGetFile(resource?.resourceId ?? 0, {
    query: {
      enabled: resource?.resourceType === "file" && resource.resourceId !== null,
      retry: false,
    },
  });
  const memoryTitle =
    resource?.resourceType === "memory" ? resource.title : null;
  const pages = useChunkPages(
    resource?.resourceType === "file" ? (resource.resourceId ?? 0) : 0,
    resource?.resourceType === "file" ? resource.chunk : null,
  );

  if (resource === null || resource.resourceId === null) {
    return null;
  }
  // A card's explicit page wins over the cited chunk's pages.
  const shownPage =
    resource.page !== null ? { start: resource.page, end: resource.page } : pages;

  if (resource.resourceType === "memory") {
    return (
      <ResourceDialogShell
        eyebrow={t("chat.resource.previewEyebrow")}
        title={
          resource.title ??
          t("chat.resource.memoryFallback", { id: resource.resourceId })
        }
        meta={`memory:${resource.resourceId}`}
        action={null}
        onClose={onClose}
      >
        <MemoryResourceBody
          memoryId={resource.resourceId}
          subject={resource.memorySubject}
          fallbackTitle={memoryTitle}
        />
      </ResourceDialogShell>
    );
  }

  const file = fileQuery.data;
  const kind = file ? classifyFile(file) : null;
  const meta = [
    kind === null ? null : kindLabel(kind, t),
    file?.mime_type ?? resource.mimeType,
    file ? formatBytes(file.size_bytes) : null,
    resource.chunk === null
      ? null
      : t("chat.common.chunk", { chunk: resource.chunk }),
    shownPage !== null ? formatPageLabel(shownPage, t) : null,
    file?.raw_file_path,
  ].filter((item): item is string => item !== null && item !== undefined && item.length > 0);

  return (
    <ResourceDialogShell
      eyebrow={t("chat.resource.previewEyebrow")}
      title={
        file?.file_name ??
        resource.title ??
        t("chat.resource.fileFallback", { id: resource.resourceId })
      }
      meta={meta.join(" · ")}
      action={
        <Link
          className="btn btn--ghost btn--sm"
          to={libraryFileUrl(resource.resourceId, "files", {
            chunk: resource.chunk,
            page: resource.page,
          })}
        >
          {t("chat.resource.openInLibrary")}
          <Icon name="arrow-up-right" size={13} />
        </Link>
      }
      onClose={onClose}
    >
      <FileResourceTabs
        key={`${resource.resourceId}:${resource.chunk ?? ""}:${resource.page ?? ""}`}
        fileId={resource.resourceId}
        chunk={resource.chunk}
        page={resource.page}
        excerpt={resource.excerpt}
        fallbackTitle={resource.title}
        thumbnail={resource.thumbnail}
      />
    </ResourceDialogShell>
  );
}
