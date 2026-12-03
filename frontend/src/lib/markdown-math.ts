/**
 * Normalizes LaTeX math delimiters in Markdown before `remark-math` parses it.
 *
 * `remark-math` runs with `singleDollarTextMath: false`, so on its own it only
 * knows `$$…$$`. This pass rewrites the other common forms into that syntax:
 *
 * - `$…$` becomes inline `$$…$$` only under Pandoc's rule: the opening `$` is
 *   followed by a non-space, the next unescaped `$` on the same line closes it,
 *   that closer follows a non-space and is not followed by a digit. Currency
 *   such as "$5 and $10" or "US$5–US$10" therefore stays plain text.
 * - `\(…\)` on one line becomes inline `$$…$$`.
 * - `\[…\]` or `$$…$$` that fills its own line becomes a display block (a
 *   `$$` fence line, the formula, a closing `$$` line). A `\[` or `$$` that
 *   opens a line and is closed on a later line is treated the same way, which
 *   is how language models usually write display math. A `\[` inside running
 *   text stays an escaped bracket, because exported notes write literal
 *   brackets and task boxes as `\[1\]` or `\[x\]`; a line-opening `\[` with
 *   text but no closer opens a block only when that text looks like TeX.
 *
 * Fenced code blocks and inline code spans are copied verbatim, as are
 * escaped delimiters (`\$`, `\\(`). Indented (four-space) code blocks are not
 * detected; they are rare in archive notes and model output. The pass is pure,
 * linear, and safe on partial (streaming) input: an unclosed `\[` simply
 * leaves the display block open to the end, like an unclosed code fence.
 */

/** Blockquote markers, indentation, and an optional list marker. */
// Bounded, non-nested alternation; flagged heuristically.
// eslint-disable-next-line security/detect-unsafe-regex
const LINE_PREFIX = /^((?:[ \t]*>)*[ \t]*)((?:[-*+]|\d{1,9}[.)])[ \t]+)?/;
const FENCE = /^(`{3,}|~{3,})/;
/** A `\[` with text after it opens a display block only if that text looks like TeX. */
const LATEX_HINT = /[\\^_={}+]/;

type DisplayCloser = "$$" | "\\]";

interface LinePrefix {
  /** The prefix as written on this line. */
  readonly lead: string;
  /** The same prefix with any list marker turned into spaces. */
  readonly continuation: string;
  readonly body: string;
}

function splitPrefix(line: string): LinePrefix {
  const match = LINE_PREFIX.exec(line);
  const quote = match?.[1] ?? "";
  const marker = match?.[2] ?? "";
  const lead = quote + marker;
  return {
    lead,
    continuation: quote + " ".repeat(marker.length),
    body: line.slice(lead.length),
  };
}

/** True when the character at `index` is preceded by an odd backslash run. */
function isEscaped(text: string, index: number): boolean {
  let count = 0;
  for (let cursor = index - 1; cursor >= 0 && text[cursor] === "\\"; cursor -= 1) {
    count += 1;
  }
  return count % 2 === 1;
}

function isSpace(char: string | undefined): boolean {
  return char === undefined || char === " " || char === "\t";
}

function isDigit(char: string | undefined): boolean {
  return char !== undefined && char >= "0" && char <= "9";
}

function runLength(text: string, index: number, char: string): number {
  let end = index;
  while (text[end] === char) {
    end += 1;
  }
  return end - index;
}

/** Index of the next run of exactly `length` copies of `char`, or -1. */
function findRun(text: string, from: number, char: string, length: number): number {
  let cursor = text.indexOf(char, from);
  while (cursor !== -1) {
    const size = runLength(text, cursor, char);
    if (size === length && !(char === "$" && isEscaped(text, cursor))) {
      return cursor;
    }
    cursor = text.indexOf(char, cursor + size);
  }
  return -1;
}

/** Index of the next unescaped `\)` or `\]` (the backslash's index), or -1. */
function findBackslashCloser(text: string, from: number, closer: ")" | "]"): number {
  let cursor = text.indexOf(`\\${closer}`, from);
  while (cursor !== -1) {
    if (!isEscaped(text, cursor)) {
      return cursor;
    }
    cursor = text.indexOf(`\\${closer}`, cursor + 2);
  }
  return -1;
}

/** Closing `$` of a Pandoc-style single-dollar span opened at `open`, or -1. */
function singleDollarCloser(text: string, open: number): number {
  if (isSpace(text[open + 1])) {
    return -1;
  }
  let cursor = text.indexOf("$", open + 1);
  while (cursor !== -1 && isEscaped(text, cursor)) {
    cursor = text.indexOf("$", cursor + 1);
  }
  if (
    cursor === -1 ||
    text[cursor + 1] === "$" ||
    isSpace(text[cursor - 1]) ||
    isDigit(text[cursor + 1])
  ) {
    return -1;
  }
  return cursor;
}

/** Text to emit for the token at `index`, and where scanning resumes. */
interface InlineStep {
  readonly text: string;
  readonly end: number;
}

/** A code span is copied whole; an unmatched backtick run is copied as text. */
function codeSpanStep(line: string, index: number): InlineStep {
  const size = runLength(line, index, "`");
  const close = findRun(line, index + size, "`", size);
  const end = close === -1 ? index + size : close + size;
  return { text: line.slice(index, end), end };
}

