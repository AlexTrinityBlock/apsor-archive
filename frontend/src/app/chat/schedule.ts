/**
 * Reading what a daily schedule leaves in a conversation. A firing is a
 * `pi.user` entry whose `data.schedule` marks it as not written by the
 * person, so the transcript shows a divider instead of a bubble. A firing
 * that started no run is a `ui.notice` with the reason `schedule_failed`.
 * Also: the approval copy a schedule's expiry needs, the badge for a Google
 * action the schedule's opt-in ran without asking, and which conversations
 * belong to a schedule (the conversation itself does not say).
 */
import type {
  AgentApprovalSchema,
  AgentEntrySchema,
  AgentScheduleSchema,
} from "../generated-apis-types/schemas";
import type { TranslationKey } from "../i18n";
import { scheduleFailureKind } from "../../lib/schedule-failure";

type UnknownRecord = Record<string, unknown>;

function asRecord(value: unknown): UnknownRecord | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as UnknownRecord)
    : null;
}

/** What a schedule firing's divider shows. */
export interface ScheduleMark {
  readonly scheduleId: number | null;
  readonly name: string;
  readonly scheduledFor: string | null;
  readonly manual: boolean;
  readonly mergedCount: number;
  readonly expiredApprovalIds: readonly number[];
}

function readMark(value: unknown): ScheduleMark | null {
  const data = asRecord(value);
  if (data === null) {
    return null;
  }
  const merged = data.merged_count;
  const ids = Array.isArray(data.expired_approval_ids) ? data.expired_approval_ids : [];
  return {
    scheduleId: typeof data.schedule_id === "number" ? data.schedule_id : null,
    name: typeof data.name === "string" ? data.name : "",
    scheduledFor:
      typeof data.scheduled_for === "string" && data.scheduled_for.length > 0
        ? data.scheduled_for
        : null,
    manual: data.manual === true,
    mergedCount: typeof merged === "number" && merged > 0 ? Math.floor(merged) : 0,
    expiredApprovalIds: ids.filter((id): id is number => typeof id === "number"),
  };
}

/** The schedule firing an entry records, if it is one. */
export function readScheduleMark(entry: AgentEntrySchema): ScheduleMark | null {
  if (entry.kind !== "pi.user") {
    return null;
  }
  return readMark(asRecord(entry.data)?.schedule);
}

/** A schedule's notification that starts a run, not a person's message. */
export function isScheduleEntry(entry: AgentEntrySchema): boolean {
  return readScheduleMark(entry) !== null;
}

/** The divider copy: a Run now, a firing that combined missed runs, or an on-time one. */
export function scheduleDividerKey(
  mark: ScheduleMark,
): "manual" | "merged" | "scheduled" {
  if (mark.manual) {
    return "manual";
  }
  return mark.mergedCount > 0 ? "merged" : "scheduled";
}

export interface ScheduleNotice {
  readonly errorCode: string | null;
  readonly mark: ScheduleMark | null;
}

/** The failed firing a notice records, if it is one. */
export function readScheduleNotice(entry: AgentEntrySchema): ScheduleNotice | null {
  if (entry.kind !== "ui.notice") {
    return null;
  }
  const data = asRecord(entry.data);
  if (data?.reason !== "schedule_failed") {
    return null;
  }
  return {
    errorCode:
      typeof data.error_code === "string" && data.error_code.length > 0
        ? data.error_code
        : null,
    mark: readMark(data.schedule),
  };
}

const FAILURE_KEYS = {
  provider: "schedules.fail.provider",
  google: "schedules.fail.google",
  usage: "core.errors.usage_limit_exceeded",
  generic: "schedules.fail.generic",
} as const satisfies Readonly<Record<string, TranslationKey>>;

/** The plain-words reason a scheduled firing failed. */
export function scheduleFailureKey(errorCode: string | null): TranslationKey {
  return FAILURE_KEYS[scheduleFailureKind(errorCode)];
}

/** Why an approval card is expired, or null when it is not a schedule's expiry. */
export function expiredApprovalKey(approval: AgentApprovalSchema): TranslationKey | null {
  if (approval.status !== "expired") {
    return null;
  }
  if (approval.expired_reason === "newer_run") {
    return "chat.approval.expiredByRun";
  }
  return approval.expired_reason === "schedule_deleted"
    ? "chat.approval.expiredByDelete"
    : null;
}

/** Whether a stored tool result ran without a card under a schedule's opt-in. */
export function isScheduleAutoApproved(data: unknown): boolean {
  return asRecord(data)?.auto_approved === "schedule";
}

/** Each schedule by the conversation it writes into. */
export function schedulesByConversation(
  schedules: readonly AgentScheduleSchema[] | undefined,
): ReadonlyMap<number, AgentScheduleSchema> {
  const map = new Map<number, AgentScheduleSchema>();
  for (const schedule of schedules ?? []) {
    if (schedule.conversation_id !== null) {
      map.set(schedule.conversation_id, schedule);
    }
  }
  return map;
}
