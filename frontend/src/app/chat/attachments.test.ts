// @ts-expect-error -- `bun:test` is provided by the Bun runtime; the frontend tsconfig does not load @types/bun.
import { describe, expect, it } from "bun:test";

import type { AgentEntrySchema } from "../generated-apis-types/schemas";
import {
  fileTypeLabel,
  isChatUploadFile,
  nameClipboardImage,
} from "./attachments";
import { readUserAttachments } from "./types";

function entry(data: Record<string, unknown>): AgentEntrySchema {
  return { data } as unknown as AgentEntrySchema;
}

describe("readUserAttachments", () => {
  it("reads archive files and keeps a retired chat image as unavailable", () => {
    const files = readUserAttachments(
      entry({
        attachments: [
          {
            file_id: 41,
            file_name: "shot.png",
            mime_type: "image/png",
            size_bytes: 1200,
            image_ref: { width: 640, height: 480 },
          },
          { file_id: 42, file_name: "notes.md", mime_type: "text/markdown", size_bytes: 9 },
          { id: 7, file_name: "old.png", mime_type: "image/png", size_bytes: 5 },
          { file_id: 43 },
        ],
      }),
    );
    expect(files).toEqual([
      {
        fileId: 41,
        fileName: "shot.png",
        mimeType: "image/png",
        sizeBytes: 1200,
        width: 640,
        height: 480,
      },
      {
        fileId: 42,
        fileName: "notes.md",
        mimeType: "text/markdown",
        sizeBytes: 9,
        width: null,
        height: null,
      },
      {
        fileId: null,
        fileName: "old.png",
        mimeType: "image/png",
        sizeBytes: 5,
        width: null,
        height: null,
      },
    ]);
  });

  it("ignores entries without attachments", () => {
    expect(readUserAttachments(entry({}))).toEqual([]);
  });
});

describe("chat upload helpers", () => {
  it("accepts archive types by name and labels the type", () => {
    expect(isChatUploadFile(new File(["x"], "plan.pdf"))).toBe(true);
    expect(isChatUploadFile(new File(["x"], "tool.exe"))).toBe(false);
    expect(fileTypeLabel("plan.final.pdf")).toBe("PDF");
    expect(fileTypeLabel("README")).toBe("FILE");
  });

  it("names a pasted screenshot and leaves named files alone", () => {
    const pasted = nameClipboardImage(new File(["x"], "", { type: "image/jpeg" }), 0);
    expect(pasted.name).toMatch(/^pasted-image-\d+-1\.jpg$/);
    const named = new File(["x"], "a.png", { type: "image/png" });
    expect(nameClipboardImage(named, 0)).toBe(named);
  });
});
