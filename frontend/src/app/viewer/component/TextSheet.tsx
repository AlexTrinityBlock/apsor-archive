import { Suspense, useMemo, useState } from "react";
import { lazyRetry } from "../../component/chunk-error";
import { useQuery } from "@tanstack/react-query";

import type { FileSchema } from "../../generated-apis-types/schemas";
import { Button } from "../../component/Button";
import { CopyButton } from "../../component/CopyButton";
import { Icon } from "../../component/Icon";
import { useI18n } from "../../i18n";
import { CsvSheet } from "./CsvSheet";
import { SandboxedFrame } from "./SandboxedFrame";
import { ViewerBoundary } from "./ViewerBoundary";
import { ViewerErrorState, ViewerLoading } from "./ViewerStates";
import { useChunkedText } from "./useChunkedText";
import { ViewerControls } from "./ViewerControls";
import { useViewerToolbarSlot } from "./viewer-toolbar-slot";
import {
  classifyFile,
  countLines,
  fetchViewerText,
  fileContentUrl,
  fileDownloadUrl,
  hasRenderedView,
  kindLabel,
  prettyJson,
  textMode,
  type TextMode,
  ViewerResourceError,
} from "./viewer-utils";
const MarkdownSheet = lazyRetry(() =>
  import("./MarkdownSheet").then((module) => ({ default: module.MarkdownSheet })),
);

interface TextSheetProps {
  readonly file: FileSchema;
}

interface TextToolbarProps {
  readonly file: FileSchema;
  readonly kind: ReturnType<typeof classifyFile>;
  readonly content: string;
  readonly lineCount: number;
  readonly wrap: boolean;
  readonly usingChunks: boolean;
  readonly onToggleWrap: () => void;
  /** Rendered or source view; `null` when the format has only one view. */
  readonly showSource: boolean | null;
  readonly onToggleSource: () => void;
}

function TextToolbar({
  file,
  kind,
  content,
  lineCount,
  wrap,
  usingChunks,
  onToggleWrap,
  showSource,
  onToggleSource,
}: TextToolbarProps) {
  const { t, formatNumber } = useI18n();
  // A dialog header that already offers Download keeps the only download link.
  const hostOffersDownload = useViewerToolbarSlot()?.offersDownload ?? false;
  return (
    <ViewerControls className="viewer-toolbar">
      <div className="viewer-toolbar__stats">
        <span className="viewer-toolbar__kind">{kindLabel(kind, t)}</span>
        <span>{t("library.viewer.text.chars", { count: formatNumber(content.length) })}</span>
        <span aria-hidden="true">·</span>
        <span>{t("library.viewer.text.lines", { count: formatNumber(lineCount) })}</span>
        {usingChunks ? (
          <span className="viewer-chip">{t("library.viewer.text.indexedChunks")}</span>
        ) : null}
      </div>
      <div className="viewer-toolbar__actions">
        {showSource === null ? null : (
          <Button variant="ghost" size="sm" onClick={onToggleSource} aria-pressed={showSource}>
            {showSource ? t("library.viewer.text.showRendered") : t("library.viewer.text.showSource")}
          </Button>
        )}
        <Button variant="ghost" size="sm" onClick={onToggleWrap} aria-pressed={wrap}>
          {wrap ? t("library.viewer.text.noWrap") : t("library.viewer.text.wrap")}
        </Button>
        <CopyButton value={content} />
        {usingChunks || hostOffersDownload ? null : (
          <a
            className="btn btn--ghost btn--sm"
            href={fileDownloadUrl(file.id)}
            download={file.file_name}
          >
            <Icon name="arrow-down" size={15} />
            {t("library.common.download")}
          </a>
        )}
      </div>
    </ViewerControls>
  );
}

function JsonSheet({ content, wrap }: { readonly content: string; readonly wrap: boolean }) {
  const { t } = useI18n();
  const json = useMemo(() => prettyJson(content), [content]);
  return (
    <div className="viewer-sheet">
      {json.valid ? null : (
        <div className="viewer-notice" role="note">
          <Icon name="info" size={16} />
          <p>{t("library.viewer.text.jsonNotice")}</p>
        </div>
      )}
      <pre className={wrap ? "viewer-pre is-wrapped" : "viewer-pre"}>{json.formatted}</pre>
    </div>
  );
}

interface TextBodyProps {
  readonly mode: TextMode;
  readonly content: string;
  readonly wrap: boolean;
  readonly fileName: string;
}

function FramedBody({
  mode,
  content,
  fileName,
}: {
  readonly mode: "html" | "svg";
  readonly content: string;
  readonly fileName: string;
}) {
  const { t } = useI18n();
  return (
    <div className="viewer-sheet viewer-sheet--framed">
      <div className="viewer-notice" role="note">
        <Icon name="info" size={16} />
        <p>{t("library.viewer.frame.notice")}</p>
      </div>
      <SandboxedFrame content={content} kind={mode} fileName={fileName} />
    </div>
  );
}

