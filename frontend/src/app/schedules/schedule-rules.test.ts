// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentScheduleSchema } from "../generated-apis-types/schemas";
import {
  DEFAULT_INSTRUCTION_MAX_CHARS,
  costWarningMinutes,
  draftFromSchedule,
  draftMinutes,
  draftPayload,
  normalizeGrants,
  firstInvalidField,
  instructionChanged,
  instructionCounterFrom,
  isDraftDirty,
  lastRunState,
  needsCostConfirm,
  newDraft,
  nextRunPreview,
  runsPerDay,
  savedOverLimit,
  sortSchedules,
  updatePayload,
  validateDraft,
  weekdayOrder,
  zonedParts,
  zonedToUtc,
  type ScheduleDraft,
  type Timing,
} from "./schedule-rules";

// Sunday 20 December 2026, 06:00 UTC (14:00 in Taipei).
const NOW = new Date("2026-12-20T06:00:00Z");

function draft(patch: Partial<ScheduleDraft> = {}): ScheduleDraft {
  return {
    ...newDraft(NOW, "Asia/Taipei"),
    name: "Morning brief",
    instruction: "Summarise unread mail.",
    ...patch,
  };
}

function schedule(patch: Partial<AgentScheduleSchema> = {}): AgentScheduleSchema {
  return {
    id: 1,
    name: "Morning brief",
    instruction: "Summarise unread mail.",
    recurrence: "daily",
    time_of_day: "08:00:00",
    weekdays: null,
    interval_minutes: null,
    run_date: null,
    time_zone: "Asia/Taipei",
    locale: "en",
    enabled: true,
    auto_approve: [],
    conversation_id: null,
    next_run_at: null,
    run_now_requested_at: null,
    last_run: null,
    created_at: "2026-12-01T00:00:00Z",
    updated_at: "2026-12-01T00:00:00Z",
    ...patch,
  };
}

function timing(patch: Partial<Timing>): Timing {
  return {
    preset: "daily",
    time: "08:00",
    days: [],
    minutes: null,
    date: "",
    timeZone: "Asia/Taipei",
    ...patch,
  };
}

describe("time zones", () => {
  test("reads the wall clock and weekday in a zone", () => {
    const parts = zonedParts(NOW, "Asia/Taipei");
    expect([parts.year, parts.month, parts.day, parts.hour, parts.minute]).toEqual([2026, 12, 20, 14, 0]);
    expect(parts.isoWeekday).toBe(7);
  });

  test("turns a wall-clock time back into an instant, across daylight saving", () => {
    expect(zonedToUtc(2026, 12, 21, 8, 0, "Asia/Taipei").toISOString()).toBe("2026-12-21T00:00:00.000Z");
    expect(zonedToUtc(2026, 7, 1, 8, 0, "Europe/London").toISOString()).toBe("2026-07-01T07:00:00.000Z");
    expect(zonedToUtc(2026, 1, 1, 8, 0, "Europe/London").toISOString()).toBe("2026-01-01T08:00:00.000Z");
  });
});

describe("nextRunPreview", () => {
  test("daily runs tomorrow once today's time has passed", () => {
    expect(nextRunPreview(timing({}), NOW)?.toISOString()).toBe("2026-12-21T00:00:00.000Z");
    expect(nextRunPreview(timing({ time: "20:30" }), NOW)?.toISOString()).toBe(
      "2026-12-20T12:30:00.000Z",
    );
  });

  test("weekdays skip the weekend and weekly takes the chosen days", () => {
    // Sunday now: the next weekday is Monday.
    expect(nextRunPreview(timing({ preset: "weekdays", time: "20:00" }), NOW)?.toISOString()).toBe(
      "2026-12-21T12:00:00.000Z",
    );
    expect(nextRunPreview(timing({ preset: "weekly", days: [3, 5] }), NOW)?.toISOString()).toBe(
      "2026-12-23T00:00:00.000Z",
    );
    expect(nextRunPreview(timing({ preset: "weekly", days: [] }), NOW)).toBeNull();
  });

  test("an interval counts from now", () => {
    expect(nextRunPreview(timing({ preset: "interval", minutes: 90 }), NOW)?.toISOString()).toBe(
      "2026-12-20T07:30:00.000Z",
    );
  });

  test("an unknown zone or a missing time has no preview", () => {
    expect(nextRunPreview(timing({ timeZone: "Mars/Olympus" }), NOW)).toBeNull();
    expect(nextRunPreview(timing({ time: "" }), NOW)).toBeNull();
  });
});

