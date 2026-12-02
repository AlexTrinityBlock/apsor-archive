import {
  memo,
  Suspense,
  useCallback,
  useState,
  type ReactNode,
} from "react";
import { lazyRetry } from "../../component/chunk-error";
import { Link } from "react-router-dom";

import { Icon, type IconName } from "../../component/Icon";
import { Loader } from "../../component/Loader";
import { MemoryReferenceCopy } from "../../component/memory/MemoryReferenceCopy";
import { useI18n } from "../../i18n";
import {
  classifyFile,
  fileContentUrl,
  kindLabel,
  type ViewerKind,
} from "../../viewer/component/viewer-utils";
import { FileThumbnail } from "../../viewer/component/FileThumbnail";
import type { ThumbnailInfo } from "../../viewer/component/thumbnail";
import { resourceHref, type ResourceMeta } from "../types";
import { framedThumbnailStyle } from "./resource-frame";

const RESOURCE_ICONS: Record<ResourceMeta["resourceType"], IconName> = {
  file: "file",
  memory: "memory",
};

const RESOURCE_LABEL_KEYS = {
  file: "chat.resource.file",
  memory: "chat.resource.memory",
} as const;

const PRESENTED_LABEL_KEYS = {
  file: "chat.resource.presentedFile",
  memory: "chat.resource.presentedMemory",
} as const;

/** Code points kept for a presented memory's preview; CSS clamps it to two lines. */
const MEMORY_PREVIEW_LIMIT = 160;

/** Code points kept for a shown file's text preview; CSS clamps the sheet. */
const FILE_TEXT_PREVIEW_LIMIT = 320;

/** Which preview a presented file card paints. */
export type PreviewMode = "thumbnail" | "image" | "pdf" | "text" | "tile";

/**
 * The preview order for a presented file: a PDF keeps its live first page
 * (with the server thumbnail underneath), any other server thumbnail comes
 * next, then an image's original, then the text read_file showed, and finally
 * the type tile.
 */
export function previewMode(
  kind: ViewerKind | null,
  hasThumbnail: boolean,
  hasText: boolean,
): PreviewMode {
  if (kind === "pdf") {
    return "pdf";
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
function PdfPendingSheet() {
  return (
    <span className="chat-resource__thumb chat-resource__thumb--pdf" aria-hidden="true">
      <span className="chat-resource__pdf-pending" />
    </span>
  );
}

/**
 * Chooses the preview for one presented resource, in a fixed order:
 * server WebP thumbnail → image original → PDF page 1 → read text → type
 * tile. Every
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
  const thumbnail = resource.resourceType === "file" ? resource.thumbnail : null;
  const text =
    resource.resourceType === "file"
      ? memoryPreviewText(resource.excerpt, FILE_TEXT_PREVIEW_LIMIT)
      : "";
  const mode = previewMode(kind, thumbnail !== null, text.length > 0);

  // Order (see previewMode): PDF page 1 → server thumbnail → original image →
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

  let icon: IconName = RESOURCE_ICONS.file;
  if (resource.resourceType === "memory") {
    icon = RESOURCE_ICONS.memory;
  } else if (kind === "image") {
    icon = "image";
  }
  const badge =
    resource.resourceType === "memory"
      ? t("chat.resource.memoryBadge")
      : thumbnailBadge(kind ?? "unsupported", resource.title);
  // No picture (or it failed to load): the text read_file showed still tells
  // the reader what the file is; the type tile is the last resort.
  const fallback =
    text.length > 0 ? (
      <TextPreviewSheet text={text} title={title} />
    ) : (
      <FileTile icon={icon} badge={badge} title={title} />
    );

  // A PDF shows its first page instead of a generic file tile. The lazy chunk
  // keeps pdf.js out of the transcript until a PDF is actually presented.
  if (resource.resourceType === "file" && kind === "pdf" && resourceId !== null) {
    if (thumbnail !== null) {
      // The thumbnail is both the Suspense fallback and the layer under the
      // pdf.js canvas, so the box keeps one size from first paint onwards.
      const still = (
        <FramedThumbnail fileId={resourceId} thumbnail={thumbnail} title={title} />
      );
      if (failed) {
        return still;
      }
      return (
        <Suspense fallback={still}>
          <ResourcePdfThumb
            fileId={resourceId}
            thumbnail={thumbnail}
            onError={markFailed}
          />
        </Suspense>
      );
    }
    if (failed) {
      return fallback;
    }
    // Without a thumbnail the fallback is the reserved A4 sheet, so the card
    // already has its final height while pdf.js loads.
    return (
      <Suspense fallback={<PdfPendingSheet />}>
        <ResourcePdfThumb fileId={resourceId} thumbnail={null} onError={markFailed} />
      </Suspense>
    );
  }

  return fallback;
}

interface ResourceCardProps {
  readonly resource: ResourceMeta;
  /** When present, the card opens the in-chat preview dialog. */
  readonly onOpen?: (resource: ResourceMeta) => void;
}

/**
 * A presented file or memory as a compact preview bubble.
 *
 * Every file kind shows its server thumbnail (a drawn snapshot for text,
 * Markdown, and spreadsheets); images and PDFs also render the original. A
 * file without a thumbnail yet shows the text read_file read, then a type
 * tile. The whole bubble is the preview trigger, so the chat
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
  const details = [
    kind === null ? null : kindLabel(kind, t),
    kind === "unsupported" ? resource.mimeType : null,
    resource.chunk === null
      ? null
      : t("chat.common.chunk", { chunk: resource.chunk }),
  ].filter(
    (item): item is string => item !== null && item.length > 0,
  );
  const href = resourceHref(resource);
  const actionable = onOpen !== undefined || href !== null;
  const actionLabel =
    resource.resourceType === "file"
      ? t("chat.resource.preview")
      : t("chat.resource.openMemory");
  const preview =
    resource.resourceType === "memory" ? memoryPreviewText(resource.excerpt) : "";
  const fallbackDetail =
    resource.resourceType === "memory"
      ? t("chat.resource.openMemory")
      : t("chat.resource.previewHint");

  const body = (
    <>
      <span className="chat-resource__preview">
        <ResourceThumb resource={resource} kind={kind} />
      </span>
      <span className="chat-resource__body">
        <span className="chat-resource__body-text">
          <span className="mono-label">
            {t(PRESENTED_LABEL_KEYS[resource.resourceType])}
          </span>
          <span className="chat-resource__title">{title}</span>
          {preview.length > 0 ? (
            <span className="chat-resource__excerpt">{preview}</span>
          ) : null}
          <span className="chat-resource__meta">
            {details.length > 0 ? details.join(" · ") : fallbackDetail}
          </span>
        </span>
        {actionable ? (
          <span className="chat-resource__action" aria-hidden="true">
            <span>{actionLabel}</span>
            <Icon name={onOpen ? "maximize" : "arrow-up-right"} size={13} />
          </span>
        ) : null}
      </span>
    </>
  );

  let card: ReactNode;
  if (onOpen) {
    card = (
      <button
        type="button"
        className="chat-resource"
        onClick={() => onOpen(resource)}
        aria-label={t("chat.resource.previewAria", { title })}
        title={t("chat.resource.preview")}
      >
        {body}
      </button>
    );
  } else if (href) {
    card = (
      <Link className="chat-resource" to={href} aria-label={actionLabel}>
        {body}
      </Link>
    );
  } else {
    card = (
      <span className="chat-resource is-static" aria-label={actionLabel}>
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
