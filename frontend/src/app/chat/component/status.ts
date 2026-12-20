import type { BadgeTone } from "../../type/ui";
import type { Translate, TranslationKey } from "../../i18n";

const TOOL_STATUS_KEYS: Readonly<Record<string, TranslationKey>> = {
  running: "chat.status.running",
  pending: "chat.status.pending",
  ok: "chat.status.ok",
  success: "chat.status.success",
  completed: "chat.status.completed",
  error: "chat.status.error",
  failed: "chat.status.failed",
  cancelled: "chat.status.cancelled",
  canceled: "chat.status.cancelled",
  "awaiting result": "chat.status.awaitingResult",
  "awaiting approval": "chat.status.awaitingApproval",
  writing: "chat.status.writing",
  recorded: "chat.common.recorded",
};

/** Localizes a recorded tool status; unknown values stay verbatim. */
export function toolStatusLabel(
  status: string | null | undefined,
  t: Translate,
  fallback: string,
): string {
  if (!status) {
    return fallback;
  }
  const key = TOOL_STATUS_KEYS[status.toLowerCase()];
  return key ? t(key) : status;
}

const SUCCESS_STATUSES = new Set(["ok", "success", "completed"]);
const ACTIVE_STATUSES = new Set([
  "running",
  "pending",
  "awaiting result",
  "awaiting approval",
]);

/** A settled tool result that should stay out of the primary reading flow. */
export function isToolFailure(status: string | null | undefined): boolean {
  const normalized = status?.toLowerCase() ?? "";
  if (normalized.length === 0) {
    return false;
  }
  return !SUCCESS_STATUSES.has(normalized) && !ACTIVE_STATUSES.has(normalized);
}

/** Shared badge tones for tool outcomes and assistant finish reasons. */
export function toolStatusTone(status: string | null): BadgeTone {
  const normalized = status?.toLowerCase() ?? "";
  if (
    normalized === "ok" ||
    normalized === "success" ||
    normalized === "completed"
  ) {
    return "moss";
  }
  if (
    normalized === "error" ||
    normalized === "failed" ||
    normalized === "cancelled"
  ) {
    return "vermilion";
  }
  return "ochre";
}

export function finishReasonTone(reason: string | null): BadgeTone {
  const normalized = reason?.toLowerCase() ?? "";
  if (normalized === "stop") {
    return "moss";
  }
  if (normalized === "tool_calls") {
    return "ochre";
  }
  if (
    normalized === "error" ||
    normalized === "length" ||
    normalized === "content_filter"
  ) {
    return "vermilion";
  }
  return "neutral";
}

const FINISH_REASON_KEYS: Readonly<Record<string, TranslationKey>> = {
  stop: "chat.finishReason.stop",
  tool_calls: "chat.finishReason.toolCalls",
  length: "chat.finishReason.length",
  content_filter: "chat.finishReason.contentFilter",
  error: "chat.finishReason.error",
};

/**
 * Localizes a provider finish reason. Unknown values stay verbatim; callers
 * keep the raw value in the badge title either way.
 */
export function finishReasonLabel(reason: string, t: Translate): string {
  const key = FINISH_REASON_KEYS[reason.toLowerCase()];
  return key ? t(key) : reason;
}
