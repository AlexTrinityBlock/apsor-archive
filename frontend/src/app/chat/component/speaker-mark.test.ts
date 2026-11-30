// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { afterEach, describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { I18nProvider } from "../../i18n";
import { SpeakerMarkView } from "./SpeakerMark";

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

/** Bun's navigator reports no language, so pin one for locale detection. */
function pinEnglish(): void {
  Object.defineProperty(globalThis, "navigator", {
    value: { language: "en", languages: ["en"] },
    configurable: true,
    writable: true,
  });
}

describe("speaker mark in work mode", () => {
  test("the reply author keeps the name and swaps only the portrait", () => {
    pinEnglish();
    const render = (workMode: boolean) =>
      renderToStaticMarkup(
        createElement(
          I18nProvider,
          null,
          createElement(SpeakerMarkView, {
            name: "Iris",
            portrait: "/companions/iris/portrait.avif",
            accent: "#336699",
            workMode,
          }),
        ),
      );
    const normal = render(false);
    expect(normal).toContain("portrait.avif");
    expect(normal).toContain("Iris");
    const work = render(true);
    expect(work).not.toContain("portrait.avif");
    expect(work).toContain('data-work-icon="grounded-answer"');
    expect(work).toContain("Iris");
    expect(work).toContain("title=");
  });

});
