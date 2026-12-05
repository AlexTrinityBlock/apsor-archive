/**
 * The provider's own, redacted account of a failed model call.
 *
 * The backend stores it on a failed step (`data.error.provider`) and sends it
 * with the `error`, `step_retry`, and `step_failed` stream events. Keys, auth
 * headers, and credentials in URLs are already removed server-side; this
 * module only reads the record and names its category in plain language.
 */
import type { TranslationKey } from "../i18n";

/** An earlier failure on another endpoint (e.g. the primary before the backup). */
export interface ProviderErrorAttempt {
  readonly endpoint: string | null;
  readonly model: string | null;
  readonly category: string | null;
  readonly statusCode: number | null;
  readonly errorCode: string | null;
  readonly errorType: string | null;
  readonly message: string | null;
  readonly requestId: string | null;
}

export interface ProviderErrorDetails {
  readonly category: string | null;
  readonly statusCode: number | null;
  readonly errorCode: string | null;
  readonly errorType: string | null;
  readonly message: string | null;
  readonly requestId: string | null;
  /** The endpoint that actually failed last. */
  readonly endpoint: string | null;
  readonly model: string | null;
  readonly attempt: number | null;
  readonly maxAttempts: number | null;
  readonly finishReason: string | null;
  readonly maxTokens: number | null;
  readonly reasoningChars: number | null;
  readonly retryAfterSeconds: number | null;
  /** A tool call cut off at the output limit, and its argument length. */
  readonly tool: string | null;
  readonly argumentChars: number | null;
  /** Earlier failures on other endpoints, oldest first. */
  readonly attempts: readonly ProviderErrorAttempt[];
}

/** The stable failure categories with their own plain-language copy. */
export const FAILURE_CATEGORIES = [
  "output_limit",
  "context_too_long",
  "provider_insufficient_balance",
  "provider_auth_failed",
  "provider_permission_denied",
  "provider_model_not_found",
  "provider_invalid_request",
  "provider_rate_limited",
  "provider_overloaded",
  "provider_server_error",
  "provider_timeout",
  "provider_network_error",
  "provider_empty_response",
  "provider_error",
] as const;

export type FailureCategory = (typeof FAILURE_CATEGORIES)[number];

const CATEGORY_SET = new Set<string>(FAILURE_CATEGORIES);

/**
 * Categories a retry of the same request cannot fix: only the root account
 * (a key, a balance, a model name) or a different request can.
 */
const NON_RETRYABLE = new Set<string>([
  "provider_insufficient_balance",
  "provider_auth_failed",
  "provider_permission_denied",
  "provider_model_not_found",
  "provider_invalid_request",
]);

function record(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim().length > 0 ? value : null;
}

