// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { splitCompactionBudget } from "./compaction-budget";

describe("compaction budget split", () => {
  test("the defaults keep 10,000 characters of the latest request and of the summary", () => {
    expect(splitCompactionBudget(25000, 40)).toEqual({
      latest: 10000,
      requests: 5000,
      summary: 10000,
    });
  });

  test("matches the backend rounding and always adds up to the budget", () => {
    const cases: readonly [number, number, number, number, number][] = [
      [8000, 10, 800, 2400, 4800],
      [8000, 70, 5600, 800, 1600],
      [30000, 55, 16500, 4500, 9000],
      [40000, 70, 28000, 4000, 8000],
      [33333, 33, 10999, 7444, 14890],
      [9001, 50, 4500, 1500, 3001],
    ];
    for (const [budget, share, latest, requests, summary] of cases) {
      const split = splitCompactionBudget(budget, share);
      expect(split).toEqual({ latest, requests, summary });
      expect(split.latest + split.requests + split.summary).toBe(budget);
    }
  });
});
