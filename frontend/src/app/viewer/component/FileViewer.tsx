import { Suspense, type ReactNode } from "react";
import { lazyRetry } from "../../component/chunk-error";

import type { FileSchema } from "../../generated-apis-types/schemas";
import { formatBytes } from "../../../lib/format";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { useCitedChunkTarget } from "../hook/useChunkPages";
import { CitedChunk } from "./CitedChunk";
import { readPageNumber, resolveJumpPage } from "./page-target";
import { TextSheet } from "./TextSheet";
import { ViewerBoundary } from "./ViewerBoundary";
import { ViewerLoading, ViewerThumbnailLoading } from "./ViewerStates";
import {
  fileThumbnailUrl,
  readThumbnail,
  thumbnailPageRatio,
} from "./thumbnail";
import {
  classifyFile,
  fileContentUrl,
  fileDownloadUrl,
  type ViewerKind,
} from "./viewer-utils";

const PdfView = lazyRetry(() =>
  import("./PdfView").then((module) => ({ default: module.PdfView })),
);
const DocxView = lazyRetry(() =>
  import("./DocxView").then((module) => ({ default: module.DocxView })),
);
const PptxView = lazyRetry(() =>
  import("./PptxView").then((module) => ({ default: module.PptxView })),
);
const ImageView = lazyRetry(() =>
  import("./ImageView").then((module) => ({ default: module.ImageView })),
);
const XlsxView = lazyRetry(() =>
  import("./XlsxView").then((module) => ({ default: module.XlsxView })),
);

function UnsupportedViewer({ file }: { readonly file: FileSchema }) {
  const { t, formatNumber } = useI18n();
  return (
    <section className="viewer-unsupported">
      <span className="viewer-unsupported__mark" aria-hidden="true">
        <Icon name="file" size={30} />
      </span>
      <p className="eyebrow">{t("library.viewer.unsupported.eyebrow")}</p>
      <h2>{t("library.viewer.unsupported.title")}</h2>
      <p>
        {t("library.viewer.unsupported.descriptionBefore")}
        <code>{file.mime_type}</code>
        {t("library.viewer.unsupported.descriptionAfter")}
      </p>
      <dl className="viewer-unsupported__meta">
        <div>
          <dt>{t("library.viewer.unsupported.fileName")}</dt>
          <dd>{file.file_name}</dd>
        </div>
        <div>
          <dt>{t("library.viewer.unsupported.size")}</dt>
          <dd>{formatBytes(file.size_bytes)}</dd>
        </div>
        <div>
          <dt>{t("library.viewer.unsupported.indexedChunks")}</dt>
          <dd>{formatNumber(file.total_chunks)}</dd>
        </div>
      </dl>
      <div className="viewer-unsupported__actions">
        <a
          className="btn btn--secondary btn--sm"
          href={fileDownloadUrl(file.id)}
          download={file.file_name}
        >
          <Icon name="arrow-down" size={15} />
          {t("library.viewer.downloadOriginal")}
        </a>
        <a
          className="btn btn--ghost btn--sm"
          href={fileContentUrl(file.id)}
          target="_blank"
          rel="noopener noreferrer"
        >
          <Icon name="external" size={15} />
          {t("library.viewer.unsupported.openRaw")}
        </a>
      </div>
    </section>
  );
}

interface RendererTarget {
  /** The page a paged viewer opens at, or `null`. */
  readonly initialPage: number | null;
  /** `initialPage` came from the caller, not from the cited chunk. */
  readonly explicitPage: boolean;
  /** The cited chunk's text, for the DOCX paragraph highlight. */
  readonly anchorText: string | null;
}

