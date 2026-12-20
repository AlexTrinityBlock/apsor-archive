import { useMemo, type ReactNode, type Ref } from "react";

import {
  highlightCode,
  type CodeLanguage,
  type CodeNode,
} from "../../../lib/code-highlight";

interface CodeBlockProps {
  readonly code: string;
  readonly language: CodeLanguage;
  /** Accessible name of the scrollable block. */
  readonly label?: string;
  readonly ref?: Ref<HTMLPreElement>;
}

function renderNodes(nodes: readonly CodeNode[], path: string): ReactNode[] {
  return nodes.map((node, index) => {
    const key = `${path}.${index}`;
    return typeof node === "string" ? (
      node
    ) : (
      <span key={key} className={node.className}>
        {renderNodes(node.children, key)}
      </span>
    );
  });
}

/**
 * A highlighted, read-only block of program text.
 *
 * Highlighting runs only when `code` changes. While a program streams in, the
 * live turn applies its argument fragments once per animation frame, so the
 * block re-highlights at most once a frame. Long lines scroll sideways inside
 * the block instead of wrapping or widening the page.
 */
export function CodeBlock({ code, language, label, ref }: CodeBlockProps) {
  const nodes = useMemo(
    () => renderNodes(highlightCode(code, language), "c"),
    [code, language],
  );
  return (
    <pre ref={ref} className="chat-code-view" tabIndex={0} aria-label={label}>
      <code className={`hljs language-${language}`}>{nodes}</code>
    </pre>
  );
}
