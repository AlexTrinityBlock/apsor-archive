// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { parseInlines, parseLightMarkdown, stripMarkup } from "./light-markdown";

function plain(text: string): string {
  return parseLightMarkdown(text)
    .map((block) => ("inlines" in block ? block.inlines.map((run) => run.text).join("") : ""))
    .join("\n");
}

describe("parseLightMarkdown", () => {
  test("keeps headings, list bullets, quotes, and paragraphs", () => {
    const blocks = parseLightMarkdown(
      "# Plum tree\n\nPlanted in\nMarch.\n\n- flour\n  - water\n1. knead\n\n> Knead well.\n\n---",
    );
    expect(blocks.map((block) => block.type)).toEqual([
      "heading",
      "paragraph",
      "list",
      "list",
      "list",
      "quote",
      "rule",
    ]);
    expect(blocks[0]).toEqual({
      type: "heading",
      level: 1,
      inlines: [{ kind: "text", text: "Plum tree" }],
    });
    // Soft line breaks join into one paragraph.
    expect(blocks[1]).toEqual({
      type: "paragraph",
      inlines: [{ kind: "text", text: "Planted in March." }],
    });
    expect(blocks[2]).toMatchObject({ type: "list", ordered: false, marker: "•", depth: 0 });
    expect(blocks[3]).toMatchObject({ type: "list", depth: 1 });
    expect(blocks[4]).toMatchObject({ type: "list", ordered: true, marker: "1." });
  });

  test("keeps fenced code lines literal", () => {
    const blocks = parseLightMarkdown("```\n<b>[x](y)</b> **no**\n```");
    expect(blocks).toEqual([{ type: "code", text: "<b>[x](y)</b> **no**" }]);
  });

  test("never passes raw HTML through as markup", () => {
    const text = plain(
      'Hi <script>alert(1)</script><img src=x onerror="alert(2)"> <b>bold</b>\n\n<div onclick="x()">block</div>',
    );
    expect(text).not.toContain("<");
    expect(text).not.toContain("onerror");
    expect(text).toContain("alert(1)");
    expect(text).toContain("bold");
    expect(text).toContain("block");
  });

  test("reduces links to their text and drops images", () => {
    expect(plain("See [the map](javascript:alert(1)) ![photo](https://x/y.png) here")).toBe(
      "See the map  here",
    );
    expect(plain("A [ref link][1] and <https://example.com/a>")).toBe(
      "A ref link and https://example.com/a",
    );
    expect(plain("[`code` link](https://example.com)")).toBe("code link");
  });

  test("drops table separators and keeps cell text", () => {
    expect(plain("| a | b |\n|---|---|\n| 1 | 2 |")).toBe("a   b\n1   2");
  });
});

describe("parseInlines", () => {
  test("styles strong, emphasis, and inline code", () => {
    expect(parseInlines("a **bold** and *soft* or _also_ with `x < y`")).toEqual([
      { kind: "text", text: "a " },
      { kind: "strong", text: "bold" },
      { kind: "text", text: " and " },
      { kind: "em", text: "soft" },
      { kind: "text", text: " or " },
      { kind: "em", text: "also" },
      { kind: "text", text: " with " },
      { kind: "code", text: "x < y" },
    ]);
  });

  test("leaves snake_case and lone asterisks alone", () => {
    expect(parseInlines("snake_case_name 2 * 3")).toEqual([
      { kind: "text", text: "snake_case_name 2 * 3" },
    ]);
  });

  test("keeps CJK text whole", () => {
    expect(parseInlines("祖母的**梅子**果醬")).toEqual([
      { kind: "text", text: "祖母的" },
      { kind: "strong", text: "梅子" },
      { kind: "text", text: "果醬" },
    ]);
  });
});

describe("stripMarkup", () => {
  test("removes comments and tags but keeps comparison text", () => {
    expect(stripMarkup("a <!-- hidden --> b <span>c</span> 1 < 2 > 0")).toBe(
      "a  b c 1 < 2 > 0",
    );
  });
});

describe("excerpts cut in the middle of syntax", () => {
  test("an unclosed code fence renders its lines as code", () => {
    expect(parseLightMarkdown("# Notes\n```js\nconst a = 1;\nconst b")).toEqual([
      { type: "heading", level: 1, inlines: [{ kind: "text", text: "Notes" }] },
      { type: "code", text: "const a = 1;" },
      { type: "code", text: "const b" },
    ]);
  });

  test("a dangling strong marker or backtick run is dropped", () => {
    expect(parseInlines("the **plum tree")).toEqual([{ kind: "text", text: "the plum tree" }]);
    expect(parseInlines("call `read_fi")).toEqual([{ kind: "text", text: "call read_fi" }]);
    expect(plain("ends with __")).toBe("ends with __");
  });

  test("half a link keeps only its label", () => {
    expect(plain("See [the map](https://exam")).toBe("See the map");
    expect(plain("See [the map][re")).toBe("See the map");
    expect(plain("Photo ![alt](https://x/y.pn")).toBe("Photo ");
  });

  test("an unterminated tag is removed", () => {
    expect(plain('Text <img src="x" onerror="al')).toBe("Text ");
  });

  test("half a table row keeps its cells", () => {
    expect(plain("| a | b |\n|---|---|\n| 1 | 2")).toBe("a   b\n1   2");
  });

  test("CJK and emoji survive untouched", () => {
    expect(plain("# 祖母的果醬 🍑\n\n- 梅子 👨‍👩‍👧")).toBe("祖母的果醬 🍑\n梅子 👨‍👩‍👧");
  });
});
