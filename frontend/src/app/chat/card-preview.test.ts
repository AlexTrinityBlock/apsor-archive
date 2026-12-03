// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import {
  PREVIEW_TABLE_MAX_CELL_CHARS,
  PREVIEW_TABLE_MAX_COLUMNS,
  PREVIEW_TABLE_MAX_ROWS,
  PREVIEW_TEXT_MAX_CHARS,
  isNumericCell,
  livePreviewFor,
  pageExcerptPreview,
  readPreviewTable,
  readPreviewText,
} from "./card-preview";
import { previewMode } from "./component/ResourceCard";
import { readResource } from "./types";

const TABLE = {
  sheet: "Household",
  rows: [
    ["Month", "Income"],
    ["2026-01", "1000"],
  ],
  truncated_rows: false,
  truncated_cols: true,
};

describe("readPreviewTable", () => {
  test("reads a stored table", () => {
    expect(readPreviewTable(TABLE)).toEqual({
      sheet: "Household",
      rows: [
        ["Month", "Income"],
        ["2026-01", "1000"],
      ],
      truncatedRows: false,
      truncatedCols: true,
    });
  });

  test("re-applies the bounds and pads ragged rows", () => {
    const wide = Array.from({ length: 9 }, (_, index) => `c${index}`);
    const table = readPreviewTable({
      rows: [wide, ["x".repeat(200)], ...Array.from({ length: 10 }, () => ["1"])],
    });
    expect(table).not.toBeNull();
    expect(table?.rows).toHaveLength(PREVIEW_TABLE_MAX_ROWS);
    expect(table?.rows.every((row) => row.length === PREVIEW_TABLE_MAX_COLUMNS)).toBe(true);
    expect(Array.from(table?.rows[1][0] ?? "")).toHaveLength(PREVIEW_TABLE_MAX_CELL_CHARS);
    expect(table?.rows[1][1]).toBe("");
    expect(table?.truncatedRows).toBe(true);
    expect(table?.truncatedCols).toBe(true);
    expect(table?.sheet).toBeNull();
  });

  test("rejects malformed or empty tables", () => {
    expect(readPreviewTable(null)).toBeNull();
    expect(readPreviewTable([])).toBeNull();
    expect(readPreviewTable({ rows: "a,b" })).toBeNull();
    expect(readPreviewTable({ rows: [["", " "]] })).toBeNull();
    expect(readPreviewTable({ rows: ["not a row"] })).toBeNull();
    expect(readPreviewTable({ rows: [[1, { html: "<b>" }, "ok"]] })?.rows).toEqual([
      ["", "", "ok"],
    ]);
  });
});

describe("readPreviewText", () => {
  test("keeps line structure and bounds the length", () => {
    expect(readPreviewText("# Title\n\n- item")).toBe("# Title\n\n- item");
    expect(Array.from(readPreviewText("字".repeat(5000)) ?? "")).toHaveLength(
      PREVIEW_TEXT_MAX_CHARS,
    );
    expect(readPreviewText("  \n ")).toBeNull();
    expect(readPreviewText(42)).toBeNull();
  });
});

describe("livePreviewFor", () => {
  const table = readPreviewTable(TABLE);
  const base = {
    previewText: null,
    previewTextTruncated: false,
    previewTable: null,
    livePreview: true,
  };

  test("paints Markdown, plain text, and tables for their kinds", () => {
    expect(
      livePreviewFor({ ...base, kind: "markdown", extension: ".md", previewText: "# Hi" }),
    ).toEqual({ type: "markdown", text: "# Hi", truncated: false });
    expect(
      livePreviewFor({
        ...base,
        kind: "text",
        extension: ".log",
        previewText: "line",
        previewTextTruncated: true,
      }),
    ).toEqual({ type: "text", text: "line", truncated: true });
    expect(
      livePreviewFor({ ...base, kind: "text", extension: ".env", previewText: "KEY=••" })?.type,
    ).toBe("text");
    expect(
      livePreviewFor({ ...base, kind: "json", extension: ".json", previewText: "{}" })?.type,
    ).toBe("text");
    for (const [kind, extension] of [
      ["csv", ".csv"],
      ["spreadsheet", ".xlsx"],
      ["text", ".tsv"],
    ] as const) {
      expect(livePreviewFor({ ...base, kind, extension, previewTable: table })?.type).toBe(
        "table",
      );
    }
  });

  test("a current text card without an excerpt gets the type tile, never the image", () => {
    expect(livePreviewFor({ ...base, kind: "markdown", extension: ".md" })).toEqual({
      type: "tile",
    });
    expect(livePreviewFor({ ...base, kind: "text", extension: ".txt" })).toEqual({
      type: "tile",
    });
  });

  test("older cards and non-text formats keep the image thumbnail", () => {
    const older = { ...base, livePreview: false };
    expect(livePreviewFor({ ...older, kind: "markdown", extension: ".md" })).toBeNull();
    for (const kind of ["docx", "pptx", "pdf", "image"] as const) {
      expect(
        livePreviewFor({ ...base, kind, extension: "", previewText: "text", previewTable: table }),
      ).toBeNull();
    }
    // A tabular card without its table keeps the snapshot.
    expect(livePreviewFor({ ...base, kind: "csv", extension: ".csv" })).toBeNull();
    expect(livePreviewFor({ ...base, kind: null, extension: ".md", previewText: "x" })).toBeNull();
  });
});

