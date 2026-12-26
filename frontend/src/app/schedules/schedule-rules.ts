/**
 * Pure rules for daily schedules: time zone arithmetic for the next-run
 * preview, the form draft and its validation, the request payload, and the
 * list order. No React and no copy; `schedule-text.ts` turns these into words.
 */
import type {
  AgentScheduleCreateSchema,
  AgentScheduleSchema,
  AgentScheduleUpdateSchema,
} from "../generated-apis-types/schemas";

/** The recurrence presets the backend accepts; never cron. */
export type Preset = "daily" | "weekdays" | "weekly" | "interval" | "once";
export type IntervalUnit = "minutes" | "hours";
/** ISO weekday numbers: 1 is Monday ... 7 is Sunday. */
export type IsoWeekday = 1 | 2 | 3 | 4 | 5 | 6 | 7;

export const PRESETS: readonly Preset[] = ["daily", "weekdays", "weekly", "interval", "once"];
export const MIN_INTERVAL_MINUTES = 5;
export const MAX_INTERVAL_MINUTES = 1440;
/** Below this interval the form warns about cost and asks once on save. */
export const COST_WARNING_BELOW_MINUTES = 30;
export const NAME_MAX_CHARS = 80;
/**
 * The server's default instruction limit, used until the stored one (root's
 * setting, `GET /agent/schedules/limits`) loads; the server enforces it either way.
 */
export const DEFAULT_INSTRUCTION_MAX_CHARS = 10_000;
/** The instruction counter appears from this share of the limit. */
export const INSTRUCTION_COUNTER_SHARE = 0.9;
export const DEFAULT_TIME = "08:00";

/** The Google actions a schedule may take without asking, each granted on its own. */
export const SCHEDULE_GRANTS = [
  "gmail_send",
  "gmail_trash",
  "calendar_create_event",
  "calendar_update_event",
  "calendar_delete_event",
] as const;
export type ScheduleGrant = (typeof SCHEDULE_GRANTS)[number];

/** Known grants once each, in `SCHEDULE_GRANTS` order. */
export function normalizeGrants(values: readonly unknown[]): ScheduleGrant[] {
  return SCHEDULE_GRANTS.filter((grant) => values.includes(grant));
}
const WORKDAYS: readonly number[] = [1, 2, 3, 4, 5];
const MINUTES_PER_DAY = 1440;

/** When a schedule runs, independent of its name and instruction. */
export interface Timing {
  readonly preset: Preset;
  /** Local `HH:MM` in `timeZone`; unused by `interval`. */
  readonly time: string;
  readonly days: readonly number[];
  readonly minutes: number | null;
  /** `once` only: the local `YYYY-MM-DD` in `timeZone`. */
  readonly date: string;
  readonly timeZone: string;
}

// --- Time zones --------------------------------------------------------------

/** The browser's IANA time zone, or UTC when the runtime does not say. */
export function browserTimeZone(): string {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC";
}

/** Whether the runtime knows `timeZone` as an IANA name. */
export function isValidTimeZone(timeZone: string): boolean {
  try {
    new Intl.DateTimeFormat("en-US", { timeZone });
    return true;
  } catch {
    return false;
  }
}

/** Every IANA zone the runtime offers, always including `current`. */
export function timeZoneOptions(current: string): string[] {
  const zones = typeof Intl.supportedValuesOf === "function" ? Intl.supportedValuesOf("timeZone") : [];
  return zones.includes(current) ? [...zones] : [current, ...zones];
}

const partFormatters = new Map<string, Intl.DateTimeFormat>();

function partFormatter(timeZone: string): Intl.DateTimeFormat {
  let formatter = partFormatters.get(timeZone);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat("en-US", {
      timeZone,
      hourCycle: "h23",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
    });
    partFormatters.set(timeZone, formatter);
  }
  return formatter;
}

export interface ZonedParts {
  readonly year: number;
  readonly month: number;
  readonly day: number;
  readonly hour: number;
  readonly minute: number;
  readonly isoWeekday: number;
}

/** The ISO weekday of a calendar date. */
export function isoWeekdayOf(year: number, month: number, day: number): number {
  const weekday = new Date(Date.UTC(year, month - 1, day)).getUTCDay();
  return weekday === 0 ? 7 : weekday;
}

