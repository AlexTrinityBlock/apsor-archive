/**
 * Reading the wake-up entries the dispatcher writes after background work
 * finishes. The notification is a `pi.user` entry whose provider-facing text
 * is never shown; the transcript renders a divider in its place. A failed
 * wake-up is a `ui.notice` that records why the agent did not resume.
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

export interface WakeupNotice {
  readonly errorCode: string | null;
}

/** The failed wake-up notice an entry records, if it is one. */
export function readWakeupNotice(
  entry: AgentEntrySchema,
): WakeupNotice | null {
  if (entry.kind !== "ui.notice") {
    return null;
  }
  const data = asRecord(entry.data);
  if (data?.reason !== "wakeup_failed") {
    return null;
  }
  return {
    errorCode:
      typeof data.error_code === "string" && data.error_code.length > 0
        ? data.error_code
        : null,
  };
}
