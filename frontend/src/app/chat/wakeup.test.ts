// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import { isWakeupEntry, readWakeupNotice } from "./wakeup";

function entry(kind: string, data: unknown): AgentEntrySchema {
  return { id: 1, kind, data } as unknown as AgentEntrySchema;
}

describe("wake-up entries", () => {
  test("a pi.user entry with data.wakeup is a wake-up", () => {
    expect(isWakeupEntry(entry("pi.user", { wakeup: { count: 1 } }))).toBe(true);
    expect(isWakeupEntry(entry("pi.user", {}))).toBe(false);
    expect(isWakeupEntry(entry("pi.assistant", { wakeup: {} }))).toBe(false);
  });

  test("reads the capped notice", () => {
    expect(
      readWakeupNotice(
        entry("ui.notice", { reason: "wakeup_capped", count: 5, max_per_chain: 5 }),
      ),
    ).toEqual({ kind: "capped", count: 5, maxPerChain: 5, errorCode: null });
  });

  test("reads the failed notice and ignores other notices", () => {
    expect(
      readWakeupNotice(
        entry("ui.notice", { reason: "wakeup_failed", error_code: "usage_limit_exceeded" }),
      )?.errorCode,
    ).toBe("usage_limit_exceeded");
    expect(readWakeupNotice(entry("ui.notice", { reason: "provider_failure" }))).toBeNull();
    expect(readWakeupNotice(entry("pi.user", { reason: "wakeup_capped" }))).toBeNull();
  });
});
