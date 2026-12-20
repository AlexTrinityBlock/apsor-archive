// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  activeRunChanged,
  activeRunPollEnabled,
  staleDetailStamp,
} from "./live-sync";

describe("activeRunPollEnabled", () => {
  test("polls an open, idle, active conversation", () => {
    expect(
      activeRunPollEnabled({ conversationId: 3, streaming: false, archived: false }),
    ).toBe(true);
  });

  test("does not poll a new chat, a live run, or an archived conversation", () => {
    expect(
      activeRunPollEnabled({ conversationId: null, streaming: false, archived: false }),
    ).toBe(false);
    expect(
      activeRunPollEnabled({ conversationId: 3, streaming: true, archived: false }),
    ).toBe(false);
    expect(
      activeRunPollEnabled({ conversationId: 3, streaming: false, archived: true }),
    ).toBe(false);
  });
});

describe("staleDetailStamp", () => {
  const detail = {
    id: 7,
    last_entry_at: "2026-12-20T10:00:00Z",
    background_activity_at: "2026-12-20T09:00:00Z",
  };

  test("is null while the detail is current", () => {
    expect(staleDetailStamp({ ...detail }, detail)).toBeNull();
  });

  test("names a newer entry on the list row", () => {
    expect(
      staleDetailStamp({ ...detail, last_entry_at: "2026-12-20T10:00:05Z" }, detail),
    ).toBe("7|2026-12-20T10:00:05Z|2026-12-20T09:00:00Z");
  });

  test("names newer background activity, even from none", () => {
    expect(
      staleDetailStamp(
        { ...detail, background_activity_at: "2026-12-20T10:01:00Z" },
        { ...detail, background_activity_at: null },
      ),
    ).not.toBeNull();
  });

  test("ignores an older row and a row of another conversation", () => {
    expect(
      staleDetailStamp({ ...detail, last_entry_at: "2026-12-20T09:59:00Z" }, detail),
    ).toBeNull();
    expect(
      staleDetailStamp({ ...detail, id: 8, last_entry_at: "2027-01-01T00:00:00Z" }, detail),
    ).toBeNull();
    expect(staleDetailStamp(null, detail)).toBeNull();
    expect(staleDetailStamp(detail, null)).toBeNull();
  });
});

describe("activeRunChanged", () => {
  test("a run appearing, ending, or being replaced is a change", () => {
    expect(activeRunChanged(null, 4)).toBe(true);
    expect(activeRunChanged(4, null)).toBe(true);
    expect(activeRunChanged(4, 5)).toBe(true);
  });

  test("the first poll and an unchanged run are not", () => {
    expect(activeRunChanged(undefined, 4)).toBe(false);
    expect(activeRunChanged(4, undefined)).toBe(false);
    expect(activeRunChanged(4, 4)).toBe(false);
    expect(activeRunChanged(null, null)).toBe(false);
  });
});
