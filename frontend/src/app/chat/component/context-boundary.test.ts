// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { entryIdRange, tagText } from "./ContextBoundaryCard";

describe("entryIdRange", () => {
  test("returns the first and last ids of a non-empty list", () => {
    expect(entryIdRange([4331, 4332, 4350])).toEqual({
      first: 4331,
      last: 4350,
    });
    expect(entryIdRange([4331])).toEqual({ first: 4331, last: 4331 });
  });

  test("returns null for empty or malformed lists", () => {
    expect(entryIdRange(null)).toBeNull();
    expect(entryIdRange([])).toBeNull();
    expect(entryIdRange(["4331"])).toBeNull();
    expect(entryIdRange([4331, "oops"])).toBeNull();
  });
});

describe("tagText", () => {
  test("reads a plain element and a labelled one", () => {
    expect(tagText("<compaction><last_user_input>a &lt;b&gt;</last_user_input></compaction>", "last_user_input")).toBe("a <b>");
    const labelled =
      '<compaction><user_requests count="1"><request n="1" entry_id="3">first</request></user_requests>' +
      '<summary>sum</summary><last_user_input label="Latest user request (verbatim)" entry_id="9">line 1\nline 2</last_user_input></compaction>';
    expect(tagText(labelled, "last_user_input")).toBe("line 1\nline 2");
    expect(tagText(labelled, "summary")).toBe("sum");
  });

  test("does not match a longer tag name with the same prefix", () => {
    expect(tagText("<summary_x>no</summary_x>", "summary")).toBeNull();
  });
});
