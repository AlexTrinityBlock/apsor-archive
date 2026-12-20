// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { partialJsonStringField } from "./partial-json";

/** Whether `partial` is a prefix of `full` (a growing stream never rewinds). */
function isPrefix(partial: string, full: string): boolean {
  return full.startsWith(partial);
}

describe("partialJsonStringField", () => {
  test("reads a complete field", () => {
    expect(partialJsonStringField('{"code": "print(1)"}', "code")).toBe("print(1)");
  });

  test("reads an unterminated string and an unterminated object", () => {
    expect(partialJsonStringField('{"code": "print(', "code")).toBe("print(");
    expect(partialJsonStringField('{"code":"a"', "code")).toBe("a");
    expect(partialJsonStringField('{"code":"', "code")).toBe("");
  });

  test("is null until the field's string has started", () => {
    for (const text of ["", " ", "{", '{"', '{"co', '{"code"', '{"code" :', '{"code": ']) {
      expect(partialJsonStringField(text, "code")).toBeNull();
    }
  });

  test("is null for a missing field, a non-string value, or a non-object", () => {
    expect(partialJsonStringField('{"other": "x"}', "code")).toBeNull();
    expect(partialJsonStringField('{"code": 12}', "code")).toBeNull();
    expect(partialJsonStringField('{"code": null}', "code")).toBeNull();
    expect(partialJsonStringField('["code", "x"]', "code")).toBeNull();
    expect(partialJsonStringField('"code"', "code")).toBeNull();
  });

  test("skips earlier fields of every kind", () => {
    const text =
      '{"a": "x\\"}", "b": {"c": [1, "]}", {"d": null}]}, "e": -1.5e3, "f": true, "code": "ok"}';
    expect(partialJsonStringField(text, "code")).toBe("ok");
  });

  test("waits while an earlier field is still being written", () => {
    expect(partialJsonStringField('{"a": "x', "code")).toBeNull();
    expect(partialJsonStringField('{"a": {"b": [1, 2', "code")).toBeNull();
    expect(partialJsonStringField('{"a": 12', "code")).toBeNull();
    expect(partialJsonStringField('{"a": 12,', "code")).toBeNull();
  });

  test("decodes the JSON escapes", () => {
    const text = '{"code": "a\\nb\\tc\\"d\\\\e\\/f\\rg\\bh\\fi\\u00e9\\u4e2d"}';
    expect(partialJsonStringField(text, "code")).toBe('a\nb\tc"d\\e/f\rg\bh\fi\u00e9\u4e2d');
  });

  test("decodes a surrogate pair and drops half of one at the end", () => {
    expect(partialJsonStringField('{"code": "x\\ud83d\\ude00"}', "code")).toBe("x😀");
    expect(partialJsonStringField('{"code": "x\\ud83d', "code")).toBe("x");
    expect(partialJsonStringField('{"code": "x\\ud83d\\ude', "code")).toBe("x");
  });

  test("keeps raw non-ASCII text as it is", () => {
    expect(partialJsonStringField('{"code": "print(\'你好 😀\')"}', "code")).toBe(
      "print('你好 😀')",
    );
  });

  test("ignores a trailing incomplete escape", () => {
    expect(partialJsonStringField('{"code": "a\\', "code")).toBe("a");
    expect(partialJsonStringField('{"code": "a\\u', "code")).toBe("a");
    expect(partialJsonStringField('{"code": "a\\u00', "code")).toBe("a");
    expect(partialJsonStringField('{"code": "a\\u00e', "code")).toBe("a");
    expect(partialJsonStringField('{"code": "a\\u00e9', "code")).toBe("aé");
  });

  test("keeps an invalid escape as written", () => {
    expect(partialJsonStringField('{"code": "\\q\\uzzzz"}', "code")).toBe("q\\uzzzz");
  });

  test("every prefix of a real call reads as a prefix of its code", () => {
    const code = [
      "import math",
      "rows = await call_tool(\"search_knowledge\", {\"query\": \"caf\u00e9 \\\"menu\\\"\"})",
      "for row in rows:\t# tab",
      "    print(f\"{row['title']}: \u4e2d\u6587 \ud83d\ude00\")",
      "return {\"n\": len(rows), \"path\": \"C:\\\\tmp\"}",
    ].join("\n");
    const full = JSON.stringify({ code, timeout_s: 30 });
    let previous = "";
    for (let end = 0; end <= full.length; end += 1) {
      const value = partialJsonStringField(full.slice(0, end), "code");
      if (value === null) {
        expect(previous).toBe("");
        continue;
      }
      expect(isPrefix(value, code)).toBe(true);
      expect(value.length).toBeGreaterThanOrEqual(previous.length);
      previous = value;
    }
    expect(previous).toBe(code);
  });

  test("every prefix with an escaped-unicode encoding reads as a prefix", () => {
    const code = "s = \"\u00e9\u4e2d\ud83d\ude00\"\nprint(s)";
    const escaped = code.replace(
      /[^\x20-\x7e]/g,
      (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`,
    );
    const full = `{"code": "${escaped.replace(/"/g, '\\"').replace(/\n/g, "\\n")}"}`;
    expect(partialJsonStringField(full, "code")).toBe(code);
    for (let end = 0; end <= full.length; end += 1) {
      const value = partialJsonStringField(full.slice(0, end), "code");
      if (value !== null) {
        expect(isPrefix(value, code)).toBe(true);
        // A lone surrogate half never shows.
        expect(/[\ud800-\udbff]$/.test(value)).toBe(false);
      }
    }
  });

  test("a field after the code key does not change it", () => {
    expect(partialJsonStringField('{"code": "x", "code2": "y', "code")).toBe("x");
  });
});
