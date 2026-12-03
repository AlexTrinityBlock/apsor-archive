/**
 * A deliberately small Markdown reader for chat file-card previews.
 *
 * It turns the first lines of an archive file into plain data: headings,
 * list items, quotes, code lines, rules, and paragraphs whose inline runs are
 * text, strong, emphasis, or code. Images are dropped, links keep only their
 * text, and raw HTML tags are removed. The renderer builds React elements from
 * this data, so archive content is never parsed as markup or injected as HTML.
 *
 * The reader is a linear hand-written scanner rather than a set of regular
 * expressions, so a hostile line can never trigger catastrophic backtracking.
 *
 * Previews are excerpts, so syntax may be cut off: an unclosed code fence
 * renders its lines as code, a dangling `**`, `__`, or backtick run is dropped,
 * half a link keeps only its label, and an unterminated tag is removed. The
 * result never shows broken markup.
 */

export type LightInlineKind = "text" | "strong" | "em" | "code";

export interface LightInline {
  readonly kind: LightInlineKind;
  readonly text: string;
}

export type LightBlock =
  | { readonly type: "heading"; readonly level: number; readonly inlines: readonly LightInline[] }
  | {
      readonly type: "list";
      readonly ordered: boolean;
      readonly marker: string;
      readonly depth: number;
      readonly inlines: readonly LightInline[];
    }
  | { readonly type: "quote"; readonly inlines: readonly LightInline[] }
  | { readonly type: "code"; readonly text: string }
  | { readonly type: "rule" }
  | { readonly type: "paragraph"; readonly inlines: readonly LightInline[] };

const MAX_LIST_DEPTH = 4;
const MAX_TAG_CHARS = 200;
const AUTOLINK_SCHEMES = ["http://", "https://", "mailto:"];

// --- Inline scanner ----------------------------------------------------------

function isWordChar(ch: string | undefined): boolean {
  return ch !== undefined && /[\p{L}\p{N}]/u.test(ch);
}

function isSpace(ch: string | undefined): boolean {
  return ch === undefined || ch.trim() === "";
}

function isLetter(ch: string | undefined): boolean {
  return ch !== undefined && /[A-Za-z]/.test(ch);
}

/** Index just past the `)` that closes the `(` at `open`, or -1. */
function closingParen(src: string, open: number): number {
  let depth = 0;
  for (let index = open; index < src.length; index += 1) {
    if (src[index] === "(") {
      depth += 1;
    } else if (src[index] === ")") {
      depth -= 1;
      if (depth === 0) {
        return index + 1;
      }
    }
  }
  return -1;
}

/**
 * A `[label](url)` or `[label][ref]` starting at `open`: its label and end.
 * A link cut off by the excerpt (no closing `)` or `]`) still keeps only its
 * label and drops the rest of the line.
 */
function linkAt(src: string, open: number): { label: string; end: number } | null {
  const close = src.indexOf("]", open + 1);
  if (close < 0) {
    return null;
  }
  const label = src.slice(open + 1, close);
  if (src[close + 1] === "(") {
    const end = closingParen(src, close + 1);
    return { label, end: end < 0 ? src.length : end };
  }
  if (src[close + 1] === "[") {
    const end = src.indexOf("]", close + 2);
    return { label, end: end < 0 ? src.length : end + 1 };
  }
  return null;
}

/** End of a raw HTML tag or comment starting at `open`, or -1. */
function tagEnd(src: string, open: number): number {
  if (src.startsWith("<!--", open)) {
    const close = src.indexOf("-->", open + 4);
    return close < 0 ? -1 : close + 3;
  }
  const next = src[open + 1];
  if (next !== "/" && !isLetter(next)) {
    return -1;
  }
  const close = src.indexOf(">", open + 1);
  if (close < 0) {
    // A tag cut off by the excerpt: drop the rest of the line.
    return src.length;
  }
  if (close - open > MAX_TAG_CHARS || src.slice(open + 1, close).includes("<")) {
    return -1;
  }
  return close + 1;
}

/** `<https://…>` starting at `open`: the bare URL text and its end. */
function autolinkAt(src: string, open: number): { url: string; end: number } | null {
  const close = src.indexOf(">", open + 1);
  if (close < 0) {
    return null;
  }
  const url = src.slice(open + 1, close);
  const lower = url.toLowerCase();
  if (!AUTOLINK_SCHEMES.some((scheme) => lower.startsWith(scheme)) || /\s/.test(url)) {
    return null;
  }
  return { url, end: close + 1 };
}

/** A code span opened by the backtick run at `open`. */
function codeAt(src: string, open: number): { text: string; end: number } | null {
  let width = 0;
  while (src[open + width] === "`") {
    width += 1;
  }
  const fence = "`".repeat(width);
  let close = src.indexOf(fence, open + width);
  while (close >= 0 && src[close + width] === "`") {
    let after = close;
    while (src[after] === "`") {
      after += 1;
    }
    close = src.indexOf(fence, after);
  }
  if (close < 0) {
    // A dangling backtick run: drop the markers, keep the text after them.
    return { text: "", end: open + width };
  }
  const inner = src.slice(open + width, close);
  return inner.trim() === "" ? null : { text: inner.trim(), end: close + width };
}

