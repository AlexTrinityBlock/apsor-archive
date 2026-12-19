// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { buildToolPreview } from "./tool-preview";

describe("buildToolPreview read_file images and grep", () => {
  test("reads the thumbnail chip, status, and text excerpts", () => {
    const preview = buildToolPreview("read_file", {
      file_id: 42,
      file_name: "hills.png",
      raw_file_path: "/photos/hills.png",
      image_status: "attached",
      thumbnail: { version: "0123456789abcdef", width: 320, height: 240 },
      chunks: [{ chunk: 1, excerpt: "Rolling hills under a clear sky." }],
      image_ref: { file_id: 42, variant: "full" },
    });
    expect(preview).toEqual({
      kind: "image",
      fileId: 42,
      title: "hills.png",
      thumbnail: { version: "0123456789abcdef", width: 320, height: 240 },
      status: "attached",
      text: "Rolling hills under a clear sky.",
    });
  });

  test("reads an offset read's text from content", () => {
    const preview = buildToolPreview("read_file", {
      file_id: 42,
      file_name: "hills.png",
      image_status: "thumbnail_attached",
      mode: "chunk",
      content: "Rolling hills under a clear sky.",
    });
    expect(preview.kind).toBe("image");
    if (preview.kind === "image") {
      expect(preview.text).toBe("Rolling hills under a clear sky.");
    }
    const text = buildToolPreview("read_file", {
      file_name: "notes.md",
      mode: "offset",
      content: "Plain words.",
    });
    expect(text).toEqual({ kind: "text", title: "notes.md", text: "Plain words." });
  });

  test("ignores untrusted thumbnails and non-image statuses", () => {
    const preview = buildToolPreview("read_file", {
      file_id: 42,
      image_status: "attached",
      thumbnail: { version: "not-hex", width: 9000, height: 1 },
    });
    expect(preview.kind).toBe("image");
    if (preview.kind === "image") {
      expect(preview.thumbnail).toBeNull();
    }
    const text = buildToolPreview("read_file", {
      file_name: "notes.md",
      image_status: "not_an_image",
      chunks: [{ chunk: 1, excerpt: "Plain words." }],
    });
    expect(text.kind).toBe("text");
  });

  test("lists grep matches as chunk excerpts", () => {
    const preview = buildToolPreview("read_file", {
      file_id: 9,
      grep: "harbour",
      matches: [
        { chunk: 2, excerpt: "the Harbour Light" },
        { chunk: 7, excerpt: "harbour wall" },
        { chunk: "x", excerpt: "dropped" },
      ],
    });
    expect(preview).toEqual({
      kind: "excerpts",
      items: [
        { label: "#2", title: null, excerpt: "the Harbour Light" },
        { label: "#7", title: null, excerpt: "harbour wall" },
      ],
      total: 2,
    });
  });

  test("keeps the no-vision status so the chip can say why", () => {
    const preview = buildToolPreview("read_file", {
      file_id: 7,
      file_name: "scan.jpg",
      image_status: "no_vision",
      thumbnail: null,
    });
    expect(preview.kind).toBe("image");
    if (preview.kind === "image") {
      expect(preview.status).toBe("no_vision");
      expect(preview.thumbnail).toBeNull();
    }
  });
});

describe("buildToolPreview history_message grep", () => {
  test("lists matching past messages with their ids and conversations", () => {
    const preview = buildToolPreview("history_message", {
      grep: 'plum "apple tree"',
      terms: ["plum", "apple tree"],
      has_more: false,
      matches: [
        {
          message_id: 41,
          conversation_title: "Orchard",
          excerpt: "the plum tree by the gate",
        },
        { message_id: 12, excerpt: "an apple tree" },
        { message_id: "x", excerpt: "dropped" },
      ],
    });
    expect(preview).toEqual({
      kind: "excerpts",
      items: [
        { label: "#41", title: "Orchard", excerpt: "the plum tree by the gate" },
        { label: "#12", title: null, excerpt: "an apple tree" },
      ],
      total: 2,
    });
  });

  test("still shows one read message as text", () => {
    const preview = buildToolPreview("history_message", {
      message_id: 41,
      conversation_title: "Orchard",
      content: "the plum tree",
    });
    expect(preview).toEqual({
      kind: "text",
      title: "Orchard",
      text: "the plum tree",
    });
  });
});

describe("buildToolPreview keeps the whole result", () => {
  test("never shortens long text, excerpts, fields, or lists", () => {
    const long = "word ".repeat(2_000).trim();
    const fetched = buildToolPreview("web_fetch", { content: long });
    expect(fetched.kind === "fetch" ? fetched.content : "").toBe(long);

    const results = Array.from({ length: 30 }, (_, index) => ({
      title: `Result ${index}`,
      url: `https://example.com/${index}`,
      excerpt: long,
    }));
    const search = buildToolPreview("web_search", { results });
    expect(search.kind).toBe("search");
    if (search.kind === "search") {
      expect(search.hits).toHaveLength(30);
      expect(search.hits[29].excerpt).toBe(long);
    }

    const generic = buildToolPreview("custom_tool", { note: long });
    expect(generic).toEqual({
      kind: "fields",
      fields: [{ key: "note", value: long }],
      collections: [],
    });
  });
});

describe("buildToolPreview search_tools", () => {
  test("lists each hit id with its purpose verbatim", () => {
    const preview = buildToolPreview("search_tools", {
      tool: "search_tools",
      query: "issue",
      ranking: "hybrid",
      hits: [
        { id: "read_file", purpose: "Read one file", source: "builtin" },
        { id: "mcp.gh.create_issue", purpose: "Create an issue", source: "mcp" },
      ],
    });
    expect(preview).toEqual({
      kind: "excerpts",
      items: [
        { label: "read_file", title: null, excerpt: "Read one file" },
        { label: "mcp.gh.create_issue", title: null, excerpt: "Create an issue" },
      ],
      total: 2,
    });
  });

  test("shows nothing for an empty hit list", () => {
    expect(buildToolPreview("search_tools", { hits: [] })).toEqual({
      kind: "none",
    });
  });
});
