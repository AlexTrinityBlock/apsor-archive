// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { draftArgumentsLength, readToolDraft } from "./tool-draft";

describe("readToolDraft", () => {
  test("a run_code call shows its code as written", () => {
    expect(
      readToolDraft({ callIndex: 0, name: "run_code", argumentsText: '{"code": "x = 1\\nprint(' }),
    ).toEqual({ kind: "code", code: "x = 1\nprint(" });
  });

  test("a run_code call before its code starts shows an empty program", () => {
    expect(readToolDraft({ callIndex: 0, name: "run_code", argumentsText: '{"co' })).toEqual({
      kind: "code",
      code: "",
    });
  });

  test("another tool shows only its name, never its JSON", () => {
    expect(
      readToolDraft({ callIndex: 1, name: "gmail_search", argumentsText: '{"code": "x"' }),
    ).toEqual({ kind: "label", name: "gmail_search" });
  });

  test("an unnamed call reads as a program once a code field appears", () => {
    expect(readToolDraft({ callIndex: 0, name: null, argumentsText: '{"q' })).toEqual({
      kind: "label",
      name: null,
    });
    expect(readToolDraft({ callIndex: 0, name: null, argumentsText: '{"code": "a' })).toEqual({
      kind: "code",
      code: "a",
    });
  });
});

describe("draftArgumentsLength", () => {
  test("sums the arguments still being written across segments", () => {
    expect(
      draftArgumentsLength([
        { toolDrafts: [{ callIndex: 0, name: "run_code", argumentsText: '{"code": "x' }] },
        {},
        {
          toolDrafts: [
            { callIndex: 0, name: null, argumentsText: "{" },
            { callIndex: 1, name: "run_code", argumentsText: "{}" },
          ],
        },
      ]),
    ).toBe(14);
  });

  test("is zero with no drafts", () => {
    expect(draftArgumentsLength([])).toBe(0);
    expect(draftArgumentsLength([{ toolDrafts: [] }])).toBe(0);
  });
});
