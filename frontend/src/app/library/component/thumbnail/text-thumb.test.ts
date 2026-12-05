// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";
// @ts-expect-error -- Node built-ins are provided by the Bun runtime; the frontend tsconfig does not load @types/node.
import { readdirSync, readFileSync } from "node:fs";
// @ts-expect-error -- Node built-ins are provided by the Bun runtime; the frontend tsconfig does not load @types/node.
import { join } from "node:path";

import { textThumbState, usesLiveText } from "./text-thumb";

const THUMB_DIR = new URL(".", import.meta.url).pathname;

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

describe("usesLiveText for SVG", () => {
  test("an SVG with a server thumbnail paints the server picture", () => {
    expect(usesLiveText("/art/logo.svg", true)).toBe(false);
    expect(usesLiveText("/art/LOGO.SVG", true)).toBe(false);
  });

  test("an SVG without a server thumbnail keeps its text excerpt", () => {
    expect(usesLiveText("/art/logo.svg")).toBe(true);
    expect(usesLiveText("/art/logo.svg", false)).toBe(true);
  });

  test("other markup and text files stay text-first even with a thumbnail", () => {
    for (const path of ["/a/page.html", "/a/feed.xml", "/a/notes.md", "/a/b.txt"]) {
      expect(usesLiveText(path, true)).toBe(true);
    }
  });
});

describe("no client-side SVG rendering", () => {
  test("no thumbnail module loads an original into an image or injects markup", () => {
    for (const name of readdirSync(THUMB_DIR) as string[]) {
      if (!/\.(ts|tsx)$/.test(name) || name.endsWith(".test.ts")) {
        continue;
      }
      const source = readFileSync(join(THUMB_DIR, name), "utf8") as string;
      for (const pattern of [
        /dangerouslySetInnerHTML/,
        /\.innerHTML\b/,
        /insertAdjacentHTML/,
        /createObjectURL/,
        /image\/svg\+xml/,
        /<svg\b/,
      ]) {
        expect({ name, match: pattern.test(source) }).toEqual({ name, match: false });
      }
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
