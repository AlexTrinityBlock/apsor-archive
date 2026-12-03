// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

import { normalizeMathDelimiters } from "../../../lib/markdown-math";
import { MATH_PLUGINS } from "./math-config";

function render(source: string): string {
  return renderToStaticMarkup(
    createElement(
      ReactMarkdown,
      {
        remarkPlugins: [remarkGfm, MATH_PLUGINS.remark],
        rehypePlugins: [MATH_PLUGINS.rehype],
        skipHtml: true,
      },
      normalizeMathDelimiters(source),
    ),
  );
}

describe("Markdown math rendering", () => {
  test("renders inline and display math with KaTeX", () => {
    const html = render("Inline $a^2$ and \\(b\\).\n\n\\[\n\\frac{1}{2}\n\\]");
    expect(html.match(/class="katex"/g)?.length).toBe(3);
    expect(html.match(/class="katex-display"/g)?.length).toBe(1);
    // MathML stays alongside the HTML for screen readers.
    expect(html).toContain("<math");
  });

  test("renders a math code fence as display math", () => {
    expect(render("```math\nx^2\n```")).toContain("katex-display");
  });

  test("keeps currency and code as text", () => {
    const html = render("It costs $5 and $10.\n\n`$x$`\n\n```\n$$y$$\n```");
    expect(html).not.toContain("katex");
    expect(html).toContain("It costs $5 and $10.");
  });

  test("does not trust links or HTML commands", () => {
    const html = render("$\\href{javascript:alert(1)}{x}$ $\\htmlClass{evil}{y}$");
    // The source survives only as inert annotation text, never as a link.
    expect(html).not.toContain("href=");
    expect(html).not.toContain("evil\"");
    expect(html).not.toContain("<a ");
  });

  test("renders malformed or half-streamed math as source", () => {
    expect(() => render("$$\n\\frac{a}{")).not.toThrow();
    expect(render("$\\frac{a$")).toContain("katex-error");
    expect(render("$$\n\\begin{aligned} a &= b")).toContain("katex");
  });

  test("bounds macro expansion", () => {
    const html = render("$\\def\\a{\\a}\\a$");
    expect(html).toContain("katex-error");
  });

  test("skips raw HTML around math", () => {
    const html = render("<script>x</script>\n\n$y$");
    expect(html).not.toContain("<script");
    expect(html).toContain("katex");
  });
});