describe("previewMode with live previews", () => {
  test("live text or table wins over the thumbnail, never over a PDF", () => {
    expect(previewMode("markdown", true, true, true)).toBe("live");
    expect(previewMode("spreadsheet", true, false, true)).toBe("live");
    expect(previewMode("pdf", true, true, true)).toBe("pdf");
  });

  test("older cards without preview data keep the thumbnail", () => {
    expect(previewMode("markdown", true, true, false)).toBe("thumbnail");
    expect(previewMode("csv", true, false)).toBe("thumbnail");
  });
});

describe("readResource preview fields", () => {
  const file = {
    resource_type: "file",
    resource_id: 7,
    viewer_url: "/viewer/file/7",
    title: "budget.xlsx",
    mime_type: null,
  };

  test("reads the new fields and leaves older cards without them", () => {
    const resource = readResource({
      ...file,
      preview_table: TABLE,
      preview_text: "a",
      preview_text_truncated: true,
      live_preview: true,
    });
    expect(resource?.previewTable?.sheet).toBe("Household");
    expect(resource?.previewText).toBe("a");
    expect(resource?.previewTextTruncated).toBe(true);
    expect(resource?.livePreview).toBe(true);
    const older = readResource(file);
    expect(older?.previewTable).toBeNull();
    expect(older?.previewText).toBeNull();
    expect(older?.previewTextTruncated).toBe(false);
    expect(older?.livePreview).toBe(false);
  });
});

describe("isNumericCell", () => {
  test("right-aligns numbers only", () => {
    for (const value of ["1000", "-3.5", "1,234,567", "$12.00", "45%", " 7 "]) {
      expect(isNumericCell(value)).toBe(true);
    }
    for (const value of ["2026-01", "abc", "", "1.2.3", "12a"]) {
      expect(isNumericCell(value)).toBe(false);
    }
  });
});

describe("pageExcerptPreview", () => {
  test("paints the shown page's text as light Markdown", () => {
    expect(pageExcerptPreview(4, "  # Page four\nBody  ")).toEqual({
      type: "markdown",
      text: "# Page four\nBody",
      truncated: false,
    });
  });

  test("bounds long page text and marks it as continuing", () => {
    const preview = pageExcerptPreview(1, "家".repeat(PREVIEW_TEXT_MAX_CHARS + 10));
    expect(Array.from(preview?.text ?? "")).toHaveLength(PREVIEW_TEXT_MAX_CHARS);
    expect(preview?.truncated).toBe(true);
  });

  test("keeps the usual preview without a page or page text", () => {
    expect(pageExcerptPreview(null, "text")).toBeNull();
    expect(pageExcerptPreview(2, null)).toBeNull();
    expect(pageExcerptPreview(2, "   ")).toBeNull();
  });
});

describe("readResource page", () => {
  const file = { resource_type: "file", resource_id: 7, title: "deck.pptx" };

  test("reads the explicit page, else the viewer URL's page", () => {
    expect(readResource({ ...file, page: 3 })?.page).toBe(3);
    expect(readResource({ ...file, viewer_url: "/viewer/file/7?chunk=2&page=5" })?.page).toBe(5);
    expect(
      readResource({ ...file, page: 2, viewer_url: "/viewer/file/7?chunk=2&page=5" })?.page,
    ).toBe(2);
  });

  test("older cards and invalid pages have no page", () => {
    expect(readResource({ ...file, viewer_url: "/viewer/file/7?chunk=2" })?.page).toBeNull();
    expect(readResource({ ...file, page: 0 })?.page).toBeNull();
    expect(readResource({ ...file, page: 1.5 })?.page).toBeNull();
    expect(readResource({ ...file, page: "x" })?.page).toBeNull();
    expect(readResource({ resource_type: "memory", resource_id: 1, page: 3 })?.page).toBeNull();
  });
});