/** The wall-clock date and time of `at` in `timeZone`. */
export function zonedParts(at: Date, timeZone: string): ZonedParts {
  const values: Record<string, number> = {};
  for (const part of partFormatter(timeZone).formatToParts(at)) {
    if (part.type !== "literal") {
      values[part.type] = Number(part.value);
    }
  }
  const year = values.year ?? 1970;
  const month = values.month ?? 1;
  const day = values.day ?? 1;
  return {
    year,
    month,
    day,
    hour: (values.hour ?? 0) % 24,
    minute: values.minute ?? 0,
    isoWeekday: isoWeekdayOf(year, month, day),
  };
}

/** Minutes `timeZone` is ahead of UTC at the instant `ms`. */
function offsetMinutes(ms: number, timeZone: string): number {
  const parts = zonedParts(new Date(ms), timeZone);
  const local = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute);
  return Math.round((local - Math.floor(ms / 60_000) * 60_000) / 60_000);
}

/** The instant a wall-clock date and time in `timeZone` names. */
export function zonedToUtc(
  year: number,
  month: number,
  day: number,
  hour: number,
  minute: number,
  timeZone: string,
): Date {
  const guess = Date.UTC(year, month - 1, day, hour, minute);
  const first = offsetMinutes(guess, timeZone);
  let instant = guess - first * 60_000;
  const second = offsetMinutes(instant, timeZone);
  if (second !== first) {
    instant = guess - second * 60_000;
  }
  return new Date(instant);
}

/** `HH:MM` as hours and minutes, or null when it is not a time. */
export function parseClock(value: string): { readonly hour: number; readonly minute: number } | null {
  const match = /^(\d{1,2}):(\d{2})/.exec(value);
  if (!match) {
    return null;
  }
  const hour = Number(match[1]);
  const minute = Number(match[2]);
  return hour < 24 && minute < 60 ? { hour, minute } : null;
}

/** `YYYY-MM-DD` as a calendar date, or null when it is not one. */
export function parseDate(
  value: string,
): { readonly year: number; readonly month: number; readonly day: number } | null {
  const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value);
  if (!match) {
    return null;
  }
  const year = Number(match[1]);
  const month = Number(match[2]);
  const day = Number(match[3]);
  const check = new Date(Date.UTC(year, month - 1, day));
  return check.getUTCFullYear() === year &&
    check.getUTCMonth() === month - 1 &&
    check.getUTCDate() === day
    ? { year, month, day }
    : null;
}

/** The local date `days` after `now` in `timeZone`, as `YYYY-MM-DD`. */
export function zonedDate(now: Date, timeZone: string, days = 0): string {
  const today = zonedParts(now, timeZone);
  const date = new Date(Date.UTC(today.year, today.month - 1, today.day + days));
  return date.toISOString().slice(0, 10);
}

function presetAllows(timing: Timing, isoWeekday: number): boolean {
  if (timing.preset === "weekdays") {
    return WORKDAYS.includes(isoWeekday);
  }
  if (timing.preset === "weekly") {
    return timing.days.includes(isoWeekday);
  }
  return true;
}

/**
 * The next run the rule gives after `now`, for the form preview. An interval
 * counts from the save, so its next run is `now` plus the interval.
 */
export function nextRunPreview(timing: Timing, now: Date): Date | null {
  if (timing.preset === "interval") {
    return timing.minutes === null ? null : new Date(now.getTime() + timing.minutes * 60_000);
  }
  const clock = parseClock(timing.time);
  if (clock === null || !isValidTimeZone(timing.timeZone)) {
    return null;
  }
  if (timing.preset === "once") {
    const date = parseDate(timing.date);
    if (date === null) {
      return null;
    }
    const at = zonedToUtc(date.year, date.month, date.day, clock.hour, clock.minute, timing.timeZone);
    return at.getTime() > now.getTime() ? at : null;
  }
  const today = zonedParts(now, timing.timeZone);
  for (let offset = 0; offset <= 7; offset += 1) {
    const date = new Date(Date.UTC(today.year, today.month - 1, today.day + offset));
    const year = date.getUTCFullYear();
    const month = date.getUTCMonth() + 1;
    const day = date.getUTCDate();
    if (!presetAllows(timing, isoWeekdayOf(year, month, day))) {
      continue;
    }
    const candidate = zonedToUtc(year, month, day, clock.hour, clock.minute, timing.timeZone);
    if (candidate.getTime() > now.getTime()) {
      return candidate;
    }
  }
  return null;
}

