// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { afterEach, describe, expect, test } from "bun:test";
import { createElement, type ReactNode } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { ToastProvider } from "../../component/Toast";
import { I18nProvider } from "../../i18n";
import {
  FullTextBlock,
  ToolArgumentsCopy,
  ToolErrorDetail,
} from "./ToolFullRecord";

const globals = globalThis as unknown as Record<string, unknown>;
const savedNavigator = globals.navigator;

afterEach(() => {
  Object.defineProperty(globalThis, "navigator", {
    value: savedNavigator,
    configurable: true,
    writable: true,
  });
});

/** Renders inside the app providers with a fixed English browser locale. */
function render(node: ReactNode): string {
  Object.defineProperty(globalThis, "navigator", {
    value: { language: "en", languages: ["en"] },
    configurable: true,
    writable: true,
  });
  return renderToStaticMarkup(
    createElement(I18nProvider, null, createElement(ToastProvider, null, node)),
  );
}

describe("FullTextBlock", () => {
  test("renders every character in a focusable, labelled, copyable box", () => {
    const text = `${"line of a very long tool result ".repeat(4_000)}END`;
    const html = render(
      createElement(FullTextBlock, {
        text,
        label: "Full result",
        copyLabel: "Copy full result",
      }),
    );
    expect(html).toContain("END");
    expect(html).not.toContain("…");
    expect(html).toContain('class="chat-full-record__text"');
    expect(html).toContain('tabindex="0"');
    expect(html).toContain('role="region"');
    expect(html).toContain('aria-label="Full result"');
    expect(html).toContain('aria-label="Copy full result"');
    expect(html).toContain('aria-live="polite"');
  });
});

describe("ToolErrorDetail", () => {
  test("shows the complete detail with a copy control", () => {
    const detail = `${"x".repeat(5_000)}tail`;
    const html = render(createElement(ToolErrorDetail, { detail }));
    expect(html).toContain(`${"x".repeat(5_000)}tail`);
    expect(html).toContain('aria-label="Copy error detail"');
  });
});

describe("ToolArgumentsCopy", () => {
  test("offers one control that copies every argument", () => {
    const html = render(
      createElement(ToolArgumentsCopy, {
        args: { query: "q", nested: { deep: [1, 2, 3] } },
        target: { current: null },
      }),
    );
    expect(html).toContain('aria-label="Copy all arguments"');
    expect(html).not.toContain("disabled");
  });
});
