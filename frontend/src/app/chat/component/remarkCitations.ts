/**
 * Turns `[file:10#2]`, `[memory:7]`, `[summary:4]`, `[history:123]`, and
 * `[web:w3]` text
 * into ordinary Markdown link nodes before rendering. Full-width brackets are
 * accepted too, because pasted briefs and IMEs commonly emit them. Code,
 * existing links, and images are left untouched, so the transform cannot
 * create nested links. The one exception is a code span holding only
 * citations (`` `[memory:63]` `` or `` `[web:w3][web:w7]` ``, optionally
 * separated by spaces or commas): models sometimes wrap citations in
 * backticks, and the reader still expects the chips.
 */
import type { Parent, PhrasingContent, Root, RootContent, Text } from "mdast";

import { citationHref, citationLabel, parseCitationLabel } from "../types";
import { getActiveLocale, translate } from "../../i18n";

// Literal alternatives plus one digit run: linear, but flagged heuristically.
const CITATION =
  // eslint-disable-next-line security/detect-unsafe-regex
  /[［[](?:(?:file|memory|summary|history):\d+(?:#\d+)?|web:w[1-9]\d{0,8})[］\]]/g;
const SKIP = new Set([
  "link",
  "linkReference",
  "image",
  "imageReference",
  "inlineCode",
  "code",
  "html",
]);

function citationLink(label: string): PhrasingContent | null {
  const token = parseCitationLabel(label);
  if (!token) {
    return null;
  }
  return {
    type: "link",
    url: citationHref(token) ?? `#citation-${token.kind}-${token.id}`,
    title: translate(
      getActiveLocale(),
      "chat.citation.archiveCitation",
      { label: citationLabel(token) },
    ),
    children: [{ type: "text", value: label }],
  };
}

// What may sit between citations in a citation-only code span.
const CITATION_SEPARATORS = /^[\s,，、;；]*$/;

/**
 * A code span made only of citation tokens and separators becomes those
 * citations; any other code span stays code.
 */
function codeSpanCitations(value: string): PhrasingContent[] | null {
  const body = value.trim();
  const labels = body.match(CITATION);
  if (!labels || !CITATION_SEPARATORS.test(body.replace(CITATION, ""))) {
    return null;
  }
  if (!labels.every((label) => parseCitationLabel(label))) {
    return null;
  }
  return splitText({ type: "text", value: body });
}

function splitText(node: Text): PhrasingContent[] {
  const pieces: PhrasingContent[] = [];
  let cursor = 0;

  for (const match of node.value.matchAll(CITATION)) {
    const start = match.index;
    if (start === undefined) {
      continue;
    }
    const label = match[0];
    const link = citationLink(label);
    if (!link) {
      continue;
    }
    if (start > cursor) {
      pieces.push({ type: "text", value: node.value.slice(cursor, start) });
    }
    pieces.push(link);
    cursor = start + label.length;
  }

  if (cursor < node.value.length) {
    pieces.push({ type: "text", value: node.value.slice(cursor) });
  }
  return pieces.length > 0 ? pieces : [node];
}

function transform(parent: Parent): void {
  const next: RootContent[] = [];
  for (const child of parent.children) {
    if (child.type === "text") {
      next.push(...splitText(child));
      continue;
    }
    if (child.type === "inlineCode") {
      const links = codeSpanCitations(child.value);
      if (links) {
        next.push(...links);
      } else {
        next.push(child);
      }
      continue;
    }
    if ("children" in child && !SKIP.has(child.type)) {
      transform(child as Parent);
    }
    next.push(child);
  }
  parent.children = next;
}

/** The remark transformer; mounted once per Markdown render. */
export function remarkCitations(): (tree: Root) => void {
  return (tree) => {
    transform(tree);
  };
}