/** `\(…\)` becomes `$$…$$`; any other escape is copied with its character. */
function backslashStep(line: string, index: number): InlineStep {
  const size = runLength(line, index, "\\");
  const next = line[index + size];
  if (size % 2 === 1 && next === "(") {
    const contentStart = index + size + 1;
    const close = findBackslashCloser(line, contentStart, ")");
    if (close > contentStart && line.slice(contentStart, close).trim() !== "") {
      const kept = line.slice(index, index + size - 1);
      return { text: `${kept}$$${line.slice(contentStart, close)}$$`, end: close + 2 };
    }
  }
  const end = next === undefined ? index + size : index + size + 1;
  return { text: line.slice(index, end), end };
}

/** Pandoc-style `$…$` becomes `$$…$$`; an existing `$$…$$` span is kept whole. */
function dollarStep(line: string, index: number): InlineStep {
  const size = runLength(line, index, "$");
  if (size === 1) {
    const close = singleDollarCloser(line, index);
    return close === -1
      ? { text: "$", end: index + 1 }
      : { text: `$$${line.slice(index + 1, close)}$$`, end: close + 1 };
  }
  const close = findRun(line, index + size, "$", size);
  const end = close === -1 ? index + size : close + size;
  return { text: line.slice(index, end), end };
}

function inlineStep(line: string, index: number): InlineStep {
  switch (line[index]) {
    case "`":
      return codeSpanStep(line, index);
    case "\\":
      return backslashStep(line, index);
    case "$":
      return dollarStep(line, index);
    default:
      return { text: line[index], end: index + 1 };
  }
}

/** Rewrites inline `$…$` and `\(…\)`; code spans and escapes stay verbatim. */
function normalizeInline(line: string): string {
  let out = "";
  let index = 0;
  while (index < line.length) {
    const step = inlineStep(line, index);
    out += step.text;
    index = step.end;
  }
  return out;
}

/** The display opener at the start of `body`, if any. */
function displayOpener(body: string): DisplayCloser | null {
  if (body.startsWith("$$") && body[2] !== "$") {
    return "$$";
  }
  if (body.startsWith("\\[")) {
    return "\\]";
  }
  return null;
}

/** Index of a display closer in `text`, ignoring escaped ones, or -1. */
function findDisplayCloser(text: string, closer: DisplayCloser): number {
  return closer === "$$" ? findRun(text, 0, "$", 2) : findBackslashCloser(text, 0, "]");
}

interface Fence {
  readonly char: string;
  readonly size: number;
}

interface OpenDisplay {
  readonly closer: DisplayCloser;
  /** Prefix for the closing `$$` line, aligned with the opening one. */
  readonly prefix: string;
}

