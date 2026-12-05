// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { textEditLocatedText } from "./text-edit-error";

describe("textEditLocatedText", () => {
  test("reads the exact original span of a whitespace match", () => {
    expect(
      textEditLocatedText({
        whitespace_matches: [{ start: 4, end: 30, text: "<li>A</li>\r\n  <li>B</li>" }],
      }),
    ).toBe("<li>A</li>\r\n  <li>B</li>");
  });

  test("falls back to the nearest candidate, then to the legacy quote", () => {
    expect(textEditLocatedText({ candidates: [{ start: 0, end: 5, text: "plums" }] })).toBe(
      "plums",
    );
    expect(textEditLocatedText({ current_text: "old quote" })).toBe("old quote");
  });

  test("an ambiguous match lists context only", () => {
    expect(textEditLocatedText({ occurrences: [{ start: 1, end: 2 }] })).toBeNull();
    expect(textEditLocatedText(null)).toBeNull();
  });
});
