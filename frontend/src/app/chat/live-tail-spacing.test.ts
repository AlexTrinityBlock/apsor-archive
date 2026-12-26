// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
// @ts-expect-error -- Node built-ins are available under Bun; the frontend tsconfig does not load @types/node.
import { readFileSync } from "node:fs";

/**
 * A live reply (a schedule firing or a reattached run, which carries no user
 * message) must sit one entry gap below the last stored entry before it has
 * written anything, exactly where its stored entry lands when it settles.
 * These checks read the shipped stylesheet and page so the live tail can never
 * again render flush against the transcript and jump when the run settles.
 */

function read(path: string): string {
  return readFileSync(new URL(path, import.meta.url), "utf8") as string;
}

function ruleBody(css: string, selector: string): string {
  const source = css.replace(/\/\*[\s\S]*?\*\//g, "");
  // A top-level rule: the selector starts a line and is followed by its block.
  const start = source.indexOf(`\n${selector} {`);
  if (start < 0) {
    throw new Error(`missing rule ${selector}`);
  }
  const open = source.indexOf("{", start);
  return source.slice(open + 1, source.indexOf("}", open));
}

describe("live tail spacing", () => {
  const css = read("./chat.css");

  test("stored entries, the live tail, and the live turn share one entry gap", () => {
    for (const selector of [".chat-thread-flow", ".chat-thread__list", ".chat-live-turn"]) {
      const body = ruleBody(css, selector);
      expect(body).toMatch(/display:\s*flex/);
      expect(body).toMatch(/flex-direction:\s*column/);
      expect(body).toMatch(/gap:\s*var\(--chat-entry-gap\)/);
    }
    expect(ruleBody(css, ".chat-stream__inner")).toMatch(/--chat-entry-gap:\s*18px/);
  });

  test("the live tail renders inside the transcript's flow", () => {
    const page = read("./page.tsx");
    expect(page).toMatch(
      /<div className="chat-thread-flow">\s*<ChatThread[\s\S]*?\/>\s*\{liveTail\}\s*<\/div>/,
    );
    expect(page).toContain('<div className="chat-thread-flow">{liveTail}</div>');
  });
});
