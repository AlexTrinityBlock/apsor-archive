/**
 * Reading the wake-up entries the dispatcher writes after background work
 * finishes. The notification is a `pi.user` entry whose provider-facing text
 * is never shown; the transcript renders a divider in its place. A capped or
 * failed wake-up is a `ui.notice` that records why the agent did not resume.
 */
import type { AgentEntrySchema } from "../generated-apis-types/schemas";

type UnknownRecord = Record<string, unknown>;

function asRecord(value: unknown): UnknownRecord | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as UnknownRecord)
    : null;
}

function wakeupData(entry: AgentEntrySchema): UnknownRecord | null {
  return asRecord(asRecord(entry.data)?.wakeup);
}

/** A wake-up notification that starts an automatic run, not a person's message. */
export function isWakeupEntry(entry: AgentEntrySchema): boolean {
  return entry.kind === "pi.user" && wakeupData(entry) !== null;
}

export type WakeupNoticeKind = "capped" | "failed";

export interface WakeupNotice {
  readonly kind: WakeupNoticeKind;
  /** Automatic continuations made since the last real user message. */
  readonly count: number;
  readonly maxPerChain: number;
  readonly errorCode: string | null;
}

function positiveInt(value: unknown, fallback: number): number {
  return typeof value === "number" && Number.isFinite(value) && value >= 0
    ? Math.floor(value)
    : fallback;
}

/** The capped or failed wake-up notice an entry records, if it is one. */
export function readWakeupNotice(
  entry: AgentEntrySchema,
): WakeupNotice | null {
  if (entry.kind !== "ui.notice") {
    return null;
  }
  const data = asRecord(entry.data);
  const reason = data?.reason;
  if (reason !== "wakeup_capped" && reason !== "wakeup_failed") {
    return null;
  }
  const maxPerChain = positiveInt(data?.max_per_chain, 0);
  return {
    kind: reason === "wakeup_capped" ? "capped" : "failed",
    count: positiveInt(data?.count, maxPerChain),
    maxPerChain,
    errorCode:
      typeof data?.error_code === "string" && data.error_code.length > 0
        ? data.error_code
        : null,
  };
}
