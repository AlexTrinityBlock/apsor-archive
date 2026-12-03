// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  DOCX_FIT_GUTTER,
  DOCX_OPTIONS,
  DOCX_VIEWER_OPTIONS,
  docxFitScale,
  scrollToDocxPage,
} from "./docx-config";

describe("docxFitScale", () => {
  test("never scales a page up", () => {
    expect(docxFitScale(1200, 816)).toBe(1);
  });

  test("scales an A4/Letter page down to fit a phone-width frame", () => {
    const scale = docxFitScale(342, 816);
    expect(scale).toBeLessThan(1);
    expect(816 * scale).toBeLessThanOrEqual(342 - DOCX_FIT_GUTTER * 2 + 1);
  });

  test("falls back to 1 for unmeasured sizes", () => {
    expect(docxFitScale(0, 816)).toBe(1);
    expect(docxFitScale(342, 0)).toBe(1);
  });
});

describe("scrollToDocxPage", () => {
  function fakeFrame(count: number) {
    const scrolled: number[] = [];
    const pages = Array.from({ length: count }, (_, index) => ({
      scrollIntoView: () => scrolled.push(index + 1),
    }));
    const frame = { querySelectorAll: () => pages } as unknown as Document;
    return { frame, scrolled };
  }

  test("scrolls the requested rendered page into view", () => {
    const { frame, scrolled } = fakeFrame(5);
    expect(scrollToDocxPage(frame, 3)).toBe(true);
    expect(scrolled).toEqual([3]);
  });

  test("clamps a page beyond the rendered layout to the last page", () => {
    const { frame, scrolled } = fakeFrame(2);
    expect(scrollToDocxPage(frame, 9)).toBe(true);
    expect(scrolled).toEqual([2]);
  });

  test("does nothing without rendered pages", () => {
    const { frame, scrolled } = fakeFrame(0);
    expect(scrollToDocxPage(frame, 1)).toBe(false);
    expect(scrolled).toEqual([]);
  });

  test("only the viewer honours Word's rendered page breaks", () => {
    expect(DOCX_VIEWER_OPTIONS.ignoreLastRenderedPageBreak).toBe(false);
    expect("ignoreLastRenderedPageBreak" in DOCX_OPTIONS).toBe(false);
  });
});