function TextBody({ mode, content, wrap, fileName }: TextBodyProps) {
  const { t } = useI18n();
  if (mode === "html" || mode === "svg") {
    return <FramedBody mode={mode} content={content} fileName={fileName} />;
  }
  if (mode === "markdown") {
    return (
      <div className="viewer-sheet">
        <ViewerBoundary
          resetKey={content.length}
          fallback={() => (
            <>
              <div className="viewer-notice" role="note">
                <Icon name="info" size={16} />
                <p>{t("library.viewer.markdown.renderFallback")}</p>
              </div>
              <pre className={wrap ? "viewer-pre is-wrapped" : "viewer-pre"}>{content}</pre>
            </>
          )}
        >
          <Suspense fallback={<ViewerLoading label={t("library.viewer.loading.markdown")} />}>
            <MarkdownSheet content={content} />
          </Suspense>
        </ViewerBoundary>
      </div>
    );
  }
  if (mode === "csv") {
    return (
      <div className="viewer-sheet viewer-sheet--table">
        <CsvSheet content={content} wrap={wrap} />
      </div>
    );
  }
  if (mode === "json") {
    return <JsonSheet content={content} wrap={wrap} />;
  }
  return (
    <div className="viewer-sheet">
      <pre className={wrap ? "viewer-pre is-wrapped" : "viewer-pre"}>{content}</pre>
    </div>
  );
}

function SourceNotice({ chunkCount }: { readonly chunkCount: number }) {
  const { tp } = useI18n();
  return (
    <div className="viewer-notice" role="note">
      <Icon name="info" size={16} />
      <p>
        {tp("library.viewer.text.sourceNotice", chunkCount)}
      </p>
    </div>
  );
}

function isUnavailable(error: unknown): boolean {
  return error instanceof ViewerResourceError && error.status === 404;
}

/**
 * The reading sheet for text, Markdown, JSON, and CSV originals.
 *
 * Text-only records without stored bytes fall back to the indexed chunks with
 * a visible notice. Markdown is rendered with raw HTML skipped and remote
 * images suppressed; JSON is pretty-printed, never evaluated.
 */
export function TextSheet({ file }: TextSheetProps) {
  const { t } = useI18n();
  const kind = classifyFile(file);
  const mode = textMode(kind);
  const [wrap, setWrap] = useState(mode !== "json" && mode !== "csv");
  const [showSource, setShowSource] = useState(false);

  const hasStoredOriginal = file.has_original;
  const contentQuery = useQuery({
    queryKey: ["viewer", "file-text", file.id],
    queryFn: ({ signal }) => fetchViewerText(fileContentUrl(file.id), signal),
    enabled: hasStoredOriginal,
    retry: false,
    staleTime: 5 * 60_000,
  });

  // Text-only records skip the original probe entirely. A 404 from a record
  // that claims to have an original still falls back to the indexed chunks.
  const unavailable = !hasStoredOriginal || isUnavailable(contentQuery.error);
  const chunksQuery = useChunkedText(file.id, file.total_chunks, unavailable);
  const usingChunks = unavailable && chunksQuery.data !== undefined;
  const originalText = hasStoredOriginal ? contentQuery.data : undefined;
  const chunkText = usingChunks ? chunksQuery.data?.text : undefined;
  const content = originalText ?? chunkText ?? "";
  const loading =
    (hasStoredOriginal && contentQuery.isLoading) ||
    (unavailable && chunksQuery.isLoading);
  const lineCount = countLines(content);
  // Indexed chunks are not the stored original: never frame them as a page.
  const framedFromChunks = (mode === "html" || mode === "svg") && usingChunks;
  const renderable = hasRenderedView(mode) && !framedFromChunks;
  const bodyMode: TextMode = framedFromChunks || (renderable && showSource) ? "text" : mode;

  if (loading) {
    return <ViewerLoading label={t("library.viewer.loading.storedText")} />;
  }

  if (unavailable && chunksQuery.error) {
    return (
      <ViewerErrorState
        error={chunksQuery.error}
        title={t("library.viewer.text.errorBoth")}
        onRetry={() => void chunksQuery.refetch()}
      />
    );
  }

  if (contentQuery.error && !unavailable) {
    return (
      <ViewerErrorState
        error={contentQuery.error}
        title={t("library.viewer.text.errorOriginal")}
        onRetry={() => void contentQuery.refetch()}
        downloadUrl={fileDownloadUrl(file.id)}
        downloadName={file.file_name}
      />
    );
  }

  if (unavailable && file.total_chunks === 0) {
    return (
      <ViewerErrorState
        error={
          new ViewerResourceError(
            404,
            "file_content_unavailable",
            t("library.viewer.text.noBodyMessage"),
          )
        }
        title={t("library.viewer.text.noBodyTitle")}
      />
    );
  }

  return (
    <div className="viewer-text">
      <TextToolbar
        file={file}
        kind={kind}
        content={content}
        lineCount={lineCount}
        wrap={wrap}
        usingChunks={usingChunks}
        onToggleWrap={() => setWrap((current) => !current)}
        showSource={renderable ? showSource : null}
        onToggleSource={() => setShowSource((current) => !current)}
      />

      {usingChunks ? (
        <SourceNotice chunkCount={chunksQuery.data?.chunkCount ?? 0} />
      ) : null}

      <TextBody
        mode={bodyMode}
        content={content}
        wrap={wrap}
        fileName={file.file_name}
      />
    </div>
  );
}
