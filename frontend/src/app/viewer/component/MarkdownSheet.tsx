import type { ComponentProps } from "react";
import ReactMarkdown from "react-markdown";
import remarkBreaks from "remark-breaks";
import remarkGfm from "remark-gfm";

import { useMarkdownMath } from "../../component/markdown/useMarkdownMath";
import { useI18n } from "../../i18n";

const REMARK_PLUGINS = [remarkGfm, remarkBreaks];

function MarkdownLink({ href, children }: ComponentProps<"a">) {
  return (
    <a href={href} target="_blank" rel="noopener noreferrer nofollow">
      {children}
    </a>
  );
}

function MarkdownImage({ alt }: ComponentProps<"img">) {
  const { t } = useI18n();
  return (
    <span className="viewer-md__image">
      {t("library.viewer.markdown.imagePlaceholder", {
        alt: alt || t("library.viewer.markdown.untitled"),
      })}
    </span>
  );
}

/**
 * Markdown is rendered as React elements with raw HTML skipped. Soft line
 * breaks stay visible so the preview matches the typed source. External
 * images are deliberately suppressed so opening a note never leaks a request
 * to an arbitrary host; links open in a new tab with `noopener`. TeX math is
 * rendered with KaTeX through the shared `useMarkdownMath` setup.
 */
export function MarkdownSheet({ content }: { readonly content: string }) {
  const math = useMarkdownMath(content, REMARK_PLUGINS);
  return (
    <div className="viewer-markdown">
      <ReactMarkdown
        remarkPlugins={math.remarkPlugins}
        rehypePlugins={math.rehypePlugins}
        skipHtml
        components={{ a: MarkdownLink, img: MarkdownImage }}
      >
        {math.markdown}
      </ReactMarkdown>
    </div>
  );
}
