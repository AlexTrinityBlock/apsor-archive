// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import {
  fullValueText,
  omittedChars,
  reasoningOmittedChars,
  storageTruncations,
  toolResultRawText,
} from "./tool-raw";

function toolEntry(content: unknown): AgentEntrySchema {
  return {
    id: 7,
    conversation_id: 1,
    commit_seq: 1,
    kind: "pi.tool-result",
    model: [{ role: "tool", tool_call_id: "c1", name: "read_file", content }],
    data: { tool: "read_file" },
    head_entry_id: null,
    edits: null,
    by_run_id: null,
    created_at: "2026-01-01T00:00:00Z",
  } as unknown as AgentEntrySchema;
}

describe("toolResultRawText", () => {
  test("returns the complete stored tool message text", () => {
    const raw = `<tool_result name="read_file">${"x".repeat(50_000)}</tool_result>`;
    expect(toolResultRawText(toolEntry(raw))).toBe(raw);
  });

  test("joins text parts and ignores image parts", () => {
    const text = toolResultRawText(
      toolEntry([
        { type: "text", text: "first" },
        { type: "image_url", image_url: { url: "data:image/png;base64,AA" } },
        { type: "text", text: "second" },
      ]),
    );
    expect(text).toBe("first\nsecond");
  });

  test("is null without a tool message", () => {
    expect(
      toolResultRawText({ ...toolEntry("x"), model: null } as AgentEntrySchema),
    ).toBeNull();
  });
});

describe("storageTruncations", () => {
  test("reads every structured marker with its lengths", () => {
    const raw =
      '<a>kept<truncated reason="tool_result_text_max_chars" limit_chars="8000" original_chars="12500" /></a>' +
      '<b>x<truncated limit_chars="600" original_chars="900" /></b>';
    const found = storageTruncations(raw);
    expect(found).toEqual([
      {
        limitChars: 8000,
        originalChars: 12500,
        reason: "tool_result_text_max_chars",
      },
      { limitChars: 600, originalChars: 900, reason: null },
    ]);
    expect(omittedChars(found[0])).toBe(4500);
  });

  test("reports a legacy plain-text marker without lengths", () => {
    expect(storageTruncations("old row\n[truncated]")).toEqual([
      { limitChars: null, originalChars: null, reason: null },
    ]);
  });

  test("finds nothing in an escaped or complete result", () => {
    expect(storageTruncations('&lt;truncated limit_chars="1" /&gt;')).toEqual(
      [],
    );
    expect(storageTruncations(null)).toEqual([]);
  });
});

describe("reasoningOmittedChars", () => {
  test("counts the characters cut from stored reasoning", () => {
    const kept = "a".repeat(100);
    expect(reasoningOmittedChars(`${kept}\n[truncated]`, 250)).toBe(150);
    expect(reasoningOmittedChars(kept, null)).toBeNull();
  });
});

describe("fullValueText", () => {
  test("never shortens a value", () => {
    const long = "y".repeat(5_000);
    expect(fullValueText(long)).toBe(long);
    expect(fullValueText({ a: [1, 2] })).toBe(
      '{\n  "a": [\n    1,\n    2\n  ]\n}',
    );
    expect(fullValueText(null)).toBe("null");
    expect(fullValueText(3)).toBe("3");
  });
});
