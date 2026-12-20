/**
 * Lenient reading of a JSON object that is still being written.
 *
 * A model streams a tool call's arguments as raw JSON text, one fragment at a
 * time, so the text seen mid-stream is usually cut off: inside a key, inside a
 * string, after a backslash, or halfway through a `\uXXXX` escape. This module
 * reads one top-level string field out of such a prefix without ever throwing:
 * a complete or unterminated string value is decoded as far as it goes, and an
 * incomplete escape at the very end is left out until its next fragment
 * arrives. It is display-only; nothing here validates the JSON.
 */

const WHITESPACE = new Set([" ", "\t", "\n", "\r"]);

const SIMPLE_ESCAPES: Readonly<Record<string, string>> = {
  '"': '"',
  "\\": "\\",
  "/": "/",
  b: "\b",
  f: "\f",
  n: "\n",
  r: "\r",
  t: "\t",
};

const HEX4 = /^[0-9a-fA-F]{4}$/;

interface DecodedString {
  readonly value: string;
  /** Index just past the closing quote; null when the string is unterminated. */
  readonly end: number | null;
}

function skipWhitespace(text: string, index: number): number {
  let cursor = index;
  while (cursor < text.length && WHITESPACE.has(text[cursor])) {
    cursor += 1;
  }
  return cursor;
}

/** Whether a UTF-16 code unit is a high (leading) surrogate. */
function isHighSurrogate(code: number): boolean {
  return code >= 0xd800 && code <= 0xdbff;
}

/**
 * Decode the JSON string whose opening quote is at `start - 1`, as far as the
 * text goes. A trailing incomplete escape and a trailing lone high surrogate
 * (the first half of a pair whose second half has not arrived) are dropped.
 */
function decodeString(text: string, start: number): DecodedString {
  let value = "";
  let cursor = start;
  while (cursor < text.length) {
    const char = text[cursor];
    if (char === '"') {
      return { value, end: cursor + 1 };
    }
    if (char !== "\\") {
      value += char;
      cursor += 1;
      continue;
    }
    const escape = text[cursor + 1];
    if (escape === undefined) {
      break;
    }
    if (escape === "u") {
      const hex = text.slice(cursor + 2, cursor + 6);
      if (hex.length < 4) {
        break;
      }
      if (!HEX4.test(hex)) {
        // Not valid JSON; show the text as written rather than guess.
        value += `\\u${hex}`;
      } else {
        value += String.fromCharCode(Number.parseInt(hex, 16));
      }
      cursor += 6;
      continue;
    }
    value += SIMPLE_ESCAPES[escape] ?? escape;
    cursor += 2;
  }
  const last = value.charCodeAt(value.length - 1);
  if (value.length > 0 && isHighSurrogate(last)) {
    value = value.slice(0, -1);
  }
  return { value, end: null };
}

/**
 * The index just past a complete JSON value starting at `start`, or null when
 * the value is cut off. Strings are skipped with their escapes; objects and
 * arrays by bracket depth outside strings; numbers and literals by their run
 * of non-delimiter characters.
 */
function skipValue(text: string, start: number): number | null {
  const first = text[start];
  if (first === undefined) {
    return null;
  }
  if (first === '"') {
    return decodeString(text, start + 1).end;
  }
  if (first === "{" || first === "[") {
    let depth = 0;
    let cursor = start;
    while (cursor < text.length) {
      const char = text[cursor];
      if (char === '"') {
        const end = decodeString(text, cursor + 1).end;
        if (end === null) {
          return null;
        }
        cursor = end;
        continue;
      }
      if (char === "{" || char === "[") {
        depth += 1;
      } else if (char === "}" || char === "]") {
        depth -= 1;
        if (depth === 0) {
          return cursor + 1;
        }
      }
      cursor += 1;
    }
    return null;
  }
  let cursor = start;
  while (
    cursor < text.length &&
    text[cursor] !== "," &&
    text[cursor] !== "}" &&
    !WHITESPACE.has(text[cursor])
  ) {
    cursor += 1;
  }
  // A number or literal at the very end may still be growing.
  return cursor < text.length ? cursor : null;
}

/**
 * The value of the top-level string field `key` in a JSON object that may be
 * cut off anywhere. Returns the decoded text so far (an empty string right
 * after the opening quote), or null when the field has not started yet, is
 * not a string, or the text is not a JSON object.
 *
 * @param text - The raw JSON text received so far.
 * @param key - The top-level field to read.
 * @returns The field's decoded (possibly partial) string, or null.
 */
export function partialJsonStringField(text: string, key: string): string | null {
  let cursor = skipWhitespace(text, 0);
  if (text[cursor] !== "{") {
    return null;
  }
  cursor += 1;
  for (;;) {
    cursor = skipWhitespace(text, cursor);
    if (text[cursor] !== '"') {
      // The object ended, or the next key has not started.
      return null;
    }
    const name = decodeString(text, cursor + 1);
    if (name.end === null) {
      return null;
    }
    cursor = skipWhitespace(text, name.end);
    if (text[cursor] !== ":") {
      return null;
    }
    cursor = skipWhitespace(text, cursor + 1);
    if (name.value === key) {
      return text[cursor] === '"' ? decodeString(text, cursor + 1).value : null;
    }
    const end = skipValue(text, cursor);
    if (end === null) {
      return null;
    }
    cursor = skipWhitespace(text, end);
    if (text[cursor] !== ",") {
      return null;
    }
    cursor += 1;
  }
}
