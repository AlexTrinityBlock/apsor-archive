// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { isOverUploadLimit } from "./useUploadLimit";

describe("isOverUploadLimit", () => {
  test("rejects only a file over a loaded limit", () => {
    const limit = 5 * 1024 * 1024;
    expect(isOverUploadLimit(limit, limit)).toBe(false);
    expect(isOverUploadLimit(limit + 1, limit)).toBe(true);
  });

  test("never rejects before the limit loads; the server still enforces it", () => {
    expect(isOverUploadLimit(10 * 1024 * 1024 * 1024, null)).toBe(false);
  });
});
