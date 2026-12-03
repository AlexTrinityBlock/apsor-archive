// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  chunkPageRange,
  clampPage,
  pageJumpTarget,
  pageLabelParts,
  readPageNumber,
  resolveJumpPage,
  viewerUrlPage,
} from "./page-target";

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

describe("readPageNumber", () => {
  test("accepts positive safe integers and their decimal strings", () => {
    expect(readPageNumber(5)).toBe(5);
    expect(readPageNumber("12")).toBe(12);
    expect(readPageNumber(" 3 ")).toBe(3);
  });

  test("rejects everything else", () => {
    for (const value of [0, -1, 1.5, Number.NaN, Number.MAX_SAFE_INTEGER + 2, "0", "-2", "1e3", "2.0", "", "x", null, undefined, {}, "99999999999999999"]) {
      expect(readPageNumber(value)).toBeNull();
    }
  });
});

describe("viewerUrlPage", () => {
  test("reads a validated page from the viewer query", () => {
    expect(viewerUrlPage("/viewer/file/7?chunk=3&page=4")).toBe(4);
    expect(viewerUrlPage("/viewer/file/7?page=2#top")).toBe(2);
  });

  test("is null without a valid page", () => {
    expect(viewerUrlPage(null)).toBeNull();
    expect(viewerUrlPage("/viewer/file/7")).toBeNull();
    expect(viewerUrlPage("/viewer/file/7?chunk=3")).toBeNull();
    expect(viewerUrlPage("/viewer/file/7?page=0")).toBeNull();
    expect(viewerUrlPage("/viewer/file/7?page=abc")).toBeNull();
    expect(viewerUrlPage("/viewer/file/7#page=3")).toBeNull();
  });
});

describe("resolveJumpPage", () => {
  test("an explicit page wins over the chunk's page", () => {
    expect(resolveJumpPage("pdf", 9, { start: 2, end: 3 })).toBe(9);
    expect(resolveJumpPage("pptx", 4, null)).toBe(4);
    expect(resolveJumpPage("docx", 6, { start: 1, end: 1 })).toBe(6);
  });

  test("falls back to the chunk's first page", () => {
    expect(resolveJumpPage("pdf", null, { start: 2, end: 3 })).toBe(2);
    expect(resolveJumpPage("pdf", null, null)).toBeNull();
  });

  test("ignores pages for non-paged viewers", () => {
    expect(resolveJumpPage("markdown", 3, { start: 3, end: 3 })).toBeNull();
    expect(resolveJumpPage("image", 1, null)).toBeNull();
  });
});
