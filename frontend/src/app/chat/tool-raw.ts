/**
 * Readers for the complete stored record of a transcript entry.
 *
 * The bounded `data` previews are for scanning; these helpers expose what was
 * actually saved: the provider-facing tool result text, full argument values,
 * and the explicit truncation markers the backend writes whenever it cut a
 * value before storing it. Nothing here hides or shortens text.
 */
import type { AgentEntrySchema } from "../generated-apis-types/schemas";

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** One place where a value was cut before it was saved. */
export interface StorageTruncation {
  /** Characters the value was cut to, when the marker recorded it. */
  readonly limitChars: number | null;
  /** The value's length before the cut, when the marker recorded it. */
  readonly originalChars: number | null;
  /** The limit's name, for example `tool_result_text_max_chars`. */
  readonly reason: string | null;
}

/** Plain-text marker older rows and UI excerpts use for a cut value. */
const LEGACY_MARKER = "[truncated]";
const TRUNCATED_ELEMENT = /<truncated\b([^<>]*)>/g;
const ATTRIBUTE = / ([a-z_]+)="([^"]*)"/g;

function messageText(content: unknown): string | null {
  if (typeof content === "string") {
    return content;
  }
  if (!Array.isArray(content)) {
    return null;
  }
  const parts = content.flatMap((part) => {
    if (typeof part === "string") {
      return [part];
    }
    if (isRecord(part) && typeof part.text === "string") {
      return [part.text];
    }
    return [];
  });
  return parts.length > 0 ? parts.join("\n") : null;
}

/** The complete stored tool result text, exactly as the agent received it. */
export function toolResultRawText(entry: AgentEntrySchema): string | null {
  const message = entry.model?.find((item) => item.role === "tool");
  return message ? messageText(message.content) : null;
}

/** The first stored model message's text (page context, compaction, …). */
export function entryModelText(entry: AgentEntrySchema): string | null {
  const message = entry.model?.[0];
  return message ? messageText(message.content) : null;
}

function positiveInt(value: string | undefined): number | null {
  if (value === undefined || !/^\d+$/.test(value)) {
    return null;
  }
  const parsed = Number(value);
  return Number.isSafeInteger(parsed) ? parsed : null;
}

/**
 * Every truncation marker in stored text. Structured `<truncated .../>`
 * elements carry the limit and original length; an older plain-text
 * `[truncated]` marker is reported without lengths.
 */
export function storageTruncations(raw: string | null): StorageTruncation[] {
  if (!raw) {
    return [];
  }
  const found: StorageTruncation[] = [];
  for (const match of raw.matchAll(TRUNCATED_ELEMENT)) {
    const values = new Map<string, string>();
    for (const attribute of (match[1] ?? "").matchAll(ATTRIBUTE)) {
      values.set(attribute[1], attribute[2]);
    }
    found.push({
      limitChars: positiveInt(values.get("limit_chars")),
      originalChars: positiveInt(values.get("original_chars")),
      reason: values.get("reason") ?? null,
    });
  }
  if (found.length === 0 && raw.includes(LEGACY_MARKER)) {
    found.push({ limitChars: null, originalChars: null, reason: null });
  }
  return found;
}

/** Characters a cut dropped, when the marker recorded both lengths. */
export function omittedChars(truncation: StorageTruncation): number | null {
  const { limitChars, originalChars } = truncation;
  if (limitChars === null || originalChars === null) {
    return null;
  }
  return Math.max(0, originalChars - limitChars);
}

/**
 * Stored reasoning cut by the backend: `reasoning_chars` is the original
 * length and the kept text ends with the plain-text marker.
 */
export function reasoningOmittedChars(
  reasoning: string,
  originalChars: number | null,
): number | null {
  if (originalChars === null) {
    return null;
  }
  const kept = reasoning.endsWith(`\n${LEGACY_MARKER}`)
    ? reasoning.length - LEGACY_MARKER.length - 1
    : reasoning.length;
  return Math.max(0, originalChars - kept);
}

/** The full text of one argument or field value: never shortened. */
export function fullValueText(value: unknown): string {
  if (value === null) {
    return "null";
  }
  if (value === undefined) {
    return "";
  }
  if (typeof value === "string") {
    return value;
  }
  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }
  try {
    return JSON.stringify(value, null, 2) ?? String(value);
  } catch {
    return String(value);
  }
}
