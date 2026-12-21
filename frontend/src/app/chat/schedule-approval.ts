/**
 * The approval card of the agent's schedule request (`manage_schedule` with
 * `request_mail_calendar_writes`, archive-tools-v45): the whole schedule as
 * the call would leave it, what an update changes, and the Google actions it
 * asks to take without asking. Names and instructions are the person's own
 * text and stay verbatim.
 */
import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import { normalizeGrants, type ScheduleGrant } from "../schedules/schedule-rules";
import { isRecord, numberValue, stringValue } from "./types";

export const SCHEDULE_TOOL = "manage_schedule";

type Preset = "daily" | "weekdays" | "weekly" | "interval" | "once";

/** One side of the card: the schedule now, or as the request leaves it. */
export interface ScheduleSide {
  readonly name: string;
  readonly instruction: string;
  readonly preset: Preset;
  readonly time: string;
  readonly days: readonly number[];
  readonly minutes: number | null;
  readonly date: string;
  readonly timeZone: string;
  readonly enabled: boolean;
  readonly nextRunAt: string | null;
}

export interface ScheduleRequest {
  readonly action: "create" | "update";
  readonly scheduleId: number | null;
  readonly after: ScheduleSide;
  readonly before: ScheduleSide | null;
  readonly requested: readonly ScheduleGrant[];
}

export function isScheduleApproval(approval: AgentApprovalSchema): boolean {
  return approval.tool_name === SCHEDULE_TOOL;
}

const PRESETS: readonly Preset[] = ["daily", "weekdays", "weekly", "interval", "once"];

function readSide(value: unknown): ScheduleSide | null {
  if (!isRecord(value)) {
    return null;
  }
  const preset = stringValue(value.recurrence);
  const days = Array.isArray(value.weekdays)
    ? value.weekdays.flatMap((day) => {
        const parsed = numberValue(day);
        return parsed === null ? [] : [parsed];
      })
    : [];
  return {
    name: stringValue(value.name) ?? "",
    instruction: stringValue(value.instruction) ?? "",
    preset: PRESETS.find((item) => item === preset) ?? "daily",
    time: stringValue(value.time_of_day) ?? "",
    days,
    minutes: numberValue(value.interval_minutes),
    date: stringValue(value.run_date) ?? "",
    timeZone: stringValue(value.time_zone) ?? "UTC",
    enabled: value.enabled !== false,
    nextRunAt: stringValue(value.next_run_at),
  };
}

/** The request the card shows, or null when the preview is not one. */
export function readScheduleRequest(approval: AgentApprovalSchema): ScheduleRequest | null {
  const preview = isRecord(approval.preview) ? approval.preview : {};
  const after = readSide(preview.schedule);
  if (after === null) {
    return null;
  }
  const requested = Array.isArray(preview.requested_grants)
    ? normalizeGrants(preview.requested_grants)
    : [];
  return {
    action: preview.action === "update" ? "update" : "create",
    scheduleId: numberValue(preview.schedule_id),
    after,
    before: readSide(preview.before),
    requested,
  };
}