/** Line-by-line state: inside a code fence, inside display math, or neither. */
interface ScanState {
  fence: Fence | null;
  display: OpenDisplay | null;
}

function closesFence(body: string, fence: Fence): boolean {
  const trimmed = body.trim();
  const closing = FENCE.exec(trimmed);
  return (
    closing !== null &&
    closing[1][0] === fence.char &&
    closing[1].length >= fence.size &&
    trimmed.slice(closing[1].length).trim() === ""
  );
}

/** A line inside open display math: copy it, or close the block. */
function scanDisplayLine(line: string, display: OpenDisplay, out: string[]): boolean {
  const close = findDisplayCloser(line, display.closer);
  if (close === -1) {
    out.push(line);
    return false;
  }
  const before = line.slice(0, close);
  const after = line.slice(close + 2).trim();
  if (splitPrefix(before).body.trim() !== "") {
    out.push(before.trimEnd());
  }
  out.push(`${display.prefix}$$`);
  if (after !== "") {
    out.push(display.prefix + normalizeInline(after));
  }
  return true;
}

/**
 * A line that starts with `$$` or `\[` and reads as display math. Returns
 * `undefined` when the line is not display math (the inline pass handles it),
 * `null` when a complete block was emitted, or the block left open.
 */
function scanDisplayOpener(
  { lead, continuation, body }: LinePrefix,
  out: string[],
): OpenDisplay | null | undefined {
  const trimmed = body.trim();
  const closer = displayOpener(trimmed);
  if (closer === null) {
    return undefined;
  }
  const rest = trimmed.slice(2).trim();
  const close = findDisplayCloser(rest, closer);
  if (close === -1) {
    // Opened here and closed on a later line (or still streaming).
    if (closer === "\\]" && rest !== "" && !LATEX_HINT.test(rest)) {
      return undefined;
    }
    out.push(`${lead}$$`);
    if (rest !== "") {
      out.push(continuation + rest);
    }
    return { closer, prefix: continuation };
  }
  const formula = rest.slice(0, close).trim();
  if (formula === "" || rest.slice(close + 2).trim() !== "") {
    return undefined;
  }
  // The whole line is one display formula.
  out.push(`${lead}$$`, continuation + formula, `${continuation}$$`);
  return null;
}

function scanLine(line: string, state: ScanState, out: string[]): void {
  const prefix = splitPrefix(line);

  if (state.fence !== null) {
    out.push(line);
    if (closesFence(prefix.body, state.fence)) {
      state.fence = null;
    }
    return;
  }

  if (state.display !== null) {
    if (scanDisplayLine(line, state.display, out)) {
      state.display = null;
    }
    return;
  }

  const opening = FENCE.exec(prefix.body.trimStart());
  if (opening) {
    state.fence = { char: opening[1][0], size: opening[1].length };
    out.push(line);
    return;
  }

  const display = scanDisplayOpener(prefix, out);
  if (display === undefined) {
    out.push(normalizeInline(line));
  } else {
    state.display = display;
  }
}

/**
 * Rewrites `\(…\)`, `\[…\]`, Pandoc-style `$…$`, and single-line `$$…$$`
 * into the `$$` syntax that `remark-math` parses with single-dollar math off.
 */
export function normalizeMathDelimiters(markdown: string): string {
  if (!markdown.includes("$") && !markdown.includes("\\")) {
    return markdown;
  }
  const out: string[] = [];
  const state: ScanState = { fence: null, display: null };
  for (const line of markdown.split("\n")) {
    scanLine(line, state, out);
  }
  return out.join("\n");
}

/** A ```` ```math ```` fence, which rehype-katex renders as display math. */
const MATH_FENCE = /^[ \t>]*(?:`{3,}|~{3,})[ \t]*math[ \t]*$/m;

/** Whether normalized Markdown has anything the math plugins would render. */
export function hasMathSyntax(normalized: string): boolean {
  return normalized.includes("$$") || MATH_FENCE.test(normalized);
}