// --- Weekdays ----------------------------------------------------------------

interface WeekInfoLocale {
  getWeekInfo?: () => { firstDay?: number };
  weekInfo?: { firstDay?: number };
}

/** The locale's first day of the week (ISO), Monday when the runtime does not say. */
export function firstDayOfWeek(locale: string): number {
  try {
    const info = new Intl.Locale(locale) as unknown as WeekInfoLocale;
    const firstDay = info.getWeekInfo?.().firstDay ?? info.weekInfo?.firstDay;
    return typeof firstDay === "number" && firstDay >= 1 && firstDay <= 7 ? firstDay : 1;
  } catch {
    return 1;
  }
}

/** The seven ISO weekdays starting from `firstDay`. */
export function weekdayOrder(firstDay: number): number[] {
  return Array.from({ length: 7 }, (_, index) => ((firstDay - 1 + index) % 7) + 1);
}

// --- Form draft --------------------------------------------------------------

/** Everything the create and edit dialog holds, as typed. */
export interface ScheduleDraft {
  readonly name: string;
  readonly instruction: string;
  readonly preset: Preset;
  readonly time: string;
  readonly days: readonly number[];
  /** The interval number as typed, so a bad value can be explained. */
  readonly every: string;
  readonly unit: IntervalUnit;
  /** `once` only: the local `YYYY-MM-DD`. */
  readonly date: string;
  readonly timeZone: string;
  readonly grants: readonly ScheduleGrant[];
  /** The chosen AI endpoint; null follows the account's schedule slot. */
  readonly chatEndpointId: number | null;
}

export type DraftField = "name" | "instruction" | "date" | "time" | "days" | "every";
export type DraftErrorCode =
  | "nameRequired"
  | "instructionRequired"
  | "instructionTooLong"
  | "timeRequired"
  | "daysRequired"
  | "intervalMin"
  | "intervalMax"
  | "wholeNumber"
  | "dateRequired"
  | "datePast";
export type DraftErrors = Partial<Record<DraftField, DraftErrorCode>>;

/** The field order errors are reported and focused in. */
export const DRAFT_FIELDS: readonly DraftField[] = [
  "name",
  "instruction",
  "date",
  "time",
  "days",
  "every",
];

/**
 * A new schedule: every day at 08:00 in the browser's zone, today pre-checked
 * for Weekly, and tomorrow as the date of a one-time run.
 */
export function newDraft(now: Date, timeZone: string): ScheduleDraft {
  return {
    name: "",
    instruction: "",
    preset: "daily",
    time: DEFAULT_TIME,
    days: [zonedParts(now, timeZone).isoWeekday],
    every: "1",
    unit: "hours",
    date: zonedDate(now, timeZone, 1),
    timeZone,
    grants: [],
    chatEndpointId: null,
  };
}

/** The draft an existing schedule opens with. */
export function draftFromSchedule(schedule: AgentScheduleSchema, now: Date): ScheduleDraft {
  const minutes = schedule.interval_minutes;
  // Whole hours read as hours; anything else, and no interval yet, as typed.
  const unit: IntervalUnit = minutes === null || minutes % 60 === 0 ? "hours" : "minutes";
  let every = "1";
  if (minutes !== null) {
    every = String(unit === "hours" ? minutes / 60 : minutes);
  }
  return {
    name: schedule.name,
    instruction: schedule.instruction,
    preset: schedule.recurrence,
    time: schedule.time_of_day?.slice(0, 5) ?? DEFAULT_TIME,
    days:
      schedule.weekdays && schedule.weekdays.length > 0
        ? [...schedule.weekdays]
        : [zonedParts(now, schedule.time_zone).isoWeekday],
    every,
    unit,
    date: schedule.run_date ?? zonedDate(now, schedule.time_zone, 1),
    timeZone: schedule.time_zone,
    grants: normalizeGrants(schedule.auto_approve),
    chatEndpointId: schedule.chat_endpoint_id ?? null,
  };
}

/** A typed interval number, or null when it is not a whole number. */
export function parseEvery(raw: string): number | null {
  const value = raw.trim();
  return /^\d+$/.test(value) ? Number(value) : null;
}

/** The draft's interval in minutes, or null when it is not an interval or not a number. */
export function draftMinutes(draft: ScheduleDraft): number | null {
  if (draft.preset !== "interval") {
    return null;
  }
  const value = parseEvery(draft.every);
  if (value === null) {
    return null;
  }
  return draft.unit === "hours" ? value * 60 : value;
}

