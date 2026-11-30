// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
// @ts-expect-error -- Node built-ins are available under Bun; the frontend tsconfig does not load @types/node.
import { readFileSync } from "node:fs";

/**
 * The reader's opacity mode is authoritative: avoidance and busy signals may
 * only set --companion-fade, which auto mode honours. These checks read the
 * shipped stylesheet so a step-aside rule can never override Opaque or
 * Translucent again.
 */

interface CssRule {
  readonly selector: string;
  readonly body: string;
}

function rules(): CssRule[] {
  const css = readFileSync(new URL("./companion.css", import.meta.url), "utf8") as string;
  const source = css.replace(/\/\*[\s\S]*?\*\//g, "");
  const found: CssRule[] = [];
  // Innermost blocks only: a rule inside @media or a keyframe step is still
  // read with the selector text that directly precedes its `{`.
  let start = 0;
  let open = -1;
  for (let index = 0; index < source.length; index += 1) {
    const char = source[index];
    if (char === "{") {
      open = index;
    } else if (char === "}") {
      if (open >= 0) {
        const selector = source.slice(start, open).trim().split(/\s+/).join(" ");
        const body = source.slice(open + 1, index);
        for (const part of splitSelectors(selector)) {
          found.push({ selector: part, body });
        }
      }
      open = -1;
      start = index + 1;
      continue;
    } else {
      continue;
    }
    // A nested `{` (an @media or @keyframes header) resets the selector start.
    const previous = source.lastIndexOf("{", index - 1);
    const previousClose = source.lastIndexOf("}", index - 1);
    if (previous > previousClose) {
      start = previous + 1;
    }
  }
  return found;
}

/** Split a selector list on top-level commas (not those inside `:not(...)`). */
function splitSelectors(selector: string): string[] {
  const parts: string[] = [];
  let depth = 0;
  let current = "";
  for (const char of selector) {
    if (char === "(") depth += 1;
    if (char === ")") depth -= 1;
    if (char === "," && depth === 0) {
      parts.push(current.trim());
      current = "";
    } else {
      current += char;
    }
  }
  parts.push(current.trim());
  return parts;
}

function declaredOpacity(body: string): string | null {
  const match = /(?:^|[;\s])opacity\s*:\s*([^;]+)/.exec(body);
  return match ? (match[1] ?? "").trim() : null;
}

/** Overlay rules that paint the figure: `.companion… .companion-stage`. */
function overlayStageRules(): CssRule[] {
  return rules().filter(
    (rule) => rule.selector.startsWith(".companion.") && rule.selector.endsWith(" .companion-stage"),
  );
}

describe("companion opacity modes", () => {
  test("only an opacity-mode rule sets the figure's opacity", () => {
    const offenders = overlayStageRules()
      .filter((rule) => declaredOpacity(rule.body) !== null)
      .filter((rule) => !/\.opacity-(opaque|translucent|auto)\b/.test(rule.selector))
      .map((rule) => rule.selector);
    expect(offenders).toEqual([]);
  });

  test("opaque is exactly 1 and translucent exactly 0.55", () => {
    const opaque = overlayStageRules().filter((rule) => rule.selector === ".companion.opacity-opaque .companion-stage");
    const translucent = overlayStageRules().filter(
      (rule) => rule.selector === ".companion.opacity-translucent .companion-stage",
    );
    expect(opaque.map((rule) => declaredOpacity(rule.body))).toEqual(["1"]);
    expect(translucent.map((rule) => declaredOpacity(rule.body))).toEqual(["0.55"]);
  });

  test("no rule lowers opaque or translucent while peeking or busy", () => {
    const lowering = overlayStageRules().filter((rule) => {
      const value = declaredOpacity(rule.body);
      return (
        value !== null &&
        /\.opacity-(opaque|translucent)\b/.test(rule.selector) &&
        /is-peek|is-busy/.test(rule.selector)
      );
    });
    expect(lowering).toEqual([]);
  });

  test("the desktop in-place step-aside only feeds auto mode", () => {
    const fade = overlayStageRules().filter((rule) => rule.selector.includes(".is-peek-fade"));
    expect(fade.length).toBeGreaterThan(0);
    for (const rule of fade) {
      expect(declaredOpacity(rule.body)).toBeNull();
      expect(rule.body).toContain("--companion-fade");
    }
  });

  test("auto mode honours the step-aside fade", () => {
    const auto = overlayStageRules().filter((rule) => rule.selector === ".companion.opacity-auto .companion-stage");
    expect(auto.map((rule) => declaredOpacity(rule.body))).toEqual(["var(--companion-fade, 1)"]);
  });

  test("the overlay root is only faded when hidden", () => {
    const root = rules().filter(
      (rule) =>
        /^\.companion(?:$|[.:])/.test(rule.selector) &&
        !rule.selector.includes(" ") &&
        declaredOpacity(rule.body) !== null,
    );
    expect(root.map((rule) => rule.selector)).toEqual([".companion.is-hidden"]);
  });
});
