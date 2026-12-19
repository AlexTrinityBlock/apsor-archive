import {
  memo,
  Suspense,
  useCallback,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { lazyRetry } from "../../component/chunk-error";
import { Link } from "react-router-dom";

import { Icon, type IconName } from "../../component/Icon";
import { Loader } from "../../component/Loader";
import { MemoryReferenceCopy } from "../../component/memory/MemoryReferenceCopy";
import { useI18n, type Translate } from "../../i18n";
import {
  classifyFile,
  fileContentUrl,
  kindLabel,
  type ViewerKind,
} from "../../viewer/component/viewer-utils";
import { FileThumbnail } from "../../viewer/component/FileThumbnail";
import type { ThumbnailInfo } from "../../viewer/component/thumbnail";
import type { FramedKind } from "../../viewer/component/sandboxed-frame";
import { resourceHref, type ResourceMeta } from "../types";
import { livePreviewFor, pageExcerptPreview, type LivePreview } from "../card-preview";
import { formatPageLabel } from "../../viewer/hook/useChunkPages";
import { CardLivePreview } from "./CardLivePreview";
import { InlineFramePreview } from "./InlineFramePreview";
import { inlineFrameKind } from "../inline-frame";
import { framedThumbnailStyle, showsFirstPage } from "./resource-frame";

const RESOURCE_LABEL_KEYS = {
  file: "chat.resource.file",
  memory: "chat.resource.memory",
} as const;

const PRESENTED_LABEL_KEYS = {
  file: "chat.resource.presentedFile",
  memory: "chat.resource.presentedMemory",
} as const;

/**
 * Code points kept for a presented memory's text, a little more than its
 * card's five-line clamp holds at full width; CSS ends the visible text.
 */
const MEMORY_PREVIEW_LIMIT = 420;

/** Code points kept for a shown file's text preview; CSS clamps the sheet. */
const FILE_TEXT_PREVIEW_LIMIT = 320;

/** Which preview a presented file card paints. */
export type PreviewMode =
  | "thumbnail"
  | "image"
  | "pdf"
  | "page"
  | "live"
  | "text"
  | "tile";

/**
 * The preview order for a presented file: a PDF keeps its live page (the
 * card's page, else page 1, with the server thumbnail underneath page 1); any
 * other file whose card shows one page paints that page's text; a text or
 * tabular file with live preview data paints it as text or a mini table; any
 * other server thumbnail comes next, then an image's original, then the text
 * read_file showed, and finally the type tile.
 */
export function previewMode(
  kind: ViewerKind | null,
  hasThumbnail: boolean,
  hasText: boolean,
  hasLive: boolean = false,
  hasPageText: boolean = false,
): PreviewMode {
  if (kind === "pdf") {
    return "pdf";
  }
  if (hasPageText) {
    return "page";
  }
  if (hasLive) {
    return "live";
  }
  if (hasThumbnail) {
    return "thumbnail";
  }
  if (kind === "image") {
    return "image";
  }
  return hasText ? "text" : "tile";
}

/**
 * A presented memory's preview text: whitespace collapsed and clipped by code
 * point (so CJK and emoji never split) with an ellipsis. Empty means none.
 */
export function memoryPreviewText(
  excerpt: string | null,
  limit: number = MEMORY_PREVIEW_LIMIT,
): string {
  const text = (excerpt ?? "").replace(/\s+/g, " ").trim();
  const points = Array.from(text);
  if (points.length <= limit) {
    return text;
  }
  return `${points.slice(0, limit - 1).join("").trimEnd()}…`;
}

/** The live text or table a shown text or tabular file card paints, if any. */
function fileLivePreview(resource: ResourceMeta, kind: ViewerKind | null): LivePreview | null {
  if (resource.resourceType !== "file") {
    return null;
  }
  return livePreviewFor({
    kind,
    extension: extensionOf(resource.title),
    previewText: resource.previewText,
    previewTextTruncated: resource.previewTextTruncated,
    previewTable: resource.previewTable,
    livePreview: resource.livePreview,
  });
}

/**
 * What a card can paint: its live preview, its server thumbnail, and the read
 * excerpt. A current card for a text file without an excerpt (`tile`) drops
 * the thumbnail and the excerpt, so it shows the type tile, never the image.
 */
function previewInputs(
  resource: ResourceMeta,
  kind: ViewerKind | null,
): { thumbnail: ThumbnailInfo | null; text: string; live: LivePreview | null } {
  if (resource.resourceType !== "file") {
    return { thumbnail: null, text: "", live: null };
  }
  const live = fileLivePreview(resource, kind);
  if (live?.type === "tile") {
    return { thumbnail: null, text: "", live };
  }
  return {
    thumbnail: resource.thumbnail,
    text: memoryPreviewText(resource.excerpt, FILE_TEXT_PREVIEW_LIMIT),
    live,
  };
}

/** Whether the reader has a non-empty text selection inside `element`. */
function hasSelectionWithin(element: HTMLElement): boolean {
  const selection = window.getSelection();
  if (selection === null || selection.isCollapsed || selection.toString().trim() === "") {
    return false;
  }
  const anchor = selection.anchorNode;
  return anchor !== null && element.contains(anchor);
}

const ResourcePdfThumb = lazyRetry(() =>
  import("./ResourcePdfThumb").then((module) => ({
    default: module.ResourcePdfThumb,
  })),
);

function FileTile({
  icon,
  badge,
  title,
}: {
  readonly icon: IconName;
  readonly badge: string;
  readonly title: string;
}) {
  return (
    <span
      className="chat-resource__thumb chat-resource__thumb--file"
      aria-hidden="true"
      title={title}
    >
      <Icon name={icon} size={56} />
      <span className="chat-resource__badge">{badge}</span>
    </span>
  );
}

function extensionOf(title: string | null): string {
  if (!title) {
    return "";
  }
  const match = /\.[^./\\]+$/.exec(title);
  return match ? match[0].toLowerCase() : "";
}

const TEXT_BADGES: Readonly<Record<string, string>> = {
  ".txt": "TXT",
  ".jsonl": "JSONL",
  ".toml": "TOML",
  ".ini": "INI",
  ".env": "ENV",
  ".log": "LOG",
  ".xml": "XML",
  ".css": "CSS",
  ".js": "JS",
  ".yaml": "YAML",
  ".yml": "YML",
};

/**
 * The tile badge for a text file: the presented extension when it is one of
 * the known text formats, otherwise the generic `TXT` badge.
 */
export function textThumbnailBadge(title: string | null): string {
  return TEXT_BADGES[extensionOf(title)] ?? "TXT";
}

function thumbnailBadge(kind: ViewerKind, title: string | null): string {
  switch (kind) {
    case "pdf":
      return "PDF";
    case "docx":
      return "DOC";
    case "pptx":
      return "PPT";
    case "spreadsheet":
      return "XLS";
    case "image":
      return "IMG";
    case "markdown":
      return "MD";
    case "json":
      return "JSON";
    case "csv":
      return "CSV";
    case "text":
      return textThumbnailBadge(title);
    default: {
      const extension = extensionOf(title).replace(".", "").slice(0, 4);
      return extension.length > 0 ? extension.toUpperCase() : "FILE";
    }
  }
}

function FramedThumbnail({
  fileId,
  thumbnail,
  title,
  onFailed,
}: {
  readonly fileId: number;
  readonly thumbnail: ThumbnailInfo;
  readonly title: string;
  readonly onFailed?: () => void;
}) {
  return (
    <span
      className="chat-resource__thumb chat-resource__thumb--framed"
      style={framedThumbnailStyle(thumbnail)}
      aria-hidden="true"
      title={title}
    >
      <FileThumbnail
        fileId={fileId}
        thumbnail={thumbnail}
        sizing="fill"
        onError={onFailed}
      />
    </span>
  );
}

/**
 * An image with a server thumbnail: the tiny WebP paints first inside a fixed
 * box and the original fades in over it. A failed original keeps the
 * thumbnail on screen instead of collapsing the card.
 */
function ThumbnailImage({
  fileId,
  thumbnail,
  onFailed,
}: {
  readonly fileId: number;
  readonly thumbnail: ThumbnailInfo;
  readonly onFailed: () => void;
}) {
  const [loaded, setLoaded] = useState(false);
  const [originalFailed, setOriginalFailed] = useState(false);
  return (
    <span
      className="chat-resource__thumb chat-resource__thumb--framed"
      style={framedThumbnailStyle(thumbnail)}
    >
      <FileThumbnail
        fileId={fileId}
        thumbnail={thumbnail}
        sizing="fill"
        onError={onFailed}
      >
        {originalFailed ? null : (
          <img
            className={`file-thumbnail__overlay${loaded ? " is-loaded" : ""}`}
            src={fileContentUrl(fileId)}
            alt=""
            loading="lazy"
            decoding="async"
            onLoad={() => setLoaded(true)}
            onError={() => setOriginalFailed(true)}
          />
        )}
      </FileThumbnail>
    </span>
  );
}

/**
 * A paper sheet with the text read_file showed, for a file whose thumbnail is
 * not ready yet (an older file before the backfill reaches it).
 */
function TextPreviewSheet({
  text,
  title,
}: {
  readonly text: string;
  readonly title: string;
}) {
  const { t } = useI18n();
  return (
    <span
      className="chat-resource__thumb chat-resource__thumb--text"
      role="img"
      aria-label={t("chat.resource.textPreviewAria")}
      title={title}
    >
      <span className="chat-resource__text-sheet">{text}</span>
    </span>
  );
}

/** Box ratio for an image card without a thumbnail, before its original loads. */
const IMAGE_FRAME_RATIO = "4 / 3";

/**
 * An image without a thumbnail yet (older file or backfill pending): a fixed
 * 4:3 frame reserves the final box, and the original fades in when decoded.
 */
function ImageOriginal({
  fileId,
  onFailed,
}: {
  readonly fileId: number;
  readonly onFailed: () => void;
}) {
  const [loaded, setLoaded] = useState(false);
  return (
    <span
      className="chat-resource__thumb chat-resource__thumb--image"
      style={{ aspectRatio: IMAGE_FRAME_RATIO }}
    >
      {loaded ? null : (
        <span className="chat-resource__thumb-loading" aria-hidden="true">
          <Loader size={18} className="chat-resource__thumb-loader" />
        </span>
      )}
      <img
        className={loaded ? "chat-resource__thumb-full is-loaded" : "chat-resource__thumb-full"}
        src={fileContentUrl(fileId)}
        alt=""
        loading="lazy"
        decoding="async"
        onLoad={() => setLoaded(true)}
        onError={onFailed}
      />
    </span>
  );
}

/** The reserved A4 sheet a PDF card shows until page 1 is drawn. */
/**
 * The reserved box of a PDF card that shows a page other than 1: the server
 * thumbnail's size, but blank white paper until pdf.js draws that page.
 */
function PdfBlankFrame({
  thumbnail,
  title,
}: {
  readonly thumbnail: ThumbnailInfo;
  readonly title: string;
}) {
  return (
    <span
      className="chat-resource__thumb chat-resource__thumb--framed chat-resource__thumb--pdf"
      style={framedThumbnailStyle(thumbnail)}
      aria-hidden="true"
      title={title}
    />
  );
}

function PdfPendingSheet() {
  return (
    <span className="chat-resource__thumb chat-resource__thumb--pdf" aria-hidden="true">
      <span className="chat-resource__pdf-pending" />
    </span>
  );
}

/**
 * A presented PDF's page drawn by pdf.js: the card's page, else page 1. The
 * lazy chunk keeps pdf.js out of the transcript until a PDF is presented.
 */
function PdfPagePreview({
  fileId,
  page,
  thumbnail,
  title,
  pagePreview,
  fallback,
}: {
  readonly fileId: number;
  readonly page: number | null;
  readonly thumbnail: ThumbnailInfo | null;
  readonly title: string;
  /** The shown page's text: what a failed page falls back to. */
  readonly pagePreview: ReturnType<typeof pageExcerptPreview>;
  /** The card's ordinary fallback without a picture. */
  readonly fallback: ReactNode;
}) {
  const [failed, setFailed] = useState(false);
  const markFailed = useCallback(() => setFailed(true), []);
  // If pdf.js fails on a shown page, that page's text still says what it is.
  const pageFallback =
    pagePreview !== null ? <CardLivePreview preview={pagePreview} title={title} /> : null;

  if (thumbnail !== null) {
    const firstPage = (
      <FramedThumbnail fileId={fileId} thumbnail={thumbnail} title={title} />
    );
    if (failed) {
      return pageFallback ?? firstPage;
    }
    // The server thumbnail is page 1. It is both the Suspense fallback and
    // the layer under the pdf.js canvas for page 1; another page keeps the
    // same box but stays blank white until it draws.
    const still = showsFirstPage(page) ? (
      firstPage
    ) : (
      <PdfBlankFrame thumbnail={thumbnail} title={title} />
    );
    return (
      <Suspense fallback={still}>
        <ResourcePdfThumb
          fileId={fileId}
          thumbnail={thumbnail}
          page={page}
          onError={markFailed}
        />
      </Suspense>
    );
  }
  if (failed) {
    return pageFallback ?? fallback;
  }
  // Without a thumbnail the fallback is the reserved A4 sheet, so the card
  // already has its final height while pdf.js loads.
  return (
    <Suspense fallback={<PdfPendingSheet />}>
      <ResourcePdfThumb fileId={fileId} thumbnail={null} page={page} onError={markFailed} />
    </Suspense>
  );
}

/**
 * Chooses the preview for one presented resource, in a fixed order:
 * a PDF's page (the card's `page`, else page 1) → the shown page's text (any
 * other card with `page`) → live text or table (text and tabular files) →
 * server WebP thumbnail → image original → read text → type tile. Every
 * branch reserves its final box up front, so loading never shifts the
 * transcript.
 */
function ResourceThumb({
  resource,
  kind,
}: {
  readonly resource: ResourceMeta;
  readonly kind: ViewerKind | null;
}) {
  const { t } = useI18n();
  const [failed, setFailed] = useState(false);
  const markFailed = useCallback(() => setFailed(true), []);
  const resourceId = resource.resourceId;
  const isImage = kind === "image" && resourceId !== null;
  const title = resource.title ?? t(RESOURCE_LABEL_KEYS[resource.resourceType]);
  const { thumbnail, text, live } = previewInputs(resource, kind);
  const pagePreview =
    resource.resourceType === "file" ? pageExcerptPreview(resource.page, resource.excerpt) : null;
  const mode = previewMode(
    kind,
    thumbnail !== null,
    text.length > 0,
    live !== null,
    pagePreview !== null,
  );

  // A card that shows one page of a non-PDF file paints that page's text; a
  // PDF draws the page itself below.
  if (mode === "page" && pagePreview !== null) {
    return <CardLivePreview preview={pagePreview} title={title} />;
  }

  if (mode === "live" && live !== null && live.type !== "tile") {
    return <CardLivePreview preview={live} title={title} />;
  }

  // Order (see previewMode): PDF page → page text → live text/table → server thumbnail → original image →
  // read text → file tile. A thumbnail fixes the box size up front, so
  // nothing below it can shift.
  if (mode === "thumbnail" && thumbnail !== null && resourceId !== null && !failed) {
    if (kind === "image") {
      return (
        <ThumbnailImage
          fileId={resourceId}
          thumbnail={thumbnail}
          onFailed={markFailed}
        />
      );
    }
    return (
      <FramedThumbnail
        fileId={resourceId}
        thumbnail={thumbnail}
        title={title}
        onFailed={markFailed}
      />
    );
  }

  if (isImage && !failed) {
    return <ImageOriginal fileId={resourceId} onFailed={markFailed} />;
  }

  // Only file cards reach the tile: a memory card shows its text instead.
  const icon: IconName = kind === "image" ? "image" : "file";
  const badge = thumbnailBadge(kind ?? "unsupported", resource.title);
  // No picture (or it failed to load): the text read_file showed still tells
  // the reader what the file is; the type tile is the last resort.
  const fallback =
    text.length > 0 ? (
      <TextPreviewSheet text={text} title={title} />
    ) : (
      <FileTile icon={icon} badge={badge} title={title} />
    );

  // A PDF shows a page (the card's page, else page 1) instead of a generic
  // file tile.
  if (mode === "pdf" && resource.resourceType === "file" && resourceId !== null) {
    return (
      <PdfPagePreview
        fileId={resourceId}
        page={resource.page}
        thumbnail={thumbnail}
        title={title}
        pagePreview={pagePreview}
        fallback={fallback}
      />
    );
  }

  return fallback;
}

/**
 * A shown HTML or SVG file card: the page rendered by the sandboxed frame,
 * then the file details as the open control. A frame can never sit inside a
 * button or link, so this card is a group whose preview and open control are
 * siblings; the rest of the card behaves like every other file card.
 */
function FramedResourceCard({
  resource,
  fileId,
  framedKind,
  kind,
  title,
  info,
  href,
  actionLabel,
  onOpen,
}: {
  readonly resource: ResourceMeta;
  readonly fileId: number;
  readonly framedKind: FramedKind;
  readonly kind: ViewerKind | null;
  readonly title: string;
  readonly info: ReactNode;
  readonly href: string | null;
  readonly actionLabel: string;
  readonly onOpen?: (resource: ResourceMeta) => void;
}) {
  const { t } = useI18n();
  const open = useMemo(
    () => (onOpen ? () => onOpen(resource) : undefined),
    [onOpen, resource],
  );
  let trigger: ReactNode;
  if (open) {
    trigger = (
      <button
        type="button"
        className="chat-resource__open"
        onClick={open}
        aria-label={t("chat.resource.previewAria", { title })}
        title={t("chat.resource.preview")}
      >
        {info}
      </button>
    );
  } else if (href) {
    trigger = (
      <Link className="chat-resource__open" to={href} aria-label={actionLabel}>
        {info}
      </Link>
    );
  } else {
    trigger = <span className="chat-resource__open is-static">{info}</span>;
  }
  return (
    <div className="chat-resource-row">
      <div
        className="chat-resource chat-resource--framed"
        role="group"
        aria-label={t("chat.resource.frame.groupAria", { title })}
      >
        <div className="chat-resource__preview chat-resource__preview--frame">
          <InlineFramePreview
            fileId={fileId}
            kind={framedKind}
            fileName={title}
            fallback={<ResourceThumb resource={resource} kind={kind} />}
            onOpen={open}
          />
        </div>
        {trigger}
      </div>
    </div>
  );
}

/** The card's detail parts: kind, MIME type of an unknown kind, chunk, page, version. */
function cardDetails(
  resource: ResourceMeta,
  kind: ViewerKind | null,
  t: Translate,
): string[] {
  return [
    kind === null ? null : kindLabel(kind, t),
    kind === "unsupported" ? resource.mimeType : null,
    resource.chunk === null
      ? null
      : t("chat.common.chunk", { chunk: resource.chunk }),
    resource.page === null
      ? null
      : formatPageLabel({ start: resource.page, end: resource.page }, t),
    resource.version === null
      ? null
      : t("chat.resource.version", { version: resource.version }),
  ].filter(
    (item): item is string => item !== null && item.length > 0,
  );
}

/** The open cue a card shows when it can be opened. */
interface CardAction {
  readonly label: string;
  readonly icon: IconName;
}

/** A presented file's details row under its preview. */
function FileCardText({
  label,
  title,
  meta,
  action,
}: {
  readonly label: string;
  readonly title: string;
  readonly meta: string;
  readonly action: CardAction | null;
}) {
  return (
    <span className="chat-resource__body">
      <span className="chat-resource__body-text">
        <span className="mono-label">{label}</span>
        <span className="chat-resource__title">{title}</span>
        <span className="chat-resource__meta">{meta}</span>
      </span>
      {action === null ? null : (
        <span className="chat-resource__action" aria-hidden="true">
          <span>{action.label}</span>
          <Icon name={action.icon} size={13} />
        </span>
      )}
    </span>
  );
}

/**
 * A presented memory's card body: no picture, the memory's own words are
 * the preview. A small label row, the title, then up to five lines of the
 * text as readable prose, and a quiet footer with any details and the open
 * cue. Without text the card is just the label, title, and footer.
 */
function MemoryCardText({
  label,
  title,
  text,
  meta,
  action,
}: {
  readonly label: string;
  readonly title: string;
  readonly text: string;
  readonly meta: string;
  readonly action: CardAction | null;
}) {
  return (
    <span className="chat-resource__memory">
      <span className="chat-resource__memory-label mono-label">
        <Icon name="memory" size={11} />
        <span>{label}</span>
      </span>
      <span className="chat-resource__memory-title">{title}</span>
      {text.length > 0 ? (
        <span className="chat-resource__memory-text">{text}</span>
      ) : null}
      {meta.length > 0 || action !== null ? (
        <span className="chat-resource__memory-foot">
          {meta.length > 0 ? <span className="chat-resource__meta">{meta}</span> : null}
          {action === null ? null : (
            <span className="chat-resource__memory-action" aria-hidden="true">
              <span>{action.label}</span>
              <Icon name={action.icon} size={11} />
            </span>
          )}
        </span>
      ) : null}
    </span>
  );
}

interface ResourceCardProps {
  readonly resource: ResourceMeta;
  /** When present, the card opens the in-chat preview dialog. */
  readonly onOpen?: (resource: ResourceMeta) => void;
}

/**
 * A presented file or memory as a compact preview bubble.
 *
 * Text and Markdown files paint their first lines as live, selectable text
 * and CSV/TSV files and workbooks a mini table, when the card carries that
 * preview data; every other kind (and an older card without it) shows its
 * server thumbnail, and images and PDFs also render the original. A file
 * without a thumbnail yet shows the text read_file read, then a type tile.
 * An HTML or SVG file renders in the card instead (`FramedResourceCard`),
 * and there only the details row opens the dialog. A memory has no picture:
 * its card is frameless, transparent text (`MemoryCardText`) behind a thin
 * left rule. Otherwise the whole bubble is the preview trigger, so the chat
 * transcript never needs to send the reader to another page just to recognise
 * what the agent presented.
 */
export const ResourceCard = memo(function ResourceCard({
  resource,
  onOpen,
}: ResourceCardProps) {
  const { t } = useI18n();
  const resourceLabel = t(RESOURCE_LABEL_KEYS[resource.resourceType]);
  const title =
    resource.title ??
    `${resourceLabel} ${
      resource.resourceId === null ? "" : `#${resource.resourceId}`
    }`.trim();
  const extension = extensionOf(resource.title);
  const kind =
    resource.resourceType === "file"
      ? classifyFile({
          mime_type: resource.mimeType ?? "",
          extension,
        })
      : null;
  const details = cardDetails(resource, kind, t);
  const href = resourceHref(resource);
  const actionable = onOpen !== undefined || href !== null;
  const actionLabel =
    resource.resourceType === "file"
      ? t("chat.resource.preview")
      : t("chat.resource.openMemory");
  const actionIcon: IconName = onOpen ? "maximize" : "arrow-up-right";
  const isMemory = resource.resourceType === "memory";

  const framedKind = inlineFrameKind(resource, kind);
  const info = isMemory ? (
    <MemoryCardText
      label={t(PRESENTED_LABEL_KEYS.memory)}
      title={title}
      text={memoryPreviewText(resource.excerpt)}
      meta={details.join(" · ")}
      action={actionable ? { label: actionLabel, icon: actionIcon } : null}
    />
  ) : (
    <FileCardText
      label={t(PRESENTED_LABEL_KEYS.file)}
      title={title}
      meta={details.length > 0 ? details.join(" · ") : t("chat.resource.previewHint")}
      action={actionable ? { label: actionLabel, icon: actionIcon } : null}
    />
  );

  // An HTML or SVG file renders in the card through the sandboxed frame.
  if (framedKind !== null && resource.resourceId !== null) {
    return (
      <FramedResourceCard
        resource={resource}
        fileId={resource.resourceId}
        framedKind={framedKind}
        kind={kind}
        title={title}
        info={info}
        href={href}
        actionLabel={actionLabel}
        onOpen={onOpen}
      />
    );
  }

  // A memory is its own preview: its text, with no picture above it.
  const body = isMemory ? (
    info
  ) : (
    <>
      <span className="chat-resource__preview">
        <ResourceThumb resource={resource} kind={kind} />
      </span>
      {info}
    </>
  );
  const cardClass = isMemory ? "chat-resource chat-resource--memory" : "chat-resource";

  let card: ReactNode;
  if (onOpen) {
    card = (
      <button
        type="button"
        className={cardClass}
        onClick={(event) => {
          // Selecting live preview text must not open the dialog.
          if (!hasSelectionWithin(event.currentTarget)) {
            onOpen(resource);
          }
        }}
        aria-label={t("chat.resource.previewAria", { title })}
        title={t("chat.resource.preview")}
      >
        {body}
      </button>
    );
  } else if (href) {
    card = (
      <Link className={cardClass} to={href} aria-label={actionLabel}>
        {body}
      </Link>
    );
  } else {
    card = (
      <span className={`${cardClass} is-static`} aria-label={actionLabel}>
        {body}
      </span>
    );
  }

  // The card is itself a button or link, so the memory's reference copy is a
  // sibling overlay rather than a nested control.
  const memoryId =
    resource.resourceType === "memory" ? resource.resourceId : null;
  if (memoryId === null) {
    return <div className="chat-resource-row">{card}</div>;
  }
  return (
    <div className="chat-resource-row memory-ref-host">
      {card}
      <MemoryReferenceCopy memoryId={memoryId} />
    </div>
  );
});