function count(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function readAttempt(value: unknown): ProviderErrorAttempt | null {
  const data = record(value);
  if (data === null) {
    return null;
  }
  const attempt: ProviderErrorAttempt = {
    endpoint: text(data.endpoint),
    model: text(data.model),
    category: text(data.category),
    statusCode: count(data.status_code),
    errorCode: text(data.error_code),
    errorType: text(data.error_type),
    message: text(data.message),
    requestId: text(data.request_id),
  };
  return Object.values(attempt).some((item) => item !== null) ? attempt : null;
}

function readAttempts(value: unknown): ProviderErrorAttempt[] {
  if (!Array.isArray(value)) {
    return [];
  }
  return value
    .map(readAttempt)
    .filter((item): item is ProviderErrorAttempt => item !== null);
}

/** Read the stored or streamed details; null when there are none. */
export function readProviderErrorDetails(
  value: unknown,
): ProviderErrorDetails | null {
  const data = record(value);
  if (data === null) {
    return null;
  }
  return {
    category: text(data.category),
    statusCode: count(data.status_code),
    errorCode: text(data.error_code),
    errorType: text(data.error_type),
    message: text(data.message),
    requestId: text(data.request_id),
    endpoint: text(data.endpoint),
    model: text(data.model),
    attempt: count(data.attempt),
    maxAttempts: count(data.max_attempts),
    finishReason: text(data.finish_reason),
    maxTokens: count(data.max_tokens),
    reasoningChars: count(data.reasoning_chars),
    retryAfterSeconds: count(data.retry_after_s),
    tool: text(data.tool),
    argumentChars: count(data.argument_chars),
    attempts: readAttempts(data.attempts),
  };
}

/** Whether a code names one of the categories with its own copy. */
export function isFailureCategory(
  code: string | null | undefined,
): code is FailureCategory {
  return typeof code === "string" && CATEGORY_SET.has(code);
}

/** Whether retrying the same request cannot help (a key, balance, or model). */
export function isNonRetryableCategory(code: string | null | undefined): boolean {
  return typeof code === "string" && NON_RETRYABLE.has(code);
}

/** The headline of a failure category. */
export function failureTitleKey(code: FailureCategory): TranslationKey {
  return `chat.failure.${code}.title` as TranslationKey;
}

/** What the person (or the root account) can do about it. */
export function failureHintKey(code: FailureCategory): TranslationKey {
  return `chat.failure.${code}.hint` as TranslationKey;
}

/** How a run recovered from a failed attempt of a step. */
export type FailureRecovery = "compaction" | "retry" | "continue";

/** The neutral headline and the "what was done" line of a recovered failure. */
export interface RecoveredFailureCopy {
  readonly title: TranslationKey;
  readonly line: TranslationKey;
}

/**
 * Describe a failure the run recovered from: what happened and what the
 * librarian did about it. It never repeats the fix-it hint, which would ask
 * the reader to act on something already handled.
 */
export function recoveredFailureCopy(
  code: string,
  recovery: FailureRecovery,
  details: ProviderErrorDetails | null,
): RecoveredFailureCopy {
  if (recovery === "continue") {
    return {
      title: "chat.failure.recovery.answerCutTitle",
      line: "chat.failure.recovery.continued",
    };
  }
  const toolCut =
    (details?.tool ?? null) !== null ||
    (recovery === "retry" && code === "output_limit");
  if (toolCut) {
    return {
      title: "chat.failure.recovery.toolCutTitle",
      line: "chat.failure.recovery.toolRetried",
    };
  }
  let title: TranslationKey = "chat.failure.provider_error.title";
  if (code === "output_limit") {
    title = "chat.failure.recovery.reasoningCutTitle";
  } else if (isFailureCategory(code)) {
    title = failureTitleKey(code);
  }
  return {
    title,
    line:
      recovery === "compaction"
        ? "chat.failure.recovery.compacted"
        : "chat.failure.recovery.retried",
  };
}

/** One labelled row of the details block, in display order. */
export interface ProviderErrorRow {
  readonly key: TranslationKey;
  readonly value: string;
}

function rowCollector(rows: ProviderErrorRow[]) {
  return (key: string, value: string | number | null) => {
    if (value !== null && `${value}`.length > 0) {
      rows.push({
        key: `chat.failure.details.${key}` as TranslationKey,
        value: `${value}`,
      });
    }
  };
}

export function providerErrorRows(
  details: ProviderErrorDetails,
): ProviderErrorRow[] {
  const rows: ProviderErrorRow[] = [];
  const add = rowCollector(rows);
  add("category", details.category);
  add("status", details.statusCode);
  add("code", details.errorCode);
  add("type", details.errorType);
  add("message", details.message);
  add("requestId", details.requestId);
  add("endpoint", details.endpoint);
  add("model", details.model);
  add(
    "attempt",
    details.attempt !== null && details.maxAttempts !== null
      ? `${details.attempt}/${details.maxAttempts}`
      : details.attempt,
  );
  add("finishReason", details.finishReason);
  add("maxTokens", details.maxTokens);
  add("reasoningChars", details.reasoningChars);
  add("tool", details.tool);
  add("argumentChars", details.argumentChars);
  add("retryAfter", details.retryAfterSeconds);
  return rows;
}

/** The rows of one earlier attempt on another endpoint. */
export function providerAttemptRows(
  attempt: ProviderErrorAttempt,
): ProviderErrorRow[] {
  const rows: ProviderErrorRow[] = [];
  const add = rowCollector(rows);
  add("category", attempt.category);
  add("status", attempt.statusCode);
  add("code", attempt.errorCode);
  add("type", attempt.errorType);
  add("message", attempt.message);
  add("requestId", attempt.requestId);
  add("model", attempt.model);
  return rows;
}