describe("validateDraft", () => {
  test("a complete draft has no errors", () => {
    expect(validateDraft(draft())).toEqual({});
  });

  test("names, instructions, times, and weekly days are required", () => {
    const errors = validateDraft(draft({ name: "  ", instruction: "", preset: "weekly", days: [], time: "" }));
    expect(errors).toEqual({
      name: "nameRequired",
      instruction: "instructionRequired",
      time: "timeRequired",
      days: "daysRequired",
    });
    expect(firstInvalidField(errors)).toBe("name");
  });

  test("an interval is a whole number from 5 minutes to 24 hours", () => {
    const interval = (every: string, unit: "minutes" | "hours" = "minutes") =>
      validateDraft(draft({ preset: "interval", every, unit })).every;
    expect(interval("4")).toBe("intervalMin");
    expect(interval("0", "hours")).toBe("intervalMin");
    expect(interval("5")).toBeUndefined();
    expect(interval("24", "hours")).toBeUndefined();
    expect(interval("25", "hours")).toBe("intervalMax");
    expect(interval("1.5", "hours")).toBe("wholeNumber");
    expect(interval("")).toBe("wholeNumber");
    expect(firstInvalidField({ every: "intervalMin" })).toBe("every");
  });

  test("an interval schedule does not need a time", () => {
    expect(validateDraft(draft({ preset: "interval", every: "2", unit: "hours", time: "" }))).toEqual({});
    expect(draftMinutes(draft({ preset: "interval", every: "2", unit: "hours" }))).toBe(120);
  });
});

describe("short-interval cost", () => {
  test("warns from 5 to 29 minutes", () => {
    expect(costWarningMinutes(draft({ preset: "interval", every: "5", unit: "minutes" }))).toBe(5);
    expect(costWarningMinutes(draft({ preset: "interval", every: "29", unit: "minutes" }))).toBe(29);
    expect(costWarningMinutes(draft({ preset: "interval", every: "30", unit: "minutes" }))).toBeNull();
    expect(costWarningMinutes(draft({ preset: "interval", every: "4", unit: "minutes" }))).toBeNull();
    expect(costWarningMinutes(draft({ preset: "interval", every: "1", unit: "hours" }))).toBeNull();
    expect(runsPerDay(15)).toBe(96);
  });

  test("asks on save only for a new or changed short interval", () => {
    const short = draft({ preset: "interval", every: "15", unit: "minutes" });
    expect(needsCostConfirm(short, null)).toBe(true);
    expect(needsCostConfirm(short, schedule())).toBe(true);
    expect(
      needsCostConfirm(short, schedule({ recurrence: "interval", time_of_day: null, interval_minutes: 20 })),
    ).toBe(true);
    // Renaming a schedule that already runs every 15 minutes does not ask again.
    expect(
      needsCostConfirm(
        { ...short, name: "Renamed" },
        schedule({ recurrence: "interval", time_of_day: null, interval_minutes: 15 }),
      ),
    ).toBe(false);
    expect(needsCostConfirm(draft({ preset: "interval", every: "30", unit: "minutes" }), null)).toBe(false);
  });
});

describe("the instruction limit", () => {
  test("a new instruction over the stored limit is an error; at the limit it is not", () => {
    const limit = { max: 1000, saved: null };
    expect(validateDraft(draft({ instruction: "x".repeat(1000) }), undefined, limit)).toEqual({});
    expect(validateDraft(draft({ instruction: "x".repeat(1001) }), undefined, limit)).toEqual({
      instruction: "instructionTooLong",
    });
    // Surrounding spaces are trimmed before saving, so they do not count.
    expect(validateDraft(draft({ instruction: ` ${"x".repeat(1000)} ` }), undefined, limit)).toEqual({});
    // Without a limit only the server checks the length.
    expect(validateDraft(draft({ instruction: "x".repeat(200_000) }))).toEqual({});
  });

  test("a saved instruction over a lowered limit stays editable until it changes", () => {
    const long = "y".repeat(5000);
    const limit = { max: 2000, saved: long };
    expect(savedOverLimit(limit)).toBe(true);
    expect(savedOverLimit({ max: 2000, saved: "short" })).toBe(false);
    expect(savedOverLimit({ max: 2000, saved: null })).toBe(false);
    expect(validateDraft(draft({ instruction: long, name: "Renamed" }), undefined, limit)).toEqual({});
    expect(validateDraft(draft({ instruction: `${long}!` }), undefined, limit)).toEqual({
      instruction: "instructionTooLong",
    });
    expect(validateDraft(draft({ instruction: "Shorter." }), undefined, limit)).toEqual({});
  });

  test("an update sends the instruction only when it changed", () => {
    const saved = schedule({ instruction: "Summarise unread mail." });
    const same = updatePayload(draft({ name: "Renamed", instruction: " Summarise unread mail. " }), "en", saved);
    expect("instruction" in same).toBe(false);
    expect(same.name).toBe("Renamed");
    const changed = updatePayload(draft({ instruction: "Read the calendar." }), "en", saved);
    expect(changed.instruction).toBe("Read the calendar.");
    expect(instructionChanged(draft(), null)).toBe(true);
    expect(instructionChanged(draft(), "Summarise unread mail.")).toBe(false);
  });

  test("the counter appears near the limit", () => {
    expect(DEFAULT_INSTRUCTION_MAX_CHARS).toBe(10_000);
    expect(instructionCounterFrom(10_000)).toBe(9000);
    expect(instructionCounterFrom(1000)).toBe(900);
  });
});

