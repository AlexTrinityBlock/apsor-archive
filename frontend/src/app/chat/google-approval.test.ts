// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentApprovalSchema } from "../generated-apis-types/schemas";
import { eventRows, isGoogleApproval, readGooglePreview } from "./google-approval";

function approval(toolName: string, preview: Record<string, unknown>): AgentApprovalSchema {
  return {
    id: 7,
    tool_name: toolName,
    tool_call_id: "call-7",
    preview,
    requested_at: "2026-12-19T10:00:00Z",
  } as unknown as AgentApprovalSchema;
}

describe("isGoogleApproval", () => {
  test("matches the google_action mode only", () => {
    expect(isGoogleApproval(approval("gmail_send", { mode: "google_action" }))).toBe(true);
    expect(isGoogleApproval(approval("save_memory", { mode: "save" }))).toBe(false);
  });
});

describe("readGooglePreview", () => {
  test("reads a reply with its original message", () => {
    const preview = readGooglePreview(
      approval("gmail_send", {
        mode: "google_action",
        action: "gmail_send",
        send_mode: "reply",
        to: ["a@example.com"],
        cc: [],
        subject: null,
        body: "Thanks!",
        body_chars: 7,
        body_truncated: false,
        original: { id: "m1", from: "a@example.com", to: "me", subject: "Hi", date: "d", snippet: "s" },
      }),
    );
    expect(preview.detail).toMatchObject({
      kind: "send",
      mode: "reply",
      to: ["a@example.com"],
      subject: null,
      body: "Thanks!",
      original: { from: "a@example.com", subject: "Hi" },
    });
  });

  test("marks an HTML body so the card renders it", () => {
    const send = (extra: Record<string, unknown>) =>
      readGooglePreview(
        approval("gmail_send", {
          mode: "google_action",
          action: "gmail_send",
          send_mode: "new",
          to: ["a@example.com"],
          subject: "News",
          body: "<h1>Daily</h1>",
          ...extra,
        }),
      ).detail;
    expect(send({ html: true })).toMatchObject({ kind: "send", html: true, body: "<h1>Daily</h1>" });
    expect(send({})).toMatchObject({ kind: "send", html: false });
  });

  test("reads a trash with only the id when Google was not asked", () => {
    const preview = readGooglePreview(
      approval("gmail_trash", {
        mode: "google_action",
        action: "gmail_trash",
        message_id: "m9",
        preview_incomplete: true,
      }),
    );
    expect(preview.incomplete).toBe(true);
    expect(preview.detail).toEqual({ kind: "trash", messageId: "m9", message: null });
  });
});

describe("eventRows", () => {
  const update = readGooglePreview(
    approval("calendar_update_event", {
      mode: "google_action",
      action: "calendar_update_event",
      calendar_id: "primary",
      event_id: "e1",
      changes: { start: "2026-12-20T10:00", end: "2026-12-20T11:00", location: "Café" },
      current: {
        id: "e1",
        summary: "Lunch",
        start: "2026-12-20T12:00",
        end: "2026-12-20T13:00",
        all_day: false,
        location: "Café",
        attendees: ["b@example.com"],
      },
    }),
  );

  test("an update keeps unnamed fields and marks only real changes", () => {
    if (update.detail?.kind !== "event") throw new Error("expected an event");
    const rows = eventRows(update.detail);
    expect(rows.map((row) => [row.field, row.changed])).toEqual([
      ["summary", false],
      ["time", true],
      ["location", false],
      ["attendees", false],
    ]);
    expect(rows[0]).toMatchObject({ current: "Lunch", next: "Lunch" });
    expect(rows[1].next).toBe("2026-12-20T10:00 – 2026-12-20T11:00");
  });

  test("a delete shows only the event as it is now", () => {
    const remove = readGooglePreview(
      approval("calendar_delete_event", {
        mode: "google_action",
        action: "calendar_delete_event",
        event_id: "e1",
        current: { summary: "Lunch", start: "s", end: "s", all_day: true },
      }),
    );
    if (remove.detail?.kind !== "event") throw new Error("expected an event");
    expect(eventRows(remove.detail)).toEqual([
      { field: "summary", current: "Lunch", next: null, changed: false },
      { field: "time", current: "s", next: null, changed: false },
    ]);
  });
});
