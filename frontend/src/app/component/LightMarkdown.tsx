import "./light-markdown.css";

import { useI18n } from "../i18n";
import {
  parseLightMarkdown,
  type LightBlock,
  type LightInline,
} from "../../lib/light-markdown";

/*
 * The shared light renderer for text-file excerpts (chat file cards and File
 * Library tiles). Everything is a span styled as a block, because a chat card
 * is itself a button. Archive text only ever becomes React text children:
 * nothing is parsed as HTML and nothing is translated.
 */

function Inlines({ runs }: { readonly runs: readonly LightInline[] }) {
  return (
    <>
      {runs.map((run, index) => {
        const key = `${index}-${run.kind}`;
        switch (run.kind) {
          case "strong":
            return <strong key={key}>{run.text}</strong>;
          case "em":
            return <em key={key}>{run.text}</em>;
          case "code":
            return (
              <code key={key} className="light-md__code">
                {run.text}
              </code>
            );
          default:
            return <span key={key}>{run.text}</span>;
        }
      })}
    </>
  );
}

function Block({ block }: { readonly block: LightBlock }) {
  switch (block.type) {
    case "heading":
      return (
        <span className={`light-md__heading light-md__heading--${Math.min(block.level, 3)}`}>
          <Inlines runs={block.inlines} />
        </span>
      );
    case "list":
      return (
        <span className="light-md__item" style={{ paddingInlineStart: `${1.2 + block.depth}em` }}>
          <span className="light-md__marker" aria-hidden="true">
            {block.marker}
          </span>
          <Inlines runs={block.inlines} />
        </span>
      );
    case "quote":
      return (
        <span className="light-md__quote">
          <Inlines runs={block.inlines} />
        </span>
      );
    case "code":
      return <span className="light-md__pre">{block.text || " "}</span>;
    case "rule":
      return <span className="light-md__rule" aria-hidden="true" />;
    default:
      return (
        <span className="light-md__para">
          <Inlines runs={block.inlines} />
        </span>
      );
  }
}

/** A light Markdown render: headings, lists, quotes, emphasis, inline code. */
export function LightMarkdown({ text }: { readonly text: string }) {
  const blocks = parseLightMarkdown(text);
  return (
    <span className="light-md">
      {blocks.map((block, index) => (
        <Block key={`${index}-${block.type}`} block={block} />
      ))}
    </span>
  );
}

/** Plain text lines kept verbatim (TXT, JSON, logs, masked `.env`). */
export function PlainTextLines({ text }: { readonly text: string }) {
  return (
    <span className="light-md">
      <span className="light-md__pre">{text}</span>
    </span>
  );
}

/**
 * The small "… more" mark at the bottom of an excerpt that the backend
 * reported as truncated. Render it only when `truncated` is true.
 */
export function ExcerptContinues() {
  const { t } = useI18n();
  return (
    <span className="light-md__continues" title={t("core.textPreview.continuesAria")}>
      <span aria-hidden="true">{t("core.textPreview.continues")}</span>
      <span className="visually-hidden">{t("core.textPreview.continuesAria")}</span>
    </span>
  );
}