describe("payload and drafts", () => {
  test("the model is sent on create only when chosen, and on update only when changed", () => {
    expect("chat_endpoint_id" in draftPayload(draft(), "en")).toBe(false);
    expect(draftPayload(draft({ chatEndpointId: 7 }), "en").chat_endpoint_id).toBe(7);
    expect(draftFromSchedule(schedule({ chat_endpoint_id: 7 }), NOW).chatEndpointId).toBe(7);
    expect(draftFromSchedule(schedule(), NOW).chatEndpointId).toBeNull();

    const chosen = schedule({ chat_endpoint_id: 7 });
    const unchanged = updatePayload(draftFromSchedule(chosen, NOW), "en", chosen);
    expect("chat_endpoint_id" in unchanged).toBe(false);
    const cleared = updatePayload({ ...draftFromSchedule(chosen, NOW), chatEndpointId: null }, "en", chosen);
    expect(cleared.chat_endpoint_id).toBeNull();
    const picked = updatePayload({ ...draftFromSchedule(schedule(), NOW), chatEndpointId: 3 }, "en", schedule());
    expect(picked.chat_endpoint_id).toBe(3);
  });

  test("sends every timing field, null when the preset does not use it", () => {
    expect(draftPayload(draft({ name: "  Morning   brief " }), "zh-TW")).toEqual({
      name: "Morning brief",
      instruction: "Summarise unread mail.",
      recurrence: "daily",
      time_of_day: "08:00",
      weekdays: null,
      interval_minutes: null,
      run_date: null,
      time_zone: "Asia/Taipei",
      locale: "zh-TW",
      auto_approve: [],
    });
    const weekly = draftPayload(draft({ preset: "weekly", days: [5, 1, 3] }), "en");
    expect(weekly.weekdays).toEqual([1, 3, 5]);
    const interval = draftPayload(draft({ preset: "interval", every: "2", unit: "hours" }), "en");
    expect([interval.time_of_day, interval.weekdays, interval.interval_minutes]).toEqual([null, null, 120]);
  });

  test("grants travel in a fixed order and open from the schedule", () => {
    const payload = draftPayload(draft({ grants: ["calendar_delete_event", "gmail_send"] }), "en");
    expect(payload.auto_approve).toEqual(["gmail_send", "calendar_delete_event"]);
    expect(newDraft(NOW, "Asia/Taipei").grants).toEqual([]);
    const opened = draftFromSchedule(schedule({ auto_approve: ["gmail_trash"] }), NOW);
    expect(opened.grants).toEqual(["gmail_trash"]);
    expect(normalizeGrants(["x", "gmail_trash", "gmail_send", "gmail_send"])).toEqual([
      "gmail_send",
      "gmail_trash",
    ]);
  });

  test("a new draft pre-checks today in the zone", () => {
    expect(newDraft(NOW, "Asia/Taipei").days).toEqual([7]);
    expect(newDraft(NOW, "Asia/Taipei").preset).toBe("daily");
  });

  test("an existing schedule opens with its own values", () => {
    const opened = draftFromSchedule(
      schedule({ recurrence: "interval", time_of_day: null, interval_minutes: 120 }),
      NOW,
    );
    expect([opened.every, opened.unit, opened.preset]).toEqual(["2", "hours", "interval"]);
    const minutes = draftFromSchedule(
      schedule({ recurrence: "interval", time_of_day: null, interval_minutes: 45 }),
      NOW,
    );
    expect([minutes.every, minutes.unit]).toEqual(["45", "minutes"]);
    const weekly = draftFromSchedule(schedule({ recurrence: "weekly", weekdays: [2, 4] }), NOW);
    expect([weekly.time, weekly.days]).toEqual(["08:00", [2, 4]]);
  });

  test("dirty only when something changed", () => {
    const start = draft();
    expect(isDraftDirty({ ...start }, start)).toBe(false);
    expect(isDraftDirty({ ...start, days: [...start.days] }, start)).toBe(false);
    expect(isDraftDirty({ ...start, name: "Other" }, start)).toBe(true);
  });
});

