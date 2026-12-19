/**
 * Typed readers for the untyped `model` and `data` JSON columns on an entry.
 *
 * The API deliberately keeps those columns open-ended, so every UI reader
 * narrows `unknown` before rendering. Nothing here injects markup.
 */
import type {
  AgentConversationDetailSchema,
  AgentEntrySchema,
} from "../generated-apis-types/schemas";
import { parentPath } from "../../lib/format";
import {
  libraryFileUrl,
  libraryMemoryUrl,
  librarySharedUrl,
  memoryReaderUrl,
  type MemorySubjectView,
} from "../../lib/library-url";
import { memorySubjectHint } from "../component/memory/subject";
import { getActiveLocale, translate, type Locale } from "../i18n";
import { readPageNumber, viewerUrlPage } from "../viewer/component/page-target";
import { readThumbnail, type ThumbnailInfo } from "../viewer/component/thumbnail";
import { readPreviewTable, readPreviewText, type PreviewTable } from "./card-preview";
import {
  readProviderErrorDetails,
  type FailureRecovery,
  type ProviderErrorDetails,
} from "./provider-error";
import { toolResultRawText } from "./tool-raw";

export type JsonRecord = Record<string, unknown>;

export interface CitationToken {
  readonly kind: "file" | "memory" | "summary" | "history" | "web";
  /** For `web` tokens this is N of `[web:wN]`. */
  readonly id: number;
  readonly chunk: number | null;
}

/** One file sent with a message. */
export interface ChatFileView {
  /**
   * The archive file id; `null` for a retired temporary chat image that
   * could not be moved into the archive (shown as no longer available).
   */
  readonly fileId: number | null;
  readonly fileName: string;
  readonly mimeType: string;
  readonly sizeBytes: number;
  /** Pixel size of the image the model saw, when it saw one. */
  readonly width: number | null;
  readonly height: number | null;
}

export interface ResourceMeta {
  readonly resourceType: "file" | "memory";
  readonly resourceId: number | null;
  readonly viewerUrl: string | null;
  readonly title: string | null;
  readonly mimeType: string | null;
  readonly rawFilePath: string | null;
  readonly chunk: number | null;
  /**
   * The 1-based page of the original document a shown file card shows (PDF
   * page, PPTX slide, DOCX page), from `page` or the viewer URL's `?page=`.
   * Absent on older cards and on whole-file cards.
   */
  readonly page: number | null;
  /** Server WebP thumbnail; absent on older transcripts and non-visual files. */
  readonly thumbnail: ThumbnailInfo | null;
  /**
   * Short text for the transcript card: a memory's content, or what read_file
   * read for a shown file. Absent on present_resource files and older transcripts.
   */
  readonly excerpt: string | null;
  /**
   * UI-only live preview of a shown text file: its first lines. Absent on
   * older transcripts, which keep their image thumbnail.
   */
  readonly previewText: string | null;
  /** The backend reported that the file continues past `previewText`. */
  readonly previewTextTruncated: boolean;
  /** The card comes from a backend that sends live previews (text never falls back to the image). */
  readonly livePreview: boolean;
  /** UI-only top-left cells of a shown CSV/TSV file or worksheet. */
  readonly previewTable: PreviewTable | null;
  /**
   * The file version the card shows (text_edit writes a new version, with a
   * new file id, per edit). Absent on memories and older transcripts.
   */
  readonly version: number | null;
  /** Size of the shown version's original in bytes; absent on older transcripts. */
  readonly sizeBytes: number | null;
  /**
   * The pool a memory card's memory lives in (`agent` also covers story
   * memories). Absent on files and on older cards, which are read from the
   * person's memories first and then the agent's.
   */
  readonly memorySubject: MemorySubjectView | null;
}

export interface AssistantMeta {
  readonly finishReason: string | null;
  readonly usage: Readonly<Record<string, number>>;
  readonly model: string | null;
  readonly provider: string | null;
  readonly step: number | null;
  readonly citations: readonly string[];
  readonly reasoning: string;
  readonly reasoningTokens: number | null;
  readonly reasoningTruncated: boolean;
  /** Reasoning length before it was cut for storage, when recorded. */
  readonly reasoningChars: number | null;
  /** Wall-clock thinking time in ms, when the server measured it. */
  readonly reasoningMs: number | null;
  /**
   * The answer text was cut off at the output limit. It is a real partial
   * answer; the next assistant entry continues it.
   */
  readonly truncated: boolean;
  readonly error: {
    readonly code: string;
    readonly detail: string;
    readonly provider: ProviderErrorDetails | null;
    /**
     * How the run recovered from this failed attempt: by compacting, by
     * retrying the step directly (a tool call cut off at the output limit),
     * or by continuing a cut-off answer. Null for a failure that ended it.
     */
    readonly recovery: FailureRecovery | null;
  } | null;
}