/** `**strong**`, `__strong__`, `*em*`, or `_em_` starting at `open`. */
function emphasisAt(
  src: string,
  open: number,
): { kind: "strong" | "em"; inner: string; end: number } | null {
  const mark = src[open];
  if (mark === "_" && isWordChar(src[open - 1])) {
    return null;
  }
  if (src[open + 1] === mark) {
    const close = src.indexOf(mark + mark, open + 2);
    if (close < 0) {
      // A dangling opener cut off by the excerpt: drop the two markers.
      return isSpace(src[open + 2]) ? null : { kind: "strong", inner: "", end: open + 2 };
    }
    const inner = src.slice(open + 2, close);
    if (inner === "" || inner.trim() !== inner) {
      return null;
    }
    return { kind: "strong", inner, end: close + 2 };
  }
  if (isSpace(src[open + 1])) {
    return null;
  }
  let close = src.indexOf(mark, open + 1);
  while (close >= 0 && (isSpace(src[close - 1]) || (mark === "_" && isWordChar(src[close + 1])))) {
    close = src.indexOf(mark, close + 1);
  }
  return close < 0 ? null : { kind: "em", inner: src.slice(open + 1, close), end: close + 1 };
}

type Token =
  | { readonly kind: "skip"; readonly end: number }
  | { readonly kind: "label" | "literal"; readonly text: string; readonly end: number }
  | { readonly kind: "strong" | "em" | "code"; readonly text: string; readonly end: number };

function bracketToken(src: string, index: number, allowLinks: boolean): Token | null {
  if (!allowLinks) {
    return null;
  }
  if (src[index] === "!") {
    const image = src[index + 1] === "[" ? linkAt(src, index + 1) : null;
    return image === null ? null : { kind: "skip", end: image.end };
  }
  const link = linkAt(src, index);
  return link === null ? null : { kind: "label", text: link.label, end: link.end };
}

function angleToken(src: string, index: number): Token | null {
  const autolink = autolinkAt(src, index);
  if (autolink !== null) {
    return { kind: "literal", text: autolink.url, end: autolink.end };
  }
  const end = tagEnd(src, index);
  return end < 0 ? null : { kind: "skip", end };
}

function tokenAt(src: string, index: number, allowLinks: boolean): Token | null {
  switch (src[index]) {
    case "`": {
      const code = codeAt(src, index);
      return code === null ? null : { kind: "code", text: code.text, end: code.end };
    }
    case "!":
    case "[":
      return bracketToken(src, index, allowLinks);
    case "<":
      return angleToken(src, index);
    case "*":
    case "_": {
      const emphasis = emphasisAt(src, index);
      return emphasis === null
        ? null
        : { kind: emphasis.kind, text: stripMarkup(emphasis.inner), end: emphasis.end };
    }
    default:
      return null;
  }
}

function pushText(runs: LightInline[], text: string): void {
  if (text.length === 0) {
    return;
  }
  const last = runs.at(-1);
  if (last?.kind === "text") {
    runs[runs.length - 1] = { kind: "text", text: last.text + text };
    return;
  }
  runs.push({ kind: "text", text });
}

function scan(src: string, runs: LightInline[], allowLinks: boolean): void {
  let buffer = "";
  let index = 0;
  while (index < src.length) {
    const token = tokenAt(src, index, allowLinks);
    if (!token) {
      buffer += src[index];
      index += 1;
      continue;
    }
    if (token.kind === "literal") {
      buffer += token.text;
    } else if (token.kind === "label") {
      pushText(runs, buffer);
      buffer = "";
      // A link label may hold code or emphasis, but never another link.
      scan(token.text, runs, false);
    } else if (token.kind !== "skip" && token.text.trim().length > 0) {
      pushText(runs, buffer);
      buffer = "";
      runs.push({ kind: token.kind, text: token.text });
    }
    index = token.end;
  }
  pushText(runs, buffer);
}

/** Split one line of Markdown into styled inline runs. */
export function parseInlines(line: string): LightInline[] {
  const runs: LightInline[] = [];
  scan(line, runs, true);
  return runs;
}

/** Drop images and raw HTML, and reduce links to their visible text. */
export function stripMarkup(text: string): string {
  return parseInlines(text)
    .map((run) => run.text)
    .join("");
}

// --- Block reader ------------------------------------------------------------

type LineClass =
  | LightBlock
  | { readonly type: "fence" }
  | { readonly type: "blank" }
  | { readonly type: "skip" }
  | { readonly type: "text"; readonly text: string };

function leadingSpaces(line: string): number {
  return line.length - line.trimStart().length;
}

