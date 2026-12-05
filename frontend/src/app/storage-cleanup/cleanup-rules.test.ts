// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  EMPTY_FORM,
  affectedAccounts,
  isActiveStatus,
  parseCount,
  previewRequest,
  progressPercent,
  runRequest,
} from "./cleanup-rules";

describe("storage cleanup rules", () => {
  test("counts are whole, non-negative, and bounded", () => {
    expect(parseCount("0", 10)).toBe(0);
    expect(parseCount(" 7 ", 10)).toBe(7);
    expect(parseCount("11", 10)).toBeNull();
    expect(parseCount("-1", 10)).toBeNull();
    expect(parseCount("1.5", 10)).toBeNull();
    expect(parseCount("", 10)).toBeNull();
  });

  test("a basket preview never sends keep_versions", () => {
    expect(
      previewRequest("empty_basket", { ...EMPTY_FORM, keepVersions: "3", olderThanDays: "30" }),
    ).toEqual({ action: "empty_basket", user_id: null, older_than_days: 30, keep_versions: 0 });
    expect(previewRequest("prune_versions", { userId: 4, olderThanDays: "0", keepVersions: "2" }))
      .toEqual({ action: "prune_versions", user_id: 4, older_than_days: 0, keep_versions: 2 });
    expect(previewRequest("prune_versions", { ...EMPTY_FORM, keepVersions: "x" })).toBeNull();
  });

  test("a run repeats the previewed options exactly", () => {
    const run = runRequest(
      {
        action: "prune_versions",
        user_id: 2,
        older_than_days: 5,
        keep_versions: 1,
        as_of: "2026-12-05T10:00:00Z",
        items: 4,
      },
      "secret",
    );
    expect(run).toEqual({
      action: "prune_versions",
      user_id: 2,
      older_than_days: 5,
      keep_versions: 1,
      as_of: "2026-12-05T10:00:00Z",
      expected_items: 4,
      password: "secret",
      confirm: true,
    });
  });

  test("progress and activity", () => {
    expect(progressPercent(1, 4)).toBe(25);
    expect(progressPercent(0, 0)).toBe(100);
    expect(isActiveStatus("queued")).toBe(true);
    expect(isActiveStatus("completed")).toBe(false);
    expect(affectedAccounts([{ items: 0 }, { items: 2 }])).toEqual([{ items: 2 }]);
  });
});
