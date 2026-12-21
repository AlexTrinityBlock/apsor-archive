// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { translate, translatePlural, type Locale } from "../i18n";
import type { Timing } from "./schedule-rules";
import {
  failureReason,
  formatClock,
  formatDate,
  formatDays,
  previewText,
  recurrenceSummary,
  recurrenceText,
  type ScheduleCopy,
} from "./schedule-text";

const NOW = new Date("2026-12-20T06:00:00Z");

function copy(locale: Locale): ScheduleCopy {
  return {
    locale,
    t: (key, vars) => translate(locale, key, vars),
    tp: (key, count, vars) => translatePlural(locale, key, count, vars),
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

describe("recurrenceText", () => {
  test("words each preset plainly, never as cron", () => {
    const en = copy("en");
    expect(recurrenceText(timing({}), en)).toBe(`Every day at ${formatClock("08:00", "en")}`);
    expect(recurrenceText(timing({ preset: "weekdays" }), en)).toBe(
      `Every weekday at ${formatClock("08:00", "en")}`,
    );
    expect(recurrenceText(timing({ preset: "weekly", days: [5, 1] }), en)).toBe(
      `Every ${formatDays([1, 5], "en")} at ${formatClock("08:00", "en")}`,
    );
    expect(recurrenceText(timing({ preset: "interval", minutes: 15 }), en)).toBe("Every 15 minutes");
    expect(recurrenceText(timing({ preset: "once", date: "2026-12-22" }), en)).toBe(
      `Once on ${formatDate("2026-12-22", "en")} at ${formatClock("08:00", "en")}`,
    );
    expect(recurrenceText(timing({ preset: "interval", minutes: 60 }), en)).toBe("Every hour");
    expect(recurrenceText(timing({ preset: "interval", minutes: 180 }), en)).toBe("Every 3 hours");
  });

  test("weekly on Monday to Friday reads as every weekday, all seven as every day", () => {
    const en = copy("en");
    expect(recurrenceText(timing({ preset: "weekly", days: [1, 2, 3, 4, 5] }), en)).toContain("weekday");
    expect(recurrenceText(timing({ preset: "weekly", days: [1, 2, 3, 4, 5, 6, 7] }), en)).toContain(
      "Every day",
    );
  });

  test("Chinese uses the locale's weekday names", () => {
    expect(recurrenceText(timing({ preset: "weekly", days: [1, 3] }), copy("zh-TW"))).toContain("週一");
    expect(recurrenceText(timing({ preset: "weekly", days: [1, 3] }), copy("zh-CN"))).toContain("周一");
    expect(recurrenceText(timing({ preset: "interval", minutes: 30 }), copy("zh-TW"))).toBe("每 30 分鐘");
  });
});

describe("recurrenceSummary", () => {
  test("adds the zone only when it differs from the browser's", () => {
    const en = copy("en");
    expect(recurrenceSummary(timing({}), en, "Asia/Taipei")).not.toContain("Asia/Taipei");
    expect(recurrenceSummary(timing({}), en, "Europe/London")).toContain("(Asia/Taipei)");
    expect(
      recurrenceSummary(timing({ preset: "interval", minutes: 30 }), en, "Europe/London"),
    ).toBe("Every 30 minutes");
  });
});

describe("previewText", () => {
  test("states the rule and its next run", () => {
    const preview = previewText(timing({}), NOW, copy("en"), "Asia/Taipei");
    expect(preview?.main.startsWith(`Every day at ${formatClock("08:00", "en")}. Next run: `)).toBe(true);
    expect(preview?.main).toContain("21");
    expect(preview?.local).toBeNull();
  });

  test("adds the browser's time when the schedule's zone differs", () => {
    const preview = previewText(timing({}), NOW, copy("en"), "Europe/London");
    expect(preview?.local?.startsWith("That is ")).toBe(true);
    expect(preview?.local).toContain("your time.");
  });

  test("an interval has no zone line", () => {
    const preview = previewText(timing({ preset: "interval", minutes: 120 }), NOW, copy("en"), "Europe/London");
    expect(preview?.main.startsWith("Every 2 hours. Next run: ")).toBe(true);
    expect(preview?.local).toBeNull();
  });

  test("no preview for a rule that never runs", () => {
    expect(previewText(timing({ preset: "weekly", days: [] }), NOW, copy("en"), "Asia/Taipei")).toBeNull();
  });
});

describe("failureReason", () => {
  test("puts the cause in plain words", () => {
    const { t } = copy("en");
    expect(failureReason("provider_timeout", t)).toBe("Your AI provider didn't respond.");
    expect(failureReason("google_reconnect_needed", t)).toBe("Google needs reconnecting in Connectors.");
    expect(failureReason("something_else", t)).toBe("Something went wrong during this run.");
  });
});
