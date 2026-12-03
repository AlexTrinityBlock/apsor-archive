// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { textThumbState, usesLiveText } from "./text-thumb";

describe("usesLiveText", () => {
  test("Markdown and plain-text files are text-first", () => {
    for (const path of [
      "/notes/a.md",
      "/notes/b.MARKDOWN",
      "/notes/c.txt",
      "/data/d.json",
      "/data/e.jsonl",
      "/logs/f.log",
      "/cfg/g.toml",
      "/cfg/h.ini",
      "/cfg/app.env",
    ]) {
      expect(usesLiveText(path)).toBe(true);
    }
  });

  test("CSV, spreadsheets, documents, and images keep their image thumbnails", () => {
    for (const path of [
      "/data/a.csv",
      "/data/b.xlsx",
      "/docs/c.docx",
      "/docs/d.pptx",
      "/docs/e.pdf",
      "/photos/f.png",
      "/misc/no-extension",
    ]) {
      expect(usesLiveText(path)).toBe(false);
    }
  });
});

describe("textThumbState", () => {
  test("shows a skeleton while the excerpt loads", () => {
    expect(textThumbState("/a.md", true, { isError: false, data: undefined })).toEqual({
      status: "loading",
    });
  });

  test("paints the excerpt with the truncation flag from the backend", () => {
    expect(
      textThumbState("/a.md", true, {
        isError: false,
        data: { text: "# Hi", truncated: true },
      }),
    ).toEqual({ status: "ready", text: "# Hi", markdown: true, truncated: true });
    expect(
      textThumbState("/a.txt", true, { isError: false, data: { text: "hi", truncated: false } }),
    ).toEqual({ status: "ready", text: "hi", markdown: false, truncated: false });
  });

  test("falls back to the type tile, never the image, when no excerpt exists", () => {
    expect(textThumbState("/a.md", true, { isError: true })).toEqual({ status: "unavailable" });
    expect(
      textThumbState("/a.md", true, { isError: false, data: { text: null, truncated: false } }),
    ).toEqual({ status: "unavailable" });
    expect(
      textThumbState("/a.md", true, { isError: false, data: { text: "  ", truncated: false } }),
    ).toEqual({ status: "unavailable" });
    expect(textThumbState("/a.md", false, { isError: false, data: undefined })).toEqual({
      status: "unavailable",
    });
  });
});
