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
  glyphPrimitives,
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

  test("every glyph is a small connected knowledge graph with one core", () => {
    for (const name of NAMES) {
      const glyph = WORK_GLYPHS[name];
      expect(glyph.nodes.length).toBeGreaterThanOrEqual(5);
      expect(glyph.nodes.length).toBeLessThanOrEqual(8);
      expect(glyph.nodes.filter((node) => node.kind === "core")).toHaveLength(1);
      // Every node sits inside the canvas on the half-pixel grid.
      for (const node of glyph.nodes) {
        expect((node.x * 2) % 1).toBe(0);
        expect((node.y * 2) % 1).toBe(0);
        expect(node.x - node.r).toBeGreaterThanOrEqual(1);
        expect(node.x + node.r).toBeLessThanOrEqual(23);
        expect(node.y - node.r).toBeGreaterThanOrEqual(1);
        expect(node.y + node.r).toBeLessThanOrEqual(23);
      }
      // Every node is reachable from the core through the edges.
      const core = glyph.nodes.findIndex((node) => node.kind === "core");
      const seen = new Set([core]);
      let grew = true;
      while (grew) {
        grew = false;
        for (const [from, to] of glyph.edges) {
          if (seen.has(from) !== seen.has(to)) {
            seen.add(from);
            seen.add(to);
            grew = true;
          }
        }
      }
      expect(seen.size).toBe(glyph.nodes.length);
    }
  });

  test("the three icons are distinct compositions", () => {
    const shapes = NAMES.map((name) => JSON.stringify(WORK_GLYPHS[name]));
    expect(new Set(shapes).size).toBe(NAMES.length);
  });

  test("edges stop at node rings and the core carries the accent", () => {
    for (const name of NAMES) {
      const { lines, circles } = glyphPrimitives(WORK_GLYPHS[name]);
      expect(lines).toHaveLength(WORK_GLYPHS[name].edges.length);
      for (const line of lines) {
        expect(Math.hypot(line.x2 - line.x1, line.y2 - line.y1)).toBeGreaterThan(1);
      }
      expect(circles.filter((circle) => circle.paint === "accent")).toHaveLength(1);
      const html = renderToStaticMarkup(createElement(WorkIcon, { name, size: 20 }));
      expect(html).toContain('class="work-icon__core"');
      expect(html).toContain('class="work-icon__edge"');
    }
  });

  test("the favicon is a standalone SVG built from the archive-core graph", () => {
    const svg = workFaviconSvg();
    expect(svg.startsWith("<svg")).toBe(true);
    const { lines, circles } = glyphPrimitives(WORK_GLYPHS["archive-core"]);
    for (const line of lines) {
      expect(svg).toContain(`x1="${line.x1}" y1="${line.y1}" x2="${line.x2}" y2="${line.y2}"`);
    }
    expect(svg.match(/<circle /g)).toHaveLength(circles.length);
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