function headingOf(line: string): LightBlock | null {
  if (leadingSpaces(line) > 3) {
    return null;
  }
  const trimmed = line.trim();
  let level = 0;
  while (trimmed[level] === "#") {
    level += 1;
  }
  if (level === 0 || level > 6 || !isSpace(trimmed[level])) {
    return null;
  }
  let body = trimmed.slice(level).trim();
  while (body.endsWith("#")) {
    body = body.slice(0, -1);
  }
  return { type: "heading", level, inlines: parseInlines(body.trim()) };
}

function isRule(trimmed: string): boolean {
  const compact = trimmed.replaceAll(" ", "");
  const mark = compact[0];
  return (
    compact.length >= 3 &&
    (mark === "-" || mark === "*" || mark === "_") &&
    [...compact].every((ch) => ch === mark)
  );
}

function isTableSeparator(trimmed: string): boolean {
  return trimmed.includes("-") && [...trimmed].every((ch) => "|-: ".includes(ch));
}

function isDigit(ch: string | undefined): boolean {
  return ch !== undefined && ch >= "0" && ch <= "9";
}

function orderedMarker(trimmed: string): string | null {
  let digits = 0;
  while (digits < 9 && isDigit(trimmed[digits])) {
    digits += 1;
  }
  const punct = trimmed[digits];
  if (digits === 0 || (punct !== "." && punct !== ")") || !isSpace(trimmed[digits + 1])) {
    return null;
  }
  return trimmed.slice(0, digits + 1);
}

function listOf(line: string): LightBlock | null {
  const trimmed = line.trimStart();
  const first = trimmed[0] ?? "";
  const bullet = first !== "" && "-*+".includes(first) && trimmed[1] === " " ? first : null;
  const ordered = bullet === null ? orderedMarker(trimmed) : null;
  const marker = bullet ?? ordered;
  if (marker === null) {
    return null;
  }
  let body = trimmed.slice(marker.length).trimStart();
  if (body.startsWith("[ ] ") || body.startsWith("[x] ") || body.startsWith("[X] ")) {
    body = body.slice(4);
  }
  const indent = line.slice(0, leadingSpaces(line)).replaceAll("\t", "    ").length;
  return {
    type: "list",
    ordered: ordered !== null,
    marker: ordered ?? "•",
    depth: Math.min(Math.floor(indent / 2), MAX_LIST_DEPTH),
    inlines: parseInlines(body),
  };
}

function tableRowText(trimmed: string): string {
  let row = trimmed;
  if (row.startsWith("|")) {
    row = row.slice(1);
  }
  if (row.endsWith("|")) {
    row = row.slice(0, -1);
  }
  return row
    .split("|")
    .map((cell) => cell.trim())
    .join("   ");
}

function classifyLine(line: string): LineClass {
  const trimmed = line.trim();
  if (trimmed.length === 0) {
    return { type: "blank" };
  }
  if (leadingSpaces(line) <= 3 && (trimmed.startsWith("```") || trimmed.startsWith("~~~"))) {
    return { type: "fence" };
  }
  const heading = headingOf(line);
  if (heading !== null) {
    return heading;
  }
  if (isRule(trimmed)) {
    return { type: "rule" };
  }
  if (isTableSeparator(trimmed)) {
    return { type: "skip" };
  }
  const list = listOf(line);
  if (list !== null) {
    return list;
  }
  if (trimmed.startsWith(">")) {
    return { type: "quote", inlines: parseInlines(trimmed.slice(1).trim()) };
  }
  if (trimmed.startsWith("|")) {
    return { type: "paragraph", inlines: parseInlines(tableRowText(trimmed)) };
  }
  return { type: "text", text: trimmed };
}

function hasVisibleText(block: LightBlock): boolean {
  if (block.type === "code" || block.type === "rule" || block.type === "list") {
    return true;
  }
  return block.inlines.some((run) => run.text.trim().length > 0);
}

/** Parse the first lines of a Markdown file into light preview blocks. */
export function parseLightMarkdown(text: string): LightBlock[] {
  const blocks: LightBlock[] = [];
  let paragraph: string[] = [];
  let inCode = false;

  const push = (block: LightBlock) => {
    if (hasVisibleText(block)) {
      blocks.push(block);
    }
  };
  const flush = () => {
    if (paragraph.length > 0) {
      push({ type: "paragraph", inlines: parseInlines(paragraph.join(" ")) });
      paragraph = [];
    }
  };

  for (const line of text.split("\n")) {
    const kind = classifyLine(line);
    if (kind.type === "fence") {
      flush();
      inCode = !inCode;
    } else if (inCode) {
      blocks.push({ type: "code", text: line.replace(/\r$/, "") });
    } else if (kind.type === "text") {
      // Soft line breaks join into one paragraph.
      paragraph.push(kind.text);
    } else {
      flush();
      if (kind.type !== "blank" && kind.type !== "skip") {
        push(kind);
      }
    }
  }
  flush();
  return blocks;
}
