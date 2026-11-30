// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { afterEach, describe, expect, test } from "bun:test";
import { createElement, type ComponentType } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { I18nProvider } from "../../i18n";
import { AppearanceSection } from "./AppearanceSection";
import { LanguagePanel } from "./LanguagePanel";

type Globals = Record<string, unknown>;
const globals = globalThis as unknown as Globals;
const savedNavigator = globals.navigator;

afterEach(() => {
  Object.defineProperty(globalThis, "navigator", {
    value: savedNavigator,
    configurable: true,
    writable: true,
  });
});

function renderEnglish(component: ComponentType): string {
  Object.defineProperty(globalThis, "navigator", {
    value: { language: "en", languages: ["en"] },
    configurable: true,
    writable: true,
  });
  return renderToStaticMarkup(createElement(I18nProvider, null, createElement(component)));
}

describe("work mode placement", () => {
  test("the Appearance tab holds the Work mode switch and its graph icons", () => {
    const html = renderEnglish(AppearanceSection);
    expect(html).toContain("Appearance");
    expect(html).toContain("Work mode");
    expect(html).toContain('data-work-icon="archive-core"');
    expect(html).toContain('data-work-icon="grounded-answer"');
    expect(html).toContain('data-work-icon="memory-constellation"');
  });

  test("the Language tab is back to the language picker alone", () => {
    const html = renderEnglish(LanguagePanel);
    expect(html).toContain("Language");
    expect(html).not.toContain("Work mode");
    expect(html).not.toContain("data-work-icon");
  });
});