function failureRecovery(value: unknown): FailureRecovery | null {
  return value === "compaction" || value === "retry" || value === "continue"
    ? value
    : null;
}

export interface ToolCallMeta {
  readonly id: string;
  readonly name: string;
  readonly arguments: JsonRecord | null;
  readonly rawArguments: string | null;
}

export interface ToolResultMeta {
  readonly tool: string | null;
  readonly status: string | null;
  readonly errorCode: string | null;
  readonly durationMs: number | null;
  readonly arguments: JsonRecord | null;
  readonly resource: ResourceMeta | null;
  readonly data: JsonRecord | null;
  readonly detail: string | null;
  /**
   * The complete stored tool result as the agent received it. Absent on a
   * live step until its entry is saved and reloaded.
   */
  readonly rawResult?: string | null;
}

export interface ToolResultInfo {
  readonly entry: AgentEntrySchema;
  readonly callId: string | null;
  readonly meta: ToolResultMeta;
}

export function isRecord(value: unknown): value is JsonRecord {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): JsonRecord | null {
  return isRecord(value) ? value : null;
}

export function stringValue(value: unknown): string | null {
  return typeof value === "string" && value.trim().length > 0 ? value : null;
}

export function numberValue(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function usageValue(value: unknown): Readonly<Record<string, number>> {
  const record = asRecord(value);
  if (!record) {
    return {};
  }
  const usage: Record<string, number> = {};
  for (const [key, item] of Object.entries(record)) {
    const parsed = numberValue(item);
    if (parsed !== null) {
      usage[key] = parsed;
    }
  }
  return usage;
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value.flatMap((item) => {
    const text = stringValue(item);
    return text ? [text] : [];
  });
}

function parseArguments(value: unknown): JsonRecord | null {
  if (isRecord(value)) {
    return value;
  }
  if (typeof value !== "string") {
    return null;
  }
  try {
    const parsed = JSON.parse(value) as unknown;
    return asRecord(parsed);
  } catch {
    return null;
  }
}

function assistantMessage(entry: AgentEntrySchema): JsonRecord | null {
  const message = entry.model?.find((item) => item.role === "assistant");
  return message ? asRecord(message) : null;
}

/** The user's words, stored in the model message rather than `data`. */
export function userText(entry: AgentEntrySchema): string {
  const message = entry.model?.find((item) => item.role === "user");
  return typeof message?.content === "string" ? message.content : "";
}

/**
 * The files sent with one user entry (`data.attachments`). An item names an
 * archive file by `file_id`; an item of the retired temporary chat images
 * that was never moved has only its old `id` and shows as unavailable.
 */
export function readUserAttachments(entry: AgentEntrySchema): ChatFileView[] {
  const data = asRecord(entry.data);
  const raw = data?.attachments;
  if (!Array.isArray(raw)) {
    return [];
  }
  const files: ChatFileView[] = [];
  for (const item of raw) {
    const record = asRecord(item);
    const fileName = stringValue(record?.file_name);
    if (record === null || fileName === null) {
      continue;
    }
    const imageRef = asRecord(record.image_ref);
    files.push({
      fileId: numberValue(record.file_id),
      fileName,
      mimeType: stringValue(record.mime_type) ?? "",
      sizeBytes: numberValue(record.size_bytes) ?? 0,
      width: numberValue(imageRef?.width),
      height: numberValue(imageRef?.height),
    });
  }
  return files;
}

export function assistantText(entry: AgentEntrySchema): string {
  const content = assistantMessage(entry)?.content;
  return typeof content === "string" ? content : "";
}

const COMPACTION_TURN_KINDS = new Set([
  "pi.compaction-request",
  "pi.assistant",
  "pi.tool-result",
  "pi.compaction",
]);

/** The agent's own compaction turn an entry belongs to, or null. */
export function compactionRunId(entry: AgentEntrySchema): string | null {
  if (!COMPACTION_TURN_KINDS.has(entry.kind)) {
    return null;
  }
  const value = asRecord(entry.data)?.compaction_run_id;
  return typeof value === "string" && value.length > 0 ? value : null;
}

/** The system's request, or a step, reply, or boundary of a compaction turn. */
export function isCompactionTurnEntry(entry: AgentEntrySchema): boolean {
  return (
    entry.kind === "pi.compaction-request" || compactionRunId(entry) !== null
  );
}

/**
 * The entry a carried copy repeats, or null for an ordinary entry.
 *
 * After an automatic compaction the backend appends a copy of the person's
 * waiting message and of the page context, so the model sees them after the
 * boundary. A compaction in the middle of a turn (the context overflowed, or
 * the model spent its output on reasoning) also copies that turn's steps and
 * tool results, and the record of each provider failure. The original stays
 * where it was; the reading view shows it once.
 */
const CARRIED_KINDS = new Set([
  "pi.user",
  "pi.page-context",
  "pi.assistant",
  "pi.tool-result",
  "ui.notice",
]);

export function carriedFromEntryId(entry: AgentEntrySchema): number | null {
  if (!CARRIED_KINDS.has(entry.kind)) {
    return null;
  }
  return numberValue(asRecord(entry.data)?.carried_from_entry_id);
}

export function isCarriedCopy(entry: AgentEntrySchema): boolean {
  return carriedFromEntryId(entry) !== null;
}

/**
 * A plain-text export of the visible user/assistant conversation.
 *
 * The agent's own compaction turn (the system's request, its steps, and its
 * handoff note) is not part of the conversation: each compaction leaves one
 * marker line. Carried copies of a waiting message are not repeated.
 */
export function transcriptText(
  entries: readonly AgentEntrySchema[],
  locale: Locale = getActiveLocale(),
): string {
  const parts: string[] = [];
  for (const entry of entries) {
    if (entry.kind === "pi.compaction") {
      parts.push(translate(locale, "chat.transcript.compaction"));
      continue;
    }
    if (isCompactionTurnEntry(entry) || isCarriedCopy(entry)) {
      continue;
    }
    if (entry.kind === "pi.user") {
      const text = userText(entry).trim();
      if (text.length > 0) {
        parts.push(
          `${translate(locale, "chat.transcript.user")} ${text}`,
        );
      }
      continue;
    }
    if (entry.kind === "pi.assistant") {
      const text = assistantText(entry).trim();
      if (text.length > 0) {
        parts.push(
          `${translate(locale, "chat.transcript.assistant")} ${text}`,
        );
      }
    }
  }
  return parts.join("\n\n");
}

export function readToolCalls(entry: AgentEntrySchema): ToolCallMeta[] {
  const raw = assistantMessage(entry)?.tool_calls;
  if (!Array.isArray(raw)) {
    return [];
  }

  const calls: ToolCallMeta[] = [];
  for (const item of raw) {
    const record = asRecord(item);
    if (!record) {
      continue;
    }
    const id = stringValue(record.id);
    const functionRecord = asRecord(record.function);
    const name = stringValue(functionRecord?.name);
    if (!id || !name) {
      continue;
    }
    const rawArguments =
      typeof functionRecord?.arguments === "string"
        ? functionRecord.arguments
        : null;
    calls.push({
      id,
      name,
      arguments: parseArguments(functionRecord?.arguments),
      rawArguments,
    });
  }
  return calls;
}

export function readAssistantMeta(entry: AgentEntrySchema): AssistantMeta {
  const data = asRecord(entry.data);
  const errorRecord = asRecord(data?.error);
  return {
    finishReason: stringValue(data?.finish_reason),
    usage: usageValue(data?.usage),
    model: stringValue(data?.model),
    provider: stringValue(data?.provider),
    step: numberValue(data?.step),
    citations: stringList(data?.citations),
    reasoning: stringValue(data?.reasoning) ?? "",
    reasoningTokens: numberValue(data?.reasoning_tokens),
    reasoningTruncated: data?.reasoning_truncated === true,
    reasoningChars: numberValue(data?.reasoning_chars),
    reasoningMs: numberValue(data?.reasoning_ms),
    truncated: data?.truncated === true,
    error: errorRecord
      ? {
          code: stringValue(errorRecord.code) ?? "agent_error",
          detail:
            stringValue(errorRecord.detail) ??
            translate(getActiveLocale(), "chat.assistant.errorFallback"),
          provider: readProviderErrorDetails(errorRecord.provider),
          recovery: failureRecovery(data?.recovery),
        }
      : null,
  };
}

/**
 * The ids of cut-off answers that a later assistant entry continues.
 *
 * The continuation stores the id of the answer it continues in
 * `continued_from_entry_id`, so this reads stored data, never position.
 */
export function continuedEntryIds(
  entries: readonly AgentEntrySchema[],
): ReadonlySet<number> {
  const ids = new Set<number>();
  for (const entry of entries) {
    if (entry.kind !== "pi.assistant") {
      continue;
    }
    const from = numberValue(asRecord(entry.data)?.continued_from_entry_id);
    if (from !== null) {
      ids.add(from);
    }
  }
  return ids;
}

export function readToolResultCallId(entry: AgentEntrySchema): string | null {
  const message = entry.model?.find((item) => item.role === "tool");
  if (message) {
    return stringValue(message.tool_call_id);
  }
  // A run_code program's call is never sent to the provider: its id is data.
  return stringValue(asRecord(entry.data)?.call_id);
}

/** The `run_code` call whose program made this call, for a nested step. */
export function readToolResultParentId(entry: AgentEntrySchema): string | null {
  return stringValue(asRecord(entry.data)?.parent_call_id);
}

export function readToolResultMeta(entry: AgentEntrySchema): ToolResultMeta {
  const data = asRecord(entry.data);
  return {
    tool: stringValue(data?.tool),
    status: stringValue(data?.status),
    errorCode: stringValue(data?.error_code),
    durationMs: numberValue(data?.duration_ms),
    arguments: asRecord(data?.arguments),
    resource: readResource(data?.resource),
    data,
    detail: stringValue(data?.detail),
    rawResult: toolResultRawText(entry),
  };
}

/** The backend adds `last_page_context_key` to conversation detail. */
export function lastPageContextKey(
  conversation: AgentConversationDetailSchema | null | undefined,
): string | null {
  const candidate = conversation?.last_page_context_key;
  return typeof candidate === "string" && candidate.length > 0 ? candidate : null;
}

export function readToolResultInfo(entry: AgentEntrySchema): ToolResultInfo {
  return {
    entry,
    callId: readToolResultCallId(entry),
    meta: readToolResultMeta(entry),
  };
}

export type RetryReason =
  | "assistant_failure"
  | "limit_error"
  | "stream_failure";

export interface RetryFailureFallback {
  readonly code?: string | null;
  readonly detail: string;
}

export interface RetryState {
  readonly retryable: boolean;
  readonly lastUserText: string;
  readonly errorCode: string | null;
  readonly errorDetail: string | null;
  readonly reason: RetryReason | null;
  /** The provider's own error behind a failed step, when one was stored. */
  readonly provider?: ProviderErrorDetails | null;
}

// Mirrors the backend's retryable finish reasons.
const RETRY_FINISH_REASONS = new Set(["error", "aborted", "cancelled", "canceled"]);

// Legacy turn-limit codes stay retryable for transcripts written before the
// cumulative caps were removed. New runs no longer produce them, and ordinary
// tool failures are followed by a successful answer, so they stay quiet.
const RETRY_LIMIT_CODES = new Set([
  "step_limit",
  "token_limit",
  "tool_call_limit",
  "tool_result_budget_exhausted",
]);

// A usage allowance cannot be fixed by retrying the same turn; an
// administrator must top up or reset it first.
const NON_RETRYABLE_ASSISTANT_CODES = new Set(["usage_limit_exceeded"]);

function latestUserEntry(entries: readonly AgentEntrySchema[]): {
  readonly index: number;
  readonly text: string;
} {
  for (let index = entries.length - 1; index >= 0; index -= 1) {
    const entry = entries[index];
    if (entry.kind === "pi.user" && !isCarriedCopy(entry)) {
      return { index, text: userText(entry) };
    }
  }
  return { index: -1, text: "" };
}

function hasAssistantAfter(
  entries: readonly AgentEntrySchema[],
  userIndex: number,
): boolean {
  for (let index = userIndex + 1; index < entries.length; index += 1) {
    const entry = entries[index];
    // The agent writing its own handoff note is not an answer.
    if (entry.kind === "pi.assistant" && !isCompactionTurnEntry(entry)) {
      return true;
    }
  }
  return false;
}

function idleRetryState(lastUserText: string): RetryState {
  return {
    retryable: false,
    lastUserText,
    errorCode: null,
    errorDetail: null,
    reason: null,
  };
}

function assistantRetryState(
  entry: AgentEntrySchema,
  lastUserText: string,
  locale: Locale,
): RetryState | null {
  if (entry.kind !== "pi.assistant") {
    return null;
  }
  const meta = readAssistantMeta(entry);
  const finishReason = meta.finishReason?.toLowerCase() ?? "";
  if (!RETRY_FINISH_REASONS.has(finishReason)) {
    return null;
  }
  if (
    meta.error?.code !== undefined &&
    NON_RETRYABLE_ASSISTANT_CODES.has(meta.error.code.toLowerCase())
  ) {
    return null;
  }
  return {
    retryable: true,
    lastUserText,
    errorCode: meta.error?.code ?? null,
    provider: meta.error?.provider ?? null,
    errorDetail:
      meta.error?.detail ??
      (meta.finishReason
        ? translate(locale, "chat.assistant.runFinished", {
            reason: meta.finishReason,
          })
        : null),
    reason: "assistant_failure",
  };
}

function toolLimitRetryState(
  entry: AgentEntrySchema,
  lastUserText: string,
  locale: Locale,
): RetryState | null {
  if (entry.kind !== "pi.tool-result") {
    return null;
  }
  const meta = readToolResultMeta(entry);
  const code = meta.errorCode?.toLowerCase() ?? null;
  if (
    meta.status?.toLowerCase() !== "error" ||
    code === null ||
    !RETRY_LIMIT_CODES.has(code)
  ) {
    return null;
  }
  return {
    retryable: true,
    lastUserText,
    errorCode: code,
    errorDetail:
      meta.detail ??
      translate(locale, "chat.assistant.limitStopped"),
    reason: "limit_error",
  };
}

function streamRetryState(
  entries: readonly AgentEntrySchema[],
  latestUserIndex: number,
  lastUserText: string,
  fallback: RetryFailureFallback | null,
): RetryState | null {
  if (
    fallback === null ||
    fallback.detail.trim().length === 0 ||
    latestUserIndex < 0 ||
    hasAssistantAfter(entries, latestUserIndex)
  ) {
    return null;
  }
  return {
    retryable: true,
    lastUserText,
    errorCode: fallback.code ?? null,
    errorDetail: fallback.detail,
    reason: "stream_failure",
  };
}

/**
 * Decide whether the latest persisted turn can be retried.
 *
 * The assistant/tool checks look only at the newest entry, so a successful
 * assistant answer after an ordinary tool error is never marked retryable.
 * The fallback covers a stream failure whose failure entry has not been
 * refetched yet, and only when the latest user entry still has no assistant.
 */
export function readRetryState(
  allEntries: readonly AgentEntrySchema[],
  fallback: RetryFailureFallback | null = null,
  locale: Locale = getActiveLocale(),
): RetryState {
  // Retry re-runs the last real message run: compaction turns, context
  // boundaries, and carried copies never decide what is retryable, and a
  // compaction step never counts as the answer to the person's message.
  // Notices (such as the provider-failure note written after a final
  // failure) are quiet asides, so the failure before them keeps its retry.
  const entries = allEntries.filter(
    (entry) =>
      entry.kind !== "pi.compaction" &&
      entry.kind !== "ui.notice" &&
      !isCompactionTurnEntry(entry) &&
      !isCarriedCopy(entry),
  );
  const latestUser = latestUserEntry(entries);
  const latest = entries.at(-1);
  if (latest) {
    const assistant = assistantRetryState(latest, latestUser.text, locale);
    if (assistant) {
      return assistant;
    }
    const toolLimit = toolLimitRetryState(latest, latestUser.text, locale);
    if (toolLimit) {
      return toolLimit;
    }
  }
  return (
    streamRetryState(entries, latestUser.index, latestUser.text, fallback) ??
    idleRetryState(latestUser.text)
  );
}

export function readResource(value: unknown): ResourceMeta | null {
  const record = asRecord(value);
  if (!record) {
    return null;
  }
  const resourceType = stringValue(record.resource_type);
  if (resourceType !== "file" && resourceType !== "memory") {
    return null;
  }
  const viewerUrl = safeViewerPath(record.viewer_url);
  return {
    resourceType,
    resourceId: numberValue(record.resource_id),
    viewerUrl,
    title: stringValue(record.title),
    mimeType: stringValue(record.mime_type),
    rawFilePath: stringValue(record.raw_file_path),
    chunk: numberValue(record.chunk),
    page: resourceType === "file" ? (readPageNumber(record.page) ?? viewerUrlPage(viewerUrl)) : null,
    thumbnail: readThumbnail(record.thumbnail),
    excerpt: stringValue(record.excerpt),
    previewText: readPreviewText(record.preview_text),
    previewTextTruncated: record.preview_text_truncated === true,
    livePreview: record.live_preview === true,
    previewTable: readPreviewTable(record.preview_table),
    version: resourceType === "file" ? positiveInteger(record.version) : null,
    sizeBytes: resourceType === "file" ? nonNegativeInteger(record.size_bytes) : null,
    memorySubject: resourceType === "memory" ? memorySubjectHint(record.subject) : null,
  };
}

function positiveInteger(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 1 ? value : null;
}

function nonNegativeInteger(value: unknown): number | null {
  return typeof value === "number" && Number.isInteger(value) && value >= 0 ? value : null;
}

/** Only same-origin viewer paths are accepted as resource links. */
export function safeViewerPath(value: unknown): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const path = value.trim();
  if (!path.startsWith("/viewer/") || path.startsWith("//")) {
    return null;
  }
  for (const character of path) {
    const code = character.codePointAt(0) ?? 0;
    if (character === "\\" || code < 0x20 || code === 0x7f) {
      return null;
    }
  }

  const base =
    typeof window === "undefined" ? "http://localhost" : window.location.origin;
  try {
    const url = new URL(path, base);
    if (url.origin !== base || !url.pathname.startsWith("/viewer/")) {
      return null;
    }
    return `${url.pathname}${url.search}${url.hash}`;
  } catch {
    return null;
  }
}