function rendererFor(file: FileSchema, target: RendererTarget): ReactNode {
  const { initialPage } = target;
  const kind: ViewerKind = classifyFile(file);
  const contentUrl = fileContentUrl(file.id);
  const thumbnail = readThumbnail(file.thumbnail);
  switch (kind) {
    case "pdf":
      return (
        <PdfView
          key={file.id}
          fileUrl={contentUrl}
          fileName={file.file_name}
          downloadUrl={fileDownloadUrl(file.id)}
          initialPageAspect={thumbnail ? thumbnailPageRatio(thumbnail) : null}
          initialPage={initialPage}
        />
      );
    case "docx":
      return (
        <DocxView
          fileId={file.id}
          fileUrl={contentUrl}
          fileName={file.file_name}
          totalChunks={file.total_chunks}
          initialPage={initialPage}
          explicitPage={target.explicitPage}
          anchorText={target.anchorText}
        />
      );
    case "pptx":
      return (
        <PptxView
          key={file.id}
          fileId={file.id}
          fileUrl={contentUrl}
          fileName={file.file_name}
          totalChunks={file.total_chunks}
          initialSlide={initialPage}
        />
      );
    case "image":
      return (
        <ImageView
          key={file.id}
          src={contentUrl}
          alt={file.file_name}
          downloadUrl={fileDownloadUrl(file.id)}
          downloadName={file.file_name}
          placeholderSrc={
            thumbnail ? fileThumbnailUrl(file.id, thumbnail.version) : null
          }
        />
      );
    case "spreadsheet":
      return (
        <XlsxView
          key={file.id}
          fileId={file.id}
          fileUrl={contentUrl}
          fileName={file.file_name}
          totalChunks={file.total_chunks}
        />
      );
    case "markdown":
    case "html":
    case "svg":
    case "json":
    case "csv":
    case "text":
      return <TextSheet file={file} />;
    default:
      return <UnsupportedViewer file={file} />;
  }
}

interface FileRendererProps {
  readonly file: FileSchema;
  /** Shows the cited-passage card above the document and jumps to its page. */
  readonly chunk?: number | null;
  /**
   * Jumps to this chunk's page without the cited-passage card (the chat
   * dialog shows the passage in its own tab). Defaults to `chunk`.
   */
  readonly jumpChunk?: number | null;
  /**
   * An explicit 1-based page to open at (a shown card's page). It wins over
   * the chunk's page; PDF, PPTX, and DOCX viewers clamp it to the document.
   */
  readonly page?: number | null;
}

/**
 * The reusable body of a file preview: cited chunk plus the actual renderer.
 * Both the Library preview modal and the Chat inspector use this component, so
 * PDF/DOCX/PPTX/spreadsheet/image/text behavior has one implementation. When
 * the cited chunk records its page, a PDF, PPTX, or DOCX opens at that page;
 * otherwise the viewer starts where it always did. An explicit `page` opens
 * there instead, and a DOCX scrolls to the cited chunk's paragraph.
 */
export function FileRenderer({ file, chunk = null, jumpChunk, page = null }: FileRendererProps) {
  const { t } = useI18n();
  const jumpTo = jumpChunk === undefined ? chunk : jumpChunk;
  const cited = useCitedChunkTarget(file.id, jumpTo);
  const kind = classifyFile(file);
  const explicitPage = readPageNumber(page);
  const initialPage = resolveJumpPage(kind, explicitPage, cited.pages);
  const rendererTarget: RendererTarget = {
    initialPage,
    explicitPage: explicitPage !== null && initialPage === explicitPage,
    anchorText: kind === "docx" ? cited.text : null,
  };
  const thumbnail = readThumbnail(file.thumbnail);
  const label = t("library.viewer.loading.rendering");
  return (
    <>
      {chunk !== null ? <CitedChunk fileId={file.id} chunk={chunk} /> : null}
      <ViewerBoundary
        resetKey={file.id}
        downloadUrl={fileDownloadUrl(file.id)}
        downloadName={file.file_name}
      >
        <Suspense
          fallback={
            thumbnail ? (
              <ViewerThumbnailLoading fileId={file.id} thumbnail={thumbnail} label={label} />
            ) : (
              <ViewerLoading label={label} />
            )
          }
        >
          {rendererFor(file, rendererTarget)}
        </Suspense>
      </ViewerBoundary>
    </>
  );
}
