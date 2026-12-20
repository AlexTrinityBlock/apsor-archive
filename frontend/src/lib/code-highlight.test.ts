// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  codeNodesText,
  highlightCode,
  parseHighlightMarkup,
  type CodeNode,
} from "./code-highlight";

function scopes(nodes: readonly CodeNode[]): string[] {
  return nodes.flatMap((node) =>
    typeof node === "string" ? [] : [node.className, ...scopes(node.children)],
  );
}

describe("highlightCode", () => {
  test("keeps the exact text and marks Python tokens", () => {
    const code = 'def f(a=1):\n    return "<&>\'" # done\n';
    const nodes = highlightCode(code, "python");
    expect(codeNodesText(nodes)).toBe(code);
    const found = scopes(nodes);
    expect(found).toContain("hljs-keyword");
    expect(found).toContain("hljs-string");
    expect(found).toContain("hljs-comment");
    expect(found.some((scope) => scope.startsWith("hljs-title"))).toBe(true);
  });

  test("never throws on half-written code", () => {
    for (const code of ['print("abc', 'f"""{x', "def (", "\\", "@"]) {
      expect(codeNodesText(highlightCode(code, "python"))).toBe(code);
    }
  });

  test("an empty program has no nodes", () => {
    expect(highlightCode("", "python")).toEqual([]);
  });
});

describe("parseHighlightMarkup", () => {
  test("nests spans and decodes entities", () => {
    expect(
      parseHighlightMarkup(
        '<span class="hljs-string">f&quot;<span class="hljs-subst">{a}</span>&lt;&amp;&gt;&#x27;</span>',
      ),
    ).toEqual([
      {
        className: "hljs-string",
        children: ['f"', { className: "hljs-subst", children: ["{a}"] }, "<&>'"],
      },
    ]);
  });

  test("closes spans left open", () => {
    expect(parseHighlightMarkup('<span class="hljs-string">x')).toEqual([
      { className: "hljs-string", children: ["x"] },
    ]);
  });
});
