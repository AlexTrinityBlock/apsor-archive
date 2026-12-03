// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { chunkPageRange, clampPage, pageJumpTarget, pageLabelParts } from "./page-target";

describe("chunkPageRange", () => {
  test("reads a single page and a range", () => {
    expect(chunkPageRange({ page_start: 3, page_end: 3 })).toEqual({ start: 3, end: 3 });
    expect(chunkPageRange({ page_start: 3, page_end: 4 })).toEqual({ start: 3, end: 4 });
  });

  test("treats missing, partial, or invalid pages as no page", () => {
    expect(chunkPageRange(null)).toBeNull();
    expect(chunkPageRange({})).toBeNull();
    expect(chunkPageRange({ page_start: null, page_end: null })).toBeNull();
    expect(chunkPageRange({ page_start: 2, page_end: null })).toBeNull();
    expect(chunkPageRange({ page_start: 0, page_end: 1 })).toBeNull();
    expect(chunkPageRange({ page_start: 5, page_end: 4 })).toBeNull();
    expect(chunkPageRange({ page_start: 1.5, page_end: 2 })).toBeNull();
  });
});

describe("pageJumpTarget", () => {
  test("jumps to the first page for page-based viewers", () => {
    const range = { start: 7, end: 8 };
    expect(pageJumpTarget("pdf", range)).toBe(7);
    expect(pageJumpTarget("pptx", range)).toBe(7);
    expect(pageJumpTarget("docx", range)).toBe(7);
  });

  test("keeps today's behaviour for other kinds and for no page", () => {
    expect(pageJumpTarget("markdown", { start: 2, end: 2 })).toBeNull();
    expect(pageJumpTarget("spreadsheet", { start: 2, end: 2 })).toBeNull();
    expect(pageJumpTarget("image", { start: 1, end: 1 })).toBeNull();
    expect(pageJumpTarget("pdf", null)).toBeNull();
  });
});

describe("clampPage", () => {
  test("keeps the page inside the document", () => {
    expect(clampPage(3, 10)).toBe(3);
    expect(clampPage(12, 10)).toBe(10);
    expect(clampPage(0, 10)).toBe(1);
    expect(clampPage(-4, 10)).toBe(1);
    expect(clampPage(4, 0)).toBe(1);
    expect(clampPage(Number.NaN, 5)).toBe(1);
  });
});

describe("pageLabelParts", () => {
  test("uses the single-page key for one page and the range key otherwise", () => {
    expect(pageLabelParts({ start: 12, end: 12 })).toEqual({
      key: "library.viewer.citation.pageSingle",
      values: { page: 12 },
    });
    expect(pageLabelParts({ start: 3, end: 4 })).toEqual({
      key: "library.viewer.citation.pageRange",
      values: { start: 3, end: 4 },
    });
  });
});
