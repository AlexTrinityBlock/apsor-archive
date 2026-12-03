import { useEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { renderAsync } from "docx-preview";

import { ChunkFallback } from "./ChunkFallback";
import {
  DOCX_FRAME,
  DOCX_VIEWER_OPTIONS,
  fitDocxPages,
  hardenFrame,
} from "./docx-config";
import {
  clearDocxHighlight,
  DOCX_ANCHOR_HIGHLIGHT_MS,
  jumpToDocxAnchor,
} from "./docx-anchor";
import { restoreNativeFileReader } from "../../../lib/native-file-reader";
import { ViewerErrorState, ViewerLoading } from "./ViewerStates";
import { fetchViewerBinary, fileDownloadUrl } from "./viewer-utils";
import { useI18n } from "../../i18n";

interface DocxViewProps {
  readonly fileId: number;
  readonly fileUrl: string;
  readonly fileName: string;
  readonly totalChunks: number;
  /**
   * The 1-based page to scroll to (a cited chunk's page). DOCX pages are the
   * layout Word last rendered, so this is best effort.
   */
  readonly initialPage?: number | null;
  /** `initialPage` is the page a card showed, not the cited chunk's page. */
  readonly explicitPage?: boolean;
  /**
   * The cited chunk's indexed text. The viewer scrolls to the paragraph it
   * starts in and briefly highlights it, falling back to `initialPage`.
   */
  readonly anchorText?: string | null;
}

/**
 * DOCX preview is rendered inside a sandboxed iframe with scripts disabled.
 * The parent only touches the frame document to run `docx-preview`, strip
 * active elements, and fit the frame height; no innerHTML is written by this
 * component. If layout fails, the indexed chunks remain readable.
 */
export function DocxView({
  fileId,
  fileUrl,
  fileName,
  totalChunks,
  initialPage = null,
  explicitPage = false,
  anchorText = null,
}: DocxViewProps) {
  const { t } = useI18n();
  const iframeRef = useRef<HTMLIFrameElement>(null);
  const [frameReady, setFrameReady] = useState(false);
  const [rendering, setRendering] = useState(true);
  const [renderError, setRenderError] = useState<string | null>(null);
  const [layoutReady, setLayoutReady] = useState(false);

  const binaryQuery = useQuery({
    queryKey: ["viewer", "file-binary", fileId],
    queryFn: ({ signal }) => fetchViewerBinary(fileUrl, signal),
    retry: false,
    staleTime: 5 * 60_000,
  });

  useEffect(() => {
    const iframe = iframeRef.current;
    if (!iframe || !frameReady || !binaryQuery.data) {
      return;
    }
    const frameDocument = iframe.contentDocument;
    if (!frameDocument) {
      setRenderError(t("library.viewer.docx.frameUnavailable"));
      setRendering(false);
      return;
    }

    const body = frameDocument.body;
    const head = frameDocument.head;
    let cancelled = false;
    setRendering(true);
    setLayoutReady(false);
    setRenderError(null);
    body.replaceChildren();
    head.querySelectorAll("style").forEach((style) => style.remove());

    let rendered = false;
    let fittedWidth = -1;
    const resize = () => {
      if (!cancelled) {
        // Refit only when the frame width changes, so the zoom change itself
        // does not feed back into the observer.
        if (rendered && iframe.clientWidth !== fittedWidth) {
          fittedWidth = iframe.clientWidth;
          fitDocxPages(frameDocument, fittedWidth);
        }
        // The bounding box includes the fit zoom; scrollHeight would not.
        const height = Math.ceil(body.getBoundingClientRect().height);
        iframe.style.height = `${Math.min(20_000, Math.max(320, height + 24))}px`;
      }
    };
    const observer = new ResizeObserver(resize);
    observer.observe(body);
    observer.observe(iframe);

    const source = binaryQuery.data.slice(0);
    restoreNativeFileReader();
    void renderAsync(source, body, head, { ...DOCX_VIEWER_OPTIONS })
      .then(() => {
        if (cancelled) {
          return;
        }
        hardenFrame(frameDocument);
        rendered = true;
        setRendering(false);
        setLayoutReady(true);
        window.requestAnimationFrame(resize);
      })
      .catch((error: unknown) => {
        if (cancelled) {
          return;
        }
        setRendering(false);
        setRenderError(
          error instanceof Error && error.message.length > 0
            ? error.message
            : t("library.viewer.docx.engineFallback"),
        );
      });

    return () => {
      cancelled = true;
      observer.disconnect();
    };
  }, [binaryQuery.data, frameReady, t]);

  // Scroll to the cited paragraph (else its page) after layout. The frame is
  // sized to its content, so only the surrounding dialog or panel body
  // scrolls; the paragraph mark fades through CSS and is removed here.
  useEffect(() => {
    if (!layoutReady || (initialPage === null && anchorText === null)) {
      return;
    }
    const frame = iframeRef.current;
    if (!frame) {
      return;
    }
    let timer: number | null = null;
    let handle = window.requestAnimationFrame(() => {
      handle = window.requestAnimationFrame(() => {
        const result = jumpToDocxAnchor(frame, {
          page: initialPage,
          explicitPage,
          chunkText: anchorText,
        });
        if (result === "paragraph") {
          timer = window.setTimeout(() => {
            const frameDocument = frame.contentDocument;
            if (frameDocument) {
              clearDocxHighlight(frameDocument);
            }
          }, DOCX_ANCHOR_HIGHLIGHT_MS);
        }
      });
    });
    return () => {
      window.cancelAnimationFrame(handle);
      if (timer !== null) {
        window.clearTimeout(timer);
      }
    };
  }, [layoutReady, initialPage, explicitPage, anchorText]);

  if (binaryQuery.isLoading) {
    return <ViewerLoading label={t("library.viewer.loading.docxOriginal")} />;
  }

  if (binaryQuery.error) {
    return (
      <ViewerErrorState
        error={binaryQuery.error}
        title={t("library.viewer.docx.errorOriginal")}
        onRetry={() => void binaryQuery.refetch()}
        downloadUrl={fileDownloadUrl(fileId)}
        downloadName={fileName}
      />
    );
  }

  if (renderError) {
    return (
      <ChunkFallback
        fileId={fileId}
        totalChunks={totalChunks}
        reason={t("library.viewer.docx.renderFallback", { reason: renderError })}
      />
    );
  }

  return (
    <div className="viewer-docx">
      <div className="viewer-notice" role="note">
        <span className="viewer-chip">{t("library.viewer.docx.chip")}</span>
        <p>{t("library.viewer.docx.notice")}</p>
      </div>
      <div className="viewer-docx__frame-wrap">
        {rendering ? (
          <div className="viewer-docx__overlay">
            <ViewerLoading label={t("library.viewer.loading.docxLayout")} />
          </div>
        ) : null}
        <iframe
          ref={iframeRef}
          className="viewer-docx__frame"
          title={t("library.viewer.docx.frameTitle", { name: fileName })}
          sandbox="allow-same-origin"
          srcDoc={DOCX_FRAME}
          onLoad={() => setFrameReady(true)}
        />
      </div>
    </div>
  );
}
