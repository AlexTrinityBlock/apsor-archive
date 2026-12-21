/**
 * Plain-language schedule copy: the recurrence summary shared by the list,
 * the detail page, and the form preview, and the run times they show.
 * Weekday names and lists come from `Intl`, never the string table.
 */
import type { Locale, Translate, TranslatePlural, TranslationKey } from "../i18n";
import { scheduleFailureKind } from "../../lib/schedule-failure";
import {
  firstDayOfWeek,
  nextRunPreview,
  parseClock,
  parseDate,
  weekdayOrder,
  type RunState,
  type Timing,
} from "./schedule-rules";

/** The translator and locale the copy is written with. */
export interface ScheduleCopy {
  readonly t: Translate;
  readonly tp: TranslatePlural;
  readonly locale: Locale;
}

const WORKDAYS = [1, 2, 3, 4, 5];

/** A local `HH:MM` as the locale writes a time of day (12- or 24-hour). */
export function formatClock(time: string, locale: Locale): string {
  const clock = parseClock(time);
  if (clock === null) {
    return time;
  }
  return new Intl.DateTimeFormat(locale, {
    hour: "numeric",
    minute: "2-digit",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(2024, 0, 1, clock.hour, clock.minute)));
}

/** A local `YYYY-MM-DD` as the locale writes a date ("Tue 22 Dec 2026"). */
export function formatDate(value: string, locale: Locale): string {
  const date = parseDate(value);
  if (date === null) {
    return value;
  }
  return new Intl.DateTimeFormat(locale, {
    weekday: "short",
    year: "numeric",
    month: "short",
    day: "numeric",
    timeZone: "UTC",
  }).format(new Date(Date.UTC(date.year, date.month - 1, date.day)));
}

/** The short name of an ISO weekday (`Mon`, `週一`, `周一`). */
export function weekdayName(isoWeekday: number, locale: Locale): string {
  // 1 January 2024 was a Monday, so ISO day N is January N.
  return new Intl.DateTimeFormat(locale, { weekday: "short", timeZone: "UTC" }).format(
    new Date(Date.UTC(2024, 0, isoWeekday)),
  );
}

/** Chosen days in the locale's week order, joined the locale's way. */
export function formatDays(days: readonly number[], locale: Locale): string {
  const order = weekdayOrder(firstDayOfWeek(locale));
  const names = order.filter((day) => days.includes(day)).map((day) => weekdayName(day, locale));
  return new Intl.ListFormat(locale, { style: "narrow", type: "conjunction" }).format(names);
}

function sameDays(days: readonly number[], expected: readonly number[]): boolean {
  return days.length === expected.length && expected.every((day) => days.includes(day));
}

/** The rule in words, without the time zone: "Every weekday at 08:00". */
export function recurrenceText(timing: Timing, copy: ScheduleCopy): string {
  const { t, tp, locale } = copy;
  if (timing.preset === "interval") {
    const minutes = timing.minutes ?? 0;
    return minutes % 60 === 0 && minutes > 0
      ? tp("schedules.recurrence.hours", minutes / 60)
      : tp("schedules.recurrence.minutes", minutes);
  }
  const time = formatClock(timing.time, locale);
  if (timing.preset === "once") {
    return t("schedules.recurrence.once", { date: formatDate(timing.date, locale), time });
  }
  if (timing.preset === "weekly") {
    if (sameDays(timing.days, [1, 2, 3, 4, 5, 6, 7])) {
      return t("schedules.recurrence.daily", { time });
    }
    if (sameDays(timing.days, WORKDAYS)) {
      return t("schedules.recurrence.weekdays", { time });
    }
    return t("schedules.recurrence.weekly", { days: formatDays(timing.days, locale), time });
  }
  return timing.preset === "weekdays"
    ? t("schedules.recurrence.weekdays", { time })
    : t("schedules.recurrence.daily", { time });
}

/**
 * The rule in words, with the time zone appended only when it differs from
 * the browser's (an interval has no wall-clock times, so never).
 */
export function recurrenceSummary(timing: Timing, copy: ScheduleCopy, browserZone: string): string {
  const summary = recurrenceText(timing, copy);
  if (timing.preset === "interval" || timing.timeZone === browserZone) {
    return summary;
  }
  return copy.t("schedules.recurrence.zone", { summary, zone: timing.timeZone });
}

/** A run time as "Mon 21 Dec, 08:00" in `timeZone` (the browser's by default). */
export function formatRunTime(at: Date | string, locale: Locale, timeZone?: string): string {
  const date = at instanceof Date ? at : new Date(at);
  if (Number.isNaN(date.getTime())) {
    return "—";
  }
  return new Intl.DateTimeFormat(locale, {
    weekday: "short",
    day: "numeric",
    month: "short",
    hour: "numeric",
    minute: "2-digit",
    timeZone,
  }).format(date);
}

export interface PreviewText {
  readonly main: string;
  /** The same next run in the browser's zone, when the schedule's differs. */
  readonly local: string | null;
}

/** "Runs every weekday at 08:00. Next run: Mon 21 Dec, 08:00." for the live preview. */
export function previewText(
  timing: Timing,
  now: Date,
  copy: ScheduleCopy,
  browserZone: string,
): PreviewText | null {
  const next = nextRunPreview(timing, now);
  if (next === null) {
    return null;
  }
  const zoned = timing.preset !== "interval" && timing.timeZone !== browserZone;
  const main = copy.t("schedules.form.preview", {
    summary: recurrenceText(timing, copy),
    time: formatRunTime(next, copy.locale, zoned ? timing.timeZone : undefined),
  });
  const local = zoned
    ? copy.t("schedules.form.previewLocal", { time: formatRunTime(next, copy.locale) })
    : null;
  return { main, local };
}

export const RUN_STATE_KEYS: Readonly<Record<RunState, TranslationKey>> = {
  never: "schedules.status.never",
  running: "schedules.status.running",
  done: "schedules.status.done",
  waiting: "schedules.status.waiting",
  failed: "schedules.status.failed",
  cancelled: "schedules.status.cancelled",
};

const FAILURE_KEYS = {
  provider: "schedules.fail.provider",
  google: "schedules.fail.google",
  usage: "core.errors.usage_limit_exceeded",
  generic: "schedules.fail.generic",
} as const satisfies Readonly<Record<string, TranslationKey>>;

/** Why a run failed, in plain words. */
export function failureReason(errorCode: string | null, t: Translate): string {
  return t(FAILURE_KEYS[scheduleFailureKind(errorCode)]);
}
