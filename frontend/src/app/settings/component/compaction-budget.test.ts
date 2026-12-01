// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { splitCompactionBudget } from "./compaction-budget";

describe("compaction budget split", () => {
  test("the defaults keep 10,000 characters of the latest request", () => {
    expect(splitCompactionBudget(25000, 40)).toEqual({
      latest: 10000,
      requests: 7500,
      summary: 7500,
    });
  });

  test("matches the backend rounding and always adds up to the budget", () => {
    const cases: readonly [number, number, number, number, number][] = [
      [8000, 10, 800, 3600, 3600],
      [8000, 70, 5600, 1200, 1200],
      [30000, 55, 16500, 6750, 6750],
      [40000, 70, 28000, 6000, 6000],
      [33333, 33, 10999, 11167, 11167],
      [9001, 50, 4500, 2250, 2251],
    ];
    for (const [budget, share, latest, requests, summary] of cases) {
      const split = splitCompactionBudget(budget, share);
      expect(split).toEqual({ latest, requests, summary });
      expect(split.latest + split.requests + split.summary).toBe(budget);
    }
  });
});
