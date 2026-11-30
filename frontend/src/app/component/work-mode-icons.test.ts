// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";

import { companionShown } from "../companion/preference";
import { BrandMarkView } from "./BrandMark";
import {
  WORK_GLYPHS,
  WORK_ICON_STROKE,
  WorkIcon,
  workFaviconHref,
  workFaviconSvg,
  type WorkIconName,
} from "./WorkModeIcons";

const NAMES = Object.keys(WORK_GLYPHS) as WorkIconName[];

describe("work mode icons", () => {
  test("every glyph shares one line language", () => {
    expect(WORK_ICON_STROKE).toBe(1.5);
    for (const name of NAMES) {
      const html = renderToStaticMarkup(createElement(WorkIcon, { name, size: 16 }));
      expect(html).toContain('viewBox="0 0 24 24"');
      expect(html).toContain('stroke="currentColor"');
      expect(html).toContain('stroke-width="1.5"');
      expect(html).toContain('stroke-linecap="round"');
      expect(html).toContain('stroke-linejoin="round"');
      expect(html).toContain('aria-hidden="true"');
      expect(html).toContain(`data-work-icon="${name}"`);
      expect(html).not.toContain("<img");
    }
  });

  test("the favicon is a standalone SVG built from the archive-core glyph", () => {
    const svg = workFaviconSvg();
    expect(svg.startsWith("<svg")).toBe(true);
    for (const d of WORK_GLYPHS["archive-core"].strokes) {
      expect(svg).toContain(d);
    }
    expect(svg).toContain("prefers-color-scheme:dark");
    expect(workFaviconHref().startsWith("data:image/svg+xml,")).toBe(true);
  });
});

describe("work mode swaps", () => {
  test("the brand seal shows the portrait normally and the line mark in work mode", () => {
    const normal = renderToStaticMarkup(createElement(BrandMarkView, { size: 36, workMode: false }));
    expect(normal).toContain('src="/icon-192.png"');
    const work = renderToStaticMarkup(createElement(BrandMarkView, { size: 36, workMode: true }));
    expect(work).not.toContain("<img");
    expect(work).toContain('data-work-icon="archive-core"');
  });

  test("work mode suppresses the overlay without changing the account setting", () => {
    expect(companionShown(true, false)).toBe(true);
    expect(companionShown(true, true)).toBe(false);
    expect(companionShown(false, false)).toBe(false);
    expect(companionShown(false, true)).toBe(false);
  });
});
