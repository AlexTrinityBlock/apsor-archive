import { memo, useMemo } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import { Link } from "react-router-dom";
import remarkGfm from "remark-gfm";

import { CitationChip } from "./CitationChip";
import { MarkdownCodeBlock } from "./MarkdownCodeBlock";
import { remarkCitations } from "./remarkCitations";
import { useMarkdownMath } from "../../component/markdown/useMarkdownMath";
import { useI18n, type Translate } from "../../i18n";
import type { CitationToken } from "../types";

const SUMMARY_HREF = /^#citation-summary-(\d+)$/;
const HISTORY_HREF = /^#citation-history-(\d+)$/;
const WEB_HREF = /^#citation-web-(\d+)$/;
// Old transcripts and model prose may still use the pre-merge /memory/{id}.
const MEMORY_HREF = /^\/(?:library\/memories|memory)\/(\d+)\/?$/;
const VIEWER_HREF = /^\/viewer\/(file|memory)\/(\d+)\/?$/;
const LIBRARY_FILE_HREF = /^\/library\/(?:media\/)?files\/(\d+)\/?$/;

function positiveId(value: string | null): number | null {
  if (value === null) {
    return null;
  }
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : null;
}

function citationFromHref(href: string): CitationToken | null {
  const web = WEB_HREF.exec(href);
  if (web) {
    const id = positiveId(web[1]);
    return id === null ? null : { kind: "web", id, chunk: null };
  }

  const history = HISTORY_HREF.exec(href);
  if (history) {
    const id = positiveId(history[1]);
    return id === null ? null : { kind: "history", id, chunk: null };
  }

  const summary = SUMMARY_HREF.exec(href);
  if (summary) {
    const id = positiveId(summary[1]);
    return id === null ? null : { kind: "summary", id, chunk: null };
  }

  try {
    const url = new URL(href, "http://localhost");

    const libraryFile = LIBRARY_FILE_HREF.exec(url.pathname);
    if (libraryFile) {
      const id = positiveId(libraryFile[1]);
      if (id === null) {
        return null;
      }
      return {
        kind: "file",
        id,
        chunk: positiveId(url.searchParams.get("chunk")),
      };
    }

    // Legacy citations and stored assistant messages still use the old
    // query-string form. Keep reading it so old links remain citations.
    if (url.pathname === "/library") {
      const id = positiveId(url.searchParams.get("file"));
      if (id === null) {
        return null;
      }
      return {
        kind: "file",
        id,
        chunk: positiveId(url.searchParams.get("chunk")),
      };
    }

    const memory = MEMORY_HREF.exec(url.pathname);
    if (memory) {
      const id = positiveId(memory[1]);
      return id === null ? null : { kind: "memory", id, chunk: null };
    }

    const viewer = VIEWER_HREF.exec(url.pathname);
    if (viewer) {
      const id = positiveId(viewer[2]);
      if (id === null) {
        return null;
      }
      if (viewer[1] === "memory") {
        return { kind: "memory", id, chunk: null };
      }
      return {
        kind: "file",
        id,
        chunk: positiveId(url.searchParams.get("chunk")),
      };
    }
  } catch {
    return null;
  }
  return null;
}

function buildComponents(
  onOpenCitation: ((token: CitationToken) => void) | undefined,
  memoryTitles: ReadonlyMap<number, string>,
  t: Translate,
): Components {
  return {
    a: ({ href, children }) => {
      if (!href) {
        return <span className="chat-markdown__plain-link">{children}</span>;
      }

      const citation = citationFromHref(href);
      if (citation) {
        return (
          <CitationChip
            token={citation}
            label={children}
            memoryTitle={
              citation.kind === "memory"
                ? memoryTitles.get(citation.id)
                : undefined
            }
            onOpen={onOpenCitation}
          />
        );
      }

      if (href.startsWith("#")) {
        return (
          <a className="chat-markdown__link" href={href}>
            {children}
          </a>
        );
      }

      if (href.startsWith("/") && !href.startsWith("//")) {
        return (
          <Link className="chat-markdown__link" to={href}>
            {children}
          </Link>
        );
      }

      if (/^https?:\/\//i.test(href)) {
        return (
          <a
            className="chat-markdown__link"
            href={href}
            target="_blank"
            rel="noreferrer noopener"
          >
            {children}
          </a>
        );
      }

      return <span className="chat-markdown__plain-link">{children}</span>;
    },
    img: ({ alt }) => (
      <span className="chat-markdown__image-note">
        {alt
          ? t("chat.markdown.imageOmittedAlt", { alt })
          : t("chat.markdown.imageOmitted")}
      </span>
    ),
    table: ({ children }) => (
      <div
        className="chat-markdown__table"
        role="region"
        aria-label={t("chat.markdown.tableAria")}
        tabIndex={0}
      >
        <table>{children}</table>
      </div>
    ),
    pre: ({ children }) => <MarkdownCodeBlock>{children}</MarkdownCodeBlock>,
  };
}

interface MarkdownBodyProps {
  readonly markdown: string;
  readonly memoryTitles?: ReadonlyMap<number, string>;
  readonly onOpenCitation?: (token: CitationToken) => void;
}

const NO_MEMORY_TITLES: ReadonlyMap<number, string> = new Map();
// A stable plugin list keeps ReactMarkdown from rebuilding its processor per token.
const REMARK_PLUGINS = [remarkGfm, remarkCitations];

/**
 * Renders model prose with GFM, KaTeX math, and safe citation links. Raw HTML
 * is skipped, remote images are not loaded, and only same-origin or http(s)
 * links survive.
 */
export const MarkdownBody = memo(function MarkdownBody({
  markdown,
  memoryTitles = NO_MEMORY_TITLES,
  onOpenCitation,
}: MarkdownBodyProps) {
  const { t } = useI18n();
  const components = useMemo(
    () => buildComponents(onOpenCitation, memoryTitles, t),
    [memoryTitles, onOpenCitation, t],
  );
  const math = useMarkdownMath(markdown, REMARK_PLUGINS);

  return (
    <div className="chat-markdown">
      <ReactMarkdown
        remarkPlugins={math.remarkPlugins}
        rehypePlugins={math.rehypePlugins}
        components={components}
        skipHtml
      >
        {math.markdown}
      </ReactMarkdown>
    </div>
  );
});
