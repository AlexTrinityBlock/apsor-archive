/**
 * Syntax highlighting as a token tree, never as HTML.
 *
 * highlight.js (BSD-3-Clause) is loaded as its core plus the one grammar the
 * chat shows, Python, so no other language reaches the bundle. Its output is
 * HTML whose only markup is `<span class="hljs-…">` and whose text is
 * entity-escaped; this module turns that into plain nodes (text and scoped
 * spans) so the caller renders React elements and no HTML string is ever
 * injected into the page.
 */
import hljs from "highlight.js/lib/core";
import python from "highlight.js/lib/languages/python";

hljs.registerLanguage("python", python);

/** The languages a code block can highlight. */
export type CodeLanguage = "python";

/** One highlighted run: its highlight.js class names and its contents. */
export interface CodeSpan {
  readonly className: string;
  readonly children: readonly CodeNode[];
}

export type CodeNode = string | CodeSpan;

const ENTITIES: Readonly<Record<string, string>> = {
  "&amp;": "&",
  "&lt;": "<",
  "&gt;": ">",
  "&quot;": '"',
  "&#x27;": "'",
  "&#39;": "'",
};

const TOKEN = /<span class="([^"]*)">|<\/span>|[^<]+/g;

function decodeEntities(text: string): string {
  return text.replace(/&(?:amp|lt|gt|quot|#x27|#39);/g, (entity) => ENTITIES[entity] ?? entity);
}

interface OpenSpan {
  readonly className: string;
  readonly children: CodeNode[];
}

/** Turn highlight.js's escaped span markup into a node tree. */
export function parseHighlightMarkup(markup: string): CodeNode[] {
  const root: CodeNode[] = [];
  const stack: OpenSpan[] = [];
  const target = (): CodeNode[] => stack.at(-1)?.children ?? root;
  for (const match of markup.matchAll(TOKEN)) {
    const [piece, className] = match;
    if (className !== undefined) {
      stack.push({ className, children: [] });
    } else if (piece.startsWith("</")) {
      const closed = stack.pop();
      if (closed !== undefined) {
        target().push(closed);
      }
    } else {
      target().push(decodeEntities(piece));
    }
  }
  // Close anything left open so no text is lost.
  while (stack.length > 0) {
    const closed = stack.pop();
    if (closed !== undefined) {
      target().push(closed);
    }
  }
  return root;
}

/**
 * Highlight `code` as `language`. Illegal or half-written syntax (a program
 * still streaming) never throws: highlight.js skips what it cannot read, and
 * any failure falls back to the plain text.
 *
 * @param code - The source text.
 * @param language - The grammar to use.
 * @returns Text and spans whose concatenated text is exactly `code`.
 */
export function highlightCode(code: string, language: CodeLanguage): CodeNode[] {
  if (code.length === 0) {
    return [];
  }
  try {
    const result = hljs.highlight(code, { language, ignoreIllegals: true });
    return parseHighlightMarkup(result.value);
  } catch {
    return [code];
  }
}

/** The plain text of a node tree. */
export function codeNodesText(nodes: readonly CodeNode[]): string {
  return nodes
    .map((node) => (typeof node === "string" ? node : codeNodesText(node.children)))
    .join("");
}
