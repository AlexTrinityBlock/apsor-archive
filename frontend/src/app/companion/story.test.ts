// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { readSurfacedLore } from "./story";

describe("surfaced lore", () => {
  test("reads at most three valid items from tool data", () => {
    expect(readSurfacedLore(null)).toEqual([]);
    expect(
      readSurfacedLore({
        results: [],
        lore: [
          { id: 1, text: " A " },
          { id: 2 },
          { text: "no id" },
          { id: 3, text: "B" },
          { id: 4, text: "C" },
          { id: 5, text: "D" },
        ],
      }),
    ).toEqual([
      { id: "1", text: "A" },
      { id: "3", text: "B" },
      { id: "4", text: "C" },
    ]);
  });
});
