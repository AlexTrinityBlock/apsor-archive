// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { DEFAULT_COLLAPSED, parseStoredSplit } from "./useChatSplit";

describe("stored inspector split", () => {
  test("a fresh reader starts with the desktop inspector hidden", () => {
    expect(DEFAULT_COLLAPSED).toBe(true);
    expect(parseStoredSplit(null)).toEqual({ ratio: 0.42, collapsed: true });
  });

  test("an explicit open or close is remembered", () => {
    expect(parseStoredSplit(JSON.stringify({ ratio: 0.3, collapsed: false }))).toEqual({
      ratio: 0.3,
      collapsed: false,
    });
    expect(parseStoredSplit(JSON.stringify({ ratio: 0.3, collapsed: true })).collapsed).toBe(true);
  });

  test("malformed or partial values fall back to the hidden default", () => {
    expect(parseStoredSplit("not json").collapsed).toBe(true);
    expect(parseStoredSplit(JSON.stringify({ ratio: 0.3 })).collapsed).toBe(true);
    expect(parseStoredSplit(JSON.stringify({ ratio: 5, collapsed: "no" }))).toEqual({
      ratio: 0.42,
      collapsed: true,
    });
  });
});
