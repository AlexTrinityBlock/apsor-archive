// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { hasMathSyntax, normalizeMathDelimiters } from "./markdown-math";

const norm = normalizeMathDelimiters;

describe("normalizeMathDelimiters: single dollars", () => {
  test("converts a Pandoc-style $…$ span to inline $$…$$", () => {
    expect(norm("Let $x^2 + y^2 = r^2$ hold.")).toBe("Let $$x^2 + y^2 = r^2$$ hold.");
    expect(norm("$a$, $b$ and $c$")).toBe("$$a$$, $$b$$ and $$c$$");
  });

  test("leaves currency alone", () => {
    for (const text of [
      "It costs $5 and $10.",
      "Between $5 and $10 total",
      "Pay $1,000 or $2,000.",
      "US$5 to US$10",
      "$5-$10 per month",
      "Only $5.",
      "$ 5 and 6 $",
      "Tip: $5 or $ 10",
    ]) {
      expect(norm(text)).toBe(text);
      expect(hasMathSyntax(norm(text))).toBe(false);
    }
  });

  test("keeps escaped dollars literal", () => {
    expect(norm("\\$5 and \\$10")).toBe("\\$5 and \\$10");
    expect(norm("$\\$5$")).toBe("$$\\$5$$");
  });

  test("does not span lines", () => {
    expect(norm("$a\nb$")).toBe("$a\nb$");
  });
});

describe("normalizeMathDelimiters: LaTeX delimiters", () => {
  test("converts \\(…\\) to inline math", () => {
    expect(norm("where \\(E = mc^2\\) holds")).toBe("where $$E = mc^2$$ holds");
  });

  test("ignores an escaped backslash before the paren", () => {
    expect(norm("a \\\\(b\\\\) c")).toBe("a \\\\(b\\\\) c");
  });

  test("leaves an unclosed \\( alone (streaming)", () => {
    expect(norm("so \\(E = m")).toBe("so \\(E = m");
  });

  test("turns a one-line \\[…\\] into a display block", () => {
    expect(norm("\\[ \\int_0^1 x\\,dx \\]")).toBe("$$\n\\int_0^1 x\\,dx\n$$");
  });

  test("turns a multi-line \\[ … \\] into a display block", () => {
    expect(norm("Text\n\\[\na = b\n\\]\nAfter")).toBe("Text\n$$\na = b\n$$\nAfter");
    expect(norm("\\[ a +\n b \\] so")).toBe("$$\na +\n b\n$$\nso");
  });

  test("keeps an unclosed \\[ block open to the end (streaming)", () => {
    expect(norm("\\[\n\\frac{a}{")).toBe("$$\n\\frac{a}{");
  });

  test("leaves escaped brackets in running text and task boxes", () => {
    for (const text of ["see \\[1\\] above", "\\[x\\] done", "\\[ \\] todo", "\\[Note: later"]) {
      expect(norm(text)).toBe(text);
    }
  });

  test("keeps LaTeX row spacing \\\\[2pt] inside a block", () => {
    expect(norm("\\[\na \\\\[2pt] b\n\\]")).toBe("$$\na \\\\[2pt] b\n$$");
  });

  test("keeps the list and quote prefix on display blocks", () => {
    expect(norm("- \\[ x^2 \\]")).toBe("- $$\n  x^2\n  $$");
    expect(norm("> \\[ x^2 \\]")).toBe("> $$\n> x^2\n> $$");
  });
});

describe("normalizeMathDelimiters: double dollars", () => {
  test("turns a line-filling $$…$$ into a display block", () => {
    expect(norm("$$E = mc^2$$")).toBe("$$\nE = mc^2\n$$");
  });

  test("keeps inline $$…$$ and existing fenced blocks", () => {
    expect(norm("a $$x$$ b")).toBe("a $$x$$ b");
    expect(norm("$$a$$ and $$b$$")).toBe("$$a$$ and $$b$$");
    expect(norm("$$\nx\n$$")).toBe("$$\nx\n$$");
  });

  test("does not rewrite dollars inside $$…$$", () => {
    expect(norm("a $$\\text{$x$}$$ b")).toBe("a $$\\text{$x$}$$ b");
  });

  test("moves text after an opening $$ into the block", () => {
    expect(norm("$$ a +\nb $$")).toBe("$$\na +\nb\n$$");
  });
});

describe("normalizeMathDelimiters: code", () => {
  test("skips inline code spans", () => {
    expect(norm("`$a$` and `` \\(x\\) ``")).toBe("`$a$` and `` \\(x\\) ``");
  });

  test("skips fenced code blocks", () => {
    const source = "```sh\necho $HOME $x$\n\\[ a \\]\n```\n$y$";
    expect(norm(source)).toBe("```sh\necho $HOME $x$\n\\[ a \\]\n```\n$$y$$");
    const tilde = "~~~~\n$a$\n~~~\nstill $b$\n~~~~\n$c$";
    expect(norm(tilde)).toBe("~~~~\n$a$\n~~~\nstill $b$\n~~~~\n$$c$$");
  });

  test("detects a math code fence", () => {
    expect(hasMathSyntax("```math\nx^2\n```")).toBe(true);
    expect(hasMathSyntax("```mathematica\nx\n```")).toBe(false);
  });

  test("keeps an unclosed fence verbatim to the end", () => {
    expect(norm("```\n$a$")).toBe("```\n$a$");
  });
});

describe("normalizeMathDelimiters: plain text", () => {
  test("returns text without delimiters unchanged", () => {
    const text = "# Title\n\n- one\n- two\n\nNo math here.";
    expect(norm(text)).toBe(text);
    expect(hasMathSyntax(norm(text))).toBe(false);
  });
});