/** The draft's timing, for the summary and the preview. */
export function draftTiming(draft: ScheduleDraft): Timing {
  return {
    preset: draft.preset,
    time: draft.time,
    days: draft.days,
    minutes: draftMinutes(draft),
    date: draft.date,
    timeZone: draft.timeZone,
  };
}

/** A saved schedule's timing. */
export function scheduleTiming(schedule: AgentScheduleSchema): Timing {
  return {
    preset: schedule.recurrence,
    time: schedule.time_of_day?.slice(0, 5) ?? "",
    days: schedule.weekdays ?? [],
    minutes: schedule.interval_minutes,
    date: schedule.run_date ?? "",
    timeZone: schedule.time_zone,
  };
}

function intervalError(draft: ScheduleDraft): DraftErrorCode | null {
  if (parseEvery(draft.every) === null) {
    return "wholeNumber";
  }
  const minutes = draftMinutes(draft) ?? 0;
  if (minutes < MIN_INTERVAL_MINUTES) {
    return "intervalMin";
  }
  return minutes > MAX_INTERVAL_MINUTES ? "intervalMax" : null;
}

/** The stored instruction limit and, when editing, the instruction as saved. */
export interface InstructionLimit {
  readonly max: number;
  /** The saved schedule's instruction; `null` for a new schedule. */
  readonly saved: string | null;
}

/** The instruction counter appears from this many characters. */
export function instructionCounterFrom(max: number): number {
  return Math.floor(max * INSTRUCTION_COUNTER_SHARE);
}

/**
 * Whether the draft's instruction differs from the saved one (always for a
 * new schedule). Only a changed instruction is sent and checked against the
 * limit, so a schedule saved under a higher limit keeps its other fields
 * editable.
 */
export function instructionChanged(draft: ScheduleDraft, saved: string | null): boolean {
  return saved === null || draft.instruction.trim() !== saved.trim();
}

/** Whether a saved instruction is longer than the limit now (it still runs whole). */
export function savedOverLimit(limit: InstructionLimit): boolean {
  return limit.saved !== null && limit.saved.trim().length > limit.max;
}

/**
 * Every problem with the draft, one per field. With `now`, a one-time run
 * whose date and time have passed is an error too; with `limit`, a new or
 * changed instruction over it is.
 */
export function validateDraft(
  draft: ScheduleDraft,
  now?: Date,
  limit?: InstructionLimit,
): DraftErrors {
  const errors: DraftErrors = {};
  if (draft.name.trim().length === 0) {
    errors.name = "nameRequired";
  }
  const instruction = draft.instruction.trim();
  if (instruction.length === 0) {
    errors.instruction = "instructionRequired";
  } else if (
    limit !== undefined &&
    instruction.length > limit.max &&
    instructionChanged(draft, limit.saved)
  ) {
    errors.instruction = "instructionTooLong";
  }
  if (draft.preset === "interval") {
    const every = intervalError(draft);
    if (every !== null) {
      errors.every = every;
    }
    return errors;
  }
  if (parseClock(draft.time) === null) {
    errors.time = "timeRequired";
  }
  if (draft.preset === "once") {
    if (parseDate(draft.date) === null) {
      errors.date = "dateRequired";
    } else if (
      now !== undefined &&
      errors.time === undefined &&
      nextRunPreview(draftTiming(draft), now) === null
    ) {
      errors.date = "datePast";
    }
  }
  if (draft.preset === "weekly" && draft.days.length === 0) {
    errors.days = "daysRequired";
  }
  return errors;
}

/** The first field with an error, in form order. */
export function firstInvalidField(errors: DraftErrors): DraftField | null {
  return DRAFT_FIELDS.find((field) => errors[field] !== undefined) ?? null;
}

/** Runs a day at an interval of `minutes`. */
export function runsPerDay(minutes: number): number {
  return Math.floor(MINUTES_PER_DAY / minutes);
}

/** The interval to warn about (5 to 29 minutes), or null. */
export function costWarningMinutes(draft: ScheduleDraft): number | null {
  const minutes = draftMinutes(draft);
  return minutes !== null &&
    minutes >= MIN_INTERVAL_MINUTES &&
    minutes < COST_WARNING_BELOW_MINUTES
    ? minutes
    : null;
}