describe("list", () => {
  test("soonest next run first, paused last and alphabetical", () => {
    const sorted = sortSchedules([
      schedule({ id: 1, name: "Zeta", enabled: false }),
      schedule({ id: 2, name: "Later", next_run_at: "2026-12-22T00:00:00Z" }),
      schedule({ id: 3, name: "Alpha", enabled: false }),
      schedule({ id: 4, name: "Soon", next_run_at: "2026-12-21T00:00:00Z" }),
    ]);
    expect(sorted.map((item) => item.id)).toEqual([4, 2, 3, 1]);
  });

  test("the last run's state, with a pending Run now as running", () => {
    const run = (status: "running" | "waiting" | "completed" | "failed" | "cancelled") =>
      lastRunState(
        schedule({
          last_run: {
            at: "2026-12-20T00:00:00Z",
            scheduled_for: "2026-12-20T00:00:00Z",
            status,
            error_code: null,
            entry_id: 9,
            conversation_id: 3,
            run_id: 4,
            manual: false,
            merged_count: 0,
          },
        }),
      );
    expect(lastRunState(schedule())).toBe("never");
    expect(run("completed")).toBe("done");
    expect(run("waiting")).toBe("waiting");
    expect(run("failed")).toBe("failed");
    expect(run("cancelled")).toBe("cancelled");
    expect(lastRunState(schedule({ run_now_requested_at: "2026-12-20T00:00:00Z" }))).toBe("running");
  });

  test("weekday order starts from the locale's first day", () => {
    expect(weekdayOrder(1)).toEqual([1, 2, 3, 4, 5, 6, 7]);
    expect(weekdayOrder(7)).toEqual([7, 1, 2, 3, 4, 5, 6]);
  });
});

describe("one-time schedules", () => {
  test("a new draft offers tomorrow in the schedule's zone", () => {
    expect(newDraft(NOW, "Asia/Taipei").date).toBe("2026-12-21");
  });

  test("runs once at the local date and time, and not after it", () => {
    const once = timing({ preset: "once", date: "2026-12-21", time: "09:00" });
    expect(nextRunPreview(once, NOW)?.toISOString()).toBe("2026-12-21T01:00:00.000Z");
    expect(nextRunPreview({ ...once, date: "2026-12-20", time: "13:00" }, NOW)).toBeNull();
    expect(nextRunPreview({ ...once, date: "2026-02-30" }, NOW)).toBeNull();
  });

  test("asks for a date, and for a later time once it has passed", () => {
    expect(validateDraft(draft({ preset: "once", date: "" }))).toEqual({ date: "dateRequired" });
    expect(validateDraft(draft({ preset: "once", date: "2026-12-20", time: "13:00" }), NOW)).toEqual({
      date: "datePast",
    });
    expect(validateDraft(draft({ preset: "once", date: "2026-12-20", time: "13:00" }))).toEqual({});
    expect(validateDraft(draft({ preset: "once", date: "2026-12-20", time: "15:00" }), NOW)).toEqual({});
  });

  test("sends the date and time, and no other timing field", () => {
    const payload = draftPayload(draft({ preset: "once", date: "2026-12-21", time: "09:30" }), "en");
    expect(payload).toMatchObject({
      recurrence: "once",
      run_date: "2026-12-21",
      time_of_day: "09:30",
      weekdays: null,
      interval_minutes: null,
    });
  });

  test("a saved one-time schedule opens with its date", () => {
    const opened = draftFromSchedule(schedule({ recurrence: "once", run_date: "2026-12-25" }), NOW);
    expect(opened.preset).toBe("once");
    expect(opened.date).toBe("2026-12-25");
  });
});
