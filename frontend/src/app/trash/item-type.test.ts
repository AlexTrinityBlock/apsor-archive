// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, test } from "bun:test";

import { extensionOf, itemType } from "./item-type";

describe("item type", () => {
  test("folders are folders whatever the name", () => {
    expect(itemType("folder", null, "Photos.pdf").id).toBe("folder");
  });

  test("an exact MIME type wins over the extension", () => {
    expect(itemType("file", "application/pdf", "scan.bin").id).toBe("pdf");
    expect(itemType("file", "image/jpeg; charset=binary", "x.png").id).toBe("jpeg");
    expect(itemType("file", "text/plain", "notes.md").id).toBe("text");
  });

  test("the extension resolves generic or missing MIME types", () => {
    expect(itemType("file", "application/octet-stream", "Report.DOCX").id).toBe("word");
    expect(itemType("file", null, "photo.jpg").id).toBe("jpeg");
    expect(itemType("file", null, "tool.py").id).toBe("code");
  });

  test("a MIME family is the next fallback", () => {
    expect(itemType("file", "image/tiff", "scan").id).toBe("image");
    expect(itemType("file", "audio/ogg", "voice").id).toBe("audio");
    expect(itemType("file", "video/webm", "clip").id).toBe("video");
    expect(itemType("file", "text/x-log", "run").id).toBe("text");
  });

  test("unknown types name the extension, or none", () => {
    expect(itemType("file", null, "data.parquet")).toEqual({ id: "generic", ext: "PARQUET" });
    expect(itemType("file", null, "README")).toEqual({ id: "genericNoExt", ext: "" });
    expect(itemType("file", null, ".env").id).toBe("genericNoExt");
    expect(itemType("file", "constructor", "x").id).toBe("genericNoExt");
  });

  test("reads extensions the way people expect", () => {
    expect(extensionOf("a.tar.gz")).toBe("gz");
    expect(extensionOf("trailing.")).toBe("");
    expect(extensionOf("/a/b/Name.PDF")).toBe("pdf");
  });
});
