// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import { isScheduleApproval, readScheduleRequest } from "./schedule-approval";

const SIDE = {
  name: "AI news",
  instruction: "Collect today's news.",
  recurrence: "weekly",
  recurrence_text: "every week on Monday at 15:00",
  time_of_day: "15:00",
  weekdays: [1],
  interval_minutes: null,
  run_date: null,
  time_zone: "Europe/Berlin",
  enabled: true,
  next_run_at: "2026-12-21T14:00:00+00:00",
  auto_approve: [],
};

function approval(preview: Record<string, unknown>): AgentApprovalSchema {
  return {
    id: 7,
    conversation_id: 1,
    run_id: 2,
    tool_call_id: "c1",
    tool_name: "manage_schedule",
    status: "pending",
    arguments: {},
    preview,
    requested_at: "2026-12-20T10:00:00Z",
  } as unknown as AgentApprovalSchema;
}

describe("readScheduleRequest", () => {
  test("reads a create request with every requested grant in order", () => {
    const request = readScheduleRequest(
      approval({
        action: "create",
        schedule: SIDE,
        before: null,
        requested_grants: ["calendar_delete_event", "gmail_send", "unknown"],
      }),
    );
    expect(request?.action).toBe("create");
    expect(request?.before).toBeNull();
    expect(request?.after.preset).toBe("weekly");
    expect(request?.after.days).toEqual([1]);
    expect(request?.after.time).toBe("15:00");
    expect(request?.requested).toEqual(["gmail_send", "calendar_delete_event"]);
  });

  test("reads both sides of an update", () => {
    const request = readScheduleRequest(
      approval({
        action: "update",
        schedule_id: 3,
        schedule: { ...SIDE, time_of_day: "16:00" },
        before: SIDE,
        requested_grants: [],
      }),
    );
    expect(request?.action).toBe("update");
    expect(request?.scheduleId).toBe(3);
    expect(request?.before?.time).toBe("15:00");
    expect(request?.after.time).toBe("16:00");
  });

  test("is null without a schedule", () => {
    expect(readScheduleRequest(approval({}))).toBeNull();
  });

  test("routes by the tool name", () => {
    expect(isScheduleApproval(approval({}))).toBe(true);
    expect(isScheduleApproval({ ...approval({}), tool_name: "gmail_send" })).toBe(false);
  });
});