/**
 * Whether saving asks "Run every N minutes?": only for a short interval on a
 * new schedule or one whose interval changed to it, never on later edits of
 * the name or the instruction, so the question keeps its weight.
 */
export function needsCostConfirm(
  draft: ScheduleDraft,
  original: AgentScheduleSchema | null,
): boolean {
  const minutes = costWarningMinutes(draft);
  if (minutes === null) {
    return false;
  }
  if (original === null) {
    return true;
  }
  return !(original.recurrence === "interval" && original.interval_minutes === minutes);
}

/** The fields every save sends. Every timing field is sent, null when unused. */
function basePayload(draft: ScheduleDraft, locale: AgentScheduleCreateSchema["locale"]) {
  const interval = draft.preset === "interval";
  return {
    name: draft.name.trim().split(/\s+/).join(" "),
    instruction: draft.instruction.trim(),
    recurrence: draft.preset,
    time_of_day: interval ? null : draft.time,
    weekdays: draft.preset === "weekly" ? [...draft.days].sort((a, b) => a - b) : null,
    interval_minutes: interval ? draftMinutes(draft) : null,
    run_date: draft.preset === "once" ? draft.date : null,
    time_zone: draft.timeZone,
    locale,
    auto_approve: normalizeGrants(draft.grants),
  } satisfies AgentScheduleCreateSchema;
}

/** The create body for a valid draft; only a real model choice is sent. */
export function draftPayload(
  draft: ScheduleDraft,
  locale: AgentScheduleCreateSchema["locale"],
): AgentScheduleCreateSchema {
  const base = basePayload(draft, locale);
  return draft.chatEndpointId === null ? base : { ...base, chat_endpoint_id: draft.chatEndpointId };
}

/**
 * The PATCH body for an edited schedule: the whole draft, without the
 * instruction when it is unchanged (a longer one saved under a higher limit
 * stays as it is), and the model only when it changed (null returns to the
 * schedule slot).
 */
export function updatePayload(
  draft: ScheduleDraft,
  locale: AgentScheduleCreateSchema["locale"],
  saved: AgentScheduleSchema,
): AgentScheduleUpdateSchema {
  const { instruction, ...rest } = basePayload(draft, locale);
  const body: AgentScheduleUpdateSchema = instructionChanged(draft, saved.instruction)
    ? { ...rest, instruction }
    : rest;
  return draft.chatEndpointId === (saved.chat_endpoint_id ?? null)
    ? body
    : { ...body, chat_endpoint_id: draft.chatEndpointId };
}

/** Whether the draft differs from where it started, so closing must ask. */
export function isDraftDirty(draft: ScheduleDraft, initial: ScheduleDraft): boolean {
  const normal = (value: ScheduleDraft) =>
    JSON.stringify({ ...value, days: [...value.days].sort((a, b) => a - b) });
  return normal(draft) !== normal(initial);
}

// --- List --------------------------------------------------------------------

/** Soonest next run first; paused schedules last, alphabetically. */
export function sortSchedules<T extends AgentScheduleSchema>(schedules: readonly T[]): T[] {
  const time = (schedule: T) =>
    schedule.next_run_at ? new Date(schedule.next_run_at).getTime() : Number.POSITIVE_INFINITY;
  return [...schedules].sort((a, b) => {
    if (a.enabled !== b.enabled) {
      return a.enabled ? -1 : 1;
    }
    if (a.enabled) {
      const delta = time(a) - time(b);
      if (delta !== 0) {
        return delta;
      }
    }
    return a.name.localeCompare(b.name);
  });
}

export type RunState = "never" | "running" | "done" | "waiting" | "failed" | "cancelled";

/** What a schedule's last firing came to; a Run now not yet started counts as running. */
export function lastRunState(schedule: AgentScheduleSchema): RunState {
  if (schedule.run_now_requested_at !== null) {
    return "running";
  }
  return runState(schedule.last_run?.status ?? null);
}

/** A firing's status as the list and the detail page word it. */
export function runState(status: string | null): RunState {
  switch (status) {
    case null:
      return "never";
    case "running":
      return "running";
    case "waiting":
      return "waiting";
    case "completed":
      return "done";
    case "cancelled":
      return "cancelled";
    default:
      return "failed";
  }
}

/** Whether a run of this schedule is under way or about to start. */
export function isRunActive(schedule: AgentScheduleSchema): boolean {
  return lastRunState(schedule) === "running";
}
