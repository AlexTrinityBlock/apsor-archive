// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { parseCompaction } from "./compaction-parts";

describe("parseCompaction", () => {
  test("reads every part, truncation markers, and omitted spans", () => {
    const content =
      "<compaction>" +
      '<user_requests count="5">' +
      '<request n="1" entry_id="3">Plan the move &amp; budget</request>' +
      '<omitted_requests count="2" first_entry_id="5" last_entry_id="9" />' +
      '<request n="4" entry_id="11" truncated="true">Long ask…</request>' +
      "</user_requests>" +
      "<summary>Found [file:3#1]\nTried 2019: nothing.</summary>" +
      '<last_user_input label="Latest user request (verbatim)" entry_id="20" truncated="true">' +
      "line 1\nline 2\n[truncated]</last_user_input>" +
      "</compaction>";
    const parts = parseCompaction(content);
    expect(parts.preamble).toBeNull();
    expect(parts.requestCount).toBe(5);
    expect(parts.requests).toEqual([
      { n: 1, entryId: 3, truncated: false, text: "Plan the move & budget" },
      { n: 4, entryId: 11, truncated: true, text: "Long ask…" },
    ]);
    expect(parts.omitted).toEqual({ count: 2, firstEntryId: 5, lastEntryId: 9 });
    expect(parts.summary).toBe("Found [file:3#1]\nTried 2019: nothing.");
    expect(parts.summaryTruncated).toBe(false);
    expect(parts.latest).toEqual({
      entryId: 20,
      truncated: true,
      text: "line 1\nline 2\n[truncated]",
    });
  });

  test("handles older entries and a forced-compaction preamble", () => {
    const parts = parseCompaction(
      "Rules: at most 10 tokens.\n\n<compaction><summary>cut\n[truncated]</summary>" +
        "<last_user_input>plain</last_user_input></compaction>",
    );
    expect(parts.preamble).toBe("Rules: at most 10 tokens.");
    expect(parts.requestCount).toBeNull();
    expect(parts.requests).toEqual([]);
    expect(parts.summaryTruncated).toBe(true);
    expect(parts.latest).toEqual({ entryId: null, truncated: false, text: "plain" });
  });

  test("a missing summary stays null", () => {
    expect(parseCompaction("<compaction></compaction>").summary).toBeNull();
    expect(parseCompaction("<summary_x>no</summary_x>").summary).toBeNull();
  });
});