// The bracket classes combine ASCII and full-width forms: `[［[]` matches the
// opening `[` or `［`, and `[］\]]` matches the closing `]` or `］`. The
// alternatives are literal and each digit run is anchored, so this is linear in
// the label length; the security plugin flags it heuristically.
// eslint-disable-next-line security/detect-unsafe-regex
const CITATION_LABEL = /^[［[](file|memory|summary|history):(\d+)(?:#(\d+))?[］\]]$/;
// `[web:w3]` cites the third web page this conversation saw.
const WEB_CITATION_LABEL = /^[［[]web:w([1-9]\d{0,8})[］\]]$/;

export function parseCitationLabel(value: string): CitationToken | null {
  const web = WEB_CITATION_LABEL.exec(value.trim());
  if (web) {
    return { kind: "web", id: Number(web[1]), chunk: null };
  }
  const match = CITATION_LABEL.exec(value.trim());
  if (!match) {
    return null;
  }
  const kind = match[1];
  const id = Number(match[2]);
  const chunk = match[3] ? Number(match[3]) : null;
  if (
    (kind !== "file" &&
      kind !== "memory" &&
      kind !== "summary" &&
      kind !== "history") ||
    !Number.isSafeInteger(id) ||
    id <= 0 ||
    // A history token addresses one immutable message, never a chunk.
    (kind === "history" && chunk !== null) ||
    (chunk !== null && (!Number.isSafeInteger(chunk) || chunk <= 0))
  ) {
    return null;
  }
  return { kind, id, chunk };
}

export function citationLabel(token: CitationToken): string {
  if (token.kind === "web") {
    return `[web:w${token.id}]`;
  }
  const suffix = token.chunk === null ? "" : `#${token.chunk}`;
  return `[${token.kind}:${token.id}${suffix}]`;
}

export function citationHref(token: CitationToken): string | null {
  if (token.kind === "file") {
    return libraryFileUrl(token.id, "files", { chunk: token.chunk });
  }
  if (token.kind === "memory") {
    return libraryMemoryUrl(token.id);
  }
  // History chips resolve their conversation URL after fetching the message;
  // summary chips have no standalone destination either.
  return null;
}

/**
 * Where a file shared with this account opens: its folder in Shared with me.
 * `shared` is the tool data's share origin (`share_id`, `path` inside the
 * share); anything else gives `null`. Built here, never taken from a URL.
 */
export function sharedFileHref(shared: unknown): string | null {
  if (!isRecord(shared)) {
    return null;
  }
  const shareId = numberValue(shared.share_id);
  const path = stringValue(shared.path);
  if (shareId === null || !Number.isSafeInteger(shareId) || shareId <= 0 || path === null) {
    return null;
  }
  return librarySharedUrl(shareId, parentPath(path));
}

/**
 * Shared-file links by file id, from tool results (`search_knowledge` hits
 * and `read_file` reads carry `file_id` + `shared`). A citation of one of
 * these ids opens in Shared with me, not the account's own library.
 */
export function buildSharedFileLinks(
  entries: readonly AgentEntrySchema[],
  liveToolData: readonly unknown[] = [],
): ReadonlyMap<number, string> {
  const links = new Map<number, string>();
  const visit = (value: unknown, depth: number): void => {
    if (depth > 6) {
      return;
    }
    if (Array.isArray(value)) {
      value.forEach((item) => visit(item, depth + 1));
      return;
    }
    if (!isRecord(value)) {
      return;
    }
    const fileId = numberValue(value.file_id);
    const href = sharedFileHref(value.shared);
    if (fileId !== null && href !== null) {
      links.set(fileId, href);
    }
    for (const child of Object.values(value)) {
      visit(child, depth + 1);
    }
  };
  for (const entry of entries) {
    if (entry.kind === "pi.tool-result") {
      visit(entry.data, 0);
    }
  }
  liveToolData.forEach((data) => visit(data, 0));
  return links;
}

/** The in-app destination for a presented file or memory resource. */
export function resourceHref(resource: ResourceMeta): string | null {
  if (resource.resourceId === null) {
    return null;
  }
  if (resource.resourceType === "file") {
    return libraryFileUrl(resource.resourceId, "files", {
      chunk: resource.chunk,
      page: resource.page,
    });
  }
  return memoryReaderUrl(resource.resourceId, resource.memorySubject ?? "user");
}

/** What the run did after a provider failure that a notice records. */
export type ProviderFailureAction = FailureRecovery | "stopped";

/**
 * A permanent `ui.notice` written after a provider failure. Its model-visible
 * message is for the model only; the reading view renders these fields.
 */
export interface ProviderFailureNotice {
  readonly category: string;
  readonly endpoint: string | null;
  readonly model: string | null;
  readonly statusCode: number | null;
  readonly errorCode: string | null;
  readonly message: string | null;
  /** Null when the notice does not say (an unknown or missing action). */
  readonly action: ProviderFailureAction | null;
}

export function readProviderFailureNotice(
  entry: AgentEntrySchema,
): ProviderFailureNotice | null {
  if (entry.kind !== "ui.notice") {
    return null;
  }
  const data = asRecord(entry.data);
  if (data?.reason !== "provider_failure") {
    return null;
  }
  const action = data.action === "stopped" ? "stopped" : failureRecovery(data.action);
  return {
    category: stringValue(data.category) ?? "provider_error",
    endpoint: stringValue(data.endpoint),
    model: stringValue(data.model),
    statusCode: numberValue(data.status_code),
    errorCode: stringValue(data.error_code),
    message: stringValue(data.message),
    action,
  };
}

export function noticeText(
  entry: AgentEntrySchema,
  fallback: string,
): string {
  const data = asRecord(entry.data);
  return (
    stringValue(data?.message) ??
    stringValue(data?.text) ??
    stringValue(data?.detail) ??
    stringValue(data?.notice) ??
    fallback
  );
}

export function mergeEntries(
  first: readonly AgentEntrySchema[],
  second: readonly AgentEntrySchema[],
): AgentEntrySchema[] {
  if (second.length === 0) {
    return [...first];
  }
  const byId = new Map<number, AgentEntrySchema>();
  for (const entry of first) {
    byId.set(entry.id, entry);
  }
  for (const entry of second) {
    byId.set(entry.id, entry);
  }
  return [...byId.values()].sort((left, right) => left.id - right.id);
}
