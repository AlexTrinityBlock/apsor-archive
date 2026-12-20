// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type {
  AgentApprovalSchema,
  AgentEntrySchema,
  AgentScheduleSchema,
} from "../generated-apis-types/schemas";
import {
  expiredApprovalKey,
  isScheduleAutoApproved,
  isScheduleEntry,
  readScheduleMark,
  readScheduleNotice,
  scheduleDividerKey,
  scheduleFailureKey,
  schedulesByConversation,
} from "./schedule";

function entry(kind: string, data: unknown): AgentEntrySchema {
  return { id: 1, kind, data, created_at: "2026-12-20T00:00:00Z" } as unknown as AgentEntrySchema;
}

const MARK = {
  schedule_id: 7,
  name: "Morning brief",
  scheduled_for: "2026-12-21T00:00:00+00:00",
  time_zone: "Asia/Taipei",
  manual: false,
  merged_count: 0,
  expired_run_id: null,
  expired_approval_ids: [],
};

describe("schedule dividers", () => {
  test("a pi.user entry with data.schedule is a firing, not a message", () => {
    expect(isScheduleEntry(entry("pi.user", { schedule: MARK }))).toBe(true);
    expect(isScheduleEntry(entry("pi.user", {}))).toBe(false);
    expect(isScheduleEntry(entry("pi.user", { schedule: "x" }))).toBe(false);
    expect(isScheduleEntry(entry("pi.assistant", { schedule: MARK }))).toBe(false);
  });

  test("reads the divider fields", () => {
    expect(
      readScheduleMark(
        entry("pi.user", {
          schedule: { ...MARK, merged_count: 3, expired_run_id: 4, expired_approval_ids: [11, "x", 12] },
        }),
      ),
    ).toEqual({
      scheduleId: 7,
      name: "Morning brief",
      scheduledFor: "2026-12-21T00:00:00+00:00",
      manual: false,
      mergedCount: 3,
      expiredApprovalIds: [11, 12],
    });
  });

  test("tolerates missing fields", () => {
    expect(readScheduleMark(entry("pi.user", { schedule: {} }))).toEqual({
      scheduleId: null,
      name: "",
      scheduledFor: null,
      manual: false,
      mergedCount: 0,
      expiredApprovalIds: [],
    });
  });

  test("picks the divider copy", () => {
    const mark = (patch: object) => readScheduleMark(entry("pi.user", { schedule: { ...MARK, ...patch } }))!;
    expect(scheduleDividerKey(mark({}))).toBe("scheduled");
    expect(scheduleDividerKey(mark({ merged_count: 2 }))).toBe("merged");
    expect(scheduleDividerKey(mark({ manual: true, merged_count: 2 }))).toBe("manual");
  });
});

describe("schedule failure notices", () => {
  test("reads the failed firing and ignores other notices", () => {
    const notice = readScheduleNotice(
      entry("ui.notice", { reason: "schedule_failed", error_code: "usage_limit_exceeded", schedule: MARK }),
    );
    expect(notice?.errorCode).toBe("usage_limit_exceeded");
    expect(notice?.mark?.name).toBe("Morning brief");
    expect(readScheduleNotice(entry("ui.notice", { reason: "wakeup_failed" }))).toBeNull();
    expect(readScheduleNotice(entry("pi.user", { reason: "schedule_failed" }))).toBeNull();
  });

  test("maps the reason to plain words", () => {
    expect(scheduleFailureKey("usage_limit_exceeded")).toBe("core.errors.usage_limit_exceeded");
    expect(scheduleFailureKey("provider_timeout")).toBe("schedules.fail.provider");
    expect(scheduleFailureKey(null)).toBe("schedules.fail.generic");
  });
});

describe("approvals and Google actions", () => {
  const approval = (status: string, reason: string | null) =>
    ({ status, expired_reason: reason }) as unknown as AgentApprovalSchema;

  test("an expired approval says why, only for a schedule's reasons", () => {
    expect(expiredApprovalKey(approval("expired", "newer_run"))).toBe("chat.approval.expiredByRun");
    expect(expiredApprovalKey(approval("expired", "schedule_deleted"))).toBe("chat.approval.expiredByDelete");
    expect(expiredApprovalKey(approval("expired", null))).toBeNull();
    expect(expiredApprovalKey(approval("pending", "newer_run"))).toBeNull();
  });

  test("marks a Google call the schedule ran without asking", () => {
    expect(isScheduleAutoApproved({ tool: "gmail_send", auto_approved: "schedule" })).toBe(true);
    expect(isScheduleAutoApproved({ tool: "gmail_send" })).toBe(false);
    expect(isScheduleAutoApproved(null)).toBe(false);
  });

  test("finds schedules by their conversation", () => {
    const map = schedulesByConversation([
      { id: 1, conversation_id: 40 },
      { id: 2, conversation_id: null },
    ] as unknown as AgentScheduleSchema[]);
    expect(map.get(40)?.id).toBe(1);
    expect(map.size).toBe(1);
  });
});
