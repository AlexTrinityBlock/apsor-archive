// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { scheduleFailureKind } from "./schedule-failure";

describe("scheduleFailureKind", () => {
  test("names the cause in plain categories", () => {
    expect(scheduleFailureKind("provider_timeout")).toBe("provider");
    expect(scheduleFailureKind("google_reconnect_needed")).toBe("google");
    expect(scheduleFailureKind("no_google_connection")).toBe("google");
    expect(scheduleFailureKind("usage_limit_exceeded")).toBe("usage");
    expect(scheduleFailureKind("aborted")).toBe("generic");
    expect(scheduleFailureKind(null)).toBe("generic");
  });
});
