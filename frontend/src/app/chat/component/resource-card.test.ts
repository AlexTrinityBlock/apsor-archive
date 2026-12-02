// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { memoryPreviewText, previewMode, textThumbnailBadge } from "./ResourceCard";
import { readResource } from "../types";

describe("textThumbnailBadge", () => {
  test("uses the presented extension for known text formats", () => {
    expect(textThumbnailBadge("events.jsonl")).toBe("JSONL");
    expect(textThumbnailBadge("settings.toml")).toBe("TOML");
    expect(textThumbnailBadge("settings.ini")).toBe("INI");
    expect(textThumbnailBadge(".env")).toBe("ENV");
    expect(textThumbnailBadge("server.log")).toBe("LOG");
    expect(textThumbnailBadge("notes.txt")).toBe("TXT");
  });

  test("keeps the generic badge for unknown or missing text names", () => {
    expect(textThumbnailBadge("LICENSE")).toBe("TXT");
    expect(textThumbnailBadge("data.unknown")).toBe("TXT");
    expect(textThumbnailBadge(null)).toBe("TXT");
  });
});

describe("memoryPreviewText", () => {
  test("collapses whitespace and keeps short text whole", () => {
    expect(memoryPreviewText("  Plum jam\n\n uses rock sugar.  ")).toBe(
      "Plum jam uses rock sugar.",
    );
  });

  test("clips long text by code point with an ellipsis", () => {
    const clipped = memoryPreviewText("祖母的梅子果醬".repeat(40), 10);
    expect(Array.from(clipped)).toHaveLength(10);
    expect(clipped.endsWith("…")).toBe(true);
    expect(memoryPreviewText("😀".repeat(20), 5)).toBe("😀😀😀😀…");
  });

  test("returns nothing without an excerpt", () => {
    expect(memoryPreviewText(null)).toBe("");
  });
});

describe("readResource excerpt", () => {
  const memory = {
    resource_type: "memory",
    resource_id: 3,
    viewer_url: "/viewer/memory/3",
    title: "Jam recipe",
    mime_type: null,
  };

  test("reads a presented memory's excerpt", () => {
    expect(readResource({ ...memory, excerpt: "Rock sugar." })?.excerpt).toBe(
      "Rock sugar.",
    );
  });

  test("older transcripts have none", () => {
    expect(readResource(memory)?.excerpt).toBeNull();
    expect(
      readResource({ ...memory, resource_type: "file", excerpt: "   " })?.excerpt,
    ).toBeNull();
  });

  test("reads what read_file showed for a file", () => {
    expect(
      readResource({ ...memory, resource_type: "file", excerpt: "# Plum tree" })
        ?.excerpt,
    ).toBe("# Plum tree");
  });
});

describe("previewMode", () => {
  test("prefers a server thumbnail over everything else", () => {
    expect(previewMode("markdown", true, true)).toBe("thumbnail");
    expect(previewMode("spreadsheet", true, false)).toBe("thumbnail");
    expect(previewMode("pdf", true, true)).toBe("pdf");
  });

  test("falls back to read text before a bare type tile", () => {
    expect(previewMode("markdown", false, true)).toBe("text");
    expect(previewMode("spreadsheet", false, true)).toBe("text");
    expect(previewMode("markdown", false, false)).toBe("tile");
  });

  test("keeps the live image and PDF renderers", () => {
    expect(previewMode("image", false, true)).toBe("image");
    expect(previewMode("pdf", false, true)).toBe("pdf");
  });
});
