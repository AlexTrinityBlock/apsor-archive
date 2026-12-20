// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { hasMiddleCrumbs, isMiddleCrumb } from "./breadcrumb-fold";

describe("breadcrumb folding", () => {
  test("short trails never fold", () => {
    for (const count of [1, 2, 3]) {
      expect(hasMiddleCrumbs(count)).toBe(false);
      for (let index = 0; index < count; index += 1) {
        expect(isMiddleCrumb(index, count)).toBe(false);
      }
    }
  });

  test("a long trail folds everything between the root and the current crumb", () => {
    expect(hasMiddleCrumbs(5)).toBe(true);
    expect([0, 1, 2, 3, 4].map((index) => isMiddleCrumb(index, 5))).toEqual([
      false,
      true,
      true,
      true,
      false,
    ]);
  });
});
